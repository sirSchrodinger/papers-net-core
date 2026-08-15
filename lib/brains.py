"""Shared utilities for master/director/critic brains.

Each brain returns structured JSON via a fenced ```json block. We parse
that, then apply the decisions: spawn packets, archive packets, update
director goals.
"""
from __future__ import annotations

import json
import re
import datetime as dt
from pathlib import Path
from typing import Any

from . import db
# v3.9.4 (8 Jul 2026): providers imported for the spawn tier gate / family
# check. Safe at module top: providers only imports toolguard (stdlib-only),
# no path back into brains.
from . import providers

ROOT = Path(__file__).resolve().parent.parent
PAPERS_DIR = ROOT / "papers"
DYNAMIC_DIR = ROOT / "packets"
PAPER_TEX_LIMIT = 12000
FINDINGS_LIMIT = 6        # per brain context, last N verified findings
PER_FINDING_CHARS = 1800


PAPER_LABELS = {
    "bsc": "Boundary-Substrate Cosmology",
    "pe": "Pinney–Ermakov isotonic equipartition",
    "a": "Smooth classification of orbit-averaged virial-equipartition",
    "b": "Universal Bohlin-natural quantum disparity",
    "c": "Bohlin cascade — double-well isotonic-Möbius",
}


def find_main_tex(target: Path) -> Path | None:
    candidates = ["main_v0_4.tex", "main.tex", "Paper_I.tex", "paper.tex"]
    for c in candidates:
        f = target / c
        if f.exists():
            return f
    for f in target.glob("*.tex"):
        return f
    return None


def truncate(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "\n…[truncated]"


def read_paper(paper: str) -> str:
    link = PAPERS_DIR / paper
    if not link.exists():
        return ""
    target = link.resolve()
    main_tex = find_main_tex(target)
    if not main_tex:
        return ""
    return truncate(main_tex.read_text(errors="replace"), PAPER_TEX_LIMIT)


def read_constitution(paper: str) -> str:
    """v3.4 (4 May): per-paper constitution.md (Sharma 2310.13548 + Bai 2212.08073).

    Each paper has a `papers/{key}/constitution.md` listing inviolable
    claims, paper-specific citation discipline, forbidden moves, and the
    acceptance bar. Director and critic both read it on every tick so the
    rules don't drift via persona-attention decay.
    """
    target = PAPERS_DIR / paper
    if target.is_symlink() or target.is_dir():
        const = target.resolve() / "constitution.md"
        if const.exists():
            return truncate(const.read_text(errors="replace"), 6000)
    fallback = PAPERS_DIR / paper / "constitution.md"
    if fallback.exists():
        return truncate(fallback.read_text(errors="replace"), 6000)
    return ""


def is_dream_mode() -> bool:
    """Local hour in [0, 8) → dream mode."""
    h = dt.datetime.now().hour
    return 0 <= h < 8


def active_paper_keys() -> list[str]:
    """v3 (3 May ikindi): dynamic active-paper list. Returns the paper
    keys for which a non-critic, non-referee director row exists with
    status='active'. Excludes paused / archived clusters (e.g. the BSC
    umbrella while it is bekletildi)."""
    from . import db as _db
    with _db.conn() as c:
        rows = c.execute(
            "SELECT paper FROM directors WHERE status='active' "
            "AND paper NOT LIKE '%-critic%' "
            "AND paper NOT LIKE '%-referee%' "
            "ORDER BY paper"
        ).fetchall()
    return [r["paper"] for r in rows]


def slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:32] or "packet"


def parse_json_block(text: str) -> dict | None:
    """Extract first ```json ... ``` fence and json.loads it. Returns None
    if no parseable block."""
    m = re.search(r"```json\s*(.*?)```", text, re.DOTALL)
    candidate = m.group(1).strip() if m else None
    if not candidate:
        # try first {...} object greedy
        m2 = re.search(r"\{.*\}", text, re.DOTALL)
        candidate = m2.group(0) if m2 else None
    if not candidate:
        return None
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        return None


