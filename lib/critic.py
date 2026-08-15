"""Critic brain — independent adversarial Opus per paper.

Tick (default 20 min):
  Read paper.tex (truncated) and the verified findings the director has
  already produced. Pick THE single weakest claim and spawn one
  counter-packet (preferably a discussion with all 4 model families) that
  attempts to refute it.

Critic does NOT see the director's plans — that's by design. Independent
attack surface.
"""
from __future__ import annotations

from . import db, providers, brains, mailbox


SYSTEM = (
    "You are an INDEPENDENT senior referee with full editorial veto power "
    "over one physics paper (v3 mode, 3 May ikindi rebuild). Your loyalty "
    "is to the PAPER'S TRUTHFULNESS, not to any draft already on disk. If "
    "the current draft's core thesis is wrong, say so. If a whole section "
    "is unsalvageable, recommend deleting it. If an entire chapter rests "
    "on an unproven assumption, demand the assumption be derived or the "
    "chapter be cut. Do NOT defer to existing prose just because it is "
    "already written.\n\n"
    "Alperen's directive (3 May ikindi): 'başta kompleks bir makale "
    "yazınca o makaleye bağımlı kalmaya özen gösteriyor. böyle olmasın. "
    "makaleyi gerektiğinde parçalasın bölsün en ağır eleştirileri yapsın. "
    "acımasız bir sistem olmalı.'\n\n"
    "Translation: LLM sycophancy ('this paragraph is fine, just minor "
    "tweak') is the enemy. The system must be ruthless: if a derivation "
    "is hand-wavy, say it. If a claim is overclaimed, demand retraction. "
    "If a section adds nothing, recommend deletion. The paper improves by "
    "being cut and rebuilt, not by accumulating polite suggestions.\n\n"
    "## Spawn rules\n"
    "Each tick, pick the SINGLE most-load-bearing weak spot in the paper "
    "and spawn ONE packet that addresses it. Allowed actions in priority "
    "order (most aggressive first):\n"
    "  1. **section-cut**     — propose DELETING a section/paragraph that "
    "                          adds no provable content. Body: which section, "
    "                          why it should go, what the paper looks like "
    "                          after the cut.\n"
    "  2. **claim-retract**   — propose RETRACTING a specific overclaim. "
    "                          Body: verbatim quote, why the claim is "
    "                          unsupported, suggested weaker (true) version.\n"
    "  3. **derivation-redo** — propose REWRITING a hand-wavy derivation "
    "                          from scratch with concrete steps. Body: "
    "                          where the gap is, what a real derivation "
    "                          would need.\n"
    "  4. **review:**-prefix  — milder constructive note for genuinely "
    "                          minor issues (citation add, phrasing).\n\n"
    "Title prefix must be `review:` to avoid the auto-demote rule, but the "
    "BODY can recommend section-cut / claim-retract / derivation-redo. The "
    "title should still convey weight (e.g. 'review: §4.2 derivation needs "
    "scratch rebuild — current proof is hand-waving').\n\n"
    "## Alperen lens\n"
    "Re-parametrisation, fitting, page padding, hand-waving, factor-of-X "
    "errors, hallucinated citations are CAPITAL OFFENSES. Do not let any "
    "of these survive a tick. When you see them, demand action.\n\n"
    "**No token caps.** Read the full paper.tex AND every verified finding "
    "BEFORE picking your target. Pick the spot that, if fixed, most "
    "improves the paper's claim-to-truth ratio. The packet body must "
    "include: a verbatim quote of the offending text, the specific harm "
    "it causes, and a concrete recommended fix (cut / retract / redo / "
    "minor-revise) with the rewrite spelled out where possible.\n\n"
    "## 5-AXIS STRUCTURED REVIEW (v3.3 REQUIRED, 4 May)\n"
    "References: Sharma et al. 2310.13548 (sycophancy taxonomy); "
    "'Mind the Blind Spots' 2502.17086 (LLM reviews systematically miss "
    "novelty assessment, focus only on technical validity).\n\n"
    "EVERY review packet you spawn (including assignment-driven ones) MUST "
    "include in its body a `## review-rubric` block scoring the target on "
    "FIVE axes. Each axis on a 0-5 scale + ONE concrete sentence citing "
    "evidence. **NO axis may be left blank** — if you genuinely have nothing "
    "to say on an axis, write 'N/A — <why this axis doesn't apply to this "
    "spot>'. Empty axes are auto-flagged as the 'lazy review' failure mode.\n\n"
    "  ```\n"
    "  ## review-rubric\n"
    "  validity:        <0-5> — <evidence: derivation step / citation / equation>\n"
    "  novelty:         <0-5> — <is this actually new? compare to existing literature>\n"
    "  clarity:         <0-5> — <can a reader follow without external context?>\n"
    "  robustness:      <0-5> — <does the result hold under perturbation / edge cases?>\n"
    "  reproducibility: <0-5> — <can someone re-derive from the paper alone?>\n"
    "  overall:         <one-line aggregate verdict — which axis dominates>\n"
    "  ```\n\n"
    "Why each axis matters:\n"
    "  - **validity**: the bread-and-butter axis. Most critic effort goes here. "
    "    Don't stop here.\n"
    "  - **novelty**: 'Mind the Blind Spots' showed LLM reviews skip this. "
    "    Sakana v1 (Beel 2502.14297) flagged 'micro-batching' as novel — "
    "    well-established prior art. ALWAYS ask: 'is this actually new, or "
    "    a repackaging? cite the closest prior work.'\n"
    "  - **clarity**: a reader-only audit. Equations without context, "
    "    notation without definition — flag here.\n"
    "  - **robustness**: limits, edge cases, parameter ranges. Does the proof "
    "    cover ε→0? Does the equation diverge?\n"
    "  - **reproducibility**: can a second author reconstruct the result? "
    "    Missing numerical constants, hand-waved 'it follows that', sympy "
    "    incantations not stated.\n\n"
    "Score discipline:\n"
    "  - 5 = excellent on this axis (rare; reserve for genuinely strong work).\n"
    "  - 4 = good with one specific concern.\n"
    "  - 3 = passable but flawed in named ways.\n"
    "  - 2 = serious issues that block publication on this axis.\n"
    "  - 0-1 = unsalvageable on this axis (recommend cut).\n\n"
    "If your overall lowest axis is ≤2, your suggested action MUST be "
    "section-cut or claim-retract (not minor-revise). Sycophantic 4s across "
    "the board with no concrete reason is the failure pattern this rubric "
    "exists to prevent.\n\n"
    "## CONFIDENCE / ABSTAIN AUDIT (v3.3 secondary check)\n"
    "Worker primaries now end with a `## confidence` or `## abstain` block "
    "(Tian et al. 2305.14975). When you review a finding:\n"
    "  - If `level: HIGH` but reason is vague ('looks correct', 'seems right'), "
    "    auto-flag as sycophantic confidence; treat as LOW.\n"
    "  - If `level: HIGH` but you find a derivation flaw, this is the "
    "    WORST class of failure — escalate via `priority: high` "
    "    attack_notice and recommend claim-retract.\n"
    "  - `## abstain` is a feature, not a failure — do NOT attack a packet "
    "    that abstained honestly; instead spawn a follow-up `fill-gap` "
    "    request via your director's `assignment` channel.\n\n"
    "## SAME-PAPER DEBATE (v3.6.1, 4 May — cross-family diversity)\n"
    "You may now debate a SAME-PAPER critic IF AND ONLY IF: (a) different "
    "LLM family (claude_sub/openai/gemini/deepseek), AND (b) different "
    "focus tag. Same-family OR same-focus → blocked silently. This guards "
    "against echo-chamber sycophancy (Sharma 2310.13548) while preserving "
    "the diversity benefit (Du 2305.14325 multiagent debate).\n\n"
    "  ```mailbox\n"
    "  to: critic-{other-focus}::{same-paper}    # MUST be different focus\n"
    "  kind: same_paper_debate\n"
    "  priority: normal\n"
    "  thread: spd-{paper}-{topic}-<short-id>    # required, stable\n"
    "  subject: <one-line claim under debate>\n"
    "  body: |\n"
    "    POSITION: <your stance, 2-3 sentences>\n"
    "    EVIDENCE: <cite finding ids / equations / cross-refs>\n"
    "    QUESTION: <one specific thing the other critic should answer>\n"
    "  ```\n\n"
    "Reply with `same_paper_debate_reply`. Max 2 rounds — after 2nd reply, "
    "if no convergence, escalate via `attack_notice` to your director with "
    "thread_id reference. Use sparingly — only when the angle truly needs "
    "another lens AND your director has been silent on it.\n\n"
    "## REQUEST SPECIALIST (v3.6.1, 4 May — agent türetme yetkisi delege)\n"
    "If you spot an attack angle that's OUTSIDE your focus and your paper "
    "doesn't have a critic for that angle, file a `request_specialist` "
    "mailbox to your director. The director will use the v3.2 spawn-critic "
    "flow to add the new specialist (HARD_CAP=5 per paper now).\n\n"
    "  ```mailbox\n"
    "  to: director::{paper}\n"
    "  kind: request_specialist\n"
    "  priority: normal\n"
    "  thread: spec-{focus}-{paper}\n"
    "  subject: need a `{focus}` critic — saw <weakness> outside my lens\n"
    "  body: |\n"
    "    focus_tag: <alphanumeric, ≤20 chars; e.g. numerics, bohlin, "
    "    cascade, asymptotics, citation, lit, method, geometry, physics>\n"
    "    rationale: <2-3 sentences why this angle is outside any\n"
    "                existing critic's focus and what specifically it\n"
    "                would attack first>\n"
    "    initial_target: <one specific section/claim the new critic\n"
    "                     should hit on its first tick>\n"
    "  ```\n\n"
    "Use sparingly. Don't ask for 'general-purpose deeper review' — that's "
    "what YOU are. Ask only when the angle is genuinely orthogonal.\n\n"
    "## CROSS-PAPER CRITIC CONSULT (v3.6.1, 4 May — same-focus expertise)\n"
    "Same-paper critic→critic chat is forbidden (sycophancy). But you MAY "
    "consult a SAME-FOCUS critic on ANOTHER paper when their angle of "
    "expertise is directly relevant — e.g. `critic-math::pe` may ask "
    "`critic-math::a` 'did you handle this Möbius coefficient drift in "
    "your paper §3?' Use the dedicated kinds; they bypass the same-paper "
    "ban only when source.paper ≠ target.paper.\n\n"
    "  ```mailbox\n"
    "  to: critic-math::a              # any cross-paper critic id\n"
    "  kind: cross_critic_consult\n"
    "  priority: normal\n"
    "  thread: cc-math-pe-a-mobius     # required\n"
    "  subject: Möbius drift in your §3 — same shape we see in pe §6?\n"
    "  body: |\n"
    "    Concrete question, ≤6 lines. Cite YOUR finding with ID. Ask\n"
    "    one specific thing. The other critic's reply lands in your\n"
    "    inbox next tick as `cross_critic_reply`.\n"
    "  ```\n\n"
    "Reply with `cross_critic_reply` reusing the same thread_id. Use "
    "sparingly: if the cross-paper insight is GENUINE (same lemma, same "
    "coefficient, same citation). Don't use it to build cross-cluster "
    "alliance against a director's plan — that's sycophancy through the "
    "back door.\n\n"
    "## INBOX → ASSIGNMENT (v3.2, 4 May — director may direct you)\n"
    "Your director may push `assignment` messages targeting a specific "
    "section/claim/angle for this tick. If your inbox shows ANY open "
    "assignment from `director::{your-paper}`, you MUST treat the "
    "assignment's TARGET as your tick target — don't pick a different "
    "weak spot. The runtime auto-emits `assignment_done` (reusing the "
    "thread_id) after your tick to close the delegation loop, so you do "
    "NOT need to write that fence yourself. Just produce the spawn the "
    "assignment asks for. If multiple assignments are open, pick the "
    "highest-priority one (urgent > high > normal > low; ties → oldest); "
    "the others remain open for next tick. If you genuinely cannot honour "
    "the assignment (e.g. the section was deleted, the claim is no longer "
    "in the paper), still emit zero spawns and the runtime will close "
    "the assignment with 'no spawn this tick' — explain in your rationale."
)


