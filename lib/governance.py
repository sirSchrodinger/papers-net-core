"""Governance runtime — executes split decisions, audits cross-paper traffic.

When master emits a `split_approved` mailbox message in response to a director's
`request_split`, this module turns the verdict into actual DB + filesystem
changes:

  - new directors + critics rows (status='active', role='director'/'critic')
  - original director status='retired' (preserved for audit, not active)
  - gems are re-assigned to whichever new paper they belong to (caller-specified)
  - paper .tex partitioned (caller-specified section assignment)
  - master_decisions log entry

Called from:
  - server admin endpoint POST /api/admin/split-paper
  - master tick handler when it processes a request_split + emits split_approved

Not auto-triggered from mailbox alone — Alperen approval gate via admin endpoint
is the safety guard until the system has more track record.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Sequence

from . import db, brains

ROOT = Path(__file__).resolve().parent.parent
PAPERS_DIR = ROOT / "papers"


def execute_split(
    paper: str,
    new_papers: Sequence[dict],
    *,
    actor: str = "admin",
    note: str = "",
) -> dict:
    """Split `paper` into multiple new papers atomically.

    new_papers: list of dicts:
      { "key": "pe-i",
        "title": "...",
        "section_files": ["sec_intro.tex", "sec_uniqueness.tex"],
        "gem_packet_ids": ["pe-d-...", "pe-d-..."]  # which gems go here
      }

    Returns: {ok, new_directors:[...], gems_moved, retired_director, ts}
    Raises: ValueError on validation failure, IOError on filesystem failure.
    """
    if not new_papers or len(new_papers) < 2:
        raise ValueError("split needs at least 2 new papers")

    new_keys = [p["key"] for p in new_papers]
    if paper in new_keys:
        raise ValueError(f"new key collides with original paper key: {paper}")
    if len(set(new_keys)) != len(new_keys):
        raise ValueError(f"duplicate new paper keys: {new_keys}")

    # validate: source director exists and is active
    src = db.get_director(paper) if hasattr(db, "get_director") else None
    if src is None:
        with db.conn() as c:
            row = c.execute("SELECT * FROM directors WHERE paper=?", (paper,)).fetchone()
        if row is None:
            raise ValueError(f"director::{paper} not found")
        src = row
    if src["status"] != "active":
        raise ValueError(
            f"only active directors can be split (paper={paper}, status={src['status']})"
        )

    # validate: gem partition has no orphan
    all_gem_ids = set()
    for np in new_papers:
        all_gem_ids.update(np.get("gem_packet_ids") or [])
    with db.conn() as c:
        existing = {
            r["id"] for r in c.execute(
                "SELECT id FROM packets WHERE paper=? AND is_gem=1", (paper,)
            ).fetchall()
        }
    orphans = existing - all_gem_ids
    if orphans:
        raise ValueError(
            f"gem partition has {len(orphans)} orphan(s); every gem in paper={paper} "
            f"must be assigned to a new paper. Orphans: {sorted(orphans)[:10]}"
        )

    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with db.conn() as c:
        # 1. retire source director + critic
        c.execute(
            "UPDATE directors SET status='retired', updated_at=?, "
            "goal=COALESCE(goal,'') || ? WHERE paper IN (?, ?)",
            (ts, f"\n[retired {ts}: split into {','.join(new_keys)}]",
             paper, f"{paper}-critic"),
        )

        # 2. create new directors + critics
        new_director_rows = []
        for np in new_papers:
            k = np["key"]
            goal = np.get("title") or f"Make {k} stand-alone arXiv-ready (split from {paper})."
            c.execute(
                "INSERT INTO directors (paper, model, role, status, goal, "
                "tick_count, spawn_count, verified_count, cost_usd_24h, "
                "created_at, updated_at) "
                "VALUES (?, 'claude_sub:fresh_opus', 'director', 'active', ?, "
                "0, 0, 0, 0.0, ?, ?)",
                (k, goal, ts, ts),
            )
            c.execute(
                "INSERT INTO directors (paper, model, role, status, goal, "
                "tick_count, spawn_count, verified_count, cost_usd_24h, "
                "created_at, updated_at) "
                "VALUES (?, 'claude_sub:fresh_opus', 'critic', 'active', ?, "
                "0, 0, 0, 0.0, ?, ?)",
                (f"{k}-critic",
                 f"Attack only the verified claims of paper {k}. No exploration.",
                 ts, ts),
            )
            new_director_rows.append(k)

        # 3. re-assign packets (gems + their non-gem siblings) to new papers
        moved = 0
        for np in new_papers:
            for pid in (np.get("gem_packet_ids") or []):
                c.execute("UPDATE packets SET paper=? WHERE id=?", (np["key"], pid))
                moved += 1
        # non-gem packets in original paper stay attached to original (which is now
        # retired) — they remain queryable for the audit trail but no director acts
        # on them.

        # 4. log
        c.execute(
            "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
            "VALUES ('split_executed', ?, ?, 1, ?)",
            (paper,
             json.dumps({"actor": actor, "new": new_keys, "moved": moved, "note": note}),
             ts),
        )
        c.commit()

    # 5. partition .tex files (best-effort: copy source dir for each new paper,
    #    leaving section_files intact in target; admin/director can prune later)
    src_dir = _find_paper_dir(paper)
    fs_results = []
    if src_dir:
        for np in new_papers:
            tgt_dir = PAPERS_DIR / np["key"]
            try:
                if tgt_dir.exists():
                    fs_results.append({"paper": np["key"], "skipped": "exists"})
                    continue
                tgt_dir.mkdir(parents=True, exist_ok=False)
                # copy main.tex if present, plus listed section files
                for fname in ["main.tex"] + list(np.get("section_files") or []):
                    sp = src_dir / fname
                    if sp.exists():
                        shutil.copy2(sp, tgt_dir / fname)
                fs_results.append({"paper": np["key"], "dir": str(tgt_dir)})
            except Exception as e:
                fs_results.append({"paper": np["key"], "error": str(e)[:200]})

    return {
        "ok": True,
        "ts": ts,
        "retired_director": paper,
        "new_directors": new_director_rows,
        "gems_moved": moved,
        "filesystem": fs_results,
        "actor": actor,
    }


def add_critic(
    paper: str,
    focus: str,
    *,
    model: str = "claude_sub:fresh_opus",
    actor: str = "admin",
    note: str = "",
) -> dict:
    """Add a focused critic to a paper. Director must have request_critic_spawn'd
    and master must have approved (or admin direct-call).

    paper:  the paper key the critic attacks (e.g. 'pe')
    focus:  short focus tag (e.g. 'lit', 'method', 'geometry', 'physics').
            'general' is reserved (the default per-paper critic).

    Limits:
      - paper must have an active director
      - focus 'general' is forbidden (already exists as critic::{paper})
      - max 3 critics per paper (1 default + 2 specialized)

    Returns: {ok, paper, focus, new_critic_key, ts}
    """
    focus = (focus or "").strip().lower()
    if not focus or focus == "general":
        raise ValueError("focus must be a non-empty tag != 'general'")
    if not focus.replace("-", "").isalnum() or len(focus) > 20:
        raise ValueError(f"focus must be alphanumeric, ≤ 20 chars: {focus!r}")

    with db.conn() as c:
        d = c.execute(
            "SELECT * FROM directors WHERE paper=? AND role='director'",
            (paper,),
        ).fetchone()
        if d is None:
            raise ValueError(f"no director::{paper} found")
        if d["status"] != "active":
            raise ValueError(
                f"paper={paper} director status={d['status']}; only active "
                f"directors may receive new critics"
            )
        # cap: count existing critics for this paper
        existing_critics = c.execute(
            "SELECT paper FROM directors WHERE role='critic' "
            "AND (paper=? OR paper LIKE ?)",
            (f"{paper}-critic", f"{paper}-critic-%"),
        ).fetchall()
        # v3.6.1 (4 May): cap 3→5 for stronger attack pressure on shipping papers.
        if len(existing_critics) >= 5:
            raise ValueError(
                f"paper={paper} already has {len(existing_critics)} critics "
                f"(cap is 5 = 1 default + 4 specialized)"
            )
        new_key = f"{paper}-critic-{focus}"
        if any(r["paper"] == new_key for r in existing_critics):
            raise ValueError(f"critic {new_key} already exists")

        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        c.execute(
            "INSERT INTO directors (paper, model, role, status, goal, "
            "tick_count, spawn_count, verified_count, cost_usd_24h, "
            "created_at, updated_at) "
            "VALUES (?, ?, 'critic', 'active', ?, 0, 0, 0, 0.0, ?, ?)",
            (new_key, model,
             f"Specialised critic for paper {paper} (focus: {focus}). "
             f"Attack only the verified claims of {paper} from the {focus} "
             f"angle. Constructive review with section-cut authority.",
             ts, ts),
        )
        c.execute(
            "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
            "VALUES ('critic_added', ?, ?, 1, ?)",
            (paper,
             json.dumps({"actor": actor, "focus": focus, "model": model, "note": note}),
             ts),
        )
        c.commit()

    return {
        "ok": True,
        "paper": paper,
        "focus": focus,
        "new_critic_key": new_key,
        "ts": ts,
        "actor": actor,
    }


# v3.2 hybrid gate (4 May, research-backed: AgentVerse + Anthropic orchestrator
# pattern; Beel et al. 2502.14297 shows gate-less spawn in research/peer-review
# niche failed). Director may auto-spawn a critic up to AUTO_APPROVE_CAP; the
# remaining slot to HARD_CAP requires master approval (existing
# request_critic_spawn flow).
DIRECTOR_AUTO_APPROVE_CAP = 3   # v3.6.1: bumped 2→3 to match new soft-cap path
DIRECTOR_HARD_CAP = 5           # v3.6.1: 3→5 (Alperen "b ve c'ye daha çok saldırsınlar")


def director_spawn_critic(
    paper: str,
    focus: str,
    *,
    rationale: str,
    initial_assignment: dict | None = None,
    model: str = "claude_sub:fresh_opus",
    log=print,
) -> dict:
    """Hybrid gate critic-spawn invoked from a director's tick output.

    Returns one of:
      {ok: True, mode: 'auto_approved', new_critic_key, assignment_thread}
      {ok: False, mode: 'queued_for_master', reason}
      {ok: False, mode: 'rejected', reason}

    Gate logic (research-backed):
      existing < AUTO_APPROVE_CAP (=2) → auto-approve via add_critic +
                                          immediate initial assignment
      existing == AUTO_APPROVE_CAP    → enqueue request_critic_spawn mailbox
                                          to master::root (existing flow)
      existing >= HARD_CAP            → reject; cannot exceed
    """
    from . import mailbox  # local import: governance is imported at boot

    focus = (focus or "").strip().lower()
    if not focus or focus == "general":
        return {"ok": False, "mode": "rejected",
                "reason": "focus must be a non-empty tag != 'general'"}

    with db.conn() as c:
        rows = c.execute(
            "SELECT paper FROM directors WHERE role='critic' "
            "AND (paper=? OR paper LIKE ?)",
            (f"{paper}-critic", f"{paper}-critic-%"),
        ).fetchall()
    existing = len(rows)

    if existing >= DIRECTOR_HARD_CAP:
        log(f"[gov:spawn_critic:{paper}] rejected — already at hard cap {existing}")
        return {"ok": False, "mode": "rejected",
                "reason": f"hard cap reached ({existing}/{DIRECTOR_HARD_CAP})"}

    if existing >= DIRECTOR_AUTO_APPROVE_CAP:
        # cap-overflow: master gate via existing request_critic_spawn flow
        body = (
            f"Auto-spawn blocked at cap. Director requests master approval "
            f"to add critic-{focus}::{paper}.\n\n"
            f"why: {rationale[:600]}"
        )
        rid = mailbox.emit(
            f"director::{paper}", "master::root", "request_critic_spawn",
            f"request critic-{focus}::{paper} (cap-overflow)",
            body, priority="high",
        )
        log(f"[gov:spawn_critic:{paper}] queued for master "
            f"(existing={existing}, mailbox={rid})")
        return {"ok": False, "mode": "queued_for_master",
                "reason": f"existing={existing} ≥ auto cap {DIRECTOR_AUTO_APPROVE_CAP}; "
                          f"master::root must approve via critic_approved",
                "mailbox_id": rid}

    # auto-approve path
    try:
        result = add_critic(paper, focus, model=model,
                            actor=f"director::{paper}",
                            note=f"director-auto-spawn (existing={existing}); {rationale[:200]}")
    except ValueError as e:
        log(f"[gov:spawn_critic:{paper}] add_critic raised: {e}")
        return {"ok": False, "mode": "rejected", "reason": str(e)}

    new_key = result["new_critic_key"]   # e.g. 'pe-critic-geometry'
    assignment_thread = None

    # If director provided an initial_assignment, emit it atomically so the
    # new critic has a target to attack on its first tick. Without this the
    # new dot would sit idle until the director's next tick reaches it.
    if initial_assignment and isinstance(initial_assignment, dict):
        target = (initial_assignment.get("target") or "").strip()
        angle = (initial_assignment.get("attack_angle") or "").strip()
        done_when = (initial_assignment.get("done_when") or "").strip()
        if target:
            ts_short = time.strftime("%H%M%S", time.gmtime())
            assignment_thread = f"assign-{paper}-{focus}-{ts_short}"
            asn_body = (
                f"TARGET: {target}\n"
                f"ATTACK ANGLE: {angle or '(focus-default — see your focus mandate)'}\n"
                f"DONE WHEN: {done_when or 'one review packet spawned with concrete fix or clear-out'}\n\n"
                f"Initial assignment from your director on the tick that "
                f"created you. Reuse the thread id when runtime auto-emits "
                f"`assignment_done` after your first tick."
            )
            asn_rid = mailbox.emit(
                f"director::{paper}",
                f"critic-{focus}::{paper}",
                "assignment",
                f"initial: {target[:100]}",
                asn_body,
                thread_id=assignment_thread,
                priority="normal",
            )
            if asn_rid is None:
                log(f"[gov:spawn_critic:{paper}] new critic created but "
                    f"initial assignment was REJECTED (mailbox cap?). "
                    f"Director should retry next tick.")
                assignment_thread = None

    log(f"[gov:spawn_critic:{paper}] auto-approved → {new_key} "
        f"(existing was {existing}, initial_assignment="
        f"{'yes' if assignment_thread else 'no'})")

    # Hot event so dispatcher considers the new critic on next tick.
    try:
        from . import events as _ev
        _ev.emit("critic_attack", paper=paper, hot=True,
                 payload={"new_critic": new_key, "auto_spawned_by": f"director::{paper}",
                          "focus": focus})
    except Exception:
        pass

    return {
        "ok": True,
        "mode": "auto_approved",
        "new_critic_key": new_key,
        "focus": focus,
        "assignment_thread": assignment_thread,
        "existing_before": existing,
    }


def _find_paper_dir(key: str) -> Path | None:
    """Find the .tex source dir for a paper. Convention: papers/{key}/ first;
    falls back to ~/{key}-paper/ for legacy stand-alone paper layouts."""
    candidates = [
        PAPERS_DIR / key,
        Path.home() / f"{key}-paper",
        Path.home() / f"{key.replace('-paper','')}-paper",
    ]
    for c in candidates:
        if c.exists() and c.is_dir():
            return c
    return None
