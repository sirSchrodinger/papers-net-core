"""MemGPT-lite — 2-tier memory for papers-net agents.

Reference: Packer et al. "MemGPT: Towards LLMs as Operating Systems"
(arXiv:2310.08560). Original MemGPT distinguishes (i) main context (always
in window), (ii) recall storage (recent messages), (iii) archival storage
(LLM-paged via function calls). The agent itself decides when to read or
write archival.

papers-net runs subprocess agents (`claude -p`) that don't natively support
multi-turn function calls within a single tick. The MemGPT-lite adaptation:

  - **CORE memory**: a small structured block that ALWAYS appears at the top
    of every brain prompt, between the SYSTEM and the user message. It holds
    pinned facts the director / critic must keep in mind across all ticks
    (paper invariants, the master goal, the last reflection). Bounded ≤ 800
    tokens.
  - **ARCHIVAL memory**: the existing `agent_reflections` table, queried via
    embedding similarity (lib/reflection). Already wired in v3.4.
  - **MEMORY-WRITE channel**: in their JSON output, agents may emit a
    `core_memory_write` field with key/value pairs. The runtime persists
    these to `core_memory` table and surfaces them on subsequent ticks.
    This is MemGPT's `core_memory_append` discipline, simplified.
  - **MEMORY-QUERY channel**: agents may emit `memory_query` strings. The
    runtime resolves them on the NEXT tick (one-tick latency function call)
    and pre-fetches matching reflections into the prompt's archival block.

The two-tick latency is fine for papers-net's hour-scale tick cadence.
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import db


CORE_MAX_BYTES = 3000          # ≈ 750 tokens
QUERY_RESULT_CAP = 5            # how many archival hits to surface per query


def _ensure_schema():
    with db.conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS core_memory (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          agent_id TEXT NOT NULL,
          key TEXT NOT NULL,
          value TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          UNIQUE(agent_id, key) ON CONFLICT REPLACE
        )""")
        c.execute("""
        CREATE TABLE IF NOT EXISTS pending_memory_queries (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          agent_id TEXT NOT NULL,
          paper TEXT NOT NULL,
          query TEXT NOT NULL,
          requested_at TEXT NOT NULL,
          consumed_at TEXT
        )""")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_core_memory_agent "
            "ON core_memory(agent_id, key)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_query_agent "
            "ON pending_memory_queries(agent_id, consumed_at)"
        )


def core_write(agent_id: str, key: str, value: str) -> bool:
    """Pin a key/value into the agent's core memory. Capped per-agent so
    runaway writes don't blow the prompt."""
    _ensure_schema()
    key = (key or "").strip()[:60]
    value = (value or "").strip()[:600]
    if not key or not value:
        return False
    with db.conn() as c:
        # Soft cap: max 12 keys per agent. Drop oldest on overflow.
        rows = c.execute(
            "SELECT key, updated_at FROM core_memory WHERE agent_id=? "
            "ORDER BY updated_at ASC", (agent_id,),
        ).fetchall()
        existing_keys = {r["key"] for r in rows}
        if key not in existing_keys and len(rows) >= 12:
            drop_key = rows[0]["key"]
            c.execute(
                "DELETE FROM core_memory WHERE agent_id=? AND key=?",
                (agent_id, drop_key),
            )
        c.execute(
            "INSERT INTO core_memory (agent_id, key, value, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(agent_id, key) DO UPDATE SET "
            "  value=excluded.value, updated_at=excluded.updated_at",
            (agent_id, key, value, db.now()),
        )
    return True


def core_read(agent_id: str) -> dict:
    """Pull all core memory for one agent."""
    _ensure_schema()
    with db.conn() as c:
        rows = c.execute(
            "SELECT key, value, updated_at FROM core_memory "
            "WHERE agent_id=? ORDER BY updated_at DESC",
            (agent_id,),
        ).fetchall()
    return {r["key"]: {"value": r["value"], "updated_at": r["updated_at"]}
            for r in rows}


def render_core(agent_id: str) -> str:
    """Format core memory as a markdown block for prompt injection."""
    mem = core_read(agent_id)
    if not mem:
        return "## core memory\n_(empty — write via `core_memory_write` JSON field)_\n"
    lines = ["## core memory (pinned facts — always in context)"]
    total = 0
    for k, v in mem.items():
        line = f"- **{k}**: {v['value']}"
        total += len(line)
        if total > CORE_MAX_BYTES:
            lines.append(f"_(...truncated; {len(mem) - len(lines) + 1} more keys)_")
            break
        lines.append(line)
    return "\n".join(lines) + "\n"


