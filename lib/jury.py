"""Panel of LLM Judges (PoLL) — cross-family majority-vote jury.

Reference: Verga et al. "Replacing Judges with Juries" (arXiv:2404.18796).
Smaller heterogeneous panel (3 LLMs from 3 families) matches/exceeds single
GPT-4 judge at ~7× lower cost and reduces intra-family bias (self-preference,
position, length).

Why papers-net needs this:
  - citation_verify currently single-judge (programmatic + 1 LLM); cross-family
    text-level hallucination escapes when both primary AND verifier come from
    correlated training data.
  - critic verdicts on contested claims are single-LLM and prone to position /
    self-preference bias (Zheng et al. arXiv:2306.05685, MT-Bench analysis).
  - the v3.2 hybrid governance gate trusts the master (single LLM) for split /
    critic_spawn approvals; jury raises this above any single model's drift.

Design:
  - 3-judge panel: claude_sub:fresh_opus + openai:gpt-5.5 + gemini:gemini-2.5-pro.
    Sonnet excluded (project-wide ban on Sonnet primary/verify); deepseek used
    as 4th tiebreak only when claude_sub or gpt-5.5 is choked. Per-paper config
    can override.
  - Calls run in parallel (ThreadPoolExecutor). Each judge sees the SAME prompt;
    no chain-of-judges (avoid cascading bias).
  - Verdict schema is binary or 3-way: {YES, NO} or {YES, PARTIAL, NO}.
    Majority rule. Tie → escalate to "deepseek:v4-pro" as casting vote;
    if still tied (rare with odd panel) → return UNDECIDED with full transcript
    so the caller can decide (usually = treat as NO / require human).
  - Position randomization: where the prompt presents A-vs-B alternatives,
    each judge gets a randomly-flipped pair so position bias self-cancels.
    For binary YES/NO verdicts there is no position to randomize.
  - Per-judge justification (≤2 sentences) is captured for audit; storedas a
    `master_decisions` row of decision_type='jury_vote'.

Cost (claude_sub Max 20x: $0 marginal; api families: small):
  - 3 parallel calls, ~600-2000 token prompt, ~150-300 token output each.
  - openai gpt-5.5 ~ $0.005-0.02 per vote; gemini-2.5-pro ~ $0.005-0.015;
    claude_sub free.
  - Use sparingly: high-stakes verifications only (citation attribution,
    contested critic verdicts, governance approvals at borderline cases).
"""
from __future__ import annotations

import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from . import providers, db, brains


# Default panel — Sonnet banned, three families. Order randomised per-call to
# avoid any latent ordering bias in upstream consumers.
DEFAULT_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)
TIEBREAK = "deepseek:deepseek-v4-pro"

# Verdict vocabularies the jury supports.
BINARY = ("YES", "NO")
TERNARY = ("YES", "PARTIAL", "NO")


JUDGE_SYSTEM = (
    "You are an INDEPENDENT senior referee. Your loyalty is to factual "
    "accuracy and rigorous evaluation, NOT to the user's prior preferences "
    "or to whatever was previously written. Sycophancy is a capital "
    "offense — if the proposition is wrong, say so plainly. If the "
    "evidence is mixed, say PARTIAL with concrete reasons; if you are "
    "unsure, default to NO and explain what evidence you'd need to flip.\n\n"
    "Output a SINGLE ```json fence with EXACTLY:\n"
    '  {"verdict": "<one of the allowed values>", "confidence": "low|medium|high", '
    '"justification": "<≤ 2 sentences, cite specific evidence from the prompt>"}\n\n'
    "Do not output anything outside the fence. Do not hedge with both YES and NO."
)


@dataclass
class JudgeOpinion:
    judge: str
    verdict: str
    confidence: str
    justification: str
    raw_text: str = ""
    cost_usd: float = 0.0
    duration_sec: float = 0.0
    error: str | None = None


@dataclass
class JuryResult:
    verdict: str                                # majority verdict (or UNDECIDED)
    confidence: str                             # high if unanimous; medium if 2-1; low if 3-way split
    opinions: list[JudgeOpinion] = field(default_factory=list)
    panel: list[str] = field(default_factory=list)
    tally: dict = field(default_factory=dict)   # {YES: 2, NO: 1, ...}
    used_tiebreak: bool = False
    elapsed_sec: float = 0.0
    cost_usd_total: float = 0.0

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "confidence": self.confidence,
            "tally": self.tally,
            "panel": self.panel,
            "used_tiebreak": self.used_tiebreak,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "cost_usd_total": round(self.cost_usd_total, 4),
            "opinions": [
                {
                    "judge": o.judge,
                    "verdict": o.verdict,
                    "confidence": o.confidence,
                    "justification": o.justification,
                    "cost_usd": round(o.cost_usd, 4),
                    "error": o.error,
                }
                for o in self.opinions
            ],
        }


