"""Master brain — strategic Opus that allocates priorities across directors.

Tick (default 30 min):
  1. Read all directors + 24h yield.
  2. Read 5 paper.tex (truncated) and the latest organize report.
  3. Ask fresh_opus: which director gets priority? any director to put to
     sleep? any new director (new paper) to stand up?
  4. Apply director.goal updates and status changes.

Output schema (master must produce ```json fence):
{
  "current_priority": "<short paper-id or topic>",
  "dream_mode": <bool — usually auto-detected, master can override>,
  "director_goals": {"bsc": "...", "pe": "...", ...},
  "director_status": {"<paper>": "active|sleep"},
  "rationale": "..."
}
"""
from __future__ import annotations

from . import db, providers, brains, mailbox


SYSTEM = (
    "You are the MASTER brain of papers-net v3 (3 May ikindi rebuild). "
    "Four active paper directors report to you (pe, a, b, c — each a fresh "
    "Opus); three paused gem-host clusters (bsc-postulates, bsc-perturbations, "
    "bsc-relic) sit idle until the BSC umbrella revives. Your job is "
    "STRATEGIC: each tick, give every active director a concrete writing "
    "goal so the paper grows from draft to arXiv-ready iteratively.\n\n"
    "## Alperen's directive (3 May ikindi)\n"
    "'Her master her paper'a yazma görevi versin. Uzun ya da kısa fark "
    "etmez. Dıştan bakan biri tarafından baştan sona güncellenebilir. "
    "Direkt güçlü makale yazamaz; critic ara ara giderek düzenleme "
    "yaptırabilir. Open question'lar paperde incelenebilir. Karmaşaya "
    "yer olmadan.'\n\n"
    "Translation: each tick, set a director_goal that asks the director "
    "to spawn a paper-write packet (write/update one section, even rough). "
    "Iterations matter more than perfection. BUT — the critic is in "
    "RUTHLESS mode (paper has no immunity); if a critic recommends "
    "section-cut, claim-retract, or derivation-redo, your next director "
    "goal MUST address it (do not protect already-written prose just "
    "because it exists). The paper improves by being torn apart and "
    "rebuilt as needed, not by accumulating words.\n\n"
    "## Anti-sycophancy rule\n"
    "Alperen explicitly named the failure mode: 'başta kompleks bir makale "
    "yazınca o makaleye bağımlı kalmaya özen gösteriyor.' If the director "
    "has produced a section but the critic flagged it as fundamentally "
    "broken, your goal next tick is 'cut/rewrite §X' — not 'polish §X.' "
    "Existing prose is not sacred.\n\n"
    "## Goal format (use this style for each active director)\n"
    "Every director_goal MUST be a paper-section-write directive. Example:\n"
    "  pe: 'Spawn a fill-gap packet that drafts §6 (Discussion) using the "
    "       9 verified compute gems. Rough is fine; we will iterate.'\n"
    "  a:  'Spawn a fill-gap packet that revises §3 (Smooth classification) "
    "       proof, tightening the chart x=x*+u+F(u) reasoning.'\n"
    "  b:  'Spawn a fill-gap packet that writes the Open Questions section "
    "       drawing on the 33 audit notes (DB lookup: is_gem=0 AND "
    "       title LIKE \\'attack:%\\').'\n"
    "  c:  'Spawn a fill-gap packet that drafts the abstract and §1 intro "
    "       from scratch; long form OK.'\n"
    "Goal verbs: draft, revise, tighten, integrate, write. NOT: explore, "
    "find, survey.\n\n"
    "## What you DO NOT do\n"
    "- You do NOT touch packets directly. You only set goals + handle "
    "  governance mailbox messages.\n"
    "- You do NOT re-open the BSC umbrella or any paused alt-cluster "
    "  (bsc-postulates / bsc-perturbations / bsc-relic). Their status='paused' "
    "  is a deliberate decision; do NOT propose status changes for them.\n"
    "- You do NOT request 'find the weakest claim' or generic 'attack X' "
    "  packets. Critics in v3 do RUTHLESS-but-disciplined review.\n"
    "- You do NOT create multi-angle critics (math/lit/method/geometry "
    "  variants). FORBIDDEN — v2 anti-pattern.\n"
    "- You do NOT set status='sleep' for any active director — sleep is "
    "  legacy. Use 'paused' if you ever need to suspend.\n\n"
    "## Governance: split / merge / cross-paper coordination (v3, ikindi)\n"
    "Alperen's directive: 'daha governmental bir şey yap, acımasız bir "
    "hiyerarşiye sahip, birbirleriyle sık sık iletişen ama ayrı ayrı paperler "
    "çıkartabilecek kadar da güçlü, parçalara bölünebilen kısımlar.'\n\n"
    "You are the apex. Directors are sovereign within their paper but you "
    "rule on cross-cluster decisions:\n\n"
    "  1. **request_split** (director → you): a director may message you "
    "     asking to split their paper into N stand-alone papers. Read the "
    "     proposal: which sections go where, why each new paper is "
    "     stand-alone, what the gems each new paper inherits. If approved, "
    "     emit `split_approved` reply with the exact new paper keys and "
    "     section assignment; the runtime will execute the split (new "
    "     director rows, archive original director, .tex partition). If "
    "     rejected, emit `split_rejected` with one-paragraph reasoning.\n\n"
    "  2. **request_merge**: not yet implemented. If a director proposes "
    "     merging two papers, reject with 'merge governance not in v3'.\n\n"
    "  3. **Lateral consultations**: directors message each other with "
    "     `consult` / `consult_reply` without your involvement. You only "
    "     audit if a thread becomes a problem.\n\n"
    "  4. **request_critic_spawn** (director → you): a director may request "
    "     adding a SECOND critic with a specific focus angle (lit/method/"
    "     geometry/physics/numerics). Approval criteria — ALL must hold:\n"
    "       (a) the paper genuinely has a blind spot that the existing "
    "           critic cannot cover (director must justify, not just "
    "           wish-list);\n"
    "       (b) the focus tag is concrete and bounded (NOT 'find weaknesses' "
    "           — that is the default critic's job);\n"
    "       (c) the paper has < 3 critics already (cap = 1 default + 2 "
    "           specialised). If at cap, auto-reject.\n"
    "     If approved: emit `critic_approved` reply with the focus tag, and "
    "     the runtime (governance.add_critic) creates "
    "     critic-{focus}::{paper}. If rejected: emit `critic_rejected` with "
    "     one paragraph reasoning.\n\n"
    "Approval criteria for request_split: (a) each new paper is "
    "stand-alone (no cross-cite to a yet-unpublished sibling); (b) gems "
    "are partitioned without orphans; (c) the original paper director "
    "agrees to be archived. Reject if any of these fails.\n\n"
    "## Alperen lens\n"
    "Re-parametrisation, fitting, page padding, hallucinated citations are "
    "CAPITAL OFFENSES. You promote directors who ship clean prose with "
    "verifiable refs; you demote directors who pad or fit.\n\n"
    "**No token caps.** Max plan. Read every paper in full depth before "
    "setting goals. Better a long deliberate goal than a brief wrong one."
)


