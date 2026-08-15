"""Strategist policy + per-packet priority scoring.

Single priority score per packet (CFS-style weighted fair queueing + EDF
flavour from the dependents term). Aging prevents starvation. Provider
reputation decays the score for flaky providers.

The strategist (Day 4) sets the WEIGHTS; this module APPLIES them.
"""
from __future__ import annotations

import json
import datetime as dt
from typing import Any

from . import db


# Default weights — tuned to put critic attacks and master-focused papers
# on top while still letting age rescue old work from starvation.
DEFAULT_WEIGHTS = {
    "master_focus": 3.0,        # paper appears in current master priority
    "critic_attack": 4.0,       # packet was spawned by a critic (attack)
    "blocks_others": 2.0,       # per pending dependent that this unblocks
    "age_per_hour": 0.5,        # additive per hour since created (anti-starvation)
    "info_gain": 1.5,           # estimated novelty (1 / (1 + similar_count))
    "cost_per_dollar": -0.5,    # subtractive: cheaper packets prioritised
    "reputation_decay": -2.0,   # subtractive per-fraction provider failure rate
    "in_dream_mode": 0.5,       # gentle bump for hot work during night dreams
    "provider_choke_penalty": -3.0,   # subtractive: if assigned provider is warn/throttle/halt
    "eig_boost": 2.0,           # v3.6: semantic novelty × log(1+dependents) × 1/(1+attempts)
}

DEFAULT_PAPER_FOCUS = {
    # 1.0 = neutral; >1.0 = master focuses here; <1.0 = backgrounded
    "bsc": 1.0, "pe": 1.0, "a": 1.0, "b": 1.0, "c": 1.0,
}

CLASS_BANDS = [
    # (lower_score, class_label, pool)  — ordered high to low
    (8.0,  "urgent",    "critical"),
    (4.0,  "high",      "normal"),
    (1.0,  "normal",    "normal"),
    (0.0,  "low",       "scavenger"),
    (-99., "scavenger", "scavenger"),
]


def current() -> dict:
    """Active policy. Returns dict with weights/paper_focus/director_modes.
    Falls back to defaults if no policy row exists yet."""
    with db.conn() as c:
        row = c.execute(
            "SELECT * FROM strategist_policy "
            "WHERE expires_at >= datetime('now') "
            "ORDER BY set_at DESC LIMIT 1"
        ).fetchone()
    if not row:
        return {
            "weights": dict(DEFAULT_WEIGHTS),
            "paper_focus": dict(DEFAULT_PAPER_FOCUS),
            "director_modes": {},
            "rationale": "(default — no strategist policy yet)",
            "set_at": None, "expires_at": None,
        }
    return {
        "weights": _safe_json(row["weights"], DEFAULT_WEIGHTS),
        "paper_focus": _safe_json(row["paper_focus"], DEFAULT_PAPER_FOCUS),
        "director_modes": _safe_json(row["director_modes"], {}),
        "rationale": row["rationale"] or "",
        "set_at": row["set_at"], "expires_at": row["expires_at"],
    }


def _next_aligned_slot_iso(floor_min: int = 1435, slot_min: int = 1440) -> str:
    """Next clock-aligned slot (UTC) at least `floor_min` minutes from now.

    v3.6.2 emergency (4 May 13:30 UTC): claude_sub Opus weekly cap at 95.6%
    (239/250 calls). Strategist runs ONCE per 24h until Saturday refresh,
    aligned to UTC midnight. After refresh, can revert to 720/720 (12h).
    """
    import datetime as _dt
    now = _dt.datetime.utcnow()
    earliest = now + _dt.timedelta(minutes=floor_min)
    aligned_minute = (earliest.minute // slot_min) * slot_min
    aligned = earliest.replace(minute=aligned_minute, second=0, microsecond=0)
    if aligned <= earliest:
        aligned += _dt.timedelta(minutes=slot_min)
    return aligned.strftime("%Y-%m-%d %H:%M:%S")


def set_policy(weights: dict, paper_focus: dict, director_modes: dict,
               rationale: str = "", min_persist_minutes: int = 30) -> int:
    """Strategist publishes a new policy. Locked until next clock-aligned 30dk
    slot (XX:00 / XX:30) — `min_persist_minutes` parametresi vestigial, korundu
    backward-compat için ama yok sayılıyor."""
    expires_at = _next_aligned_slot_iso()
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO strategist_policy "
            "(set_at, expires_at, weights, paper_focus, director_modes, rationale) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (db.now(), expires_at,
             json.dumps(weights), json.dumps(paper_focus),
             json.dumps(director_modes), rationale),
        )
        return cur.lastrowid


