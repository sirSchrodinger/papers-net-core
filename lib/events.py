"""Append-only event log + emit/fetch helpers.

The `events` table is the source of truth for "who needs to wake up next".
Every state transition that another brain might care about emits an event.
The dispatcher (Day 2) reads unhandled events and routes them.

Design notes (from the deep-research synthesis):
  - Append-only — never UPDATE except `handled_by` JSON list.
  - `hot=1` → dispatcher fires within 10s instead of waiting for tick window.
  - `handled_by` is per-handler so multiple handlers can claim the same event
    without racing (one director-handler + one critic-handler can both consume
    a `packet_verified` event independently).
  - SQLite WAL handles concurrent readers/writers; we run with PRAGMA wal already.
"""
from __future__ import annotations

import json
from typing import Any, Iterable

from . import db


VALID_KINDS = {
    # packet lifecycle
    "packet_pending",       # new packet ready to run
    "packet_started",       # worker picked it up
    "packet_primary_done",  # primary call returned, awaiting verify
    "packet_verified",      # all verifiers AGREE
    "packet_conflict",      # ≥1 PARTIAL/DISAGREE
    "packet_failed",        # call error or attempts exhausted
    # brain-level
    "critic_attack",        # critic spawned an attack packet
    "director_idle",        # director ticked but spawned nothing
    "director_overloaded",  # director has >N pending children
    # cross-cutting
    "provider_circuit_open",
    "topic_budget_exhausted",
    "info_gain_collapse",
    # strategic
    "strategy_needed",      # strategist mini-tick triggered (always hot=1)
    "policy_set",           # strategist published new policy
    # v3.8 (5 May, Faz 2 Tier A): soft-warn from new pre-checks
    "dim_warn",             # dim_check found mismatch (soft, attack_notice emitted)
    "smt_warn",             # SMT counterexample (soft, attack_notice emitted)
}


def emit(kind: str, *, paper: str | None = None, packet_id: str | None = None,
         payload: dict | None = None, hot: bool = False) -> int | None:
    """Append an event. Returns row id, None if rejected (unknown kind)."""
    if kind not in VALID_KINDS:
        return None
    payload_json = json.dumps(payload or {})
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO events (ts, kind, paper, packet_id, payload, hot) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (db.now(), kind, paper, packet_id, payload_json, 1 if hot else 0),
        )
        return cur.lastrowid


def fetch_unhandled(handler_id: str | None = None, limit: int = 200,
                    hot_only: bool = False) -> list[dict]:
    """Pull events not yet claimed by `handler_id`.

    If handler_id is None, returns events with empty handled_by list.
    Otherwise returns events whose handled_by JSON does NOT contain handler_id.
    Hot events come first.
    """
    where = ["1=1"]
    if hot_only:
        where.append("hot=1")
    if handler_id is None:
        where.append("(handled_by='[]' OR handled_by IS NULL)")
    else:
        # JSON list filter: handler_id NOT in handled_by
        # SQLite doesn't have native JSON contains until 3.45; use LIKE fallback
        where.append(f"(handled_by NOT LIKE '%\"{handler_id}\"%')")
    sql = (
        "SELECT * FROM events WHERE " + " AND ".join(where) +
        " ORDER BY hot DESC, ts ASC LIMIT ?"
    )
    with db.conn() as c:
        rows = c.execute(sql, (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"]) if d["payload"] else {}
        except Exception:
            d["payload"] = {}
        try:
            d["handled_by"] = json.loads(d["handled_by"]) if d["handled_by"] else []
        except Exception:
            d["handled_by"] = []
        out.append(d)
    return out


def mark_handled(event_ids: Iterable[int], handler_id: str) -> int:
    """Append handler_id to each event's handled_by list. Idempotent."""
    n = 0
    with db.conn() as c:
        for eid in event_ids:
            row = c.execute(
                "SELECT handled_by FROM events WHERE id=?", (eid,)
            ).fetchone()
            if not row:
                continue
            try:
                handled = set(json.loads(row["handled_by"]) if row["handled_by"] else [])
            except Exception:
                handled = set()
            if handler_id in handled:
                continue
            handled.add(handler_id)
            c.execute(
                "UPDATE events SET handled_by=? WHERE id=?",
                (json.dumps(sorted(handled)), eid),
            )
            n += 1
    return n


def has_hot(kind: str | None = None, handler_id: str | None = None) -> bool:
    """Cheap check: any unhandled hot event waiting?

    If handler_id is given, returns True for events not yet handled by THAT
    handler (mirrors fetch_unhandled). Otherwise checks for events untouched
    by any handler. Per-handler form lets one handler (e.g. strategist) keep
    seeing a signal even after another (dispatcher) marks it.
    """
    sql = "SELECT 1 FROM events WHERE hot=1"
    args: list = []
    if handler_id:
        sql += f" AND (handled_by NOT LIKE '%\"{handler_id}\"%')"
    else:
        sql += " AND (handled_by='[]' OR handled_by IS NULL)"
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " LIMIT 1"
    with db.conn() as c:
        return c.execute(sql, args).fetchone() is not None


def archive_handled_older_than(hours: int = 24) -> int:
    """Sweep events that have been handled by at least one handler and are
    older than N hours. Keeps the events table from growing unbounded.

    For now we keep all events (good for dashboard replay), but expose this
    for a nightly cron later.
    """
    with db.conn() as c:
        cur = c.execute(
            "DELETE FROM events WHERE handled_by != '[]' AND handled_by IS NOT NULL "
            "AND julianday('now') - julianday(ts) > ? / 24.0",
            (hours,),
        )
        return cur.rowcount


def stats(window_min: int = 30) -> dict:
    """Quick aggregate for dashboard observability."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT kind, COUNT(*) AS n FROM events "
            "WHERE julianday('now') - julianday(ts) <= ? / 1440.0 "
            "GROUP BY kind ORDER BY n DESC",
            (window_min,),
        ).fetchall()
        unhandled = c.execute(
            "SELECT COUNT(*) AS n FROM events WHERE handled_by='[]' OR handled_by IS NULL"
        ).fetchone()["n"]
        hot = c.execute(
            "SELECT COUNT(*) AS n FROM events WHERE hot=1 AND (handled_by='[]' OR handled_by IS NULL)"
        ).fetchone()["n"]
    return {
        "by_kind_window": {r["kind"]: r["n"] for r in rows},
        "unhandled_total": unhandled,
        "hot_pending": hot,
    }