def gather_verified_findings(paper: str) -> str:
    """Compact summary of recent verified findings for this paper."""
    out = ["## verified findings (recent)"]
    with db.conn() as c:
        rows = c.execute(
            "SELECT p.id, p.title, p.phase FROM packets p "
            "WHERE p.paper=? AND p.status='verified' "
            "ORDER BY p.updated_at DESC LIMIT ?",
            (paper, FINDINGS_LIMIT),
        ).fetchall()
    for r in rows:
        out.append(f"\n### {r['id']} — {r['title']} ({r['phase'] or 'no-phase'})")
        with db.conn() as c:
            run = c.execute(
                "SELECT result_path FROM runs WHERE packet_id=? AND role='primary' "
                "AND status='success' ORDER BY id DESC LIMIT 1",
                (r["id"],),
            ).fetchone()
        if run and run["result_path"]:
            f = ROOT / run["result_path"]
            if f.exists():
                out.append(truncate(f.read_text(errors="replace"), PER_FINDING_CHARS))
    return "\n".join(out)


def gather_open_packets(paper: str) -> str:
    out = ["## currently open packets (status snapshot)"]
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, type, status, title, assigned_to, verify_by, depends_on "
            "FROM packets WHERE paper=? AND status NOT IN ('verified','archived','failed') "
            "ORDER BY status, id",
            (paper,),
        ).fetchall()
    if not rows:
        out.append("- (no open packets)")
    for r in rows:
        out.append(
            f"- `{r['id']}` ({r['status']}, {r['type']}) — {r['title']}  "
            f"\n  assigned: {r['assigned_to']}; verify: {r['verify_by']}; deps: {r['depends_on'] or '—'}"
        )
    return "\n".join(out)


def gather_archived_topics(paper: str, limit: int = 80) -> str:
    """v3 (3 May ikindi): show the director the topics that have been
    asked-and-archived, so the same question is not re-spawned. Includes
    BOTH old v2 cleanup archives AND any future archives. Director must
    treat these titles as 'previously asked, do not re-ask'."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT type, title FROM packets "
            "WHERE paper=? AND status='archived' "
            "ORDER BY archived_at DESC LIMIT ?",
            (paper, limit),
        ).fetchall()
    if not rows:
        return ""
    out = [
        "## previously archived topics (DO NOT re-spawn — these were asked "
        "and archived; the questions are already in the history)"
    ]
    for r in rows:
        out.append(f"- ({r['type']}) {r['title']}")
    return "\n".join(out)


def gather_dead_end_topics(paper: str, min_hits: int = 2, max_attempts: int = 3) -> str:
    """v3.11 (2 Haz) — dead-end → creative-pivot signal.

    A topic is a DEAD END when the direct approach keeps failing: either the
    same topic_hash has accumulated >= min_hits failed/conflict packets, or a
    single packet on it has burned to attempts >= max_attempts. Re-spawning the
    identical claim just reopens the same loop (observed: conformal-bandit §3
    dual-role coupling theorem retracted 8×, attempts=3, over and over).

    We surface these so the director STOPS re-attempting the same claim and
    instead pivots creatively — a weaker-but-provable restatement, an
    orthogonal angle, or an honest null/limitation. This block does NOT kill
    anything; it only changes how the director thinks about the cluster."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT topic_hash, COUNT(*) AS n, MAX(attempts) AS att, "
            "       MAX(updated_at) AS last, "
            "       (SELECT title FROM packets p2 WHERE p2.topic_hash=p.topic_hash "
            "        AND p2.paper=p.paper AND p2.status IN ('failed','conflict') "
            "        ORDER BY p2.attempts DESC, p2.updated_at DESC LIMIT 1) AS rep_title "
            "FROM packets p "
            "WHERE paper=? AND status IN ('failed','conflict') "
            "      AND topic_hash IS NOT NULL AND topic_hash != '' "
            "      AND archived_at IS NULL "
            "GROUP BY topic_hash "
            "HAVING n >= ? OR att >= ? "
            "ORDER BY n DESC, att DESC LIMIT 20",
            (paper, min_hits, max_attempts),
        ).fetchall()
    if not rows:
        return ""
    out = [
        "## DEAD-END TOPICS (direct approach exhausted — PIVOT, do NOT re-spawn "
        "the same claim)",
        "These directions have repeatedly failed verification or stalled in "
        "conflict at max attempts. Re-proposing the identical theorem/claim "
        "re-opens the same loop and wastes the tick. For any cluster below you "
        "MUST do ONE of: (a) restate as a WEAKER but actually-provable claim; "
        "(b) attack from an ORTHOGONAL angle (different method, weaker "
        "assumption, numerical-only evidence); or (c) convert it into an "
        "HONEST null/limitation the paper states plainly. Banging the same "
        "claim again is forbidden.",
    ]
    for r in rows:
        title = (r["rep_title"] or "(untitled)").strip()
        out.append(f"- [{r['n']}× fail/conflict, attempts={r['att']}] {title}")
    return "\n".join(out)