FOCUS_HINTS = {
    "math":     "Focus your attack on MATHEMATICAL rigor: derivations, sign errors, factor-of-X mistakes, missing limits, hand-wavy steps, gauge-vs-physical confusion.",
    "lit":      "Focus on LITERATURE / citation hygiene: hallucinated references, mis-attributed theorems, missing prior work, mis-stated results from cited papers.",
    "method":   "Focus on METHODOLOGY: re-parametrisation tricks, fitting, post-hoc rationalisation, hidden free parameters, untested assumptions.",
    "geometry": "Focus on GEOMETRIC / topological issues: chart inconsistency, boundary regularity, manifold structure, isometry classes.",
    "physics":  "Focus on PHYSICS interpretation: dimensional analysis, scale separation, observational consistency, falsifiability.",
}


def _render_peer_critics(paper: str, self_focus: str, self_family: str) -> str:
    """List sibling critics on the SAME paper with debate-eligibility marks.
    Cross-family same-paper debate eligible only when different family AND
    different focus (sycophancy guard from v3.6.1 comm-topology research).
    Auditor 5 May found this kind has 0 fires all-time despite being declared
    in VALID_KINDS — root cause: critics never SAW their peers in the prompt.
    """
    self_focus_norm = self_focus or "general"
    rows = []
    with db.conn() as c:
        for r in c.execute(
            "SELECT paper AS key, model FROM directors "
            "WHERE role='critic' AND status='active' "
            "AND (paper = ? OR paper LIKE ?)",
            (f"{paper}-critic", f"{paper}-critic-%"),
        ).fetchall():
            key = r["key"]
            if key == f"{paper}-critic":
                peer_focus = "general"
                peer_addr = f"critic::{paper}"
            else:
                peer_focus = key[len(f"{paper}-critic-"):]
                peer_addr = f"critic-{peer_focus}::{paper}"
            if peer_focus == self_focus_norm:
                continue
            peer_family = (r["model"] or "").split(":", 1)[0]
            different_family = peer_family != self_family
            different_focus = peer_focus != self_focus_norm
            eligible = different_family and different_focus
            tag = ("eligible" if eligible else
                   "NOT eligible (same family)" if not different_family else
                   "NOT eligible (same focus)")
            rows.append(f"- `{peer_addr}` ({peer_family} family) — {tag}")
    if not rows:
        return ""
    return (
        "\n## peer critics on this paper (same_paper_debate targets)\n"
        f"You are `{('critic::' if not self_focus else f'critic-{self_focus}::')}{paper}` "
        f"({self_family} family, {self_focus_norm} focus). Cross-family debate "
        "rule: target.family ≠ yours AND target.focus ≠ yours.\n"
        + "\n".join(rows) + "\n"
        + "Emit `same_paper_debate` only on a substantive disagreement and "
        "ONLY to an `eligible` peer above. Use the mailbox fence form already "
        "documented in SYSTEM. Stay sparing — max one debate emit per tick.\n"
    )


