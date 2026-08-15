"""Auditor — MASFT-driven failure-recovery agent.

Reference: Cemri+ "Why Do Multi-Agent LLM Systems Fail?" (arXiv:2503.13657);
PALADIN "Self-Correcting Language Model Agents" (arXiv:2509.25238); "Where
LLM Agents Fail and How They Can Learn From Failures" (arXiv:2509.25370).

CRITICAL: self-correction literature (TACL "When Can LLMs Actually Correct
Their Own Mistakes" + arXiv:2509.25370) shows error-rate >0.5% causes
self-correction to HARM more than help. Solution: external evidence shall
be inserted into the auditor's prompt (citation_verify outcomes,
lean_check verdicts, sympy results, jury votes). This auditor is a thin
LLM wrapper that reads MAST tags + external evidence and emits structured
recommendations to the responsible director. NEVER runs self-critique
without external grounding.

What it does:
  1. Read recent MAST classifications (last 24h).
  2. Group by failure_mode + paper.
  3. For modes hit ≥2 times in window, build an "external evidence"
     bundle: jury votes on the failed packets, lean check (if any),
     citation_verify hits, recent reflections.
  4. LLM call: given the failure mode + external evidence, recommend ONE
     concrete intervention (e.g. "spawn critic-{focus} on paper X" /
     "drop packet Y" / "request_split paper Z").
  5. Emit `failure_diagnosis` mailbox to director (same paper) OR to
     master (cross-cutting / structural).
  6. Director picks up next tick, processes via existing governance flow.

Default model: claude_sub:fresh_opus. Daily cron via systemd timer.
"""
from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from typing import Any

from . import db, providers, brains, mailbox, mast


AUDITOR_ID = "auditor::root"
DEFAULT_MODEL = "claude_sub:fresh_opus"


SYSTEM = (
    "You are an INDEPENDENT failure-recovery auditor for a multi-agent "
    "scientific-paper-writing system (papers-net). Your job: read recent "
    "failure traces (already classified into MASFT 14-mode taxonomy by "
    "lib/mast.py) AND external evidence (jury verdicts, lean checks, "
    "citation_verify outcomes) and emit ONE concrete intervention per "
    "recurring failure mode.\n\n"
    "## absolute discipline (CRITICAL)\n"
    "Self-correction literature (TACL 'When Can LLMs Actually Correct "
    "Their Own Mistakes'; arXiv:2509.25370) shows that without EXTERNAL "
    "EVIDENCE, self-corrective interventions hurt more than help when "
    "system error-rate exceeds 0.5%. Therefore:\n"
    "  - Every recommendation MUST cite a piece of external evidence "
    "    (jury vote, lean exit code, citation verify outcome, sympy "
    "    computation, packet conflict trace).\n"
    "  - If no external evidence supports an intervention, recommend "
    "    'INSUFFICIENT_EVIDENCE' instead of guessing.\n"
    "  - Never recommend 'try harder', 'be more careful', 'review again'. "
    "    Only structured actions: spawn-critic / kill-packet / "
    "    request-split / freeze-section / re-route-provider.\n\n"
    "## output schema\n"
    "Output a SINGLE ```json fence:\n"
    '  {"recommendations": [\n'
    '    {\n'
    '      "target_agent": "director::pe" | "master::root" | ...,\n'
    '      "failure_mode": "FM-X.Y",\n'
    '      "evidence": "<cite the external signal: jury 3/3 NO on cite Z / lean rejected lemma W / sympy gave 1/8 not 1/16 / etc>",\n'
    '      "recommendation": "<one structured action verb>",\n'
    '      "reasoning": "<≤2 sentences>"\n'
    '    }\n'
    '  ], "skipped": [<pattern>], "note": "<≤1 sentence>"}\n\n'
    "If a pattern is recurring but evidence is insufficient, list it under "
    "`skipped` with the reason (e.g. 'FM-2.3 hit 3× but no jury / lean / "
    "cite-verify ran on these packets — need external grounding before "
    "intervention')."
)


def _gather_external_evidence(packet_id: str) -> list[dict]:
    """Pull external-signal records associated with a failed packet:
    jury votes, lean checks, citation verify, sympy/pal results."""
    out = []
    with db.conn() as c:
        rows = c.execute(
            "SELECT decision_type, reasoning, ts FROM master_decisions "
            "WHERE target = ? AND decision_type IN ("
            "'jury_vote','cite_attribution','paperqa_lite','lean_check',"
            "'pal_verify','semantic_entropy','cove_audit','selfcheck') "
            "ORDER BY id DESC LIMIT 5",
            (packet_id,),
        ).fetchall()
    for r in rows:
        try:
            payload = json.loads(r["reasoning"])
        except Exception:
            payload = {"raw": (r["reasoning"] or "")[:300]}
        out.append({
            "type": r["decision_type"],
            "ts": r["ts"],
            "summary": _summarise_evidence(r["decision_type"], payload),
        })
    return out


def _summarise_evidence(kind: str, payload: dict) -> str:
    if kind == "jury_vote" or kind == "cite_attribution":
        v = payload.get("verdict", "?")
        tally = payload.get("tally", {})
        return f"jury verdict={v} tally={tally}"
    if kind == "lean_check":
        return f"lean accepted={payload.get('accepted')} note={payload.get('note','')[:100]}"
    if kind == "pal_verify":
        return (f"sympy verdict={payload.get('verdict','?')} "
                f"computed={payload.get('computed_value','?')} "
                f"vs claimed={payload.get('claimed_value','?')}")
    if kind == "selfcheck":
        return f"selfcheck flagged={payload.get('n_flagged')}/{payload.get('n_sentences')}"
    if kind == "semantic_entropy":
        return f"semantic_entropy normalized={payload.get('normalised_entropy')}"
    if kind == "cove_audit":
        return f"cove disagree={payload.get('n_disagree')}/{len(payload.get('questions',[]))}"
    if kind == "paperqa_lite":
        return f"paperqa-lite verdict={payload.get('verdict','?')}"
    return str(payload)[:200]


