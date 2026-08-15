import sqlite3
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "state.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS packets (
  id TEXT PRIMARY KEY,
  paper TEXT NOT NULL,
  phase TEXT NOT NULL DEFAULT '',
  type TEXT NOT NULL,
  title TEXT NOT NULL,
  prompt_path TEXT NOT NULL,
  assigned_to TEXT NOT NULL,
  depends_on TEXT NOT NULL DEFAULT '',
  verify_by TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  parent_packet_id TEXT,
  spawned_by TEXT NOT NULL DEFAULT '',
  archived_at TEXT
);

CREATE TABLE IF NOT EXISTS directors (
  paper TEXT PRIMARY KEY,
  model TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'director',
  status TEXT NOT NULL DEFAULT 'active',
  goal TEXT NOT NULL DEFAULT '',
  last_tick_at TEXT,
  tick_count INTEGER NOT NULL DEFAULT 0,
  spawn_count INTEGER NOT NULL DEFAULT 0,
  verified_count INTEGER NOT NULL DEFAULT 0,
  cost_usd_24h REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS master_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  model TEXT NOT NULL,
  last_tick_at TEXT,
  tick_count INTEGER NOT NULL DEFAULT 0,
  dream_mode INTEGER NOT NULL DEFAULT 0,
  current_priority TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS master_decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  decision_type TEXT NOT NULL,
  target TEXT,
  reasoning TEXT NOT NULL,
  applied INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_md_ts ON master_decisions(ts);

CREATE TABLE IF NOT EXISTS agent_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  from_agent TEXT NOT NULL,
  to_agent TEXT NOT NULL,
  thread_id TEXT,
  kind TEXT NOT NULL,
  priority TEXT NOT NULL DEFAULT 'normal',
  subject TEXT,
  body TEXT NOT NULL,
  refs TEXT,
  read_by TEXT NOT NULL DEFAULT '[]',
  replied INTEGER NOT NULL DEFAULT 0,
  ttl_ticks INTEGER NOT NULL DEFAULT 6,
  archived_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_inbox ON agent_messages(to_agent, archived_at, ts);
CREATE INDEX IF NOT EXISTS idx_thread ON agent_messages(thread_id, ts);
CREATE INDEX IF NOT EXISTS idx_msgs_pair_ts ON agent_messages(from_agent, to_agent, ts);

-- v2 scheduler: append-only event log. Source of truth for "who needs to wake".
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  kind TEXT NOT NULL,                    -- packet_pending | packet_verified | packet_conflict
                                          --  | critic_attack | provider_circuit_open
                                          --  | topic_budget_exhausted | strategy_needed | …
  paper TEXT,
  packet_id TEXT,
  payload TEXT,                           -- JSON
  hot INTEGER NOT NULL DEFAULT 0,         -- 1 → dispatcher fires within 10s
  handled_by TEXT NOT NULL DEFAULT '[]'   -- JSON list of handler ids
);
CREATE INDEX IF NOT EXISTS idx_events_unhandled ON events(handled_by, hot, ts);
CREATE INDEX IF NOT EXISTS idx_events_paper ON events(paper, ts);

-- Strategist sets policy; replaces master_state.current_priority opaque string.
CREATE TABLE IF NOT EXISTS strategist_policy (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  set_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,               -- min_persist_minutes from set_at
  weights TEXT NOT NULL,                  -- JSON: {master_focus, critic_attack, age_per_hour, …}
  paper_focus TEXT NOT NULL,              -- JSON: {bsc: 1.5, pe: 1.0, a: 0.8, …}
  director_modes TEXT NOT NULL,           -- JSON: {bsc: "active", c: "scavenger", …}
  rationale TEXT
);
CREATE INDEX IF NOT EXISTS idx_policy_set_at ON strategist_policy(set_at);

-- Provider circuit breaker. Closed = healthy; open = stop routing here.
CREATE TABLE IF NOT EXISTS provider_health (
  provider TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'closed',   -- closed | open | half_open
  failures INTEGER NOT NULL DEFAULT 0,
  successes INTEGER NOT NULL DEFAULT 0,
  opened_at TEXT
);