def write_packet_md(
    pid: str, paper: str, phase: str, ptype: str, title: str,
    assigned_to: str, verify_by: str, depends_on: str,
    body: str, parent: str = "", spawned_by: str = "",
) -> str:
    """Write packet .md to packets/{paper}/_dynamic/ and register in DB."""
    rel_dir = f"packets/{paper}/_dynamic"
    abs_dir = ROOT / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"{rel_dir}/{pid}.md"
    abs_path = ROOT / rel_path
    fm = (
        "---\n"
        f"title: \"{title.replace(chr(34), chr(39))}\"\n"
        f"paper: {paper}\n"
        f"phase: {phase}\n"
        f"type: {ptype}\n"
        f"assigned_to: {assigned_to}\n"
        f"verify_by: {verify_by}\n"
        f"depends_on: {depends_on}\n"
        f"spawned_by: {spawned_by}\n"
        f"parent: {parent}\n"
        "---\n"
    )
    abs_path.write_text(fm + body.strip() + "\n")
    return rel_path


def register_packet(
    pid: str, paper: str, phase: str, ptype: str, title: str,
    rel_path: str, assigned_to: str, verify_by: str = "",
    depends_on: str = "", parent: str = "", spawned_by: str = "",
) -> bool:
    """Insert packet into DB. Returns False if id collision."""
    if db.get_packet(pid):
        return False
    ts = db.now()
    with db.conn() as c:
        c.execute(
            "INSERT INTO packets (id, paper, phase, type, title, prompt_path, "
            "assigned_to, depends_on, verify_by, parent_packet_id, spawned_by, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, paper, phase, ptype, title, rel_path, assigned_to,
             depends_on, verify_by, parent or None, spawned_by, ts, ts),
        )
    return True


def gen_packet_id(paper: str, prefix: str, slug: str) -> str:
    """Make a unique packet id like 'bsc-d-1746812345-attack-w'."""
    ts = int(dt.datetime.now().timestamp())
    return f"{paper}-{prefix}-{ts}-{slug}"[:80]


# v3.6.2 auto-link causality. Empirical: directors / critics fill `depends_on`
# only ~9% of the time, leaving the dependency graph mostly empty even when
# spawns clearly reference earlier packets in their rationale. The pattern
# below matches our gen_packet_id format and is used to backfill `parent` /
# `depends_on` from rationale + assignment context BEFORE the spawn insert.
PACKET_ID_RE = re.compile(
    r'\b(?:bsc-postulates|bsc-relic|bsc-perturbations|bsc|pe|[abc])'
    r'-d-\d{10}-[a-z0-9-]+'
)


def extract_packet_refs(text: str, paper: str | None = None) -> list[str]:
    """Return ordered, deduped list of packet IDs mentioned in text.
    Same-paper matches come first when `paper` is given."""
    if not text:
        return []
    seen: list[str] = []
    for m in PACKET_ID_RE.finditer(text):
        pid = m.group(0).strip(" -.,;:()[]")
        if pid not in seen:
            seen.append(pid)
    if paper:
        same = [p for p in seen if p.startswith(f"{paper}-")]
        other = [p for p in seen if not p.startswith(f"{paper}-")]
        return same + other
    return seen


def auto_link_spawn(sp: dict, paper: str, context_text: str) -> None:
    """Mutate sp dict to fill `parent` and `depends_on` from packet IDs
    found in context_text. Idempotent; does nothing if both fields are
    already non-empty.

    Causality fields fill rate was 9.1% across active packets — the LLM
    rarely echoes `depends_on` even when the spawn body cites parent
    packets verbatim. This backfill closes the gap so the gem-classifier
    has a real dependency signal."""
    if sp.get("parent") and sp.get("depends_on"):
        return
    refs = extract_packet_refs(context_text, paper)
    if not refs:
        return
    if not sp.get("parent"):
        sp["parent"] = refs[0]
    if not sp.get("depends_on"):
        sp["depends_on"] = ",".join(refs[:5])


