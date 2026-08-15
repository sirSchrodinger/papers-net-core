"""Strategist — narrow, expensive, rare. Replaces the monolithic master.

The OLD master did:
  1. Read everything (5 papers + findings + open packets + organize)
  2. Decide priority phrase
  3. Spawn N packets
  4. Kill stale packets
  5. Set director goals
  6. Set director statuses
  7. Identify cross-paper related pairs
  8. Update notes
  ALL in one Opus call. Single bottleneck.

The NEW strategist does ONE thing:
  Output a POLICY (weights + paper_focus + director_modes + min_persist_minutes).
  That policy is applied by the dispatcher (cheap, frequent) and consumed by
  scoring (lib.policy.score_packet). Everything else is downstream.

Spawning, killing, goal-setting, related-pair detection — all moved into
the per-director handler tick (which the dispatcher fires on events).

Cost: smaller prompt + Anthropic prompt-caching of static prefix → ~10× cheaper.
Frequency: hourly OR on `strategy_needed` hot event (whichever comes first).
"""
from __future__ import annotations

import json
from . import db, providers, brains, policy, events as ev, mailbox, usage


SYSTEM = (
    "You are the STRATEGIST of a federal multi-paper research system. You "
    "do NOT spawn packets, kill packets, write per-packet goals, or detect "
    "cross-paper related pairs. Those happen downstream automatically based "
    "on the POLICY you publish.\n\n"
    "Your one job: publish a POLICY for the next hour. The policy has four "
    "fields:\n"
    "  - weights         : score-formula weight overrides (numeric, optional)\n"
    "  - paper_focus     : per-paper multiplier (0.0 = sleep, 1.0 = neutral, "
    "                      2.0 = hot focus). Promote what's promising; "
    "                      backgrounded what's stuck without yield.\n"
    "  - director_modes  : per-director status hints (active | sleep | "
    "                      scavenger). 'sleep' = stop ticking that director "
    "                      until next strategist run.\n"
    "  - min_persist_minutes : how long this policy must hold (anti-thrashing). "
    "                          Default 60. Use lower (30) only on emergency.\n\n"
    "Alperen lens: re-parametrisation, fitting, page padding are CAPITAL "
    "OFFENSES. Promote directors that derive postulate-clean results, "
    "demote those that add free parameters or stall.\n\n"
    "**Quality preserved.** You are Opus. The user is on max plan and asked "
    "for full reasoning depth. Read every paper finding word-by-word. Read "
    "the inbox carefully. Better an over-deliberated correct policy than a "
    "hasty wrong one. Hierarchical: BSC umbrella; PE/A/B/C are sub-papers."
)


