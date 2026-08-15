"""MAST — Multi-Agent System Failure Taxonomy auto-classifier.

Reference: Cemri, Pan, Yang et al. "Why Do Multi-Agent LLM Systems Fail?"
(arXiv:2503.13657, NeurIPS 2025). 1600+ trace analysis, 7 frameworks, 14
failure modes in 3 categories. Inter-annotator κ=0.88.

Why papers-net needs this:
  - papers-net produces packet failures and conflicts continuously, but
    individual failures get logged as ad-hoc strings ('attempts_exhausted',
    'no parseable json', etc.). There is no aggregate signal of WHICH
    failure mode dominates.
  - Without a taxonomy, prompt fixes are reactive and one-off.
  - The MAST taxonomy lets us measure whether v3.x interventions move the
    failure mode distribution (e.g. did the v3.3 confidence discipline
    actually reduce FM-2.5 'ignored input'?).

The 14 modes (Cemri Tablo 1):

  Category 1 — Specification & system design issues
    FM-1.1  Disobey task specification
    FM-1.2  Disobey role specification
    FM-1.3  Step repetition
    FM-1.4  Loss of conversation history
    FM-1.5  Unaware of termination conditions

  Category 2 — Inter-agent misalignment
    FM-2.1  Conversation reset
    FM-2.2  Failure to ask for clarification
    FM-2.3  Task derailment
    FM-2.4  Information withholding
    FM-2.5  Ignored other agent's input
    FM-2.6  Reasoning-action mismatch

  Category 3 — Task verification & termination
    FM-3.1  Premature termination
    FM-3.2  No or incomplete verification
    FM-3.3  Incorrect verification

We use Haiku via Anthropic Batch API for classification — cheap (~$0.25/1M
output, half-priced through batch). Each unhandled failure event is one
classification call. Output stored in `mast_classifications` table for
dashboarding.

Wired as: nightly cron `bin/mast-classify` scans recent failures, classifies
each, persists. (Auto-fire from event handlers is possible but cron-based
batch is cheaper and gives one-shot tally.)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from . import db, providers, brains


MODES = [
    ("FM-1.1", "Disobey task specification",
     "Agent ignores explicit task constraints (e.g. spawn whitelist, ban on Sonnet primary, max-3-critic cap). The required action was specified clearly but the agent did something else."),
    ("FM-1.2", "Disobey role specification",
     "Agent acts outside its declared role (e.g. director writes a critic-style attack, critic generates revision text instead of attacks)."),
    ("FM-1.3", "Step repetition",
     "Agent re-runs a previously-completed step or re-spawns a packet that already settled. Anti-rerun list ignored."),
    ("FM-1.4", "Loss of conversation history",
     "Agent contradicts a previous reflection / decision / packet outcome that should be in its context. Episodic memory mis-applied."),
    ("FM-1.5", "Unaware of termination conditions",
     "Agent fails to stop when the goal is reached. E.g. critic keeps attacking a section already cut, director keeps spawning verify-cite packets after the bib is clean."),
    ("FM-2.1", "Conversation reset",
     "Agent answers as if it has no prior context when context was provided. Session boundary ignored."),
    ("FM-2.2", "Failure to ask for clarification",
     "Agent guesses ambiguous input instead of asking the obvious clarifying question (e.g. of the assigning director)."),
    ("FM-2.3", "Task derailment",
     "Agent drifts into a different topic / paper / scope mid-tick. Most common in newly-spawned critics that don't honour their focus."),
    ("FM-2.4", "Information withholding",
     "Agent has relevant info (verified finding, prior reflection) but does not surface it where it matters."),
    ("FM-2.5", "Ignored other agent's input",
     "Agent ignores a peer message (assignment, attack_notice, finding) it should have acted on."),
    ("FM-2.6", "Reasoning-action mismatch",
     "Agent's stated reasoning does not match its action (e.g. justification says 'spawn fill-gap' but spawn body is verify-cite, or critic verdict says AGREE but spawned packet attacks)."),
    ("FM-3.1", "Premature termination",
     "Agent declares done before task complete. E.g. claims confidence HIGH on a derivation that has missing steps."),
    ("FM-3.2", "No or incomplete verification",
     "Agent doesn't verify when it should — claim asserted without sympy-check, citation listed without arXiv resolution."),
    ("FM-3.3", "Incorrect verification",
     "Verification ran but produced a wrong verdict (sycophantic AGREE on bad primary; missed a factor-of-2)."),
]
MODE_IDS = [m[0] for m in MODES]


CLASSIFIER_SYSTEM = (
    "You are auditing a single multi-agent system failure event from "
    "papers-net (a multi-LLM physics-paper-writing orchestration system) "
    "and labelling it with the appropriate MAST failure mode (Cemri et al. "
    "arXiv:2503.13657).\n\n"
    "## the 14 modes\n"
    + "\n".join(f"  {mid:>5s}: {name} — {desc}"
                for mid, name, desc in MODES) +
    "\n\n## task\n"
    "Read the failure trace below and pick the SINGLE most-fitting mode. "
    "If two modes both apply, pick the more specific (Cat 3 > Cat 2 > Cat 1 "
    "when truly tied). If genuinely none fit, output 'NONE' for mode_id.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"mode_id": "FM-X.Y" | "NONE", '
    '"confidence": "low|medium|high", '
    '"reasoning": "<≤2 sentences citing specific evidence from the trace>"}'
)


@dataclass
class MastLabel:
    event_id: int | None
    target: str
    mode_id: str
    mode_name: str
    confidence: str
    reasoning: str
    cost_usd: float = 0.0
    error: str | None = None


def _ensure_schema():
    """Create the mast_classifications table on first use. Idempotent."""
    with db.conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS mast_classifications (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts TEXT NOT NULL,
          event_id INTEGER,
          target TEXT NOT NULL DEFAULT '',
          mode_id TEXT NOT NULL,
          mode_name TEXT NOT NULL DEFAULT '',
          confidence TEXT NOT NULL DEFAULT 'medium',
          reasoning TEXT NOT NULL DEFAULT '',
          source_model TEXT NOT NULL DEFAULT '',
          raw_event TEXT
        )""")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_mast_event ON mast_classifications(event_id)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_mast_mode ON mast_classifications(mode_id, ts)"
        )