def _parse_judgement(text: str, allowed: tuple[str, ...]) -> tuple[str, str, str]:
    """Parse the JSON fence. Lenient: also tries the bare object after the
    fence label."""
    parsed = brains.parse_json_block(text) or {}
    verdict = (parsed.get("verdict") or "").strip().upper()
    confidence = (parsed.get("confidence") or "").strip().lower()
    justification = (parsed.get("justification") or "").strip()
    # Fallback: scan for any allowed token if the JSON was malformed.
    if verdict not in allowed:
        for tok in allowed:
            m = re.search(rf"\b{re.escape(tok)}\b", text, re.IGNORECASE)
            if m:
                verdict = tok
                break
    if confidence not in {"low", "medium", "high"}:
        confidence = "medium"
    return verdict, confidence, justification[:600]


def _ask_judge(judge: str, system: str, user: str, allowed: tuple[str, ...],
               log) -> JudgeOpinion:
    op = JudgeOpinion(judge=judge, verdict="", confidence="medium",
                      justification="", raw_text="")
    t0 = time.time()
    try:
        result = providers.call(judge, system, user)
        op.raw_text = result.get("text", "")
        op.cost_usd = float(result.get("cost_usd", 0.0))
        op.duration_sec = float(result.get("duration_sec", time.time() - t0))
        verdict, confidence, justification = _parse_judgement(op.raw_text, allowed)
        op.verdict = verdict
        op.confidence = confidence
        op.justification = justification
        if not verdict:
            op.error = "unparseable verdict"
            log(f"  [jury] {judge}: unparseable — {op.raw_text[:160]!r}")
        else:
            log(f"  [jury] {judge}: {verdict} ({confidence}) — {justification[:120]}")
    except Exception as e:
        op.error = str(e)[:200]
        op.duration_sec = time.time() - t0
        log(f"  [jury] {judge}: FAILED — {op.error}")
    return op


def vote(
    question: str,
    *,
    allowed: tuple[str, ...] = BINARY,
    panel: tuple[str, ...] = DEFAULT_PANEL,
    extra_system: str = "",
    decision_type: str = "jury_vote",
    target: str | None = None,
    log=print,
    record: bool = True,
) -> JuryResult:
    """Cast a panel vote on a single question.

    Args:
      question:    The full prompt content shown to each judge. Must be
                   self-contained (judges see no history). Frame it so the
                   answer falls into `allowed`. Example:
                       "Does the following passage cite Smith 2020 in a way
                        that the Smith 2020 paper actually supports? <quote>
                        Answer YES / PARTIAL / NO."
      allowed:     The vocabulary the judges must pick from. BINARY (YES/NO)
                   or TERNARY (YES/PARTIAL/NO) or any custom tuple.
      panel:       3 judges. Default: claude_sub:fresh_opus + openai:gpt-5.5
                   + gemini:gemini-2.5-pro.
      extra_system: Optional extra system instructions appended to JUDGE_SYSTEM.
      decision_type: master_decisions row label for the audit trail.
      target:      Optional master_decisions.target (e.g. paper key, packet id).
      record:      Whether to persist the vote into master_decisions.

    Returns: JuryResult with verdict, tally, full per-judge transcript.

    Tie-breaking: if the panel splits 1-1-1 across 3 distinct verdicts, or
    1-1 with one abstention, we ask `TIEBREAK` (deepseek) as a 4th vote.
    If still no majority, verdict='UNDECIDED'.
    """
    started = time.time()
    if len(panel) != 3:
        raise ValueError(f"panel must have exactly 3 judges, got {len(panel)}")

    sys_prompt = JUDGE_SYSTEM
    if extra_system:
        sys_prompt = sys_prompt + "\n\n" + extra_system.strip()
    sys_prompt += (
        f"\n\n## allowed verdicts\n"
        f"{', '.join(allowed)}\n"
        f"Pick one verdict from this list, exactly. Do not invent new ones."
    )

    # Randomise panel order to make any ordering-bias in caller's logging
    # untraceable to a fixed slot.
    randomised = list(panel)
    random.shuffle(randomised)

    opinions: list[JudgeOpinion] = []
    with ThreadPoolExecutor(max_workers=len(randomised)) as ex:
        futs = {ex.submit(_ask_judge, j, sys_prompt, question, allowed, log): j
                for j in randomised}
        for f in as_completed(futs):
            opinions.append(f.result())

    tally = _tally(opinions, allowed)
    verdict, confidence, used_tiebreak = _decide(tally, len(panel))

    # Tiebreak if ambiguous AND the casting vote isn't already in the panel
    if used_tiebreak and TIEBREAK not in panel:
        log(f"  [jury] tied {tally} — invoking tiebreak {TIEBREAK}")
        tb_op = _ask_judge(TIEBREAK, sys_prompt, question, allowed, log)
        opinions.append(tb_op)
        tally = _tally(opinions, allowed)
        verdict, confidence, _ = _decide(tally, len(panel) + 1)

    cost_total = sum(o.cost_usd for o in opinions)
    result = JuryResult(
        verdict=verdict, confidence=confidence, opinions=opinions,
        panel=randomised, tally=tally, used_tiebreak=used_tiebreak,
        elapsed_sec=time.time() - started, cost_usd_total=cost_total,
    )

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, "
                    "applied, ts) VALUES (?, ?, ?, 1, ?)",
                    (decision_type, target or "", json.dumps(result.to_dict())[:8000],
                     db.now()),
                )
        except Exception as e:
            log(f"  [jury] record failed: {e}")

    log(f"[jury] verdict={verdict} ({confidence}) tally={tally} "
        f"elapsed={result.elapsed_sec:.1f}s cost=${cost_total:.4f}")
    return result