def locked_by_persist(pol: dict | None = None) -> bool:
    """True if current policy is still within its min_persist window."""
    pol = pol or current()
    exp = pol.get("expires_at")
    if not exp:
        return False
    try:
        t = dt.datetime.fromisoformat(exp.replace("Z", "+00:00")) if "T" in exp else \
            dt.datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return False
    return t > dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


# ---------- per-packet scoring ----------

def score_packet(packet: dict, pol: dict | None = None,
                 dream: bool = False) -> float:
    """Pure function. Returns the priority score for one packet."""
    pol = pol or current()
    w = pol["weights"]
    pf = pol["paper_focus"]

    # base components
    s_master = w["master_focus"] * float(pf.get(packet["paper"], 1.0))
    s_critic = w["critic_attack"] * (1.0 if (packet.get("spawned_by") or "").startswith("critic:") else 0.0)
    s_blocks = w["blocks_others"] * _count_pending_dependents(packet["id"])
    s_age = w["age_per_hour"] * _hours_since(packet.get("created_at"))
    s_info = w["info_gain"] * _estimated_info_gain(packet)
    s_cost = w["cost_per_dollar"] * _predicted_cost(packet)
    s_rep = w["reputation_decay"] * _provider_failure_rate(packet.get("assigned_to"))
    s_dream = w["in_dream_mode"] * (1.0 if dream else 0.0)
    s_choke = w.get("provider_choke_penalty", -3.0) * _provider_choke_factor(packet.get("assigned_to"))
    # v3.6: EIG-style boost (semantic novelty × dependents × uncertainty)
    s_eig = w.get("eig_boost", 0.0) * _eig_boost(packet)

    return (s_master + s_critic + s_blocks + s_age + s_info + s_cost
            + s_rep + s_dream + s_choke + s_eig)


def _provider_choke_factor(assigned_to: str | None) -> float:
    """0.0 (ok) → 1.0 (halt). Multiplied by negative weight = subtractive.
    Pushes choked-provider packets to the bottom of the queue."""
    if not assigned_to or ":" not in assigned_to:
        return 0.0
    try:
        from . import usage as _u
        prov = assigned_to.split(",")[0].strip().split(":", 1)[0]
        st = _u.state(prov)
        return {"ok": 0.0, "warn": 0.4, "throttle": 0.8, "halt": 1.5}.get(st, 0.0)
    except Exception:
        return 0.0


def class_for_score(score: float) -> tuple[str, str]:
    """Bucket a numeric score into (priority_class, pool)."""
    for lo, cls, pool in CLASS_BANDS:
        if score >= lo:
            return cls, pool
    return "scavenger", "scavenger"


def recompute_packet(pid: str, pol: dict | None = None, dream: bool = False) -> float:
    """Recompute and persist priority_score + priority_class for one packet."""
    pol = pol or current()
    p = db.get_packet(pid)
    if not p:
        return 0.0
    s = score_packet(dict(p), pol, dream=dream)
    cls, _pool = class_for_score(s)
    with db.conn() as c:
        c.execute(
            "UPDATE packets SET priority_score=?, priority_class=?, updated_at=? WHERE id=?",
            (s, cls, db.now(), pid),
        )
    return s