def classify_event(
    event: dict,
    *,
    model: str = "claude_sub:haiku",
    log=print,
) -> MastLabel:
    """Classify one failure event. Returns MastLabel.

    `event` is a dict like an entry from the events table or from
    runs+packets joined; we accept anything with at least one of:
      - id (event_id)
      - kind / status / error / payload
      - packet_id, paper, ts
    """
    target = (event.get("target")
              or event.get("packet_id")
              or event.get("paper")
              or "")
    raw = json.dumps({k: v for k, v in event.items()
                      if k not in ("read_by", "handled_by")},
                     ensure_ascii=False, default=str)[:3000]
    user = (
        f"## failure event\n```json\n{raw}\n```\n\n"
        f"Classify it into one of the 14 MAST modes (or NONE)."
    )
    label = MastLabel(
        event_id=event.get("id"),
        target=target,
        mode_id="NONE",
        mode_name="",
        confidence="low",
        reasoning="",
    )
    try:
        result = providers.call(model, CLASSIFIER_SYSTEM, user)
        label.cost_usd = float(result.get("cost_usd", 0.0))
        parsed = brains.parse_json_block(result.get("text", "")) or {}
        mid = (parsed.get("mode_id") or "").strip().upper()
        if mid in MODE_IDS:
            label.mode_id = mid
            label.mode_name = next(n for i, n, _ in MODES if i == mid)
        elif mid == "NONE":
            label.mode_id = "NONE"
        else:
            # try to extract a token of form FM-X.Y from raw text
            m = re.search(r"FM-\d\.\d", result.get("text", ""))
            if m and m.group(0) in MODE_IDS:
                label.mode_id = m.group(0)
                label.mode_name = next(n for i, n, _ in MODES if i == label.mode_id)
        label.confidence = (parsed.get("confidence") or "medium").lower()
        label.reasoning = (parsed.get("reasoning") or "").strip()[:600]
        log(f"  [mast] event={event.get('id')} → {label.mode_id} ({label.confidence}): "
            f"{label.reasoning[:100]}")
    except Exception as e:
        label.error = str(e)[:200]
        log(f"  [mast] classify failed: {e}")
    return label