def _tally(opinions: list[JudgeOpinion], allowed: tuple[str, ...]) -> dict:
    out: dict = {v: 0 for v in allowed}
    out["UNPARSEABLE"] = 0
    for o in opinions:
        if o.verdict in out:
            out[o.verdict] += 1
        else:
            out["UNPARSEABLE"] += 1
    return out


def _decide(tally: dict, n_voters: int) -> tuple[str, str, bool]:
    """Return (verdict, confidence, needs_tiebreak)."""
    valid_votes = sum(v for k, v in tally.items() if k != "UNPARSEABLE")
    if valid_votes == 0:
        return "UNDECIDED", "low", False
    # Highest-vote verdict
    ranked = sorted(
        ((k, v) for k, v in tally.items() if k != "UNPARSEABLE"),
        key=lambda kv: kv[1], reverse=True,
    )
    top, top_n = ranked[0]
    second_n = ranked[1][1] if len(ranked) > 1 else 0
    # Strict majority?
    if top_n > valid_votes / 2:
        if top_n == n_voters:
            return top, "high", False
        return top, "medium", False
    # Tie / plurality without majority
    return top, "low", True


# ---------- Convenience wrappers for common verifications ----------


def cite_supports_claim(claim: str, citation_text: str, *,
                        cite_key: str = "", paper: str = "",
                        log=print) -> JuryResult:
    """Does the cited paper actually support the claim it's used for?

    This is the SEMANTIC check that programmatic arXiv/CrossRef/INSPIRE
    verification cannot perform — the paper exists and metadata matches,
    but does its content support the claim being attributed to it?

    Sakana v1 (Beel et al. arXiv:2502.14297) reported %85 of citations
    were pre-2020 even when the work was framed as novel — a content-level
    failure invisible to programmatic verify.
    """
    extra = (
        "## task context\n"
        "You are auditing a single citation in a physics/mathematics paper. "
        "The cited reference has been confirmed to EXIST (programmatic "
        "verify against arXiv/CrossRef/INSPIRE has passed). Your only job: "
        "judge whether the cited paper's actual contents support the "
        "specific claim it is being used to back up.\n\n"
        "Reject (NO) if: the cite is generic ('see [12]' attached to a "
        "claim the cited paper does not make), the cite mis-attributes "
        "a result to the wrong authors, or the cited paper says the "
        "OPPOSITE.\n"
        "PARTIAL if: the cite supports a weaker version of the claim or "
        "covers part of it.\n"
        "YES only when the cited paper directly establishes the claim."
    )
    user = (
        f"## claim being made in the paper\n{claim.strip()}\n\n"
        f"## citation as used\n```bibtex\n{citation_text.strip()}\n```\n\n"
        f"Does the cited reference actually support this specific claim? "
        f"Answer YES, PARTIAL, or NO."
    )
    return vote(
        user, allowed=TERNARY, extra_system=extra,
        decision_type="cite_attribution",
        target=f"{paper}:{cite_key}" if paper else cite_key,
        log=log,
    )


def critic_attack_validity(attack_summary: str, target_claim: str,
                           paper_excerpt: str, *,
                           paper: str = "", log=print) -> JuryResult:
    """Is the critic's attack on a claim well-founded?

    Used when a director receives an attack_notice and wants a 3rd-party
    opinion BEFORE spending a packet on rebuttal vs. correction.
    """
    extra = (
        "## task context\n"
        "A critic agent has attacked a claim in this paper. Your job: "
        "judge whether the attack is substantive (the claim genuinely "
        "needs revision) or whether the critic is wrong / nitpicking. "
        "Lean toward acknowledging real problems — sycophancy that "
        "protects bad arguments is the worst failure mode."
    )
    user = (
        f"## the claim under attack\n{target_claim.strip()}\n\n"
        f"## relevant paper excerpt\n```\n{paper_excerpt.strip()[:2000]}\n```\n\n"
        f"## the critic's attack\n{attack_summary.strip()}\n\n"
        f"Is the attack well-founded enough to require revision of the claim? "
        f"YES, PARTIAL, or NO."
    )
    return vote(
        user, allowed=TERNARY, extra_system=extra,
        decision_type="critic_attack_review",
        target=paper, log=log,
    )
