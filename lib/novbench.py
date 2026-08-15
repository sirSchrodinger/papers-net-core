"""NovBench — pre-submit novelty assessment gate for academic papers.

Reference: NovBench (arXiv:2604.11543) + Literature-Grounded Novelty
(arXiv:2506.22026). LLMs are systematically poor at novelty judgment
('Mind the Blind Spots' arXiv:2502.17086 finds reviewers focus on technical
validity but miss novelty). NovBench-style explicit 5-axis rubric forces
the panel to address novelty separately, with concrete prior-work references.

In papers-net (Faz 2 Tier A, 5 May 2026):
  - input: paper.tex
  - cost: ~$0.20-0.40/paper run
  - replaces: nothing — orthogonal to FaStfact (factuality) and to the
    per-packet 5-axis critic rubric (which is a per-spawn check, not a
    paper-level gate)
  - output: NovBenchResult with per-axis 0-5 score + verdict, persisted
    in master_decisions(decision_type='novbench')

Default panel: cross-family 3-LLM (claude_sub:fresh_opus + openai:gpt-5.5
+ gemini:gemini-2.5-pro). Average across panel; final verdict
{ACCEPT, MINOR, MAJOR, REJECT} from the average.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import providers, db, brains


DEFAULT_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)


SYSTEM = (
    "You are an INDEPENDENT academic reviewer for a physics / math paper. "
    "Your only task is to score the paper on FIVE AXES, each 0-5, with "
    "ONE concrete sentence of evidence per axis. You are NOT a copy-editor "
    "and NOT a typo-hunter — focus on intellectual content.\n\n"
    "## the 5 axes (NovBench-style)\n"
    "  1. originality — to what degree are the central results genuinely new\n"
    "                   relative to known prior literature? 5 = brand-new\n"
    "                   theorem / closed-form / connection; 0 = published\n"
    "                   elsewhere already.\n"
    "  2. significance — how much does the result advance the field? 5 = a\n"
    "                   field-shifting result; 0 = trivial / inconsequential.\n"
    "  3. soundness   — are the derivations / proofs / numerical results\n"
    "                   correct? 5 = airtight; 0 = falsified or vacuous.\n"
    "  4. clarity     — can a knowledgeable reader follow without ambiguity?\n"
    "                   5 = self-contained, well-structured; 0 = unreadable.\n"
    "  5. contribution — does the paper supply enough scaffolding (worked\n"
    "                   examples, derivations, comparisons) for the field to\n"
    "                   USE the result? 5 = ready-to-cite; 0 = a sketch.\n\n"
    "## CRITICAL discipline\n"
    "  - Do NOT inflate originality. If a result is obviously a special case\n"
    "    of known work (e.g. Asorey-Cariñena-Marmo-Perelomov 2007 for orbit-\n"
    "    averaged identities), score originality 1-2 with the citation.\n"
    "  - 'Mind the Blind Spots' (arXiv:2502.17086) finds LLM reviewers ALWAYS\n"
    "    miss novelty assessment. Do not be that LLM. Specifically check\n"
    "    against known close prior work before assigning originality.\n"
    "  - 'Sycophancy' (arXiv:2310.13548) — do NOT round up. A 3 is a 3.\n"
    "  - On Polyakov-Lüscher / conformal anomaly type claims: if the paper\n"
    "    asserts a structural identity without rigorous derivation, that\n"
    "    weakens originality+soundness simultaneously.\n\n"
    "## output\n"
    "Output a SINGLE ```json fence with this schema:\n"
    "```json\n"
    "{\n"
    '  "originality":  {"score": <0-5>, "evidence": "<one sentence + citation>"},\n'
    '  "significance": {"score": <0-5>, "evidence": "<one sentence>"},\n'
    '  "soundness":    {"score": <0-5>, "evidence": "<one sentence>"},\n'
    '  "clarity":      {"score": <0-5>, "evidence": "<one sentence>"},\n'
    '  "contribution": {"score": <0-5>, "evidence": "<one sentence>"},\n'
    '  "overall_verdict": "<ACCEPT | MINOR | MAJOR | REJECT>",\n'
    '  "one_paragraph_summary": "<plain-English overall assessment, 3-5 sentences>",\n'
    '  "top_concerns": ["<concern 1>", "<concern 2>", "<concern 3>"]\n'
    "}\n"
    "```\n"
)


AXES = ("originality", "significance", "soundness", "clarity", "contribution")


@dataclass
class ReviewerOpinion:
    reviewer: str
    scores: dict[str, int] = field(default_factory=dict)
    evidence: dict[str, str] = field(default_factory=dict)
    overall_verdict: str = ""
    summary: str = ""
    concerns: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    error: Optional[str] = None


@dataclass
class NovBenchResult:
    paper: str
    opinions: list[ReviewerOpinion] = field(default_factory=list)
    avg_scores: dict[str, float] = field(default_factory=dict)
    final_verdict: str = ""        # ACCEPT | MINOR | MAJOR | REJECT
    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0

    def summary(self) -> str:
        scores = " ".join(f"{a[:4]}={self.avg_scores.get(a, 0):.1f}" for a in AXES)
        return (
            f"[{self.paper}] NovBench: {self.final_verdict} "
            f"({scores}) · ${self.cost_usd_total:.3f} · {self.elapsed_sec:.1f}s"
        )


def _call_one_reviewer(reviewer: str, tex: str, log) -> ReviewerOpinion:
    op = ReviewerOpinion(reviewer=reviewer)
    user = (
        f"## paper text (LaTeX, may be truncated)\n```latex\n"
        f"{tex[:60000]}\n```\n\n"
        f"## task\nReview per the 5-axis NovBench rubric in the system "
        f"prompt. Be ruthless on originality and sycophancy. Output "
        f"the JSON fence and nothing else."
    )
    try:
        result = providers.call(reviewer, SYSTEM, user)
    except Exception as e:
        op.error = f"call failed: {e}"
        log(f"[novbench:{reviewer}] {op.error}")
        return op
    op.cost_usd = float(result.get("cost_usd", 0.0))
    parsed = brains.parse_json_block(result.get("text", "")) or {}
    if not parsed:
        op.error = "no parseable JSON fence"
        log(f"[novbench:{reviewer}] {op.error}")
        return op
    for axis in AXES:
        v = parsed.get(axis) or {}
        if isinstance(v, dict):
            try:
                op.scores[axis] = int(v.get("score") or 0)
            except (TypeError, ValueError):
                op.scores[axis] = 0
            op.evidence[axis] = (v.get("evidence") or "")[:300]
        elif isinstance(v, (int, float)):
            op.scores[axis] = int(v)
    op.overall_verdict = (parsed.get("overall_verdict") or "").upper().strip()
    op.summary = (parsed.get("one_paragraph_summary") or "")[:1000]
    concerns = parsed.get("top_concerns") or []
    if isinstance(concerns, list):
        op.concerns = [str(c)[:200] for c in concerns[:5]]
    return op


def _aggregate_verdict(avg_scores: dict[str, float]) -> str:
    """Derive ACCEPT/MINOR/MAJOR/REJECT from average scores. Soundness has
    veto power: very low soundness forces MAJOR/REJECT regardless."""
    snd = avg_scores.get("soundness", 0)
    orig = avg_scores.get("originality", 0)
    sig = avg_scores.get("significance", 0)
    if snd <= 1.5:
        return "REJECT"
    overall = sum(avg_scores.values()) / max(1, len(avg_scores))
    if orig <= 1.5 and sig <= 2.0:
        return "REJECT"
    if overall >= 4.0 and snd >= 3.5 and orig >= 3.0:
        return "ACCEPT"
    if overall >= 3.0 and snd >= 3.0:
        return "MINOR"
    return "MAJOR"


def assess(
    tex_path_or_text: str,
    *,
    paper: str = "",
    panel: tuple[str, ...] = DEFAULT_PANEL,
    log=print,
    record: bool = True,
) -> NovBenchResult:
    started = time.time()
    p = Path(tex_path_or_text)
    if p.exists() and p.is_file():
        tex = p.read_text(errors="ignore")
        paper = paper or p.parent.name
    else:
        tex = tex_path_or_text
    res = NovBenchResult(paper=paper or "?")
    if len(tex.strip()) < 500:
        log(f"[novbench] text too short ({len(tex)} chars) — abort")
        res.elapsed_sec = time.time() - started
        return res

    log(f"[novbench] panel={panel} on paper {res.paper} ({len(tex)} chars)")
    with ThreadPoolExecutor(max_workers=len(panel)) as ex:
        futs = {ex.submit(_call_one_reviewer, r, tex, log): r for r in panel}
        for f in as_completed(futs):
            op = f.result()
            res.opinions.append(op)
            res.cost_usd_total += op.cost_usd

    # Aggregate non-error opinions
    valid = [o for o in res.opinions if not o.error and o.scores]
    if not valid:
        log(f"[novbench] all reviewers errored — no aggregate")
        res.final_verdict = "ERROR"
        res.elapsed_sec = time.time() - started
        return res
    for axis in AXES:
        vals = [o.scores.get(axis, 0) for o in valid if axis in o.scores]
        if vals:
            res.avg_scores[axis] = sum(vals) / len(vals)
    res.final_verdict = _aggregate_verdict(res.avg_scores)
    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('novbench', ?, ?, 1, ?)",
                    (res.paper,
                     json.dumps({
                         "verdict": res.final_verdict,
                         "avg_scores": {k: round(v, 2) for k, v in res.avg_scores.items()},
                         "n_reviewers": len(valid),
                         "n_errors": len(res.opinions) - len(valid),
                         "cost_usd": round(res.cost_usd_total, 4),
                         "elapsed_sec": round(res.elapsed_sec, 1),
                         "concerns": list({c for o in valid for c in o.concerns})[:8],
                     }),
                     db.now()),
                )
        except Exception as e:
            log(f"[novbench] record failed: {e}")

    log(res.summary())
    return res