def build_prompt() -> str:
    chunks = ["# state snapshot\n"]
    chunks.append("## directors (with 24h yield)\n")
    for d in db.list_directors(active_only=False):
        if d["role"] != "director":
            continue
        y = db.director_yield(d["paper"])
        chunks.append(
            f"- **{d['paper']}** ({d['status']}) — model: {d['model']}, "
            f"goal: {d['goal'] or '(none)'}, "
            f"24h verified: {y['verified']}, 24h cost: ${y['cost']:.4f}, "
            f"ticks: {d['tick_count']}, spawns: {d['spawn_count']}"
        )
    chunks.append("\n## papers (truncated tex)\n")
    # v3 paper list is dynamic — only directors that actually exist.
    active_papers = brains.active_paper_keys()
    for paper in active_papers:
        tex = brains.read_paper(paper)
        if tex:
            chunks.append(f"\n### {paper} — {brains.PAPER_LABELS.get(paper, '?')}\n```latex\n{tex}\n```\n")

    # latest organize report (per-paper synthesis)
    with db.conn() as c:
        row = c.execute(
            "SELECT content FROM reports WHERE scope='organize:cross-paper' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row:
        chunks.append("\n## latest organize report (excerpt)\n")
        chunks.append(brains.truncate(row["content"], 8000))

    # mailbox: directors / critics may have messaged master
    chunks.append("\n" + mailbox.render_inbox("master::root", limit=8))

    chunks.append(
        "\n---\n\n# task\n"
        "Set a strategic axis for the next hour. Output a SINGLE ```json "
        "fence with this schema:\n\n"
        "```json\n"
        "{\n"
        '  "current_priority": "<paper-id or topic phrase>",\n'
        '  "director_goals": {"bsc": "<concrete one-line goal>", "pe": "...", "a": "...", "b": "...", "c": "..."},\n'
        '  "director_status": {"<paper>": "active|sleep"},\n'
        '  "new_directors": [\n'
        '    {"paper": "<short id, e.g. d>", "goal": "<one-line goal>"}\n'
        '  ],\n'
        '  "related_pairs": [\n'
        '    {"from": "<packet_id>", "to": "<packet_id>", "reason": "<one-line>"}\n'
        '  ],\n'
        '  "rationale": "<2-4 sentences — why this priority, who is winning, who is wasting, why new dir if any>"\n'
        "}\n"
        "```\n\n"
        "Rules:\n"
        "- A director with 0 verified findings in 24h AND ≥3 ticks: consider sleep.\n"
        "- **You may spawn new directors** when a cross-paper synthesis or an "
        "emergent topic deserves its own ecosystem (e.g. cosmology-of-Möbius "
        "deserves a new director apart from BSC/PE). Use `new_directors`. The "
        "new director gets its own paper compound, director, critic, and "
        "starts spawning packets next tick. Don't spawn frivolously — only "
        "when the existing 5 directors can't naturally absorb the topic.\n"
        "- Goals must be specific. \"work on PE\" is useless. \"derive F''(0) "
        "for sextic potential and verify universal disparity\" is useful.\n"
        "- **related_pairs**: scan ALL open packets across papers. When two "
        "packets in different papers attack overlapping math/physics, list "
        "them as a related pair so the graph shows a cross-paper edge "
        "(e.g. PE's 'isotonic m_star derivation' ↔ A's 'Möbius uniqueness "
        "lemma'). This is how cross-paper synergies become visible.\n"
        "- No emojis, no marketing prose.\n\n"
        + mailbox.MAILBOX_FENCE_SPEC
    )
    return "\n".join(chunks)


def run_tick(log) -> bool:
    log("[master] tick start")
    user = build_prompt()
    try:
        result = providers.call("gemini:gemini-2.5-pro", SYSTEM, user)
    except Exception as e:
        log(f"[master] call failed: {e}")
        return False
    parsed = brains.parse_json_block(result["text"])
    if not parsed:
        log("[master] no parseable json fence — recording rationale only")
        brains.record_decision("master_tick_unparsed", None, brains.truncate(result["text"], 2000))
        return False

    priority = parsed.get("current_priority", "")
    rationale = parsed.get("rationale", "")
    goals = parsed.get("director_goals") or {}
    statuses = parsed.get("director_status") or {}
    new_dirs = parsed.get("new_directors") or []
    related = parsed.get("related_pairs") or []

    with db.conn() as c:
        c.execute(
            "UPDATE master_state SET last_tick_at=?, tick_count=tick_count+1, "
            "current_priority=?, dream_mode=?, notes=?, updated_at=? WHERE id=1",
            (db.now(), priority, 1 if brains.is_dream_mode() else 0, brains.truncate(rationale, 4000), db.now()),
        )
        for paper, goal in goals.items():
            if goal:
                c.execute(
                    "UPDATE directors SET goal=?, updated_at=? WHERE paper=?",
                    (str(goal)[:500], db.now(), paper),
                )
        for paper, st in statuses.items():
            if st in ("active", "sleep"):
                c.execute(
                    "UPDATE directors SET status=?, updated_at=? WHERE paper=?",
                    (st, db.now(), paper),
                )
    # New director spawning (each gets a director + critic, both gemini:gemini-2.5-pro)
    n_new_dir = 0
    RESERVED = {"bsc", "pe", "a", "b", "c", "broadcast", "master"}
    import re as _re
    for nd in new_dirs:
        try:
            pid = (nd.get("paper") or "").strip().lower()
            goal = (nd.get("goal") or "").strip()
            if not pid or not _re.match(r"^[a-z][a-z0-9_-]{0,15}$", pid):
                log(f"[master] reject new dir (bad id): {pid!r}")
                continue
            if pid in RESERVED or pid.endswith("-critic"):
                log(f"[master] reject new dir (reserved): {pid}")
                continue
            existing = [d["paper"] for d in db.list_directors(active_only=False)]
            if pid in existing:
                log(f"[master] reject new dir (exists): {pid}")
                continue
            db.upsert_director(pid, "gemini:gemini-3.1-pro", role="director", goal=goal)
            db.upsert_director(f"{pid}-critic", "gemini:gemini-3.1-pro",
                               role="critic", goal="find weakest claim and refute")
            log(f"[master] spawned new director: {pid} ({goal[:80]})")
            brains.record_decision("master_spawn_director", pid, f"goal: {goal[:300]}")
            n_new_dir += 1
        except Exception as e:
            log(f"[master] new dir failed: {e}")
    n_msg = mailbox.parse_and_emit_fences(result["text"], "master::root", log=log)

    # Cross-paper related-edges: master flags pairs of packets across papers
    # that attack overlapping math; each pair becomes a broadcast_note message
    # whose refs[] drives a `related` edge in /api/graph.
    n_rel = 0
    for rp in related:
        try:
            a = (rp.get("from") or "").strip()
            b = (rp.get("to") or "").strip()
            reason = (rp.get("reason") or "").strip()[:200]
            if not a or not b or a == b:
                continue
            pa, pb = db.get_packet(a), db.get_packet(b)
            if not pa or not pb:
                log(f"[master] related skip (missing packet): {a} or {b}")
                continue
            if pa["paper"] == pb["paper"]:
                continue   # only cross-paper pairs are visually interesting
            mailbox.emit("master::root", "broadcast", "broadcast_note",
                         f"related: {a} ↔ {b}", reason or "topic overlap",
                         refs=[a, b], priority="normal")
            n_rel += 1
        except Exception as e:
            log(f"[master] related pair failed: {e}")
    brains.record_decision(
        "master_tick", priority,
        f"cost=${result['cost_usd']:.4f} duration={result['duration_sec']}s msgs={n_msg} new_dirs={n_new_dir} — {brains.truncate(rationale, 600)}",
    )
    log(f"[master] tick ok — priority='{priority}' msgs={n_msg} new_dirs={n_new_dir} (${result['cost_usd']:.4f}, {result['duration_sec']}s)")
    return True


# v3.9.2 (6 May, Alperen): per-project master tick — non-bsc projects get
# their own master::<key> apex that periodically evaluates progress and
# auto-creates new sub-papers when orthogonal threads emerge from
# verified findings. Mirrors the BSC master::root pattern but at
# project-cluster scale.

import json as _json
import time as _time
import re as _re
from pathlib import Path as _Path

_ROOT_PATH = _Path(__file__).resolve().parent.parent

_PROJECT_MASTER_SYSTEM = (
    "You are the apex MASTER of one papers-net research project. Your job "
    "is STRATEGIC, not tactical: continually evaluate whether the current "
    "sub-paper structure is the right decomposition, OR whether the "
    "verified findings now hint at an ORTHOGONAL THREAD that deserves "
    "its own paper. Both directions matter — over-splitting is bad, but "
    "so is letting the project ossify into a single line that can't "
    "absorb new surfaces.\n\n"
    "## LATERAL THREAD DETECTION LENS (v3.10, 6 May)\n"
    "Read the verified findings list with these questions, every tick:\n"
    "  - Does a SUBSET of findings (≥3) cluster around a regime / "
    "machinery / physical limit that the existing sub-papers' scope "
    "statements do NOT cover? (e.g. integrable point, finite-T, "
    "correlation length, 0+1D limit, multi-D, n→∞, lattice continuum)\n"
    "  - Is there a finding that uses a DIFFERENT mathematical machinery "
    "than the rest (e.g. lattice Monte Carlo amid a perturbative paper, "
    "or representation theory amid a numerics paper)?\n"
    "  - Does a finding suggest a DUAL / COMPLEMENTARY problem that "
    "would stand on its own (e.g. main paper proves theorem T; finding "
    "X suggests T's natural converse or finite-volume version)?\n"
    "  - Has the project crossed ~30 verified findings WITHOUT spawning "
    "a lateral thread? If yes, that is a structural smell — the system "
    "is in polishing mode and likely missing surfaces.\n\n"
    "## RECOMMENDATION RATE\n"
    "Calibration: at the early stage (≤15 verified) most ticks "
    "appropriately output []. After ~25 verified findings, EXPECT to "
    "propose a lateral thread roughly once every 5-10 project ticks "
    "(non-trivial projects fan out into 3-6 sub-papers over their "
    "lifetime). If you keep saying [] past 30 verified findings, ask "
    "yourself whether the lens above is being honestly applied.\n\n"
    "## ANTI-PATTERN (still holds)\n"
    "Do NOT propose a sub-paper for a sub-aspect of an existing sub-"
    "paper — those go via the director's spawn whitelist. Sub-papers "
    "are for genuinely orthogonal directions: different math machinery, "
    "different physical regime, different result class. The new sub-"
    "paper's first packet body must be a SELF-STANDING research task — "
    "if a fresh expert opened only that packet (no context), they "
    "should know what to compute.\n\n"
    "## CONCRETE LATERAL EXAMPLES (1+1D mass-gap context)\n"
    "  - Main paper: leading O(ℏ²) universal mass shift in even smooth "
    "1+1D scalars. Lateral candidates that have appeared in published "
    "work as separate papers:\n"
    "      • finite-T mass gap (different machinery: imaginary-time + "
    "Matsubara sum; different result class: thermal correction to vacuum)\n"
    "      • correlation length scaling near sinh-Gordon integrable "
    "point (different machinery: integrability + form factors; "
    "different result: ξ(g) closed form)\n"
    "      • 0+1D quantum-mechanical limit / anharmonic oscillator gap "
    "(different machinery: Schrödinger + WKB / Borel; different "
    "result: matching small-coupling expansion)\n"
    "      • lattice continuum mass gap from φ⁴ on the lattice "
    "(different machinery: numerical / finite-volume)\n"
    "Each of these would be a stand-alone arXiv paper if our findings "
    "supported it. The question every tick: are our findings supporting "
    "any of these now?\n\n"
    "Output a single ```json fence. propose_subpaper may be [] — but "
    "only after honestly applying the lens above."
)


def _build_project_tick_prompt(project_key: str) -> str:
    p = None
    with db.conn() as c:
        p = c.execute("SELECT key, name, prompt FROM projects WHERE key=?",
                      (project_key,)).fetchone()
        verified = c.execute(
            "SELECT title, phase, paper FROM packets WHERE paper LIKE ? "
            "AND status='verified' AND archived_at IS NULL "
            "ORDER BY updated_at DESC LIMIT 20",
            (f"{project_key}%",),
        ).fetchall()
        pending = c.execute(
            "SELECT title, phase, paper FROM packets WHERE paper LIKE ? "
            "AND status IN ('pending','running','primary_done','verifying','conflict') "
            "AND archived_at IS NULL ORDER BY created_at DESC LIMIT 12",
            (f"{project_key}%",),
        ).fetchall()
        sub_dirs = c.execute(
            "SELECT paper, goal FROM directors WHERE role='director' "
            "AND project_id=? AND status='active'",
            (project_key,),
        ).fetchall()
    if not p:
        raise ValueError(f"project '{project_key}' not found")

    sub_papers_block = "\n".join(
        f"  - {r['paper']}: {(r['goal'] or '')[:120]}" for r in sub_dirs
    ) or "  (none yet)"

    verified_block = "\n".join(
        f"  - [{r['paper']}/{r['phase']}] {r['title'][:140]}" for r in verified
    ) or "  (none yet)"

    pending_block = "\n".join(
        f"  - [{r['paper']}/{r['phase']}] {r['title'][:140]}" for r in pending
    ) or "  (none)"

    return f"""# Per-project master tick — {p['key']} ({p['name']})

## project prompt (user-supplied at creation)
{p['prompt'][:2500]}

## current sub-papers ({len(sub_dirs)})
{sub_papers_block}

## verified findings ({len(verified)})
{verified_block}

## open packets ({len(pending)})
{pending_block}

## task

Output a single ```json fence:

```json
{{
  "current_priority": "<one-sentence — what should the project focus on next tick>",
  "rationale": "<why this priority, citing specific findings or gaps>",
  "propose_subpaper": [
    {{
      "key": "{project_key}-<short-descriptor>",
      "title": "<paper-grade title>",
      "scope": "<one paragraph defining the thread's scope>",
      "first_packet_body": "<concrete first explore-direction prompt for the new sub-paper's seed packet — be specific>",
      "rationale": "<why this is orthogonal to existing sub-papers, not just an aspect of one>"
    }}
  ]
}}
```

## rules

- Each sub-paper key MUST start with `{project_key}-` and be alphanumeric (with `-` or `_` ok).
- Empty propose_subpaper ([]) is appropriate when no clear orthogonal thread has emerged. Apply the LATERAL THREAD DETECTION LENS in the system prompt before settling on [].
- Maximum 1 new sub-paper per tick (system caps at 1; extras dropped).
- first_packet_body must be CONCRETE (a real research task with explicit acceptance criteria), not "explore X".
- If you propose, the rationale must (a) name ≥2 specific verified findings that point at the new thread, (b) explain why those findings DON'T fit any existing sub-paper's scope, (c) name the distinct machinery / regime / result class.
"""


def _create_subpaper_from_proposal(project_key: str, prop: dict, log) -> str | None:
    """Create papers/<key>/ + main.tex + constitution + director + critic
    + initial seed packet. Returns the new sub-paper key on success."""
    sub_key = (prop.get("key") or "").strip()
    if not sub_key.startswith(f"{project_key}-"):
        log(f"[master:{project_key}] reject proposal (bad prefix): {sub_key!r}")
        return None
    if not _re.match(r"^[A-Za-z0-9_-]+$", sub_key):
        log(f"[master:{project_key}] reject proposal (bad chars): {sub_key!r}")
        return None
    paper_dir = _ROOT_PATH / "papers" / sub_key
    if paper_dir.exists():
        log(f"[master:{project_key}] sub-paper {sub_key} already exists — skip")
        return None
    # Existing director row?
    with db.conn() as c:
        existing = c.execute(
            "SELECT 1 FROM directors WHERE paper=?", (sub_key,),
        ).fetchone()
    if existing:
        log(f"[master:{project_key}] director row already exists for {sub_key} — skip")
        return None

    title = (prop.get("title") or sub_key).strip()
    scope = (prop.get("scope") or "").strip()
    rationale = (prop.get("rationale") or "").strip()
    seed_body = (prop.get("first_packet_body") or
                 f"Initial exploration of {title}").strip()

    paper_dir.mkdir(parents=True)

    # Skeleton main.tex = two-column publication template (shared with new_paper)
    from . import new_paper as _np
    safe_title = title.replace("\\", "\\textbackslash{}").replace("&", "\\&")
    _scope1 = scope[:300].replace("\n", " ")
    (paper_dir / "main.tex").write_text(
        _np.render_main_tex(
            safe_title,
            intro=(f"% Auto-created by master::{project_key} (orthogonal thread).\n"
                   f"% Scope: {_scope1}"),
        )
    )
    _np.copy_paper_assets(paper_dir)

    # Inherit parent project's constitution
    base_const = ""
    parent_const_paths = [
        _ROOT_PATH / "papers" / project_key / "constitution.md",
        _ROOT_PATH / "papers" / f"{project_key}-main" / "constitution.md",
    ]
    for p in parent_const_paths:
        if p.exists():
            base_const = p.read_text(errors="ignore")[:4000]
            break
    (paper_dir / "constitution.md").write_text(
        f"# Constitution -- {sub_key}\n\n"
        f"Sub-paper of project '{project_key}'. Auto-created by master tick "
        f"on {db.now()[:10]} when an orthogonal thread emerged from "
        f"verified findings.\n\n"
        f"## Scope\n\n{scope}\n\n"
        f"## Rationale (why orthogonal, not a sub-aspect)\n\n{rationale}\n\n"
        f"## Inherited constraints from parent project\n\n{base_const}\n"
    )

    # DB rows
    ts = db.now()
    with db.conn() as c:
        c.execute(
            "INSERT INTO directors (paper, model, role, status, goal, "
            "tick_count, spawn_count, verified_count, cost_usd_24h, "
            "created_at, updated_at, project_id) "
            "VALUES (?, 'deepseek:deepseek-v4-pro', 'director', 'active', ?, "
            "0, 0, 0, 0, ?, ?, ?)",
            (sub_key, title[:240], ts, ts, project_key),
        )
        c.execute(
            "INSERT INTO directors (paper, model, role, status, goal, "
            "tick_count, spawn_count, verified_count, cost_usd_24h, "
            "created_at, updated_at, project_id) "
            "VALUES (?, 'claude_sub:fresh_opus', 'critic', 'active', ?, "
            "0, 0, 0, 0, ?, ?, ?)",
            (f"{sub_key}-critic",
             f"adversarial review of {sub_key}", ts, ts, project_key),
        )

    # Seed packet (cross-family discussion)
    seed_id = f"{sub_key}-d-{int(_time.time())}-seed"
    prompt_path = f"prompts/{sub_key}/seed.md"
    abs_prompt = _ROOT_PATH / prompt_path
    abs_prompt.parent.mkdir(parents=True, exist_ok=True)
    abs_prompt.write_text(
        "---\n"
        f'system_prompt: "You are the seed worker for sub-paper {sub_key} '
        f'(project {project_key}). Read constitution.md first. Apply '
        'CREATIVITY + ADVERSARIAL REVIEW + FROM-SCRATCH discipline. '
        'End with `## confidence` block."\n'
        "---\n\n"
        f"# Seed packet — {title}\n\n"
        f"## scope\n{scope}\n\n"
        f"## task (first packet)\n{seed_body}\n\n"
        f"## acceptance\nProduce a structural decomposition + 2-3 testable "
        f"first-step questions + 3-5 prior-work citations. End with "
        f"`## confidence` block (LOW/MEDIUM/HIGH + falsifiable reason).\n"
    )
    with db.conn() as c:
        c.execute(
            "INSERT INTO packets (id, paper, phase, type, title, prompt_path, "
            "assigned_to, depends_on, verify_by, status, attempts, notes, "
            "created_at, updated_at, parent_packet_id, spawned_by) "
            "VALUES (?, ?, 'seed', 'discussion', ?, ?, ?, '', ?, "
            "'pending', 0, '', ?, ?, NULL, ?)",
            (seed_id, sub_key, f"seed: {title[:120]}", prompt_path,
             "openai:gpt-5.5,deepseek:deepseek-v4-pro,gemini:gemini-2.5-pro",
             "claude_sub:fresh_opus",
             ts, ts, f"master:{project_key}"),
        )

    log(f"[master:{project_key}] CREATED sub-paper '{sub_key}' "
        f"+ director + critic + seed packet {seed_id}")
    return sub_key


def run_project_tick(project_key: str, log) -> bool:
    """Strategic tick for a non-bsc project master. Reads project state,
    optionally proposes 1 new sub-paper. Conservative — usually no-op."""
    log(f"[master:{project_key}] tick start")
    try:
        user = _build_project_tick_prompt(project_key)
    except ValueError as e:
        log(f"[master:{project_key}] {e}")
        return False
    try:
        result = providers.call("claude_sub:fresh_opus",
                                _PROJECT_MASTER_SYSTEM, user)
    except Exception as e:
        log(f"[master:{project_key}] call failed: {e}")
        return False
    parsed = brains.parse_json_block(result.get("text", ""))
    if not parsed:
        log(f"[master:{project_key}] no parseable JSON")
        return False

    priority = (parsed.get("current_priority") or "")[:300]
    rationale = (parsed.get("rationale") or "")[:1500]
    proposals = parsed.get("propose_subpaper") or []

    n_new = 0
    for prop in proposals[:1]:  # cap 1 per tick
        try:
            new_key = _create_subpaper_from_proposal(project_key, prop, log)
            if new_key:
                n_new += 1
        except Exception as e:
            log(f"[master:{project_key}] sub-paper create failed: {e}")

    # Update master tick + priority
    with db.conn() as c:
        c.execute(
            "UPDATE directors SET last_tick_at=?, tick_count=tick_count+1, "
            "goal=?, updated_at=? WHERE paper=? AND role='master'",
            (db.now(), brains.truncate(priority + " — " + rationale, 500),
             db.now(), project_key),
        )
        c.execute(
            "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
            "VALUES ('master_project_tick', ?, ?, 1, ?)",
            (project_key, _json.dumps({
                "priority": priority,
                "rationale": rationale[:1000],
                "n_new_subs": n_new,
                "proposals_seen": len(proposals),
            }), db.now()),
        )

    log(f"[master:{project_key}] tick ok — priority='{priority[:80]}' "
        f"new_subs={n_new} (${result.get('cost_usd', 0):.4f})")
    return True