def collect_recurring_failures(hours: int = 24, min_count: int = 2) -> list[dict]:
    """Group MAST classifications by (mode_id, paper-of-target) and return
    those hit at least `min_count` times in the window."""
    mast._ensure_schema()
    with db.conn() as c:
        rows = c.execute(
            "SELECT mode_id, mode_name, target, raw_event "
            "FROM mast_classifications "
            "WHERE julianday(ts) >= julianday(datetime('now', ?)) "
            "AND mode_id != 'NONE'",
            (f"-{hours} hours",),
        ).fetchall()

    bucket: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        mode = r["mode_id"]
        # try to extract paper from raw_event
        try:
            ev = json.loads(r["raw_event"]) if r["raw_event"] else {}
        except Exception:
            ev = {}
        paper = (ev.get("paper") or "").strip()
        if not paper and r["target"]:
            # target may be a packet id like 'pe-d-...' — first segment is paper key
            paper = r["target"].split("-", 1)[0] if "-" in r["target"] else r["target"]
        bucket[(mode, paper)].append({"target": r["target"], "raw": ev})

    out = []
    for (mode, paper), occurrences in bucket.items():
        if len(occurrences) >= min_count:
            mode_name = next((n for i, n, _ in mast.MODES if i == mode), mode)
            out.append({
                "mode_id": mode,
                "mode_name": mode_name,
                "paper": paper,
                "n_occurrences": len(occurrences),
                "targets": [o["target"] for o in occurrences[:10]],
            })
    return sorted(out, key=lambda x: -x["n_occurrences"])


def run(model: str = DEFAULT_MODEL, hours: int = 24,
        min_count: int = 2, log=print) -> dict:
    """Single audit pass. Returns aggregate + emits failure_diagnosis mailboxes."""
    started = time.time()
    patterns = collect_recurring_failures(hours=hours, min_count=min_count)
    if not patterns:
        log(f"[auditor] no recurring failure patterns in last {hours}h")
        return {"n_patterns": 0, "n_emitted": 0, "cost_usd": 0.0}

    # Pull external evidence for each pattern's targets
    enriched = []
    for p in patterns:
        evidences = []
        for tgt in p["targets"][:5]:
            ev = _gather_external_evidence(tgt)
            if ev:
                evidences.append({"target": tgt, "external": ev})
        enriched.append({**p, "evidence_bundle": evidences})

    user = (
        "## recent recurring failure patterns (MASFT-classified)\n\n"
        f"```json\n{json.dumps(enriched, ensure_ascii=False, indent=2)[:10000]}\n```\n\n"
        "Audit. Output the recommendations JSON per the schema. "
        "REMEMBER: every recommendation cites external evidence, otherwise "
        "list it under `skipped`."
    )

    try:
        result = providers.call(model, SYSTEM, user)
    except Exception as e:
        log(f"[auditor] LLM call failed: {e}")
        return {"n_patterns": len(patterns), "n_emitted": 0, "cost_usd": 0.0,
                "error": str(e)}
    cost = float(result.get("cost_usd", 0.0))
    parsed = brains.parse_json_block(result.get("text", "")) or {}
    recs = parsed.get("recommendations", []) or []
    skipped = parsed.get("skipped", []) or []

    # Emit each recommendation as a `failure_diagnosis` mailbox to its target
    n_emitted = 0
    for rec in recs[:6]:
        tgt = rec.get("target_agent") or ""
        if not tgt:
            continue
        body = (
            f"FAILURE_MODE: {rec.get('failure_mode','?')}\n"
            f"EVIDENCE: {rec.get('evidence','')[:400]}\n"
            f"RECOMMENDATION: {rec.get('recommendation','')[:300]}\n"
            f"REASONING: {rec.get('reasoning','')[:500]}\n"
        )
        rid = mailbox.emit(
            AUDITOR_ID, tgt, "failure_diagnosis",
            f"audit: {rec.get('failure_mode','')} on {tgt}",
            body, priority="high",
        )
        if rid:
            n_emitted += 1
            log(f"[auditor] emit → {tgt}: {rec.get('failure_mode')} / {rec.get('recommendation','')[:60]}")

    elapsed = time.time() - started
    log(f"[auditor] done: {len(patterns)} patterns, {n_emitted} emits, "
        f"{len(skipped)} skipped (insufficient evidence) — ${cost:.4f}/{elapsed:.1f}s")

    # Persist for audit trail
    try:
        with db.conn() as c:
            c.execute(
                "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                "VALUES ('auditor_pass', ?, ?, 1, ?)",
                (AUDITOR_ID,
                 json.dumps({
                     "patterns": patterns,
                     "recommendations": recs,
                     "skipped": skipped,
                     "n_emitted": n_emitted,
                     "cost_usd": round(cost, 4),
                     "elapsed_sec": round(elapsed, 2),
                 })[:10000],
                 db.now()),
            )
    except Exception:
        pass

    return {"n_patterns": len(patterns), "n_emitted": n_emitted,
            "n_skipped": len(skipped), "cost_usd": cost,
            "elapsed_sec": elapsed}