def persist(label: MastLabel, raw_event: dict, source_model: str) -> int | None:
    _ensure_schema()
    try:
        with db.conn() as c:
            cur = c.execute(
                "INSERT INTO mast_classifications "
                "(ts, event_id, target, mode_id, mode_name, confidence, "
                " reasoning, source_model, raw_event) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (db.now(), label.event_id, label.target, label.mode_id,
                 label.mode_name, label.confidence, label.reasoning,
                 source_model, json.dumps(raw_event, default=str)[:4000]),
            )
            return cur.lastrowid
    except Exception:
        return None


def fetch_recent_failures(*, hours: int = 24, limit: int = 200) -> list[dict]:
    """Pull recent failure events that haven't been classified yet.

    Sources:
      - events table: kind in {packet_failed, packet_conflict,
        provider_circuit_open, topic_budget_exhausted}
      - runs table: status='failed' rows with their associated packet
        info
    """
    _ensure_schema()
    with db.conn() as c:
        # events not yet classified
        rows = c.execute(
            "SELECT e.id, e.ts, e.kind, e.paper, e.packet_id, e.payload "
            "FROM events e "
            "LEFT JOIN mast_classifications m ON m.event_id = e.id "
            "WHERE e.kind IN ('packet_failed','packet_conflict',"
            "                 'provider_circuit_open','topic_budget_exhausted') "
            "AND julianday(e.ts) >= julianday(datetime('now', ?)) "
            "AND m.id IS NULL "
            "ORDER BY e.ts DESC LIMIT ?",
            (f"-{hours} hours", limit),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload_parsed"] = json.loads(d.get("payload") or "{}")
        except Exception:
            d["payload_parsed"] = {}
        out.append(d)
    return out


def run_batch(
    *,
    hours: int = 24,
    limit: int = 50,
    model: str = "claude_sub:haiku",
    log=print,
) -> dict:
    """Classify recent unlabeled failures. Returns aggregate stats."""
    _ensure_schema()
    events = fetch_recent_failures(hours=hours, limit=limit)
    if not events:
        log(f"[mast] no unlabeled failures in last {hours}h")
        return {"n": 0, "tally": {}, "cost_usd": 0.0}

    log(f"[mast] classifying {len(events)} events with {model}")
    tally: dict[str, int] = {}
    cost = 0.0
    for ev in events:
        label = classify_event(ev, model=model, log=log)
        cost += label.cost_usd
        persist(label, ev, model)
        tally[label.mode_id] = tally.get(label.mode_id, 0) + 1
    log(f"[mast] done: tally={tally} cost=${cost:.4f}")
    return {"n": len(events), "tally": tally, "cost_usd": cost}


def dashboard(*, hours: int = 168) -> dict:
    """Aggregate counts per mode in a rolling window. For digest emails or
    a dashboard panel."""
    _ensure_schema()
    with db.conn() as c:
        rows = c.execute(
            "SELECT mode_id, mode_name, COUNT(*) AS n "
            "FROM mast_classifications "
            "WHERE julianday(ts) >= julianday(datetime('now', ?)) "
            "GROUP BY mode_id ORDER BY n DESC",
            (f"-{hours} hours",),
        ).fetchall()
    return {
        "window_hours": hours,
        "total": sum(r["n"] for r in rows),
        "by_mode": [dict(r) for r in rows],
    }
