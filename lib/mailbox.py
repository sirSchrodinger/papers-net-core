"""Append-only inter-agent mailbox.

Production multi-agent literature (Anthropic, MetaGPT, blackboard 2507.01701)
converges on this pattern for tick-based subprocess agents: a single DB
table that is the authoritative message bus. Senders append; receivers pull
on tick.

Anti-patterns guarded:
  - thread depth ≤ MAX_THREAD_DEPTH (no infinite ping-pong)
  - per-tick per-agent emit cap (no spam)
  - body capped (no context blow-up)
  - critic→critic forbidden (no sycophancy chains)
  - broadcast restricted to kinds {finding, close, alert} (no chat spam)
  - emission via tool-call style (parser fails silently — no fake coordination)
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import db

MAX_THREAD_DEPTH = 4
PER_TICK_EMIT_CAP = 5     # v3.6: 2→5. Director needs to fit reply (critic ack)
                          # + consult (peer director) + assignment (own critic)
                          # + finding broadcast in one tick window without throttle.
MAX_BODY_BYTES = 2048
VALID_KINDS = {"ping", "question", "finding", "reply", "attack_notice",
               "close", "alert", "broadcast_note",
               # v3 (3 May ikindi) governmental layer:
               "request_split",   # director → master: "split this paper into N"
               "split_approved",  # master → director: "your split request is approved"
               "split_rejected",  # master → director: "split request denied; reason ..."
               "consult",         # director → director: lateral cross-paper consultation
               "consult_reply",   # director → director: reply to a consult
               # cross-cluster joint work (Alperen's 'işler de etkileşsin'):
               "joint_spawn_proposal",  # director → director: "let's open a joint packet"
               "joint_spawn_accept",    # director → director: "yes, here are my deps"
               "joint_spawn_decline",   # director → director: "not now, sorry"
               # critic-spawn governance (Alperen's 'gerektiğinde ek critic'):
               "request_critic_spawn",  # director → master: "I need a critic-{focus} for my paper"
               "critic_approved",       # master → director: "approved; runtime will create it"
               "critic_rejected",       # master → director: "denied; reason ..."
               # v3.2 (4 May, intra-cluster two-way feedback): director-driven
               # critic targeting. "yavruyla iki yönlü konuşma":
               "assignment",            # director → critic[*]::{same paper}: "attack this section/claim next"
               "assignment_done",       # critic → director::{same paper}: "tick closed, here is what I spawned"
               # v3.6.1 (4 May): lateral critic↔critic consult, but ONLY
               # cross-paper. Same-paper critic→critic stays forbidden
               # (sycophancy chains, anti-pattern). Cross-paper same-focus
               # critics can share angle expertise (e.g. critic-math::pe ↔
               # critic-math::a) under their directors' implicit OK.
               "cross_critic_consult",  # critic[*]::paperA → critic[*]::paperB (paperA ≠ paperB)
               "cross_critic_reply",    # the reply
               # v3.6.1 (4 May, "criticler agent türetemez mi"): critic
               # surfaces an attack angle outside its own focus and asks
               # the director to spawn a specialist. Director routes to
               # governance.director_spawn_critic same as if critic had
               # been a fresh director request.
               "request_specialist",    # critic[*]::{paper} → director::{paper}
               # v3.6.1 (4 May, comm-topology research): cross-family
               # same-paper critic debate. Same-paper critic→critic was
               # forbidden for sycophancy. Allowed ONLY when source.family
               # ≠ target.family AND source.focus ≠ target.focus. This
               # preserves the diversity literature (Du 2305.14325, Hear
               # Both Sides 2603.20640) while keeping echo-chamber gate.
               "same_paper_debate",     # critic[*]::{paper} → critic[*]::{same paper}
               "same_paper_debate_reply",
               # v3.6 (4 May): MASFT auditor → director/master. Auditor reads
               # mast_classifications + external evidence (jury, lean,
               # citation_verify) and emits ONE concrete intervention per
               # recurring failure mode. Silent-drop bug 5 May audit: kinds
               # were missing from this set, so emits returned None and
               # auditor recommendations never reached agents.
               "failure_diagnosis",     # auditor::root → director/master
               "recovery_action"}       # auditor::root → director/master
VALID_PRIORITIES = {"low", "normal", "high", "urgent"}
BROADCAST_OK_KINDS = {"finding", "close", "alert", "broadcast_note"}
GOVERNMENTAL_KINDS = {"request_split", "split_approved", "split_rejected",
                      "consult", "consult_reply"}


def _critic_focus(agent_id: str) -> str:
    """Pull focus tag from critic agent_id. critic::pe → 'general';
    critic-math::pe → 'math'."""
    if "::" not in agent_id:
        return ""
    head, _, _ = agent_id.partition("::")
    if head == "critic":
        return "general"
    if head.startswith("critic-"):
        return head[len("critic-"):]
    return ""


# Family extraction from critic's model — anthropic / openai / google / deepseek.
# Reads the directors row to find the model assigned to this critic, then
# maps provider → family. Falls back to "" when unknown.
_PROV_TO_FAMILY = {
    "claude_sub": "anthropic",
    "openai":     "openai",
    "gemini":     "google",
    "deepseek":   "deepseek",
}


def _critic_family(agent_id: str) -> str:
    if "::" not in agent_id:
        return ""
    head, _, tail = agent_id.partition("::")
    if not head.startswith("critic"):
        return ""
    if head == "critic":
        paper_field = f"{tail}-critic"
    else:
        focus = head[len("critic-"):]
        paper_field = f"{tail}-critic-{focus}"
    try:
        with db.conn() as c:
            row = c.execute(
                "SELECT model FROM directors WHERE paper=? AND role='critic'",
                (paper_field,),
            ).fetchone()
        if row and row["model"]:
            prov = row["model"].split(":", 1)[0]
            return _PROV_TO_FAMILY.get(prov, "")
    except Exception:
        pass
    return ""


def _agent_paper_key(agent_id: str) -> str | None:
    """Extract the paper key from an agent id, or None if not paper-bound.
    `director::pe` → 'pe'; `critic::a` → 'a'; `critic-lit::pe` → 'pe';
    `master::root` → None; `worker::pe` → 'pe'."""
    if "::" not in agent_id:
        return None
    head, _, tail = agent_id.partition("::")
    if not tail or tail == "root":
        return None
    return tail


def _same_paper_pair(a: str, b: str) -> bool:
    pa, pb = _agent_paper_key(a), _agent_paper_key(b)
    return bool(pa) and pa == pb


def open_assignments(critic_id: str) -> list[dict]:
    """Critic-side: open `assignment` messages (not yet closed by an
    `assignment_done` reply). Used by critic.run_tick to (a) inject the
    director's chosen target into the prompt with priority, (b) auto-emit
    `assignment_done` after the tick so the loop closes deterministically."""
    critic_id = _norm_agent(critic_id)
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM agent_messages "
            "WHERE to_agent=? AND kind='assignment' "
            "AND replied=0 AND archived_at IS NULL "
            "ORDER BY ts ASC",
            (critic_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _norm_agent(s: str) -> str:
    """Normalise agent identifiers. Master is the apex; bsc-director resolves
    to master::root because of the federal merge."""
    s = s.strip()
    aliases = {
        "master": "master::root",
        "bsc-director": "master::root", "director::bsc": "master::root",
    }
    return aliases.get(s, s)


def emit(from_agent: str, to_agent: str, kind: str, subject: str,
         body: str, *, thread_id: str | None = None,
         refs: list[str] | None = None, priority: str = "normal",
         ttl_ticks: int = 6) -> int | None:
    """Append a message. Returns row id, or None if rejected (cap, depth, kind)."""
    from_agent = _norm_agent(from_agent)
    to_agent = _norm_agent(to_agent)

    if kind not in VALID_KINDS:
        return None
    if priority not in VALID_PRIORITIES:
        priority = "normal"

    body = (body or "").strip()
    if not body:
        return None
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        body = body.encode("utf-8")[:MAX_BODY_BYTES].decode("utf-8", errors="ignore") + "\n…[truncated]"

    # Anti-pattern: critic → critic chains in the SAME paper (sycophancy
    # / echo chamber). Two safe exceptions:
    #   1. cross_critic_consult/reply — same-focus across DIFFERENT papers.
    #   2. same_paper_debate/reply — same paper but DIFFERENT family AND
    #      DIFFERENT focus (diversity literature: Du arXiv:2305.14325 +
    #      Hear Both Sides arXiv:2603.20640).
    if (from_agent.startswith("critic::") or from_agent.startswith("critic-")) \
       and (to_agent.startswith("critic::") or to_agent.startswith("critic-")):
        if kind in ("cross_critic_consult", "cross_critic_reply"):
            pa = _agent_paper_key(from_agent)
            pb = _agent_paper_key(to_agent)
            if not pa or not pb or pa == pb:
                return None
        elif kind in ("same_paper_debate", "same_paper_debate_reply"):
            pa = _agent_paper_key(from_agent)
            pb = _agent_paper_key(to_agent)
            if not pa or not pb or pa != pb:
                return None
            # Family + focus disjoint check — query critic rows
            from_focus = _critic_focus(from_agent)
            to_focus = _critic_focus(to_agent)
            if from_focus == to_focus:
                return None    # same focus = echo chamber
            from_fam = _critic_family(from_agent)
            to_fam = _critic_family(to_agent)
            if from_fam and to_fam and from_fam == to_fam:
                return None    # same family = sycophancy risk
        else:
            return None
    # Governance kinds: only certain agent types allowed
    if kind in ("request_split", "request_critic_spawn"):
        # only director → master
        if not (from_agent.startswith("director::") and to_agent == "master::root"):
            return None
    if kind in ("split_approved", "split_rejected", "critic_approved", "critic_rejected"):
        # only master → director
        if not (from_agent == "master::root" and to_agent.startswith("director::")):
            return None
    if kind in ("consult", "consult_reply",
                "joint_spawn_proposal", "joint_spawn_accept", "joint_spawn_decline"):
        # only director ↔ director (no master, no critic, no broadcast)
        if not (from_agent.startswith("director::") and to_agent.startswith("director::")):
            return None
    # v3.6.1 — request_specialist: critic asks its director for a new
    # specialist on a focus the critic itself can't cover. critic→director,
    # same paper.
    if kind == "request_specialist":
        if not (from_agent.startswith("critic::") or from_agent.startswith("critic-")):
            return None
        if not to_agent.startswith("director::"):
            return None
        if not _same_paper_pair(from_agent, to_agent):
            return None

    # v3.2 intra-cluster delegation: assignment / assignment_done bound to one paper.
    # director::{paper} ↔ critic[-focus]::{paper}; same paper key on both ends.
    if kind in ("assignment", "assignment_done"):
        same_paper = _same_paper_pair(from_agent, to_agent)
        if not same_paper:
            return None
        if kind == "assignment":
            if not (from_agent.startswith("director::")
                    and (to_agent.startswith("critic::") or to_agent.startswith("critic-"))):
                return None
        else:  # assignment_done
            if not ((from_agent.startswith("critic::") or from_agent.startswith("critic-"))
                    and to_agent.startswith("director::")):
                return None
        if not thread_id:
            return None  # delegation must be threaded so the loop can close
    # Anti-pattern: broadcast spam (only certain kinds)
    if to_agent == "broadcast" and kind not in BROADCAST_OK_KINDS:
        return None
    # Anti-pattern: thread depth runaway
    if thread_id:
        depth = thread_depth(thread_id)
        if depth >= MAX_THREAD_DEPTH:
            return None

    # Per-tick emit cap (uses last 8 minutes ≈ tick window). Master is the
    # orchestrator and may emit many broadcast_notes for cross-paper links —
    # exempt it from the cap. worker::* is also exempt because workers fan
    # out per-packet `finding` notifications after each verify settles
    # (v3.1 intra-cluster vertical channel, 3 May akşam).
    if from_agent != "master::root" and not from_agent.startswith("worker::"):
        # NOTE julianday() compare: ts is stored as Python isoformat
        # ('2026-05-04T..+00:00') while sqlite datetime('now') returns
        # ' '-separated; raw string >= compare is broken because 'T' (0x54) >
        # ' ' (0x20) treats every same-day row as "recent". julianday parses
        # both formats correctly.
        with db.conn() as c:
            recent = c.execute(
                "SELECT COUNT(*) AS n FROM agent_messages "
                "WHERE from_agent=? "
                "AND julianday(ts) >= julianday(datetime('now', '-8 minutes')) "
                "AND archived_at IS NULL",
                (from_agent,),
            ).fetchone()
            if recent and recent["n"] >= PER_TICK_EMIT_CAP:
                return None

    refs_json = json.dumps(refs or [])
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO agent_messages (ts, from_agent, to_agent, thread_id, "
            "kind, priority, subject, body, refs, ttl_ticks) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (db.now(), from_agent, to_agent, thread_id, kind, priority,
             (subject or "")[:200], body, refs_json, ttl_ticks),
        )
        new_id = cur.lastrowid
        # v3.1 (3 May akşam): a `reply` with a thread_id closes prior messages
        # in that thread. Lets us see "director addressed every open critic
        # attack" in the digest without manual sweeps.
        # v3.2 (4 May): assignment_done plays the same role for delegation
        # threads — closes the open assignment on the critic-side.
        if kind in ("reply", "assignment_done") and thread_id:
            c.execute(
                "UPDATE agent_messages SET replied=1 "
                "WHERE thread_id=? AND id<>? AND replied=0",
                (thread_id, new_id),
            )
        return new_id


def inbox(agent_id: str, limit: int = 5, mark_read: bool = True) -> list[dict]:
    """Pull unread messages for an agent. Highest priority first, then newest.
    If mark_read, append agent to each row's read_by JSON list."""
    agent_id = _norm_agent(agent_id)
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM agent_messages "
            "WHERE (to_agent=? OR to_agent='broadcast') AND archived_at IS NULL "
            "ORDER BY CASE priority "
            "  WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 "
            "  WHEN 'normal' THEN 2 ELSE 3 END, ts DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
    out = [dict(r) for r in rows]
    if mark_read and out:
        with db.conn() as c:
            for r in out:
                read_by = set(json.loads(r["read_by"]) if r["read_by"] else [])
                if agent_id in read_by:
                    continue
                read_by.add(agent_id)
                c.execute(
                    "UPDATE agent_messages SET read_by=? WHERE id=?",
                    (json.dumps(sorted(read_by)), r["id"]),
                )
    return out


