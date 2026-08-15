"""Multi-project support — each project has its own master::<key> apex.

A project is the top-level grouping above the existing paper-clusters
(pe/a/b/c). The legacy 'bsc' project covers everything that already
exists. Fresh research questions ("hoca'nın problemi") live in their
own project so the BSC graph stays untouched.

Public API:
  list_projects(active_only=False) -> list[dict]
  create_project(key, name, prompt, master_model="claude_sub:fresh_opus")
      Creates project row + master::<key> brain + initial planning packet.
  toggle_project(key, status='paused'|'active')
      Pause/resume — sets project.status AND propagates to its directors
      so the daemon's debounce gates skip them when paused.
  is_active(key) -> bool
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import db


ROOT = Path(__file__).resolve().parent.parent


PLANNING_PROMPT_TEMPLATE = """# Planning packet — project `{key}`

You are the apex master for a fresh research project. Your job in this
seed packet is to TURN A USER PROMPT INTO A WORKING PROJECT PLAN.

## the user's prompt (verbatim)

{prompt}

## task — produce a project skeleton

1. **Title** — a one-line working title for the eventual paper(s).
2. **Decomposition** — break the problem into 2-4 sub-papers if it is
   too big for a single arXiv submission. Each sub-paper key should be
   alphanumeric with `-` separator (e.g. `{key}-energetics`,
   `{key}-formal`). Default: ONE sub-paper named `{key}-main` if the
   problem fits a single paper.
3. **Per sub-paper, list:**
   - Sub-paper key
   - Working title
   - 1-paragraph scope
   - 2-3 first-step packets to spawn (`explore-direction`,
     `find-novelty`, `verify-cite`, etc.)
4. **Initial bibliography seed** — 3-5 papers/books a knowledgeable
   reviewer would expect to see referenced. Mark which are tentative
   (will be `verify-cite` packets) vs which you are confident about.
5. **Open questions** — 2-3 questions you cannot answer without doing
   the work. These become `explore-direction` packets.

## output schema

Output a single ```json fence:

```json
{{
  "title": "...",
  "decomposition_rationale": "...",
  "sub_papers": [
    {{
      "key": "{key}-main",
      "title": "...",
      "scope": "...",
      "first_packets": [
        {{"type": "explore-direction|find-novelty|verify-cite",
          "title": "...", "body": "..."}},
        ...
      ]
    }}
  ],
  "bibliography_seed": [
    {{"key": "Author2020", "tentative": true|false, "context": "..."}},
    ...
  ],
  "open_questions": ["...", "...", "..."]
}}
```

Be concrete. Vague spawns produce vague follow-ups. Cite real prior
work — programmatic verify will run on bibitems.
"""


def list_projects(active_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM projects"
    if active_only:
        sql += " WHERE status='active'"
    sql += " ORDER BY created_at"
    with db.conn() as c:
        return [dict(r) for r in c.execute(sql).fetchall()]


def get_project(key: str) -> dict | None:
    with db.conn() as c:
        r = c.execute("SELECT * FROM projects WHERE key=?", (key,)).fetchone()
    return dict(r) if r else None


def is_active(key: str) -> bool:
    p = get_project(key)
    return bool(p and p.get("status") == "active")


def create_project(
    key: str,
    *,
    name: str,
    prompt: str,
    master_model: str = "claude_sub:fresh_opus",
    log=print,
) -> dict:
    """Create project row + master::<key> brain + initial planning packet.

    Returns the created project row. Idempotent on key — refuses if a
    project with that key already exists."""
    if not key or not key.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"key must be alphanumeric (with - or _ ok): {key!r}")
    if get_project(key):
        raise FileExistsError(f"project '{key}' already exists")

    ts = db.now()
    with db.conn() as c:
        c.execute(
            "INSERT INTO projects (key, name, prompt, status, master_model, "
            "created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?, ?)",
            (key, name.strip(), prompt.strip(), master_model, ts, ts),
        )
        # Master brain row in directors (role=master). The existing
        # master::root keeps managing the bsc legacy cluster; new projects
        # get master::<key>.
        master_paper_field = key  # so master::<key> emerges from the
                                  # _brain_id helper used by server/app.py
        c.execute(
            "INSERT INTO directors (paper, model, role, status, goal, "
            "tick_count, spawn_count, verified_count, cost_usd_24h, "
            "created_at, updated_at, project_id) "
            "VALUES (?, ?, 'master', 'active', ?, 0, 0, 0, 0, ?, ?, ?)",
            (master_paper_field, master_model,
             f"apex of project '{key}': {name[:140]}", ts, ts, key),
        )

    # Initial planning packet — master reads the prompt, emits a project plan.
    seed_id = f"{key}-master-plan-{int(time.time())}"
    prompt_path = f"prompts/{key}/master-plan.md"
    abs_prompt = ROOT / prompt_path
    abs_prompt.parent.mkdir(parents=True, exist_ok=True)
    body = PLANNING_PROMPT_TEMPLATE.format(key=key, prompt=prompt.strip())
    pkt_text = (
        "---\n"
        f"system_prompt: \"You are master::{key}, the apex of a fresh "
        f"research project. Read the user prompt and produce a project "
        f"decomposition + first-step packets. Be concrete; the rest of "
        f"the system will pick up your output and start working.\"\n"
        "---\n\n"
        + body
    )
    abs_prompt.write_text(pkt_text)

    with db.conn() as c:
        c.execute(
            "INSERT INTO packets (id, paper, phase, type, title, prompt_path, "
            "assigned_to, depends_on, verify_by, status, attempts, notes, "
            "created_at, updated_at, parent_packet_id, spawned_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, 'pending', 0, '', ?, ?, NULL, ?)",
            (seed_id, key, "master-plan", "discussion",
             f"master plan for project '{key}': {name[:120]}",
             prompt_path,
             # cross-family discussion seed
             f"{master_model},openai:gpt-5.5,deepseek:deepseek-v4-pro",
             "deepseek:deepseek-v4-pro",
             ts, ts, f"master:{key}"),
        )
    log(f"[projects] created '{key}' + master::{key} + seed packet {seed_id}")
    return get_project(key) or {}


def toggle_project(key: str, status: str) -> dict | None:
    """Set project.status and propagate to directors. status ∈ {active, paused}."""
    if status not in ("active", "paused"):
        raise ValueError(f"status must be 'active' or 'paused', got {status!r}")
    p = get_project(key)
    if not p:
        return None
    ts = db.now()
    with db.conn() as c:
        c.execute("UPDATE projects SET status=?, updated_at=? WHERE key=?",
                  (status, ts, key))
        # Propagate: directors of this project get status flipped too.
        # Bsc legacy: paper field is the bare project key only for the
        # master row; sub-papers (pe/a/b/c) reference 'bsc' via project_id.
        c.execute("UPDATE directors SET status=?, updated_at=? WHERE project_id=?",
                  (status, ts, key))
    return get_project(key)
