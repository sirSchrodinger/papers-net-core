"""Blackboard view — read-only shared scratchpad for cross-paper visibility.

Reference: Hayes-Roth 1985 blackboard architecture; modern LLM uyarlamaları
arXiv:2507.01701 (Han & Zhang) + arXiv:2510.01285 (information-discovery).
WARNING: full blackboard (read AND write) is an antipattern in LLM systems —
context pollution + memory hallucination cascade (arXiv:2604.16548). This
module is **READ-ONLY VIEW**: all writes still go through mailbox; the
blackboard is a periodic SQL snapshot that brain prompts inject so peer
activity is visible without synchronous consult.

Usage:
  text = render_blackboard_for(paper="pe", limit_per_paper=4)
  → markdown block ready to paste into director.build_prompt
"""
from __future__ import annotations

from typing import Any

from . import db


def _list_active_papers() -> list[str]:
    with db.conn() as c:
        rows = c.execute(
            "SELECT DISTINCT paper FROM directors "
            "WHERE role='director' AND status='active' "
            "ORDER BY paper"
        ).fetchall()
    return [r["paper"] for r in rows]


def render_blackboard_for(paper: str, limit_per_paper: int = 4,
                          window_hours: int = 24) -> str:
    """Markdown snapshot of OTHER papers' recent activity (verified findings,
    open critic attacks, recent gems). Excludes the caller's own paper."""
    papers = [p for p in _list_active_papers() if p != paper]
    if not papers:
        return ""
    lines = [
        f"## blackboard (peer-paper recent activity, last {window_hours}h)",
        "Read-only snapshot of what OTHER active papers' agents are working on. "
        "Use to spot synthesis opportunities (`cross-paper-synthesis`) or to "
        "avoid duplicating work peers have already verified.\n",
    ]
    for p in papers:
        lines.append(f"### `{p}`")
        with db.conn() as c:
            # latest verified packets
            verified = c.execute(
                "SELECT title, updated_at FROM packets "
                "WHERE paper=? AND status='verified' AND archived_at IS NULL "
                "AND julianday(updated_at) >= julianday(datetime('now', ?)) "
                "ORDER BY updated_at DESC LIMIT ?",
                (p, f"-{window_hours} hours", limit_per_paper),
            ).fetchall()
            # open conflicts (not yet resolved)
            conflicts = c.execute(
                "SELECT title, updated_at FROM packets "
                "WHERE paper=? AND status='conflict' AND archived_at IS NULL "
                "ORDER BY updated_at DESC LIMIT ?",
                (p, max(2, limit_per_paper // 2)),
            ).fetchall()
            # newly-pinned gems
            gems = c.execute(
                "SELECT title, gem_tier FROM packets "
                "WHERE paper=? AND is_gem=1 AND archived_at IS NULL "
                "AND julianday(gem_pinned_at) >= julianday(datetime('now', ?)) "
                "ORDER BY gem_pinned_at DESC LIMIT ?",
                (p, f"-{window_hours} hours", max(2, limit_per_paper // 2)),
            ).fetchall()

        any_content = False
        if verified:
            for r in verified:
                lines.append(f"- ✓ verified: {(r['title'] or '')[:120]}")
                any_content = True
        if conflicts:
            for r in conflicts:
                lines.append(f"- ✗ open conflict: {(r['title'] or '')[:120]}")
                any_content = True
        if gems:
            tier_glyph = {1:'•', 2:'◆', 3:'★', 4:'✦'}
            for r in gems:
                g = tier_glyph.get(r['gem_tier'], '•')
                lines.append(f"- {g} new gem: {(r['title'] or '')[:120]}")
                any_content = True
        if not any_content:
            lines.append("- _(quiet)_")
        lines.append("")

    lines.append(
        "**Use this view to:** (a) propose `cross-paper-synthesis` when "
        "a peer's verified theorem fits your paper; (b) avoid spawning a "
        "fill-gap on a topic a peer is already actively working on; "
        "(c) emit `consult` or `joint_spawn_proposal` when you spot a "
        "concrete connection. Do NOT re-derive what a peer already verified."
    )
    return "\n".join(lines) + "\n"
