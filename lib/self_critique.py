"""Constitutional self-critique — RLAIF-lite revision pass.

Reference: Bai et al. "Constitutional AI: Harmlessness from AI Feedback"
(arXiv:2212.08073). Original CAI uses a constitution + critique-revise loop
to align model behavior. We adapt the *critique pass* (without RL training):
after a director or critic produces its tick output, we run a second pass
asking a fresh-context model to critique the output AGAINST the paper's
constitution and propose a corrected output if needed.

Why this differs from existing critics (`lib/critic.py`):
  - Critics attack PUBLISHED CLAIMS in the paper text + verified findings.
  - Self-critique attacks the AGENT'S OWN TICK OUTPUT before it lands.
    Catches constitution violations at production time.

Pipeline:
  1. Director / critic produces JSON output (spawn list + rationale).
  2. Self-critique pass: cross-family LLM (different from the producer)
     reads (constitution, output) and decides whether output violates the
     constitution. If yes, returns a revised output.
  3. Runtime applies the revised output instead of the original.

This is opt-in via env flag SELF_CRITIQUE=1 (so cost stays in budget).
When enabled, every director / critic tick costs +1 LLM call (~$0.01-0.05).
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from . import providers, brains, db


CRITIQUE_SYSTEM = (
    "You are a constitutional auditor for a multi-agent paper-writing "
    "system. A director or critic agent has produced a JSON output for "
    "this tick. Your job: read the paper-specific CONSTITUTION and the "
    "AGENT OUTPUT, and decide whether the output violates any "
    "constitution rule.\n\n"
    "Examples of violations:\n"
    "  - Spawning a packet that asserts a forbidden form (e.g. AC-B²=c "
    "    instead of AC-B²=c/W² in PE constitution).\n"
    "  - Citing a key flagged as 'red flag' in the constitution "
    "    (e.g. Albouy2008).\n"
    "  - Suggesting a re-parametrisation when the constitution forbids it.\n"
    "  - Claiming novelty against a forbidden comparison set.\n"
    "  - Skipping a required acceptance-bar criterion.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"verdict": "PASS|REVISE|REJECT", '
    '"violations": ["<rule-name>: <one-line concrete cite>", ...], '
    '"revised_json": {<corrected output, only when verdict=REVISE>}, '
    '"note": "<≤2 sentences>"}\n\n'
    "PASS: output respects the constitution. REVISE: minor violation, "
    "include `revised_json` with the corrected output. REJECT: severe "
    "violation, output should be discarded entirely.\n\n"
    "If you have ANY doubt, prefer REVISE over PASS — sycophancy that "
    "lets a constitution violation through is the worst failure."
)


def critique(
    *,
    paper: str,
    output_json: dict,
    agent_role: str,        # 'director' | 'critic'
    constitution: str,
    critic_model: str = "claude_sub:fresh_opus",
    log=print,
    record: bool = True,
    target: str | None = None,
) -> dict:
    """Returns {verdict, violations[], revised_json, note, cost_usd}.

    The critic_model SHOULD be a different family from the producer so
    correlated training-data sycophancy doesn't propagate (paper-net's
    cross-family discipline).
    """
    if not constitution:
        return {"verdict": "PASS", "violations": [], "revised_json": None,
                "note": "no constitution for this paper", "cost_usd": 0.0,
                "elapsed_sec": 0.0}

    started = time.time()
    user = (
        f"## paper-specific CONSTITUTION (paper `{paper}`)\n"
        f"{constitution}\n\n"
        f"## agent role\n{agent_role}\n\n"
        f"## agent JSON output to audit\n```json\n"
        f"{json.dumps(output_json, ensure_ascii=False, indent=2)[:6000]}\n```\n\n"
        f"Audit per the schema. If REVISE, the `revised_json` MUST be a "
        f"complete JSON object replacing the original (same top-level "
        f"keys: spawn, kill, rationale, etc.)."
    )
    out = {"verdict": "PASS", "violations": [], "revised_json": None,
           "note": "", "cost_usd": 0.0, "elapsed_sec": 0.0}
    try:
        result = providers.call(critic_model, CRITIQUE_SYSTEM, user)
        out["cost_usd"] = float(result.get("cost_usd", 0.0))
        parsed = brains.parse_json_block(result.get("text", "")) or {}
        verdict = (parsed.get("verdict") or "PASS").upper()
        if verdict not in ("PASS", "REVISE", "REJECT"):
            verdict = "PASS"
        out["verdict"] = verdict
        out["violations"] = list(parsed.get("violations") or [])[:10]
        rev = parsed.get("revised_json")
        if isinstance(rev, dict) and verdict == "REVISE":
            out["revised_json"] = rev
        out["note"] = (parsed.get("note") or "").strip()[:400]
    except Exception as e:
        log(f"  [self-critique] failed: {e}")
        out["note"] = f"critique call failed: {e}"
    out["elapsed_sec"] = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('self_critique', ?, ?, 1, ?)",
                    (target or paper,
                     json.dumps({k: v for k, v in out.items() if k != "revised_json"})[:4000],
                     db.now()),
                )
        except Exception:
            pass

    log(f"[self-critique] {agent_role}::{paper}: {out['verdict']} "
        f"(v={len(out['violations'])} cost=${out['cost_usd']:.4f} "
        f"{out['elapsed_sec']:.1f}s)")
    return out


def is_enabled() -> bool:
    """Opt-in via env flag. Default OFF (cost discipline). Set
    SELF_CRITIQUE=1 in .env to enable."""
    return os.environ.get("SELF_CRITIQUE", "0") in ("1", "true", "yes", "on")


def maybe_apply(
    *,
    paper: str,
    output_json: dict,
    agent_role: str,
    log,
) -> tuple[dict, dict | None]:
    """If SELF_CRITIQUE=1 and a constitution exists, run critique. Returns
    (final_output_json, critique_summary_or_None)."""
    if not is_enabled():
        return output_json, None
    constitution = brains.read_constitution(paper)
    if not constitution:
        return output_json, None
    cr = critique(paper=paper, output_json=output_json,
                  agent_role=agent_role, constitution=constitution,
                  log=log)
    if cr["verdict"] == "PASS":
        return output_json, cr
    if cr["verdict"] == "REVISE" and cr.get("revised_json"):
        log(f"[self-critique] applying revision; "
            f"{len(cr['violations'])} violations cited")
        return cr["revised_json"], cr
    if cr["verdict"] == "REJECT":
        log(f"[self-critique] REJECTING output; "
            f"{len(cr['violations'])} violations cited — emitting empty plan")
        return {"spawn": [], "kill": [], "rationale": f"self-critique REJECTED: {cr['note']}"}, cr
    return output_json, cr