def record_decision(decision_type: str, target: str | None, reasoning: str, applied: bool = True) -> None:
    with db.conn() as c:
        c.execute(
            "INSERT INTO master_decisions (ts, decision_type, target, reasoning, applied) "
            "VALUES (?, ?, ?, ?, ?)",
            (db.now(), decision_type, target, reasoning, 1 if applied else 0),
        )


def _emit_packet_pending(pid: str, paper: str) -> None:
    """Emit packet_pending event after a successful spawn so the dispatcher
    sees fresh work without waiting for the next director tick."""
    try:
        from . import events as ev
        ev.emit("packet_pending", paper=paper, packet_id=pid)
    except Exception:
        pass


def apply_spawns(spawns: list[dict], paper: str, spawned_by: str, log) -> int:
    """Validate and create new packets from a spawn-decision list.

    Provider-diversity gate: a spawn whose primary == verifier (same provider)
    is rejected.
    """
    n = 0
    for sp in spawns:
        try:
            title = (sp.get("title") or "").strip()
            ptype = (sp.get("type") or "compute").strip()
            assigned_to = (sp.get("assigned_to") or "").strip()
            verify_by = (sp.get("verify_by") or "").strip()
            depends_on = (sp.get("depends_on") or "").strip()
            phase = (sp.get("phase") or "").strip()
            body = (sp.get("body") or sp.get("prompt") or "").strip()
            parent = (sp.get("parent") or "").strip()
            if not title or not body or not assigned_to:
                log(f"  skip spawn (missing title/body/assigned_to): {sp.get('title','?')}")
                continue
            slug = slugify(title)
            # v3.9.4 (8 Jul 2026): tier gate — resolve every target at spawn
            # time instead of execution time. Kills two live failure classes:
            #   1. Sonnet/Haiku smuggled into primary/verify via director drift
            #      ('anthropic:claude-sonnet-4-...' resolves under claude_sub
            #      to real Sonnet) despite the owner's ban → force fresh_opus.
            #   2. Unresolvable targets ('model', bare 'deepseek') that used to
            #      register anyway and rot as zombie packets → reject here.
            try:
                # assigned_to can be a comma-list (discussion participants,
                # see director.py) — gate each element, like verify_by below.
                a_parts = [x.strip() for x in assigned_to.split(",") if x.strip()]
                a_gated = [_tier_gate_target(a) for a in a_parts]
                if a_gated != a_parts:
                    for _orig, _new in zip(a_parts, a_gated):
                        if _new != _orig:
                            log(f"  [tier_gate] {slug}: {_orig} -> {_new}")
                    assigned_to = ",".join(a_gated)
                v_parts = [x.strip() for x in verify_by.split(",") if x.strip()]
                v_gated = [_tier_gate_target(v) for v in v_parts]
                if v_gated != v_parts:
                    for _orig, _new in zip(v_parts, v_gated):
                        if _new != _orig:
                            log(f"  [tier_gate] {slug}: {_orig} -> {_new}")
                    verify_by = ",".join(v_gated)
            except ValueError as e:
                log(f"  skip spawn (unresolvable_target: {e}): {title}")
                continue
            surviving = _provider_diverse(assigned_to, verify_by, slug, log)
            if surviving is None:
                log(f"  skip spawn (no provider diversity): {title}")
                continue
            verify_by = surviving
            # claude_sub:fresh_opus is the PREFERRED brain (lowest hallucination,
            # abundant Max quota). Rotate away ONLY when the live 5h Claude window
            # is genuinely choked — NOT a hardcoded block. (The old 4-May "blocked
            # until Saturday" gate was stale and starved Opus for weeks; 2026-06-01.)
            if assigned_to.startswith("claude_sub:") or verify_by.startswith("claude_sub:"):
                from . import usage as _usage
                if _usage.is_choked("claude_sub"):
                    log(f"  skip spawn (claude_sub 5h window choked — rotating to cheap): {title}")
                    continue
            pid = sp.get("id") or gen_packet_id(paper, "d", slug)
            rel = write_packet_md(
                pid, paper, phase, ptype, title,
                assigned_to, verify_by, depends_on, body,
                parent=parent, spawned_by=spawned_by,
            )
            if register_packet(pid, paper, phase, ptype, title, rel,
                               assigned_to, verify_by, depends_on,
                               parent=parent, spawned_by=spawned_by):
                log(f"  spawn ✓ {pid} ({ptype}, {assigned_to})")
                record_decision("spawn", pid, f"by {spawned_by}: {title}")
                _emit_packet_pending(pid, paper)
                n += 1
            else:
                log(f"  skip spawn (id collision): {pid}")
        except Exception as e:
            log(f"  spawn failed: {e}")
    return n