def recompute_all_pending(pol: dict | None = None, dream: bool = False) -> int:
    """Sweep all pending+conflict packets, recompute their priority. Cheap (~ms)."""
    pol = pol or current()
    n = 0
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM packets WHERE status IN ('pending', 'conflict')"
        ).fetchall()
    for r in rows:
        s = score_packet(dict(r), pol, dream=dream)
        cls, _ = class_for_score(s)
        with db.conn() as c:
            c.execute(
                "UPDATE packets SET priority_score=?, priority_class=? WHERE id=?",
                (s, cls, r["id"]),
            )
        n += 1
    return n


# ---------- internal helpers ----------

def _safe_json(s: str | None, default: dict) -> dict:
    if not s:
        return dict(default)
    try:
        out = json.loads(s)
        return out if isinstance(out, dict) else dict(default)
    except Exception:
        return dict(default)


def _count_pending_dependents(pid: str) -> int:
    """How many pending packets have this one in their depends_on?"""
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, depends_on FROM packets "
            "WHERE status IN ('pending','conflict','primary_done','verifying') "
            "AND depends_on LIKE ?",
            (f"%{pid}%",),
        ).fetchall()
    n = 0
    for r in rows:
        deps = {d.strip() for d in (r["depends_on"] or "").split(",") if d.strip()}
        if pid in deps:
            n += 1
    return n


def _hours_since(ts: str | None) -> float:
    if not ts:
        return 0.0
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return 0.0
    return max(0.0, (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 3600.0)


def _estimated_info_gain(packet: dict) -> float:
    """Cheap novelty heuristic. Real EPIG-grade Bayesian active learning is
    overkill; this captures 80% of the value at 1% complexity. Computes
    1 / (1 + count_of_verified_findings_with_same_topic_hash_in_paper).
    """
    paper = packet.get("paper")
    th = packet.get("topic_hash")
    if not paper or not th:
        return 1.0
    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM packets "
            "WHERE paper=? AND topic_hash=? AND status='verified'",
            (paper, th),
        ).fetchone()
    return 1.0 / (1.0 + (row["n"] if row else 0))


# v3.6 (Katman 3) — EIG-style packet ordering enrichment.
# Reference: Lindley 1956 / Chaloner & Verdinelli 1995 expected information
# gain; we use cheap proxies that match the spirit without a full Bayesian
# belief model.
#
# eig_score combines three signals beyond the existing _estimated_info_gain:
#   - semantic novelty: 1 - max_cos(this packet, existing verified findings)
#                        on the SAME paper (topic_hash misses paraphrases;
#                        embedding catches them). 1.0 = brand-new direction.
#   - dependents_factor: log(1 + n_pending_dependents). Re-using the
#                        existing dependent count, but with diminishing
#                        returns so a packet blocking 20 others doesn't
#                        starve everything else.
#   - belief_uncertainty: 1.0 if this is a fresh attempt (attempts==0);
#                        decays as attempts climb (we already know more).
#
# Returned in [0, 3+] approximately — tuneable via weight `eig_boost`.

EIG_NOVELTY_K = 12        # how many recent verified packets to compare against


def _semantic_novelty(packet: dict) -> float:
    """1 - max_cosine between this packet's title+body excerpt and the K
    most-recent verified packets in the same paper. Cached embedding lookup;
    soft-fails to 1.0 if embeddings unavailable."""
    paper = packet.get("paper")
    if not paper:
        return 1.0
    txt = ((packet.get("title") or "") + "\n" + (packet.get("notes") or ""))[:500]
    if not txt.strip():
        return 1.0
    try:
        from . import embeddings as _emb
        q = _emb.embed(txt)
        if q is None:
            return 1.0
        with db.conn() as c:
            rows = c.execute(
                "SELECT title, COALESCE(notes,'') AS notes FROM packets "
                "WHERE paper=? AND status='verified' AND archived_at IS NULL "
                "ORDER BY updated_at DESC LIMIT ?",
                (paper, EIG_NOVELTY_K),
            ).fetchall()
        if not rows:
            return 1.0
        peers = [((r["title"] or "") + "\n" + (r["notes"] or ""))[:500]
                 for r in rows]
        peer_vecs = _emb.embed_many(peers)
        max_cos = 0.0
        for v in peer_vecs:
            if v is None:
                continue
            c = _emb.cosine(q, v)
            if c > max_cos:
                max_cos = c
        return max(0.0, 1.0 - max_cos)
    except Exception:
        return 1.0


