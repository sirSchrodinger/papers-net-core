"""Dispatcher — fast event router that maps unhandled events to handler invocations.

Two-tier design (quality preserved, cost minimised):

  TIER 1 — pure Python rules (free, deterministic).
    Handles ~90% of events. Examples:
      packet_verified  → recompute downstream priority + maybe fire director
      critic_attack    → fire that paper's director immediately
      packet_conflict  → escalate to strategist if 3+ in last hour
      packet_pending   → recompute its priority

  TIER 2 — Haiku consult (cheap, ~$0.001) on AMBIGUITY only.
    When rules can't decide (e.g. 3 directors all eligible, which fires first?),
    ask Haiku for a routing decision.

  TIER 3 — Opus fallback ON Haiku failure or low-confidence answer.
    User explicitly demanded Opus quality preserved. If Haiku output is
    unparseable or marked low-confidence, escalate to fresh_opus.

The dispatcher NEVER does strategy. It only routes. Strategy lives in
strategist.py (Day 4) and per-brain prompts.
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from . import db, events as ev, policy, providers, brains, shutdown as _shutdown

DISPATCHER_ID = "dispatcher"
HOT_BACKLOG_FORCE_STRATEGIST = 5     # ≥5 hot events backlog → emit strategy_needed


# ------------------------------------------------------------------ Tier 1: rules


def rule_route(event: dict, pol: dict, plans: dict) -> None:
    """Pure Python routing. Mutates `plans` to accumulate actions for this batch.

    plans = {
      "fire_director": set[paper],
      "fire_critic":   set[paper],
      "recompute":     set[packet_id],
      "escalate":      list[reason],          # → emit strategy_needed
      "circuit_check": set[provider],
    }
    """
    kind = event["kind"]
    paper = event.get("paper")
    pid = event.get("packet_id")
    payload = event.get("payload") or {}

    if kind == "packet_verified":
        if pid:
            plans["recompute"].add(pid)          # itself, in case re-eval needed
            for dep_pid in _packets_depending_on(pid):
                plans["recompute"].add(dep_pid)  # dependents may now run
        # Verified findings don't need to wake the director — they accumulate
        # naturally for the next director tick. UNLESS this verification
        # closes a long-running BSC bottleneck, in which case strategist
        # should be re-evaluated; that's a strategist call, not dispatcher.
        return

    if kind == "packet_conflict":
        if pid:
            plans["recompute"].add(pid)
        # Fire critic so it can attack the underlying claim
        if paper:
            plans["fire_critic"].add(paper)
        # Escalate if too many recent conflicts
        if _recent_conflict_count(window_min=60) >= 3:
            plans["escalate"].append(f"3+ conflicts in 60min ({paper})")
        return

    if kind == "packet_failed":
        if pid:
            plans["recompute"].add(pid)
        prov = (payload.get("provider") or "")
        if prov:
            plans["circuit_check"].add(prov)
        return

    if kind == "critic_attack":
        if paper:
            plans["fire_director"].add(paper)
        return

    if kind == "packet_pending":
        if pid:
            plans["recompute"].add(pid)
        return

    if kind == "packet_primary_done":
        # No action: verifier will be claimed by next worker pull.
        return

    if kind == "provider_circuit_open":
        plans["escalate"].append(f"provider down: {payload.get('provider','?')}")
        return

    if kind == "topic_budget_exhausted":
        plans["escalate"].append(f"topic exhausted: {payload.get('topic_hash','?')}")
        return

    if kind == "strategy_needed":
        # No-op: strategist owns this signal (consumed via has_hot + mark_handled).
        # Re-escalating here would emit a fresh strategy_needed at end of run(),
        # creating an infinite self-feeding loop (one event per dispatcher tick).
        return

    if kind == "policy_set":
        # New policy: every pending packet's score may have shifted.
        plans["recompute_all"] = True
        return


def _packets_depending_on(pid: str) -> list[str]:
    """Return packet ids whose depends_on contains pid."""
    out = []
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, depends_on FROM packets "
            "WHERE status IN ('pending','conflict') AND depends_on LIKE ?",
            (f"%{pid}%",),
        ).fetchall()
    for r in rows:
        deps = {d.strip() for d in (r["depends_on"] or "").split(",") if d.strip()}
        if pid in deps:
            out.append(r["id"])
    return out


def _recent_conflict_count(window_min: int) -> int:
    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM events "
            "WHERE kind='packet_conflict' "
            "AND julianday('now') - julianday(ts) <= ? / 1440.0",
            (window_min,),
        ).fetchone()
    return row["n"] if row else 0


# ------------------------------------------------------------------ Tier 1.5: minute-since-last gates

DIRECTOR_DEBOUNCE_MIN = 45.0   # v3.6.2 (4 May): 15→45. Slower cadence + multi-spawn per tick (3-5 packets) for deeper task definitions; same total throughput at 1/3 the brain calls.
                                # 4 dir × 4 ticks/h = 16 ticks/h cluster-wide.
                                # ToT off so each tick is ~30-60s, fits easily.
CRITIC_DEBOUNCE_MIN = 90.0     # v3.6.2 (4 May): 25→90. Critics run deeper 5-axis review with 2-3 follow-up assignments per tick; less frequent fires, higher per-tick yield.


def _minutes_since_last_tick(paper: str, role: str) -> float:
    import datetime as dt
    db_paper = paper if role == "director" else f"{paper}-critic"
    return _minutes_since_last_tick_by_key(db_paper)


def _minutes_since_last_tick_by_key(critic_key: str) -> float:
    """Per-row debounce — works for any directors.paper value (default critic
    `{paper}-critic` or specialised `{paper}-critic-{focus}`)."""
    import datetime as dt
    with db.conn() as c:
        row = c.execute(
            "SELECT last_tick_at FROM directors WHERE paper=?", (critic_key,)
        ).fetchone()
    if not row or not row["last_tick_at"]:
        return 1e9
    try:
        t = dt.datetime.fromisoformat(row["last_tick_at"].replace("Z", "+00:00"))
        return (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 60.0
    except Exception:
        return 1e9


def _get_critic_rows_for_paper(paper: str) -> list:
    """All active critic rows for a paper — default `{paper}-critic` plus any
    specialised `{paper}-critic-{focus}` rows added via governance.add_critic.
    Without this the dispatcher only ever fired the default critic and
    specialised critics sat idle (tick_count=0) forever."""
    with db.conn() as c:
        return c.execute(
            "SELECT * FROM directors WHERE role='critic' AND status='active' "
            "AND (paper=? OR paper LIKE ?) ORDER BY paper",
            (f"{paper}-critic", f"{paper}-critic-%"),
        ).fetchall()


# ------------------------------------------------------------------ Tier 2/3: ambiguity escalation (Haiku → Opus)


HAIKU_SYSTEM = (
    "You are the DISPATCHER. You do NOT strategise. Given a list of "
    "ambiguous routing situations, choose mechanically which directors / "
    "critics to fire next. Output one ```json fence with: "
    "{\"fire_director\": [\"paper\", ...], \"fire_critic\": [\"paper\", ...], "
    "\"confidence\": \"high|low\", \"why\": \"<one line>\"}. Be terse."
)


def _consult_ambiguity(situations: list[dict], log) -> dict | None:
    """When rules can't decide, ask Haiku. Returns parsed plan or None.

    Falls back to fresh_opus if Haiku low-confidence or unparseable, so we
    never sacrifice quality for speed.
    """
    if not situations:
        return None
    user = "## ambiguous routing situations\n"
    for i, s in enumerate(situations, 1):
        user += f"\n{i}. {s.get('summary', json.dumps(s))}\n"
    user += (
        "\n## task\nProduce a JSON fence with `fire_director`, `fire_critic`, "
        "`confidence`, `why`. Fire only the brains that are most relevant. "
        "If unsure, set confidence='low' and we will escalate to Opus."
    )

    # Tier 2: Haiku
    try:
        result = providers.call("claude_sub:haiku", HAIKU_SYSTEM, user)
        parsed = brains.parse_json_block(result["text"])
        if parsed and parsed.get("confidence", "high") == "high":
            log(f"  [tier2 haiku] {parsed.get('why','')[:100]} (${result['cost_usd']:.4f})")
            return parsed
        log("  [tier2 haiku] low-confidence — escalating to opus")
    except Exception as e:
        log(f"  [tier2 haiku] failed: {e} — escalating to opus")

    # Tier 3: free cross-family fallback (Gemini via gemini_cli, $0). Routing is
    # a SIMPLE/COMPLEX decision, NOT HIGH_STAKE — must not burn the shared Max
    # quota (karpathy quota-protection). Opus stays reserved for HIGH_STAKE.
    # NOTE: gemini-2.5-pro is the model id registered in models.yaml; naming an
    # unregistered id (e.g. gemini-3.1-pro) silently falls back to 2.5-pro via
    # providers.resolve() MODEL_DEFAULT, mislabeling the log. Bump here only
    # after adding the 3.x row to models.yaml.
    try:
        result = providers.call("gemini:gemini-2.5-pro", HAIKU_SYSTEM, user)
        parsed = brains.parse_json_block(result["text"])
        if parsed:
            log(f"  [tier3 gemini] {parsed.get('why','')[:100]} (${result['cost_usd']:.4f})")
            return parsed
    except Exception as e:
        log(f"  [tier3 gemini] failed: {e}")
    return None


# ------------------------------------------------------------------ Main loop


def run(events_batch: list[dict] | None = None, log=print) -> dict:
    """Process unhandled events. Returns a stats dict for the dashboard.

    Called from bin/tick (or bin/loop). Cheap (~tens of ms) when only Tier 1
    rules fire. Tier 2/3 only when ambiguous situations require LLM.
    """
    pol = policy.current()
    if events_batch is None:
        events_batch = ev.fetch_unhandled(handler_id=DISPATCHER_ID, limit=200)
    if not events_batch:
        return {"events_processed": 0}

    plans = {
        "fire_director": set(), "fire_critic": set(),
        "recompute": set(), "escalate": [],
        "circuit_check": set(), "recompute_all": False,
    }

    # Tier 1 routing
    for e in events_batch:
        rule_route(e, pol, plans)

    # Apply: recompute priority for all touched packets
    if plans["recompute_all"]:
        n = policy.recompute_all_pending(pol)
        log(f"[dispatcher] policy_set → recomputed all {n} pending")
    else:
        for pid in plans["recompute"]:
            policy.recompute_packet(pid, pol)
        if plans["recompute"]:
            log(f"[dispatcher] recomputed {len(plans['recompute'])} packets")

    # Apply: fire director / critic handlers (debounced)
    fired = {"director": [], "critic": []}
    from . import director as _dir, critic as _crit
    for paper in plans["fire_director"]:
        if _shutdown.is_shutting_down():
            log(f"[dispatcher] shutdown — skipping remaining director fires")
            break
        if _minutes_since_last_tick(paper, "director") >= DIRECTOR_DEBOUNCE_MIN:
            row = _get_director_row(paper, "director")
            if row and row["status"] == "active":
                try:
                    _dir.run_tick(row, log)
                    fired["director"].append(paper)
                except Exception as e:
                    log(f"[dispatcher] director:{paper} crashed: {e}")
        else:
            log(f"[dispatcher] director:{paper} debounced (just ran)")

    for paper in plans["fire_critic"]:
        if _shutdown.is_shutting_down():
            log(f"[dispatcher] shutdown — skipping remaining critic fires")
            break
        rows = _get_critic_rows_for_paper(paper)
        if not rows:
            log(f"[dispatcher] critic:{paper} no active critic rows")
            continue
        for row in rows:
            if _shutdown.is_shutting_down():
                break
            critic_key = row["paper"]
            if _minutes_since_last_tick_by_key(critic_key) >= CRITIC_DEBOUNCE_MIN:
                try:
                    _crit.run_tick(row, log)
                    fired["critic"].append(critic_key)
                except Exception as e:
                    log(f"[dispatcher] critic:{critic_key} crashed: {e}")
            else:
                log(f"[dispatcher] critic:{critic_key} debounced")

    # Apply: emit strategy_needed if backlog of escalations / hot events
    hot_backlog = sum(1 for e in events_batch if e.get("hot"))
    if plans["escalate"] or hot_backlog >= HOT_BACKLOG_FORCE_STRATEGIST:
        reason = "; ".join(plans["escalate"][:5]) or f"hot backlog {hot_backlog}"
        ev.emit("strategy_needed", payload={"reason": reason}, hot=True)
        log(f"[dispatcher] → strategy_needed: {reason}")

    # Mark all batch events as handled by dispatcher
    ev.mark_handled([e["id"] for e in events_batch], DISPATCHER_ID)

    return {
        "events_processed": len(events_batch),
        "fired_director": fired["director"],
        "fired_critic": fired["critic"],
        "recomputed": len(plans["recompute"]),
        "escalations": len(plans["escalate"]),
    }


def _get_director_row(paper: str, role: str):
    db_paper = paper if role == "director" else f"{paper}-critic"
    with db.conn() as c:
        return c.execute(
            "SELECT * FROM directors WHERE paper=?", (db_paper,)
        ).fetchone()