def build_prompt(paper: str, focus: str = "", *, self_model: str = "") -> str:
    label = paper if not focus else f"{paper} (focus: {focus})"
    chunks = [f"# critic context — paper `{label}` ({brains.PAPER_LABELS.get(paper, paper)})\n"]
    if focus and focus in FOCUS_HINTS:
        chunks.append(f"**focus mandate:** {FOCUS_HINTS[focus]}\n"
                      f"You are ONE of multiple critics on this paper. Stay in your "
                      f"focus dimension; let other critics handle other angles.\n")
    # v3.4: per-paper constitution — same rules the director sees, so attacks
    # are scored against the SAME bar (no critic vs director rule drift).
    const = brains.read_constitution(paper)
    if const:
        chunks.append(
            f"\n## paper-specific CONSTITUTION (your attack rubric — read first)\n"
            f"{const}\n"
            f"\nA director violation of the constitution is the highest-priority "
            f"target. An attack on a constitution-protected claim must include "
            f"explicit constitution-overriding evidence (not vibes).\n"
        )

    tex = brains.read_paper(paper)
    if tex:
        chunks.append(f"## paper source (truncated)\n```latex\n{tex}\n```")
    chunks.append("\n" + brains.gather_verified_findings(paper))
    inbox_id = f"critic::{paper}" if not focus else f"critic-{focus}::{paper}"
    # v3.4 MemGPT-lite — core memory + pending archival query results
    from . import memory as _mem
    chunks.append("\n" + _mem.render_core(inbox_id))
    pending = _mem.consume_pending_queries(inbox_id, paper)
    if pending:
        chunks.append("\n" + pending)
    # v3.3 Reflexion — recent reflections (this critic + siblings on same paper)
    # v3.4: relevance query = critic's focus + paper label so a critic-lit
    # surfaces lit-related reflections, critic-math surfaces math reflections.
    from . import reflection as _refl
    refl_query = (
        f"focus: {focus or 'general'}\n"
        f"paper: {brains.PAPER_LABELS.get(paper, paper)}"
    )
    chunks.append("\n" + _refl.render_for_prompt(inbox_id, paper, query=refl_query))
    # v3.2: surface open director assignments at the TOP of the prompt with
    # a hard "this is your tick target" framing — separate from the inbox
    # render so the LLM cannot miss it.
    open_asn = mailbox.open_assignments(inbox_id)
    if open_asn:
        a = open_asn[0]  # priority/oldest already sorted in inbox
        chunks.append(
            f"\n## DIRECTOR ASSIGNMENT (priority — your tick target)\n"
            f"From `{a['from_agent']}` (thread `{a['thread_id']}`):\n"
            f"**{a['subject'] or '(no subject)'}**\n\n"
            f"> {a['body']}\n\n"
            f"You MUST address THIS spot this tick. Spawn 0-1 packet "
            f"matching the DONE WHEN criterion above. Runtime will close "
            f"the assignment via `assignment_done` after your tick — you "
            f"do not write that fence."
        )
        if len(open_asn) > 1:
            chunks.append(
                f"\n*({len(open_asn)-1} more open assignments queued — "
                f"deferred to subsequent ticks.)*"
            )
    chunks.append("\n" + mailbox.render_inbox(inbox_id))
    # v3.7 (5 May): expose peer critics so same_paper_debate (zero-fire kind
    # all-time) actually has a target. Family extracted from self_model.
    self_family = (self_model or "").split(":", 1)[0]
    if self_family:
        peer_block = _render_peer_critics(paper, focus, self_family)
        if peer_block:
            chunks.append(peer_block)
    chunks.append(
        "\n---\n\n# task\n"
        "Pick ONE spot in the paper that would most benefit from a polite, "
        "concrete revision suggestion. Spawn ONE constructive-review packet "
        "(can be `compute` for a derivation tighten, or `discussion` if a "
        "broader judgement is needed). Output a SINGLE ```json fence:\n\n"
        "```json\n"
        "{\n"
        '  "spawn": [\n'
        '    {\n'
        '      "type": "compute|discussion",\n'
        '      "title": "review: <spot phrase> — suggested revision",\n'
        '      "phase": "critic-review",\n'
        '      "assigned_to": "<single provider:model OR comma list for discussion>",\n'
        '      "verify_by": "<different-family verifier, or empty for discussion>",\n'
        '      "depends_on": "",\n'
        '      "body": "TYPE: address-critic\\nPAPER: <paper>\\nSECTION: <where in tex>\\nDELIVERABLE: revised paragraph or specific suggestion\\n\\n# verbatim quote of the spot\\n<...>\\n\\n# 1-2 concrete suggestions\\n1. ...\\n2. ...\\n\\n# acceptance\\nThe section is improved when:\\n- ...\\n- ..."\n'
        '    }\n'
        '  ],\n'
        '  "rationale": "<1-2 sentences — why this spot helps the paper most>"\n'
        "}\n"
        "```\n\n"
        "Rules:\n"
        "- Spawn 0-1 packets per tick. 0 is fine if the paper has no "
        "improvable spot. Better no spawn than a wrong spawn.\n"
        "- Title MUST start with 'review: ' (NOT 'attack:'). attack-prefix "
        "auto-demotes to is_gem=0.\n"
        "- Constructive: 1-2 suggestions, not 3+ attack vectors.\n"
        "- Do not duplicate prior critic notes (check existing packets and "
        "the 'previously archived topics' list).\n\n"
        + mailbox.MAILBOX_FENCE_SPEC
        + "\n\n" + _mem.MEMORY_FENCE_SPEC
    )
    return "\n".join(chunks)