def thread_depth(thread_id: str) -> int:
    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM agent_messages WHERE thread_id=?",
            (thread_id,),
        ).fetchone()
    return row["n"] if row else 0


def archive_old() -> int:
    """Sweep replied or expired messages."""
    with db.conn() as c:
        cur = c.execute(
            "UPDATE agent_messages SET archived_at=? "
            "WHERE archived_at IS NULL AND "
            "(replied=1 OR julianday(ts) < julianday("
            "  datetime('now', '-' || (ttl_ticks * 5) || ' minutes')"
            "))",
            (db.now(),),
        )
        return cur.rowcount


def recent_active_pairs(window_min: int = 15) -> list[dict]:
    """For dashboard: which (from, to) pairs have message traffic recently?
    Returns list of {from, to, count, last_kind, last_priority, last_ts}."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT from_agent, to_agent, COUNT(*) AS cnt, "
            "MAX(ts) AS last_ts, "
            "(SELECT kind FROM agent_messages WHERE from_agent=m.from_agent "
            " AND to_agent=m.to_agent ORDER BY ts DESC LIMIT 1) AS last_kind, "
            "(SELECT priority FROM agent_messages WHERE from_agent=m.from_agent "
            " AND to_agent=m.to_agent ORDER BY ts DESC LIMIT 1) AS last_priority "
            "FROM agent_messages m "
            "WHERE archived_at IS NULL "
            "AND julianday(ts) >= julianday(datetime('now', '-' || ? || ' minutes')) "
            "GROUP BY from_agent, to_agent",
            (window_min,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- prompt-injection helpers ----------

def render_inbox(agent_id: str, limit: int = 5) -> str:
    """Markdown inbox block to prepend in brain prompts."""
    msgs = inbox(agent_id, limit=limit, mark_read=True)
    if not msgs:
        return "## inbox\n(no unread messages)\n"
    out = ["## inbox (top {} unread, priority-sorted)".format(len(msgs))]
    for m in msgs:
        prio_tag = f" [{m['priority']}]" if m["priority"] != "normal" else ""
        out.append(
            f"- **from {m['from_agent']}** → {m['kind']}{prio_tag}: "
            f"_{m['subject'] or '(no subject)'}_\n"
            f"  thread: `{m['thread_id'] or '—'}` · refs: {m['refs'] or '[]'}\n"
            f"  > {m['body'][:600]}"
        )
    return "\n".join(out) + "\n"


MAILBOX_FENCE_SPEC = (
    "## peer messaging (optional)\n"
    "If you want to message another brain, end your response with one or "
    "more fenced blocks:\n\n"
    "```mailbox\n"
    "to: <agent_id>           # director::pe, master::root, critic::a, broadcast\n"
    "kind: question           # see kinds list below\n"
    "priority: normal         # low|normal|high|urgent\n"
    "subject: <one line>\n"
    "thread: <optional id>    # if replying, reuse the thread id\n"
    "refs: <optional, comma packet ids>\n"
    "body: |\n"
    "  multi-line body, kept under ~1.5 KB\n"
    "```\n\n"
    "## kinds\n"
    "  - **standard**: ping | question | finding | reply | attack_notice | close | alert\n"
    "  - **delegation** (v3.2, 4 May intra-cluster):\n"
    "    - `assignment` (director::{paper} → critic[-focus]::{same paper}): "
    "      give your critic a specific target for its next tick — section, "
    "      claim, or focus angle. Body must include: (a) target spot "
    "      (section/equation/claim quote), (b) what to attack, (c) what "
    "      counts as 'task done'. Thread id REQUIRED. Critic answers with "
    "      `assignment_done` reusing the same thread.\n"
    "    - `assignment_done` (critic[-focus]::{paper} → director::{same paper}): "
    "      report back what you spawned (or 'no spawn this tick: <why>'). "
    "      Reuse the assignment's thread_id; runtime auto-closes the "
    "      original assignment.\n"
    "  - **governance** (v3, 3 May ikindi):\n"
    "    - `request_split` (director → master): propose splitting your "
    "      paper into N stand-alone papers. Body must list the new paper "
    "      keys + which sections go to each. Master decides.\n"
    "    - `split_approved` / `split_rejected` (master → director): master's "
    "      verdict on your split request, plus reasoning.\n"
    "    - `consult` (director ↔ director): lateral consultation with "
    "      another paper-cluster's director. Use when your paper needs "
    "      a result that lives in another cluster's gem pool, or when you "
    "      want to coordinate cross-paper structure.\n"
    "    - `consult_reply` (director → director): reply to a consult.\n\n"
    "Hard caps (silently dropped if exceeded): max 2 messages per tick; "
    "thread depth max 4; body max 2 KB; critic→critic forbidden; broadcast "
    "only with kind in {finding, close, alert, broadcast_note}; governance "
    "kinds restricted to the agent pairs above.\n"
)


_FENCE_RE = re.compile(r"```mailbox\s*\n(.*?)```", re.DOTALL)


def parse_and_emit_fences(text: str, from_agent: str, log) -> int:
    """Find ```mailbox``` blocks in `text`, parse, emit. Returns count emitted."""
    n = 0
    for m in _FENCE_RE.finditer(text):
        block = m.group(1)
        try:
            kv = _parse_kv_block(block)
        except Exception as e:
            log(f"[mailbox] parse fail by {from_agent}: {e}")
            continue
        to = kv.get("to", "").strip()
        kind = kv.get("kind", "").strip()
        if not to or not kind:
            log(f"[mailbox] skip (missing to/kind) by {from_agent}")
            continue
        priority = (kv.get("priority", "normal") or "normal").strip()
        subject = (kv.get("subject", "") or "").strip()
        body = kv.get("body", "").strip()
        thread_id = (kv.get("thread", "") or "").strip() or None
        refs_raw = (kv.get("refs", "") or "").strip()
        refs = [s.strip() for s in refs_raw.split(",") if s.strip()] if refs_raw else None
        rid = emit(from_agent, to, kind, subject, body,
                   thread_id=thread_id, refs=refs, priority=priority)
        if rid is not None:
            log(f"[mailbox] {from_agent} → {to} [{kind}/{priority}] #{rid}: {subject[:60]}")
            n += 1
        else:
            log(f"[mailbox] dropped by {from_agent} → {to} [{kind}] (cap/depth/kind reject)")
    return n


def _parse_kv_block(s: str) -> dict[str, Any]:
    """Lenient YAML-ish key:value parser. Supports `body: |` block scalar."""
    out: dict[str, str] = {}
    lines = s.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1; continue
        if ":" not in line:
            i += 1; continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if val == "|":
            # block scalar — collect indented lines until non-indented or EOF
            buf = []
            i += 1
            while i < len(lines) and (lines[i].startswith("  ") or not lines[i].strip()):
                buf.append(lines[i][2:] if lines[i].startswith("  ") else lines[i])
                i += 1
            out[key] = "\n".join(buf).strip()
            continue
        out[key] = val.strip().strip('"').strip("'")
        i += 1
    return out