def build_prompt() -> str:
    chunks = ["# state snapshot\n"]
    chunks.append("\n" + usage.render_for_prompt() + "\n")
    chunks.append("(if any provider is in warn/throttle/halt, downstream "
                  "directors are auto-re-routed; you can also lower paper_focus "
                  "for papers heavily routed through a choked provider.)\n")
    chunks.append("\n## directors (24h yield)\n")
    for d in db.list_directors(active_only=False):
        if d["role"] != "director":
            continue
        y = db.director_yield(d["paper"])
        chunks.append(
            f"- **{d['paper']}** ({d['status']}) — model: {d['model']}, "
            f"24h verified: {y['verified']}, 24h cost: ${y['cost']:.4f}, "
            f"ticks: {d['tick_count']}, spawns: {d['spawn_count']}"
        )

    chunks.append("\n## current policy (yours to revise)\n")
    pol = policy.current()
    chunks.append("```json")
    chunks.append(json.dumps({
        "weights": pol["weights"],
        "paper_focus": pol["paper_focus"],
        "director_modes": pol["director_modes"],
        "rationale": pol.get("rationale", "")[:300],
    }, indent=2))
    chunks.append("```")

    chunks.append("\n## papers (truncated tex)\n")
    # v3 (3 May ikindi): paper list is dynamic — only directors that
    # actually exist in the DB. BSC umbrella is paused; if it returns,
    # add a director row.
    active_papers = brains.active_paper_keys()
    for paper in active_papers:
        tex = brains.read_paper(paper)
        if tex:
            chunks.append(f"\n### {paper} — {brains.PAPER_LABELS.get(paper, '?')}\n```latex\n{tex}\n```\n")

    # Recent strategist signals
    chunks.append("\n## events worth reviewing (last 30 min, hot first)\n")
    with db.conn() as c:
        rows = c.execute(
            "SELECT kind, paper, packet_id, payload, ts FROM events "
            "WHERE julianday('now') - julianday(ts) <= 30.0/1440.0 "
            "AND kind IN ('packet_conflict','critic_attack','provider_circuit_open',"
            "'topic_budget_exhausted','strategy_needed','info_gain_collapse') "
            "ORDER BY hot DESC, ts DESC LIMIT 30"
        ).fetchall()
    if not rows:
        chunks.append("(none)")
    for r in rows:
        try:
            pl = json.loads(r["payload"]) if r["payload"] else {}
        except Exception:
            pl = {}
        chunks.append(f"- {r['ts'][11:19]} {r['kind']:24} {r['paper'] or '-':4} "
                      f"{r['packet_id'] or '-':40} {json.dumps(pl)[:80]}")

    # latest organize report (if any) — strategist still benefits from per-paper synthesis
    with db.conn() as c:
        row = c.execute(
            "SELECT content FROM reports WHERE scope='organize:cross-paper' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row:
        chunks.append("\n## latest organize report (excerpt)\n")
        chunks.append(brains.truncate(row["content"], 6000))

    # mailbox: directors / critics may have escalated
    chunks.append("\n" + mailbox.render_inbox("master::root", limit=8))

    chunks.append(
        "\n---\n\n# task — output ONE policy\n"
        "Output a SINGLE ```json fence:\n\n"
        "```json\n"
        "{\n"
        '  "weights": {\n'
        '    "master_focus": 3.0,\n'
        '    "critic_attack": 4.0,\n'
        '    "blocks_others": 2.0,\n'
        '    "age_per_hour": 0.5,\n'
        '    "info_gain": 1.5,\n'
        '    "cost_per_dollar": -0.5,\n'
        '    "reputation_decay": -2.0,\n'
        '    "in_dream_mode": 0.5\n'
        "  },\n"
        '  "paper_focus": {"bsc": 1.0, "pe": 1.0, "a": 1.0, "b": 1.0, "c": 1.0},\n'
        '  "director_modes": {"<paper>": "active|sleep|scavenger"},\n'
        '  "new_critics": [\n'
        '    {"paper": "<paper-id>", "focus": "math|lit|method|geometry|...", "reason": "<one-line>"}\n'
        '  ],\n'
        '  "min_persist_minutes": 60,\n'
        '  "rationale": "<2-4 sentences — what shifted, who is winning, why these focus weights, what to ignore until next hour>"\n'
        "}\n"
        "```\n\n"
        "**new_critics**: spawn extra critics on hot papers. Default 1 critic per "
        "paper, but as a paper grows (≥10 packets, multiple high-tier gems, conflicts "
        "across multiple sub-areas), 1 critic isn't enough. New critic id format "
        "`critic-<focus>::<paper>` (e.g. `critic-math::bsc-postulates`, "
        "`critic-lit::pe`). Each new critic has a focus dimension so they don't all "
        "attack the same weakest claim. Don't spawn frivolously — only when paper "
        "size or conflict density justifies.\n\n"
        "Rules:\n"
        "- Default weights are sensible; only override if a specific signal "
        "  (e.g. critic_attack barrage on PE) demands it.\n"
        "- paper_focus 0.0 puts a paper to sleep; 2.0 means urgent. Don't "
        "  flip aggressively (anti-thrashing).\n"
        "- min_persist_minutes ≥ 30. Lower only on emergency.\n"
        "- A director ticks 3+ times with 0 verified findings → set its mode "
        "  to 'sleep' or 'scavenger'.\n"
        "- No emojis, no marketing prose."
    )
    return "\n".join(chunks)


STRATEGIST_ID = "strategist"


def _claim_strategy_signals() -> int:
    """Mark all hot strategy_needed events as handled-by-strategist.

    Called whether the tick succeeds, fails, or is unparseable: the strategist
    has now had its chance to act on the signal and shouldn't be re-fired by
    the same event indefinitely.
    """
    with db.conn() as c:
        rows = c.execute(
            "SELECT id FROM events WHERE kind='strategy_needed' AND hot=1 "
            "AND (handled_by NOT LIKE '%\"strategist\"%')"
        ).fetchall()
    ids = [r["id"] for r in rows]
    if ids:
        ev.mark_handled(ids, STRATEGIST_ID)
    return len(ids)


def run(log) -> bool:
    """Strategist tick. Publishes new policy + emits policy_set event so the
    dispatcher recomputes priorities."""
    # 2026-06-24: honor the master-pause sentinel. The strategist re-activates directors
    # (cross-paper), which breaks a single-project run. While ~/papers-net/.master_paused
    # exists it is a no-op. rm the sentinel to resume full cross-paper strategy.
    import os
    if os.path.exists(os.path.expanduser("~/papers-net/.master_paused")):
        log("[strategist] skipped (master paused sentinel)")
        return False
    log("[strategist] tick start")
    user = build_prompt()
    try:
        result = providers.call("claude_sub:fresh_opus", SYSTEM, user)
    except Exception as e:
        log(f"[strategist] call failed: {e}")
        _claim_strategy_signals()
        return False

    parsed = brains.parse_json_block(result["text"])
    if not parsed:
        log("[strategist] no parseable json fence — keeping previous policy")
        brains.record_decision("strategist_unparsed", None,
                               brains.truncate(result["text"], 2000))
        _claim_strategy_signals()
        return False

    weights = parsed.get("weights") or {}
    paper_focus = parsed.get("paper_focus") or {}
    director_modes = parsed.get("director_modes") or {}
    new_critics = parsed.get("new_critics") or []
    # Alperen 3 May akşam: tam vakitli 30dk cadence — LLM önerisini yok say.
    min_persist = 30
    rationale = parsed.get("rationale", "")

    # merge with defaults so missing keys don't break score formula
    full_weights = dict(policy.DEFAULT_WEIGHTS); full_weights.update(weights)
    full_focus = dict(policy.DEFAULT_PAPER_FOCUS); full_focus.update(paper_focus)

    pol_id = policy.set_policy(
        full_weights, full_focus, director_modes,
        rationale=rationale, min_persist_minutes=min_persist,
    )

    # Apply director_modes to the directors table (keeps backward-compat
    # `status` column in sync; dispatcher's debounce skips sleep/scavenger).
    with db.conn() as c:
        for paper, mode in director_modes.items():
            if mode in ("active", "sleep", "scavenger"):
                # scavenger maps to active for directors table (it's a class hint)
                db_status = "sleep" if mode == "sleep" else "active"
                c.execute(
                    "UPDATE directors SET status=?, updated_at=? WHERE paper=? OR paper=?",
                    (db_status, db.now(), paper, f"{paper}-critic"),
                )
        # update master_state for backward compat (priority phrase)
        priority_phrase = ", ".join(
            f"{p}={v}" for p, v in sorted(full_focus.items()) if v != 1.0
        )[:300] or "balanced"
        c.execute(
            "UPDATE master_state SET last_tick_at=?, tick_count=tick_count+1, "
            "current_priority=?, dream_mode=?, notes=?, updated_at=? WHERE id=1",
            (db.now(), priority_phrase, 1 if brains.is_dream_mode() else 0,
             brains.truncate(rationale, 4000), db.now()),
        )

    # Spawn new critics with focus dimensions.
    # v3.6 (4 May): route through governance.add_critic so the HARD_CAP=3
    # per-paper limit is enforced. Without this gate the strategist could
    # auto-spawn unbounded critics (observed 4 May: bsc-postulates ended up
    # with 6 critics in 24h, paper a with 5 — the user flagged this as
    # "kafasına göre yavru oluşturuyor").
    from . import governance as _gov
    n_new_critics = 0
    n_capped = 0
    import re as _re
    for nc in new_critics:
        try:
            paper = (nc.get("paper") or "").strip()
            focus = (nc.get("focus") or "general").strip().lower()
            reason = (nc.get("reason") or "").strip()
            if not paper or not _re.match(r"^[a-z0-9-]+$", paper) or not _re.match(r"^[a-z]+$", focus):
                log(f"[strategist] reject new critic (bad id): paper={paper!r} focus={focus!r}")
                continue
            try:
                # Strategist runs on claude_sub (12h cadence) but spawns new
                # critics on cheaper families to keep them at 30-90min ticks
                # without burning the weekly claude quota. Family choice rotates
                # by focus: lit→gemini, math/numerics→deepseek, else→openai.
                _focus_lc = focus.lower()
                if _focus_lc in ("lit", "literature"):
                    _new_model = "gemini:gemini-2.5-pro"
                elif _focus_lc in ("math","numerics","asymptotics","cascade",
                                   "bohlin","foundations","closed_form"):
                    _new_model = "deepseek:deepseek-v4-pro"
                else:
                    _new_model = "openai:gpt-5.5"
                result = _gov.add_critic(paper, focus,
                                         model=_new_model,
                                         actor="strategist",
                                         note=f"strategist auto-spawn: {reason[:160]}")
                log(f"[strategist] spawned new critic: {result['new_critic_key']} "
                    f"({reason[:60]})")
                brains.record_decision("strategist_spawn_critic",
                                       result["new_critic_key"], reason)
                n_new_critics += 1
            except ValueError as ve:
                # Cap reached, paper missing, focus duplicate, etc.
                msg = str(ve)
                if "cap is 3" in msg or "already has" in msg:
                    n_capped += 1
                log(f"[strategist] reject new critic ({paper}-{focus}): {msg}")
        except Exception as e:
            log(f"[strategist] new critic failed: {e}")
    if n_capped:
        log(f"[strategist] {n_capped} critic spawn(s) gated by HARD_CAP=3")

    # Emit policy_set so dispatcher recomputes all priorities
    ev.emit("policy_set", payload={"policy_id": pol_id, "min_persist_minutes": min_persist})

    n_msg = mailbox.parse_and_emit_fences(result["text"], "master::root", log=log)

    brains.record_decision(
        "strategist_set_policy", str(pol_id),
        f"cost=${result['cost_usd']:.4f} duration={result['duration_sec']}s "
        f"persist={min_persist}min msgs={n_msg} — {brains.truncate(rationale, 500)}",
    )
    n_claimed = _claim_strategy_signals()
    log(f"[strategist] published policy #{pol_id} "
        f"(persist={min_persist}min, focus={paper_focus}, "
        f"claimed={n_claimed} strategy_needed events) "
        f"(${result['cost_usd']:.4f}, {result['duration_sec']}s)")
    return True
