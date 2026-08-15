"""FaStfact — fast atomic-claim factuality evaluation.

Reference: FaStfact (arXiv:2510.12839). FActScore-style evaluation but
faster: instead of grounding every atomic fact against an external corpus,
we (a) decompose the paper into atomic claims with one LLM pass, (b) sample
a subset, (c) cross-check each via a 3-LLM panel, and (d) report a
support-rate score with per-claim verdicts.

In papers-net (Faz 2 Tier A, 5 May 2026):
  - input: any paper.tex or draft string
  - cost: ~$0.20-0.50/paper run; sample size + panel size tunable
  - replaces: nothing — orthogonal to PaperQA-lite (which grounds individual
    citations against arXiv abstracts), to PoLL jury (per-packet attribution),
    to Lean (theorem-skeleton-only)
  - output: FastfactResult with per-claim verdicts + overall score, persisted
    in master_decisions(decision_type='fastfact').

Default panel: cross-family 3-LLM (claude_sub:fresh_opus + openai:gpt-5.5 +
gemini:gemini-2.5-pro). Falls back to single-LLM if cross-family infeasible
(quota choke).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import providers, db, brains
from . import jury as _jury


DEFAULT_DECOMPOSER = "claude_sub:fresh_opus"
DEFAULT_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)


DECOMPOSER_SYSTEM = (
    "You are an atomic-claim decomposer for a physics paper. Read the "
    "given LaTeX text and emit a JSON list of self-contained, falsifiable "
    "atomic claims. Each claim must be:\n"
    "  - One single factual / mathematical / bibliographic assertion.\n"
    "  - Stand-alone (does not require neighbouring sentences to interpret).\n"
    "  - Verifiable in principle: a knowledgeable reviewer could mark it\n"
    "    YES (supported), NO (contradicted/false), or PARTIAL (true under\n"
    "    a restriction not stated in the claim).\n\n"
    "Skip rhetorical sentences, hedges, transitions, framing prose. Only\n"
    "extract claims that ASSERT something checkable.\n\n"
    "Output: a single ```json fence with one key `claims`, value = list\n"
    "of strings, max 30 claims. Order = appearance in source.\n"
)


@dataclass
class ClaimVerdict:
    claim: str
    verdict: str          # YES | NO | PARTIAL | UNDECIDED
    confidence: str       # high | medium | low
    rationale: str = ""
    cost_usd: float = 0.0


@dataclass
class FastfactResult:
    paper: str
    n_claims_extracted: int = 0
    n_claims_checked: int = 0
    n_yes: int = 0
    n_no: int = 0
    n_partial: int = 0
    n_undecided: int = 0
    score_supported: float = 0.0   # n_yes / n_checked
    verdicts: list[ClaimVerdict] = field(default_factory=list)
    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0

    def summary(self) -> str:
        return (
            f"[{self.paper}] FastFact: {self.n_yes}/{self.n_claims_checked} "
            f"supported ({self.score_supported*100:.0f}%), "
            f"{self.n_no} contradicted, {self.n_partial} partial, "
            f"{self.n_undecided} undecided · ${self.cost_usd_total:.3f} · "
            f"{self.elapsed_sec:.1f}s"
        )


def _decompose_to_claims(tex: str, *, model: str, log) -> tuple[list[str], float]:
    user = (
        f"## paper text (LaTeX)\n```latex\n{tex[:40000]}\n```\n\n"
        f"## task\nDecompose into atomic claims per the instructions. "
        f"Max 30 claims; if the paper has more, keep only the most "
        f"load-bearing (theorems, numerical constants, attributed citations, "
        f"key derivation steps)."
    )
    try:
        result = providers.call(model, DECOMPOSER_SYSTEM, user)
    except Exception as e:
        log(f"[fastfact] decomposer call failed: {e}")
        return [], 0.0
    cost = float(result.get("cost_usd", 0.0))
    parsed = brains.parse_json_block(result.get("text", "")) or {}
    claims = parsed.get("claims") or []
    cleaned = []
    for c in claims:
        if isinstance(c, str) and len(c.strip()) >= 20:
            cleaned.append(c.strip())
    return cleaned[:30], cost


def _check_claim(claim: str, *, panel: tuple[str, ...], paper: str,
                 log) -> tuple[ClaimVerdict, float]:
    """Run a 3-LLM jury on a single claim. Returns (verdict, cost)."""
    res = _jury.vote(
        f"## claim under review\n{claim}\n\n## task\n"
        f"Is this claim factually correct as stated, given standard "
        f"physics / mathematics / bibliographic knowledge? Answer YES, "
        f"PARTIAL, or NO. PARTIAL = true under an unstated restriction. "
        f"NO = directly false or contradicts standard sources.",
        allowed=_jury.TERNARY,
        panel=panel,
        decision_type="fastfact_claim",
        target=f"{paper}:{claim[:60]}",
        log=lambda m: log(f"  [fastfact:jury] {m}"),
    )
    verdict_label = res.verdict.upper() if res.verdict else "UNDECIDED"
    if verdict_label == "UNDECIDED":
        verdict_label = "UNDECIDED"
    cv = ClaimVerdict(
        claim=claim,
        verdict=verdict_label,
        confidence=res.confidence or "low",
        rationale="; ".join(o.justification[:80] for o in res.opinions if o.justification)[:300],
        cost_usd=res.cost_usd_total,
    )
    return cv, res.cost_usd_total


def check_paper(
    tex_path_or_text: str,
    *,
    paper: str = "",
    sample_size: int = 12,
    decomposer: str = DEFAULT_DECOMPOSER,
    panel: tuple[str, ...] = DEFAULT_PANEL,
    log=print,
    record: bool = True,
) -> FastfactResult:
    """Run FaStfact on a paper. tex_path_or_text may be a Path-string or raw."""
    started = time.time()
    p = Path(tex_path_or_text)
    if p.exists() and p.is_file():
        tex = p.read_text(errors="ignore")
        paper = paper or p.parent.name
    else:
        tex = tex_path_or_text
    res = FastfactResult(paper=paper or "?")
    if len(tex.strip()) < 200:
        log(f"[fastfact] text too short ({len(tex)} chars) — abort")
        res.elapsed_sec = time.time() - started
        return res

    # 1. decompose
    log(f"[fastfact] decomposing paper {res.paper} ({len(tex)} chars)")
    claims, cost_dec = _decompose_to_claims(tex, model=decomposer, log=log)
    res.cost_usd_total += cost_dec
    res.n_claims_extracted = len(claims)
    if not claims:
        log(f"[fastfact] no claims extracted")
        res.elapsed_sec = time.time() - started
        return res
    log(f"[fastfact] {len(claims)} atomic claims extracted")

    # 2. sample
    if sample_size and sample_size < len(claims):
        import random
        sampled = random.sample(claims, sample_size)
    else:
        sampled = claims

    # 3. check each via 3-LLM jury (sequential — each jury call is already
    # parallel internally over the panel; sequential outer loop avoids
    # hammering claude_sub when N×3 = many concurrent sub-calls).
    log(f"[fastfact] checking {len(sampled)} sampled claims via {len(panel)}-LLM jury")
    for i, claim in enumerate(sampled):
        cv, cost = _check_claim(claim, panel=panel, paper=res.paper, log=log)
        res.cost_usd_total += cost
        res.verdicts.append(cv)
        res.n_claims_checked += 1
        if cv.verdict == "YES":
            res.n_yes += 1
        elif cv.verdict == "NO":
            res.n_no += 1
        elif cv.verdict == "PARTIAL":
            res.n_partial += 1
        else:
            res.n_undecided += 1
        log(f"  [{i+1}/{len(sampled)}] {cv.verdict:10} {claim[:60]}…")

    if res.n_claims_checked > 0:
        res.score_supported = res.n_yes / res.n_claims_checked
    res.elapsed_sec = time.time() - started

    # 4. record
    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('fastfact', ?, ?, 1, ?)",
                    (res.paper,
                     json.dumps({
                         "n_extracted": res.n_claims_extracted,
                         "n_checked": res.n_claims_checked,
                         "n_yes": res.n_yes, "n_no": res.n_no,
                         "n_partial": res.n_partial,
                         "n_undecided": res.n_undecided,
                         "score": round(res.score_supported, 3),
                         "cost_usd": round(res.cost_usd_total, 4),
                         "elapsed_sec": round(res.elapsed_sec, 1),
                         "no_examples": [v.claim[:140] for v in res.verdicts
                                          if v.verdict == "NO"][:5],
                     }),
                     db.now()),
                )
        except Exception as e:
            log(f"[fastfact] record failed: {e}")

    log(res.summary())
    return res