def request_query(agent_id: str, paper: str, query: str) -> int | None:
    """Queue an archival memory query. Resolved on the agent's NEXT tick by
    `consume_pending_queries` — a one-tick-latency function call."""
    _ensure_schema()
    query = (query or "").strip()[:300]
    if not query:
        return None
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO pending_memory_queries "
            "(agent_id, paper, query, requested_at) VALUES (?, ?, ?, ?)",
            (agent_id, paper, query, db.now()),
        )
        return cur.lastrowid


def consume_pending_queries(agent_id: str, paper: str, *, k: int = QUERY_RESULT_CAP) -> str:
    """Resolve all unresolved queries for this agent into a markdown block.
    Marks them consumed so the next tick doesn't re-resolve."""
    _ensure_schema()
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, query FROM pending_memory_queries "
            "WHERE agent_id=? AND consumed_at IS NULL ORDER BY id ASC",
            (agent_id,),
        ).fetchall()
    if not rows:
        return ""

    from . import reflection as _refl
    blocks = ["## archival memory query results (from your previous tick's `memory_query`)"]
    consumed = []
    for r in rows:
        results = _refl.fetch_for_agent(agent_id, paper, k=k, query=r["query"])
        consumed.append(r["id"])
        if not results:
            blocks.append(f"### query: `{r['query']}`\n_(no matches)_")
            continue
        bullet = []
        for res in results:
            bullet.append(
                f"- `{res['ts'][:16]}` [{res['agent_id']}/{res['outcome']}] "
                f"{res['body'][:240]}"
            )
        blocks.append(f"### query: `{r['query']}`\n" + "\n".join(bullet))

    if consumed:
        with db.conn() as c:
            c.executemany(
                "UPDATE pending_memory_queries SET consumed_at=? WHERE id=?",
                [(db.now(), cid) for cid in consumed],
            )
    return "\n\n".join(blocks) + "\n"


def parse_and_apply_brain_output(parsed: dict, *, agent_id: str, paper: str,
                                 log) -> dict:
    """Inspect a director/critic JSON output for memory-related fields and
    apply them. Returns {n_writes, n_queries}.

    Recognises:
      - `core_memory_write`: dict | list of {key, value} — pin facts.
      - `core_memory_delete`: list of keys to forget.
      - `memory_query`: list of strings; queued for next tick.
    """
    n_writes = n_queries = 0
    cmw = parsed.get("core_memory_write") or {}
    if isinstance(cmw, dict):
        items = list(cmw.items())
    elif isinstance(cmw, list):
        items = [(d.get("key", ""), d.get("value", "")) for d in cmw
                 if isinstance(d, dict)]
    else:
        items = []
    for k, v in items:
        if core_write(agent_id, str(k), str(v)):
            n_writes += 1
            log(f"  [memory] {agent_id} core_write: {k!r}")

    for k in (parsed.get("core_memory_delete") or [])[:6]:
        try:
            with db.conn() as c:
                c.execute(
                    "DELETE FROM core_memory WHERE agent_id=? AND key=?",
                    (agent_id, str(k)),
                )
            log(f"  [memory] {agent_id} core_delete: {k!r}")
        except Exception:
            pass

    queries = parsed.get("memory_query")
    if isinstance(queries, str):
        queries = [queries]
    for q in (queries or [])[:3]:
        if request_query(agent_id, paper, str(q)):
            n_queries += 1
            log(f"  [memory] {agent_id} query queued: {q[:80]!r}")

    return {"n_writes": n_writes, "n_queries": n_queries}


# ---- prompt-fence spec for brain SYSTEM prompts ----

MEMORY_FENCE_SPEC = (
    "## MemGPT-lite memory channels (v3.4 optional)\n"
    "Your JSON output may include three optional fields to manage your "
    "long-running memory:\n\n"
    "  ```json\n"
    '  "core_memory_write": {\n'
    '    "<key>": "<value, ≤600 chars — a pinned fact you want to see "\n'
    '    "every tick>"\n'
    "  },\n"
    '  "core_memory_delete": ["<key>", ...],\n'
    '  "memory_query": "<archival search query, ≤300 chars>"\n'
    "  ```\n\n"
    "Cap: 12 core keys per agent (oldest dropped on overflow). Memory "
    "queries resolve on your NEXT tick (one-tick latency function call) — "
    "the runtime injects matching archival reflections into your "
    "`## archival memory query results` block. Use sparingly; the "
    "default reflection retrieval already serves recency × relevance.\n"
)