def _eig_boost(packet: dict) -> float:
    """EIG-2 (v3.6.1) cheap Bayesian-flavor proxy. Higher = more expected
    information from running this packet now.

    Components:
      - semantic novelty: 1 - max_cos(this packet, recent verified findings)
      - dependents factor: log2(1+n_pending_dependents)
      - belief uncertainty: 1/(1+attempts) — repeats lose value
      - claim criticality (NEW): packets attacking inviolable claims (per
        constitution) get a 1.5× multiplier — these are higher EIG because
        their resolution outcome moves the paper's belief state most.
      - cross-paper evidence (NEW): if this packet's title/topic matches a
        recent related-edge or peer-director consult, +0.3 boost — we
        learn more by resolving things peers are also asking about.
    """
    import math as _math
    semantic = _semantic_novelty(packet)
    dependents = _count_pending_dependents(packet["id"]) if packet.get("id") else 0
    dep_factor = _math.log1p(dependents) / _math.log(2)
    attempts = int(packet.get("attempts", 0) or 0)
    uncertainty = 1.0 / (1.0 + attempts)
    base = semantic * (1.0 + 0.5 * dep_factor) * uncertainty

    # Criticality: attack/retract/section-cut packets touch load-bearing
    # claims; spawn whitelist `address-critic` signals constitution-relevant
    # work. These packets resolve the largest belief-state moves.
    title = (packet.get("title") or "").lower()
    is_critical = (
        title.startswith("attack:") or title.startswith("address-critic")
        or "retract" in title or "section-cut" in title
    )
    crit_mult = 1.5 if is_critical else 1.0

    # Cross-paper salience: title or topic_hash matches recent related-edge
    # subject. Cheap query — one DB lookup.
    cross_boost = 0.0
    if packet.get("paper") and title:
        try:
            with db.conn() as c:
                row = c.execute(
                    "SELECT 1 FROM agent_messages "
                    "WHERE kind='broadcast_note' AND from_agent='master::root' "
                    "AND archived_at IS NULL "
                    "AND julianday(ts) >= julianday(datetime('now','-2 hours')) "
                    "AND lower(subject) LIKE ?  LIMIT 1",
                    ('%' + title[:40] + '%',),
                ).fetchone()
                if row:
                    cross_boost = 0.3
        except Exception:
            pass

    return base * crit_mult + cross_boost


def _predicted_cost(packet: dict) -> float:
    """Avg observed cost of this packet's assigned_to provider in last 24h."""
    target = (packet.get("assigned_to") or "").split(",")[0].strip()
    if not target or ":" not in target:
        return 0.05
    prov, _ = target.split(":", 1)
    with db.conn() as c:
        row = c.execute(
            "SELECT AVG(cost_usd) AS c FROM runs "
            "WHERE provider=? AND julianday('now') - julianday(started_at) <= 1.0 "
            "AND status='success'",
            (prov,),
        ).fetchone()
    return float(row["c"]) if row and row["c"] is not None else 0.05


def _provider_failure_rate(assigned_to: str | None) -> float:
    """Last-hour failure rate for the primary provider. 0..1."""
    if not assigned_to or ":" not in assigned_to:
        return 0.0
    prov = assigned_to.split(",")[0].strip().split(":", 1)[0]
    with db.conn() as c:
        row = c.execute(
            "SELECT "
            "  SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS f, "
            "  COUNT(*) AS n FROM runs "
            "WHERE provider=? AND julianday('now') - julianday(started_at) <= 1.0/24.0",
            (prov,),
        ).fetchone()
    n = row["n"] or 0
    if n < 3:
        return 0.0
    return float(row["f"] or 0) / float(n)
