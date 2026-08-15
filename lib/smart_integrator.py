"""Smart paper-aware gem integrator.

Replaces the mechanical regex filter (lib/gem_integration_filter.py) with
a 3-LLM cross-family panel that reads:
  1. The full paper.tex (current draft)
  2. The paper's constitution.md (Opus-review feedback + invariants)
  3. The candidate gem's primary finding text

…and decides for each gem: KEEP / PARTIAL / REJECT, plus an insertion
hint (which §section the gem belongs in).

Why this exists (5 May 2026, Faz 2 — Alperen direktif "sen seçemiyor
musun"): the regex filter rejects ~80% of silver/gold gems via T1a
"does not propose" pattern, which catches innocuous attribution prose
("the cited paper does not propose this — we extend it"). Mechanical
filter cannot read paper context. This module asks an LLM panel: "given
THIS specific paper's current state and the constitution constraints,
does THIS gem improve it?"

Design:
  - cross-family panel (claude_sub + gpt-5.5 + gemini), per-gem TERNARY vote
  - majority KEEP → forward to MoA aggregator for paper.tex insertion
  - majority PARTIAL → demote to remark/footnote
  - majority REJECT → drop with rationale
  - insertion_hint: "§N — <descriptor>"  (best-of-3 by content overlap)

Cost: ~$0.05/gem × 30 gems ≈ $1.5/run. Run nightly via cron, not per
packet. master_decisions(decision_type='smart_integrate') logs each.

Output:
  list[GemDecision]
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import providers, db, brains
from . import jury as _jury


ROOT = Path(__file__).resolve().parent.parent

DEFAULT_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)


SYSTEM = (
    "You are a paper-aware integration judge. You read the FULL current "
    "draft of a physics paper, its constitution.md (the paper-specific "
    "rules and Opus-review feedback that bind the integrator), and ONE "
    "candidate gem-finding. You decide whether inserting this gem would "
    "MEANINGFULLY improve the paper.\n\n"
    "## decision rubric\n"
    "  KEEP    — the gem adds genuine technical content (new derivation,\n"
    "            cleaner formulation, missing citation, correction of a\n"
    "            constitution-flagged issue) that fits ONE specific\n"
    "            section of the current draft. Insertion would not\n"
    "            duplicate, contradict, or pad existing prose.\n"
    "  PARTIAL — the gem has value but only as a remark/footnote/single\n"
    "            sentence, not a subsection. Or it overlaps existing\n"
    "            material and only the delta is useful.\n"
    "  REJECT  — gem is off-topic, restates a textbook result without\n"
    "            extension, contradicts the constitution (e.g. self-cite,\n"
    "            sycophancy, claim-overreach the Opus review flagged),\n"
    "            or merely paraphrases existing paper content.\n\n"
    "## anti-patterns to reject\n"
    "  - Gem-padding (adding length without claim-to-truth ratio gain)\n"
    "  - Self-citation (cite Erden / Alperen — constitution forbids)\n"
    "  - Standard-textbook restatement framed as new\n"
    "  - 'Numerical observation, not derived prediction' style hedges\n"
    "  - Constitution invariant violations (read constitution carefully)\n\n"
    "## output\n"
    "Output a SINGLE ```json fence:\n"
    "```json\n"
    "{\n"
    '  "verdict": "KEEP | PARTIAL | REJECT",\n'
    '  "insertion_hint": "<section descriptor, e.g. \\"§4 after eq. 23\\" or \\"footnote in §2 intro\\"; empty if REJECT>",\n'
    '  "rationale": "<one sentence — what specifically the gem adds, or why it is rejected>",\n'
    '  "constitution_alignment": "<which constitution rule the gem supports or violates; \'neutral\' if neither>"\n'
    "}\n"
    "```"
)


@dataclass
class GemDecision:
    gem_id: str
    title: str
    paper: str
    verdict: str   # KEEP | PARTIAL | REJECT | UNDECIDED
    confidence: str
    insertion_hint: str = ""
    rationale: str = ""
    constitution_alignment: str = ""
    opinions: list[dict] = field(default_factory=list)  # per-judge raw verdicts
    cost_usd: float = 0.0
    elapsed_sec: float = 0.0


def _read_paper_tex(paper: str) -> str:
    cand = [
        ROOT / "papers" / paper / "main.tex",
        ROOT / "papers" / paper / "main_v0_4.tex",
        ROOT / "papers" / paper / "Paper_I.tex",
    ]
    for f in cand:
        if f.exists():
            return f.read_text(errors="ignore")
    # fallback to any .tex in the dir
    p = ROOT / "papers" / paper
    if p.exists():
        for f in p.glob("*.tex"):
            if "DEPRECATED" not in f.name.upper():
                return f.read_text(errors="ignore")
    return ""


def _read_constitution(paper: str) -> str:
    f = ROOT / "papers" / paper / "constitution.md"
    if f.exists():
        return f.read_text(errors="ignore")
    return ""


def _read_gem_primary(gem_id: str, paper: str) -> str:
    """Pull the primary finding text for a gem packet."""
    findings = ROOT / "findings" / paper
    if not findings.exists():
        return ""
    for f in findings.rglob(f"{gem_id}-primary*.md"):
        try:
            return f.read_text(errors="ignore")[:6000]
        except Exception:
            pass
    # fallback: packet body file
    return ""


def _build_user_prompt(paper: str, paper_tex: str, constitution: str,
                       gem: dict, gem_text: str) -> str:
    paper_tex_trimmed = paper_tex[:30000]
    return (
        f"## paper key: {paper}\n\n"
        f"## current paper draft (LaTeX, may be truncated)\n"
        f"```latex\n{paper_tex_trimmed}\n```\n\n"
        f"## paper constitution (binding rules + Opus-review feedback)\n"
        f"{constitution[:4000]}\n\n"
        f"## candidate gem\n"
        f"  id: {gem.get('id')}\n"
        f"  title: {gem.get('title','')}\n"
        f"  tier: {gem.get('gem_tier','?')}\n"
        f"  type: {gem.get('type','?')}\n\n"
        f"### primary finding (gem content)\n{gem_text[:5000]}\n\n"
        f"## task\nDecide KEEP / PARTIAL / REJECT per the rubric. Be "
        f"ruthless on gem-padding and constitution violations. Output the "
        f"JSON fence and nothing else."
    )


def _call_one_judge(judge: str, system: str, user: str, log) -> dict:
    out = {"judge": judge, "verdict": "UNDECIDED", "insertion_hint": "",
           "rationale": "", "constitution_alignment": "", "cost_usd": 0.0,
           "error": None}
    try:
        result = providers.call(judge, system, user)
    except Exception as e:
        out["error"] = f"call failed: {e}"
        log(f"  [smart-int:{judge}] {out['error']}")
        return out
    out["cost_usd"] = float(result.get("cost_usd", 0.0))
    parsed = brains.parse_json_block(result.get("text", "")) or {}
    if not parsed:
        out["error"] = "no JSON fence"
        return out
    out["verdict"] = (parsed.get("verdict") or "UNDECIDED").upper().strip()
    out["insertion_hint"] = (parsed.get("insertion_hint") or "")[:200]
    out["rationale"] = (parsed.get("rationale") or "")[:400]
    out["constitution_alignment"] = (parsed.get("constitution_alignment") or "")[:200]
    return out


def evaluate_gem(gem: dict, *, panel: tuple[str, ...] = DEFAULT_PANEL,
                 log=print, record: bool = True) -> GemDecision:
    """Run the 3-LLM panel on one gem. Returns GemDecision with majority
    verdict + best insertion_hint (longest from the KEEP/PARTIAL voters)."""
    started = time.time()
    paper = gem.get("paper") or ""
    paper_tex = _read_paper_tex(paper)
    constitution = _read_constitution(paper)
    gem_text = _read_gem_primary(gem.get("id") or "", paper)
    if not paper_tex or len(paper_tex) < 500:
        log(f"[smart-int] no paper.tex for {paper} — skip")
        return GemDecision(gem_id=gem.get("id") or "", title=gem.get("title") or "",
                            paper=paper, verdict="UNDECIDED",
                            confidence="low", rationale="no paper.tex found")
    user = _build_user_prompt(paper, paper_tex, constitution, gem, gem_text)

    opinions = []
    cost = 0.0
    with ThreadPoolExecutor(max_workers=len(panel)) as ex:
        futs = {ex.submit(_call_one_judge, j, SYSTEM, user, log): j for j in panel}
        for f in as_completed(futs):
            opinions.append(f.result())
            cost += opinions[-1]["cost_usd"]

    # Tally
    valid = [o for o in opinions if not o.get("error")]
    from collections import Counter
    tally = Counter(o["verdict"] for o in valid)
    if not valid:
        verdict = "UNDECIDED"
        confidence = "low"
    else:
        top, n_top = tally.most_common(1)[0]
        verdict = top
        if n_top == len(valid):
            confidence = "high"   # unanimous
        elif n_top * 2 > len(valid):
            confidence = "medium"  # majority
        else:
            confidence = "low"

    # Best insertion_hint: longest non-empty from voters that supported the
    # majority verdict
    insertion_hint = ""
    rationale = ""
    constitution_alignment = ""
    for o in valid:
        if o["verdict"] == verdict:
            if len(o["insertion_hint"]) > len(insertion_hint):
                insertion_hint = o["insertion_hint"]
            if len(o["rationale"]) > len(rationale):
                rationale = o["rationale"]
            if len(o["constitution_alignment"]) > len(constitution_alignment):
                constitution_alignment = o["constitution_alignment"]

    elapsed = time.time() - started
    decision = GemDecision(
        gem_id=gem.get("id") or "",
        title=gem.get("title") or "",
        paper=paper,
        verdict=verdict,
        confidence=confidence,
        insertion_hint=insertion_hint,
        rationale=rationale,
        constitution_alignment=constitution_alignment,
        opinions=[{
            "judge": o["judge"], "verdict": o["verdict"],
            "rationale": o["rationale"][:120],
            "error": o.get("error"),
        } for o in opinions],
        cost_usd=cost,
        elapsed_sec=elapsed,
    )

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('smart_integrate', ?, ?, 1, ?)",
                    (f"{paper}:{decision.gem_id}",
                     json.dumps({
                         "verdict": verdict,
                         "confidence": confidence,
                         "insertion_hint": insertion_hint,
                         "rationale": rationale[:240],
                         "constitution_alignment": constitution_alignment[:200],
                         "tally": dict(tally),
                         "cost_usd": round(cost, 4),
                         "elapsed_sec": round(elapsed, 1),
                     }),
                     db.now()),
                )
        except Exception as e:
            log(f"[smart-int] record failed: {e}")

    log(f"[smart-int] {paper}:{gem.get('id','?')[:48]} → {verdict} ({confidence}) "
        f"hint={insertion_hint[:60]!r}")
    return decision


def gather_candidate_gems(paper: str, hours: int = 72,
                          max_gems: int = 30) -> list[dict]:
    """Pull non-archived, non-integrated tier≥2 content gems from the
    given paper, last `hours` window."""
    cutoff = f"datetime('now','-{int(hours)} hours')"
    with db.conn() as c:
        rows = list(c.execute(
            f"SELECT * FROM packets WHERE is_gem=1 AND gem_kind='content' "
            f"AND gem_tier >= 2 AND archived_at IS NULL "
            f"AND (integrated_at IS NULL OR integrated_at='') "
            f"AND paper=? AND gem_pinned_at > {cutoff} "
            f"ORDER BY gem_tier DESC, gem_pinned_at DESC LIMIT ?",
            (paper, max_gems),
        ))
    return [dict(r) for r in rows]


def evaluate_paper(paper: str, *, hours: int = 72, max_gems: int = 30,
                   panel: tuple[str, ...] = DEFAULT_PANEL,
                   log=print) -> dict:
    """Run smart filter on all candidate gems for one paper. Returns
    {keep:[...], partial:[...], reject:[...], cost_usd}.
    NOT modifying paper.tex — caller decides what to do with KEEP list."""
    started = time.time()
    gems = gather_candidate_gems(paper, hours=hours, max_gems=max_gems)
    log(f"[smart-int] {paper}: {len(gems)} candidate gems (hours={hours})")
    if not gems:
        return {"paper": paper, "keep": [], "partial": [], "reject": [],
                "cost_usd": 0.0, "n_total": 0}

    keep, partial, reject = [], [], []
    cost_total = 0.0
    for i, g in enumerate(gems):
        d = evaluate_gem(g, panel=panel, log=log, record=True)
        cost_total += d.cost_usd
        if d.verdict == "KEEP":
            keep.append(d)
        elif d.verdict == "PARTIAL":
            partial.append(d)
        elif d.verdict == "REJECT":
            reject.append(d)
    elapsed = time.time() - started
    log(f"[smart-int] {paper}: KEEP={len(keep)} PARTIAL={len(partial)} "
        f"REJECT={len(reject)} · ${cost_total:.3f} · {elapsed:.1f}s")
    return {"paper": paper, "keep": keep, "partial": partial,
            "reject": reject, "cost_usd": cost_total, "n_total": len(gems)}