-- Airflow-style worker pools (foreground/scavenger separation).
CREATE TABLE IF NOT EXISTS pool_slots (
  pool TEXT PRIMARY KEY,                  -- critical | normal | scavenger
  capacity INTEGER NOT NULL,
  in_use INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  packet_id TEXT NOT NULL,
  role TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  result_path TEXT,
  status TEXT NOT NULL,
  error TEXT,
  cost_usd REAL NOT NULL DEFAULT 0,
  duration_sec INTEGER,
  started_at TEXT NOT NULL,
  completed_at TEXT,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (packet_id) REFERENCES packets(id)
);

CREATE INDEX IF NOT EXISTS idx_packets_status ON packets(status);
CREATE INDEX IF NOT EXISTS idx_runs_packet ON runs(packet_id);

CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  generated_at TEXT NOT NULL,
  scope TEXT NOT NULL,
  content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_at ON reports(generated_at);

CREATE TABLE IF NOT EXISTS conversations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  ts TEXT NOT NULL,
  FOREIGN KEY (conversation_id) REFERENCES conversations(id)
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id);

-- v3.3 (4 May): Reflexion-style verbal reinforcement memory.
-- Reference: Shinn et al. arXiv:2303.11366. After every settled packet, the
-- agent that owned the work writes a 1-2 sentence reflection on what it
-- learned (or where the failure was). Future ticks pull the most-relevant
-- recent reflections into the prompt so the agent doesn't repeat itself.
CREATE TABLE IF NOT EXISTS agent_reflections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  agent_id TEXT NOT NULL,             -- 'director::pe', 'critic::a', 'critic-lit::pe', ...
  paper TEXT NOT NULL,                -- normalised paper key for retrieval
  scope TEXT NOT NULL DEFAULT 'packet',  -- 'packet' | 'tick' | 'daily'
  packet_id TEXT,                     -- nullable; FK-loose since packets get archived
  outcome TEXT NOT NULL,              -- 'verified' | 'conflict' | 'failed' | 'killed' | 'no_spawn' | ...
  body TEXT NOT NULL,                 -- 1-2 sentence reflection
  source TEXT NOT NULL DEFAULT '',    -- which model wrote it (e.g. 'claude_sub:fresh_opus')
  embedding TEXT,                     -- v3.4: JSON float[] (text-embedding-3-small, 1536d)
  archived_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_refl_lookup ON agent_reflections(paper, agent_id, ts);