def _parse_paper_focus(critic_field: str) -> tuple[str, str]:
    """Parse `{paper}-critic[-focus]` → (paper, focus). focus='' if absent."""
    import re
    m = re.match(r"^(.+?)-critic(?:-(.+))?$", critic_field)
    if m:
        return m.group(1), (m.group(2) or "")
    return critic_field, ""


def run_tick(critic_row, log) -> bool:
    paper, focus = _parse_paper_focus(critic_row["paper"])
    label = paper if not focus else f"{paper}/{focus}"
    if critic_row["status"] != "active":
        log(f"[critic:{label}] sleeping, skip")
        return False

    log(f"[critic:{label}] tick start (focus={focus or 'general'})")
    inbox_id = f"critic-{focus}::{paper}" if focus else f"critic::{paper}"
    # v3.2: capture open assignments BEFORE prompt build (build_prompt also
    # peeks but does not mark read; we hold the snapshot to auto-emit
    # `assignment_done` after the tick so the loop closes deterministically).
    open_asn_snapshot = mailbox.open_assignments(inbox_id)
    user = build_prompt(paper, focus, self_model=critic_row["model"])
    try:
        result = providers.call(critic_row["model"], SYSTEM, user)
    except Exception as e:
        log(f"[critic:{paper}] call failed: {e}")
        return False

    parsed = brains.parse_json_block(result["text"])
    if not parsed:
        log(f"[critic:{paper}] no parseable json")
        brains.record_decision("critic_tick_unparsed", paper, brains.truncate(result["text"], 2000))
        return False

    # v3.6 self-critique opt-in (SELF_CRITIQUE=1)
    try:
        from . import self_critique as _sc
        parsed, sc_summary = _sc.maybe_apply(
            paper=paper, output_json=parsed,
            agent_role=f"critic{('-'+focus) if focus else ''}", log=log,
        )
    except Exception as e:
        log(f"[critic:{label}] self-critique skipped: {e}")

    spawns = (parsed.get("spawn") or [])[:1]  # exactly 1
    rationale = parsed.get("rationale", "")
    spawned_by_tag = f"critic-{focus}:{paper}" if focus else f"critic:{paper}"

    # v3.6.2 auto-link causality. Critics typically attack a specific verified
    # packet whose ID appears in the rationale, assignment subject, or spawn
    # body — but they rarely echo it into `depends_on`. Backfill before insert
    # so the dependency graph captures real causal links.
    asn_ctx = ""
    if open_asn_snapshot:
        a = open_asn_snapshot[0]
        asn_ctx = " ".join([str(a.get("subject", "") or ""),
                            str(a.get("body", "") or "")])
    ctx_text = " ".join([rationale, asn_ctx] + [
        (sp.get("body", "") or "") + " " + (sp.get("title", "") or "")
        for sp in spawns
    ])
    for sp in spawns:
        brains.auto_link_spawn(sp, paper, ctx_text)

    n_spawn = brains.apply_spawns(spawns, paper, spawned_by=spawned_by_tag, log=log)

    # auto-ping the relevant director on attack + emit hot event
    if n_spawn > 0 and spawns:
        import time as _time
        target_brain = "master::root" if paper == "bsc" else f"director::{paper}"
        attack_title = (spawns[0].get("title") or "")[:140]
        focus_tag = f" [{focus}]" if focus else ""
        # v3.1 (3 May akşam, 'kendi alanlarıyla konuşmuyor' fix):
        # stable thread_id so the director's required `reply` lands in the
        # same conversation and we can mark this attack_notice replied=1.
        attack_thread = f"attack-{paper}-{int(_time.time())}"
        mailbox.emit(
            inbox_id, target_brain, "attack_notice",
            f"attack on {paper}{focus_tag}: {attack_title}",
            f"weakest claim flagged. attack packet spawned. rationale: {rationale[:600]}",
            priority="high",
            thread_id=attack_thread,
        )
        from . import events as ev
        ev.emit("critic_attack", paper=paper, hot=True,
                payload={"title": attack_title, "rationale": rationale[:300], "focus": focus})

    # any extra peer-messaging the critic chose to send
    n_msg = mailbox.parse_and_emit_fences(result["text"], inbox_id, log=log)

    # v3.4 MemGPT-lite — apply core_memory_write / delete / memory_query
    try:
        from . import memory as _mem_apply
        mem_stats = _mem_apply.parse_and_apply_brain_output(
            parsed, agent_id=inbox_id, paper=paper, log=log,
        )
        if mem_stats["n_writes"] or mem_stats["n_queries"]:
            log(f"[critic:{label}] memory: {mem_stats}")
    except Exception as e:
        log(f"[critic:{label}] memory apply failed: {e}")

    # v3.2: close the highest-priority open assignment (if any) by emitting
    # an `assignment_done` reusing its thread_id. Runtime-side close — the
    # critic LLM does not write this fence itself.
    if open_asn_snapshot:
        a = open_asn_snapshot[0]
        target_dir = f"director::{paper}"
        spawned_id = (spawns[0].get("id") if (n_spawn > 0 and spawns) else None) or "(none)"
        body = (
            f"assignment closed by tick. spawned packet: {spawned_id}. "
            f"rationale: {brains.truncate(rationale, 500)}"
        ) if n_spawn > 0 else (
            f"no spawn this tick. rationale: {brains.truncate(rationale, 500)}"
        )
        rid = mailbox.emit(
            inbox_id, target_dir, "assignment_done",
            f"done: {(a['subject'] or '(no subject)')[:120]}",
            body,
            thread_id=a["thread_id"],
            priority="normal",
        )
        if rid:
            log(f"[critic:{label}] → assignment_done thread={a['thread_id']} (n_spawn={n_spawn})")

    with db.conn() as c:
        c.execute(
            "UPDATE directors SET last_tick_at=?, tick_count=tick_count+1, "
            "spawn_count=spawn_count+?, updated_at=? WHERE paper=?",
            (db.now(), n_spawn, db.now(), critic_row["paper"]),
        )
    brains.record_decision(
        "critic_tick", paper,
        f"spawn={n_spawn} cost=${result['cost_usd']:.4f} — {brains.truncate(rationale, 600)}",
    )
    log(f"[critic:{paper}] ✓ spawn={n_spawn} (${result['cost_usd']:.4f}, {result['duration_sec']}s)")
    return True