# v3.9.4 (8 Jul 2026): Sonnet/Haiku ban was only prompt text in director.py —
# 29 Sonnet primaries ran in 30 days anyway. Enforce it in code.
_BANNED_CLAUDE_TIERS = ("sonnet", "haiku")


def _tier_gate_target(target: str) -> str:
    """Resolve one spawn target; enforce the owner's Anthropic-tier ban.

    Raises ValueError (from providers.resolve) if the target is unresolvable —
    caller rejects the spawn, preventing zombie packets. A claude_sub target
    that resolves to sonnet/haiku is rewritten to fresh_opus; everything else
    passes through with its original string (worker resolves again at run
    time, so canonicalizing here is unnecessary churn)."""
    prov, model, _ = providers.resolve(target)
    # v3.9.5 (8 Jul 2026): owner retired OpenRouter (cost) — OFFLINE_PROVIDERS
    # is the single switch; spawns targeting an offline provider are rejected
    # here so they never become choke-looping packets.
    from . import usage as _usage
    if prov in _usage.OFFLINE_PROVIDERS:
        raise ValueError(f"provider offline/retired: {prov} (target {target})")
    if prov == "claude_sub" and any(t in model.lower() for t in _BANNED_CLAUDE_TIERS):
        return "claude_sub:fresh_opus"
    return target


def _family(prov: str, model: str) -> str:
    """Canonical model family for the diversity gate. The provider string IS
    the family, EXCEPT openrouter, which is a transport, not a family: gpt-*
    routed through openrouter is still OpenAI judgment (mirrors usage.py
    v3.9.2, which counts openrouter gpt-* inside the openai quota)."""
    if prov == "openrouter" and model.lower().startswith(("gpt", "openai/")):
        return "openai"
    return prov


def _provider_diverse(assigned_to: str, verify_by: str, slug: str, log) -> str | None:
    """Family-disjoint verifier gate (v3.9.4, 8 Jul 2026).

    The old check compared raw provider prefixes and passed if ANY single
    verifier differed — so 'claude:opus' vs 'claude_sub:fresh_opus' counted
    as diverse (both Anthropic). Now every target is resolved to a canonical
    family; same-family verifiers are DROPPED, and at least one cross-family
    verifier must survive. Returns the surviving verify_by string (unchanged
    object when nothing was dropped), or None → caller rejects the spawn.
    Callers must run _tier_gate_target first so resolve() cannot raise here.
    """
    if not verify_by:
        return verify_by  # discussion-type packets often skip verify
    # assigned_to can be a comma-list (discussion participants) — a verifier
    # sharing a family with ANY participant is dropped, mirroring the old
    # set-difference over every comma element.
    a_fams = {_family(*providers.resolve(a.strip())[:2])
              for a in assigned_to.split(",") if a.strip()}
    parts = [x.strip() for x in verify_by.split(",") if x.strip()]
    kept = []
    for v in parts:
        v_fam = _family(*providers.resolve(v)[:2])
        if v_fam in a_fams:
            log(f"  [family_drop] {slug}: verifier {v} shares family "
                f"'{v_fam}' with primary {assigned_to}")
            continue
        kept.append(v)
    if not kept:
        return None
    return verify_by if kept == parts else ",".join(kept)


def apply_kills(kills: list[str], reason_prefix: str, log) -> int:
    n = 0
    for pid in kills:
        p = db.get_packet(pid)
        if not p:
            log(f"  kill skip (not found): {pid}")
            continue
        if p["status"] in ("verified", "archived", "failed"):
            log(f"  kill skip (already {p['status']}): {pid}")
            continue
        db.archive_packet(pid, f"{reason_prefix}")
        record_decision("kill", pid, reason_prefix)
        log(f"  kill ✓ {pid}")
        n += 1
    return n