CREATE INDEX IF NOT EXISTS idx_refl_packet ON agent_reflections(packet_id);
"""

# Status state machine for a packet:
#   pending → running → primary_done → verifying → verified | conflict | failed
# `conflict` and `failed` need orchestrator (human) intervention.
VALID_STATUSES = {
    "pending", "running", "primary_done", "verifying",
    "verified", "conflict", "failed", "archived",
}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    # 15s busy_timeout + WAL: under concurrent worker writes the FastAPI
    # /api/brain reader was hitting the default 5s lock window and 500'ing
    # the right-panel ("error loading director::X"). WAL splits readers from
    # the single writer; busy_timeout makes the rare contention wait, not error.
    c = sqlite3.connect(DB_PATH, timeout=30.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode = WAL")
    c.execute("PRAGMA busy_timeout = 30000")
    c.execute("PRAGMA synchronous = NORMAL")
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA temp_store = MEMORY")
    c.execute("PRAGMA cache_size = -64000")
    c.execute("PRAGMA wal_autocheckpoint = 1000")
    return c


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        # v3.9 (6 May): projects table — multi-project support. Each project
        # has its own master::<key> apex and zero-or-more directors. The
        # legacy "bsc" project is auto-seeded if not present so existing
        # bsc/pe/a/b/c stay grouped under it.
        c.execute("""
            CREATE TABLE IF NOT EXISTS projects (
              key         TEXT PRIMARY KEY,
              name        TEXT NOT NULL,
              prompt      TEXT NOT NULL DEFAULT '',
              status      TEXT NOT NULL DEFAULT 'active',
              master_model TEXT NOT NULL DEFAULT 'claude_sub:fresh_opus',
              created_at  TEXT NOT NULL,
              updated_at  TEXT NOT NULL
            )
        """)
        # Seed BSC project if missing (legacy compat)
        if not c.execute("SELECT 1 FROM projects WHERE key='bsc'").fetchone():
            ts = now()
            c.execute(
                "INSERT INTO projects (key, name, prompt, status, master_model, "
                "created_at, updated_at) VALUES ('bsc', 'BSC', "
                "'Boundary-Substrate Cosmology — original umbrella + 4 sub-papers', "
                "'active', 'claude_sub:fresh_opus', ?, ?)",
                (ts, ts),
            )
        # in-place migration for existing DBs
        cols = {r["name"] for r in c.execute("PRAGMA table_info(packets)").fetchall()}
        if "parent_packet_id" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN parent_packet_id TEXT")
        if "spawned_by" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN spawned_by TEXT NOT NULL DEFAULT ''")
        if "archived_at" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN archived_at TEXT")
        # v2 scheduler additions (additive — old code keeps working)
        if "priority_score" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN priority_score REAL NOT NULL DEFAULT 0.0")
        if "priority_class" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN priority_class TEXT NOT NULL DEFAULT 'normal'")
        if "deadline_at" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN deadline_at TEXT")
        if "topic_hash" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN topic_hash TEXT")
        if "attempts_topic" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN attempts_topic INTEGER NOT NULL DEFAULT 0")
        if "is_gem" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN is_gem INTEGER NOT NULL DEFAULT 0")
        if "gem_pinned_at" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN gem_pinned_at TEXT")
        if "gem_note" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN gem_note TEXT")
        if "gem_tier" not in cols:
            # 1 = bronze (notable), 2 = silver (important), 3 = gold (breakthrough)
            c.execute("ALTER TABLE packets ADD COLUMN gem_tier INTEGER NOT NULL DEFAULT 1")
        if "gem_summary" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN gem_summary TEXT")
        if "gem_summary_at" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN gem_summary_at TEXT")
        # v3.6.2: separate audit-flavour gems (review:-prefix critic notes) from
        # paper-content gems (closed_form / theorem / explore-direction / lemma).
        # Both stay queryable; dashboard filters by kind so audit notes don't
        # pollute the "paper-ready content" view.
        if "gem_kind" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN gem_kind TEXT NOT NULL DEFAULT 'content'")
        # v3.6.2: track gems that have been auto-integrated into the paper.tex
        # so the integrator doesn't process the same gem twice (idempotent).
        if "integrated_at" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN integrated_at TEXT")
        if "integrated_marker" not in cols:
            c.execute("ALTER TABLE packets ADD COLUMN integrated_marker TEXT")
        # token tracking on runs (Anthropic dashboard is token-weighted, not call-count)
        run_cols = {r["name"] for r in c.execute("PRAGMA table_info(runs)").fetchall()}
        if "tokens_in" not in run_cols:
            c.execute("ALTER TABLE runs ADD COLUMN tokens_in INTEGER NOT NULL DEFAULT 0")
        if "tokens_out" not in run_cols:
            c.execute("ALTER TABLE runs ADD COLUMN tokens_out INTEGER NOT NULL DEFAULT 0")
        # backfill topic_hash from title for existing rows (cheap)
        import hashlib
        for r in c.execute("SELECT id, title FROM packets WHERE topic_hash IS NULL OR topic_hash=''").fetchall():
            h = hashlib.sha1((r["title"] or "").lower().strip().encode()).hexdigest()[:16]
            c.execute("UPDATE packets SET topic_hash=? WHERE id=?", (h, r["id"]))
        # seed default pool capacities
        c.executemany(
            "INSERT OR IGNORE INTO pool_slots (pool, capacity) VALUES (?, ?)",
            [("critical", 1), ("normal", 2), ("scavenger", 1)],
        )
        # seed circuit breakers (closed = healthy by default)
        for prov in ("claude_sub", "openai", "gemini", "deepseek"):
            c.execute(
                "INSERT OR IGNORE INTO provider_health (provider, state) VALUES (?, 'closed')",
                (prov,),
            )
        # v3.3 (4 May): agent_reflections table is in SCHEMA, but for older
        # databases we ensure it exists explicitly so init() is idempotent
        # without a separate migration script. The CREATE TABLE IF NOT EXISTS
        # in SCHEMA already covers this — left here as the natural place to
        # add follow-up migrations (column adds) when the schema evolves.
        # v3.4 (4 May): embedding column for reflection semantic retrieval.
        refl_cols = {r["name"] for r in
                     c.execute("PRAGMA table_info(agent_reflections)").fetchall()}
        if refl_cols and "embedding" not in refl_cols:
            c.execute("ALTER TABLE agent_reflections ADD COLUMN embedding TEXT")
        # v3.9 (6 May): project_id on directors so multi-project clusters
        # don't bleed into each other's federation/recompute queries.
        # 'bsc' default for backward compat — existing pe/a/b/c rows get
        # bsc as their project, new projects pass their own key.
        director_cols = {r["name"] for r in
                         c.execute("PRAGMA table_info(directors)").fetchall()}
        if "project_id" not in director_cols:
            c.execute("ALTER TABLE directors ADD COLUMN project_id TEXT NOT NULL DEFAULT 'bsc'")


def upsert_director(paper: str, model: str, role: str = "director", goal: str = "") -> None:
    ts = now()
    with conn() as c:
        c.execute(
            "INSERT INTO directors (paper, model, role, goal, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(paper) DO UPDATE SET model=excluded.model, role=excluded.role, "
            "goal=COALESCE(NULLIF(excluded.goal, ''), directors.goal), updated_at=excluded.updated_at",
            (paper, model, role, goal, ts, ts),
        )


def list_directors(active_only: bool = True):
    q = "SELECT * FROM directors"
    if active_only:
        q += " WHERE status='active'"
    q += " ORDER BY paper"
    with conn() as c:
        return c.execute(q).fetchall()


def director_yield(paper: str, hours: int = 24) -> dict:
    """Return (verified_count, cost_usd) over the last N hours for a paper."""
    with conn() as c:
        row = c.execute(
            "SELECT COUNT(DISTINCT p.id) AS verified, "
            "COALESCE(SUM(r.cost_usd), 0) AS cost "
            "FROM packets p LEFT JOIN runs r ON r.packet_id = p.id "
            "WHERE p.paper = ? AND p.status = 'verified' "
            "AND julianday('now') - julianday(p.updated_at) <= ? / 24.0",
            (paper, hours),
        ).fetchone()
    return {"verified": row["verified"] or 0, "cost": row["cost"] or 0.0}


def upsert_master(model: str) -> None:
    ts = now()
    with conn() as c:
        c.execute(
            "INSERT INTO master_state (id, model, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET model=excluded.model, updated_at=excluded.updated_at",
            (model, ts),
        )


def get_master():
    with conn() as c:
        return c.execute("SELECT * FROM master_state WHERE id=1").fetchone()


def archive_packet(pid: str, reason: str = "") -> None:
    ts = now()
    with conn() as c:
        c.execute(
            "UPDATE packets SET status='archived', archived_at=?, "
            "notes=COALESCE(notes,'') || ? , updated_at=? WHERE id=?",
            (ts, f"\narchived: {reason} at {ts}" if reason else f"\narchived at {ts}", ts, pid),
        )


def add_packet(
    pid: str, paper: str, phase: str, ptype: str, title: str,
    prompt_path: str, assigned_to: str,
    depends_on: str = "", verify_by: str = "", notes: str = "",
) -> None:
    ts = now()
    with conn() as c:
        c.execute(
            "INSERT INTO packets (id, paper, phase, type, title, prompt_path, "
            "assigned_to, depends_on, verify_by, notes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, paper, phase, ptype, title, prompt_path,
             assigned_to, depends_on, verify_by, notes, ts, ts),
        )


def set_status(pid: str, status: str) -> None:
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid status {status!r}")
    with conn() as c:
        c.execute(
            "UPDATE packets SET status=?, updated_at=?, attempts=attempts+? WHERE id=?",
            (status, now(), 1 if status == "running" else 0, pid),
        )


def get_packet(pid: str):
    with conn() as c:
        return c.execute("SELECT * FROM packets WHERE id=?", (pid,)).fetchone()


def list_packets(paper: str | None = None, status: str | None = None):
    q = "SELECT * FROM packets"
    args: list = []
    where = []
    if paper:
        where.append("paper=?"); args.append(paper)
    if status:
        where.append("status=?"); args.append(status)
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY created_at"
    with conn() as c:
        return c.execute(q, args).fetchall()


def deps_satisfied(pid: str) -> bool:
    p = get_packet(pid)
    if not p:
        return False
    deps = [d.strip() for d in (p["depends_on"] or "").split(",") if d.strip()]
    if not deps:
        return True
    with conn() as c:
        rows = c.execute(
            f"SELECT id, status FROM packets WHERE id IN ({','.join('?' * len(deps))})",
            deps,
        ).fetchall()
    # `archived` is a deliberate terminal: director chose to drop the parent.
    # Children should not stay blocked forever by an intentionally-abandoned
    # ancestor, so treat archived as satisfied alongside verified. `conflict`
    # is NOT satisfied — it means verifiers disagreed and human/jury must
    # resolve before downstream work runs on contested ground.
    return all(r["status"] in ("verified", "archived") for r in rows) and len(rows) == len(deps)


def claim_pending(limit: int = 3):
    """Return packets ready to run primary (pending + deps satisfied).

    Legacy FIFO: kept for backward compatibility. New code should use
    claim_next() which is score-DESC + pool-aware (Day 3 v2 scheduler).
    """
    out = []
    for p in list_packets(status="pending"):
        if deps_satisfied(p["id"]):
            out.append(p)
            if len(out) >= limit:
                break
    return out


# Pool → priority_class membership (Airflow-style separation).
POOL_CLASSES = {
    "critical":  ("urgent",),
    "normal":    ("high", "normal"),
    "scavenger": ("low", "scavenger"),
}


def claim_next(pool: str = "normal", limit: int = 1):
    """Score-DESC, pool-aware. Returns packets ready to run primary in the
    given pool's priority classes. Highest priority_score first; ties broken
    by oldest-first (deterministic) so old work eventually surfaces.

    Pool semantics:
      critical  — only `urgent` packets (critic-attack, conflict, hot)
      normal    — `high` + `normal` (main flow)
      scavenger — `low` + `scavenger` (background fill, runs only when other
                  pools idle since worker-pool will check critical first)
    """
    classes = POOL_CLASSES.get(pool, POOL_CLASSES["normal"])
    placeholders = ",".join("?" * len(classes))
    out = []
    with conn() as c:
        rows = c.execute(
            f"SELECT * FROM packets WHERE status='pending' "
            f"AND priority_class IN ({placeholders}) "
            f"ORDER BY priority_score DESC, created_at ASC",
            classes,
        ).fetchall()
    for r in rows:
        if deps_satisfied(r["id"]):
            out.append(r)
            if len(out) >= limit:
                break
    return out


def packets_needing_verify_priority(limit: int = 1, pool: str = "normal"):
    """Same priority logic for primary_done → verify queue."""
    classes = POOL_CLASSES.get(pool, POOL_CLASSES["normal"])
    placeholders = ",".join("?" * len(classes))
    with conn() as c:
        return c.execute(
            f"SELECT * FROM packets WHERE status='primary_done' "
            f"AND priority_class IN ({placeholders}) "
            f"ORDER BY priority_score DESC, created_at ASC LIMIT ?",
            (*classes, limit),
        ).fetchall()


def packets_needing_verify(limit: int = 3):
    return list_packets(status="primary_done")[:limit]


def add_run(
    packet_id: str, role: str, provider: str, model: str,
    status: str, result_path: str | None = None, error: str | None = None,
    cost_usd: float = 0.0, duration_sec: int | None = None,
    started_at: str | None = None,
    tokens_in: int = 0, tokens_out: int = 0,
) -> int:
    with conn() as c:
        cur = c.execute(
            "INSERT INTO runs (packet_id, role, provider, model, result_path, "
            "status, error, cost_usd, duration_sec, started_at, completed_at, "
            "tokens_in, tokens_out) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (packet_id, role, provider, model, result_path,
             status, error, cost_usd, duration_sec,
             started_at or now(), now(),
             int(tokens_in or 0), int(tokens_out or 0)),
        )
        return cur.lastrowid


def runs_for(packet_id: str):
    with conn() as c:
        return c.execute(
            "SELECT * FROM runs WHERE packet_id=? ORDER BY started_at",
            (packet_id,),
        ).fetchall()
