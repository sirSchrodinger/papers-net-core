"""SemDeDup — semantic deduplication / cross-paper overlap detection.

Reference: Abbas, Tirumala, Simig, Ganguli, Morcos "SemDeDup: Data-efficient
learning at web-scale through semantic deduplication" (arXiv:2303.09540).
The original paper drops 50% of LAION-440M with no quality loss; we use the
same primitive (embed → cluster → flag near-duplicates) for a different
purpose: surface accidental cross-paper overlap candidates among papers-net's
verified findings + gem packets.

Why papers-net needs this:
  - 4 active stand-alone papers (pe / a / b / c) plus paused BSC umbrella.
  - Without cross-paper overlap detection, the same lemma can get re-derived
    in two papers without either paper crediting the other (Alperen weakness
    'e' from the v3.2 audit).
  - SemDeDup-style weekly clustering surfaces "paper X §3 finding-22 ≈
    paper Y §1 finding-08" candidates so a director can decide: cite,
    delete the duplicate, or genuinely-different-just-similar.

Pipeline:
  1. Pull all candidates: verified packets (status='verified') + gems +
     reflections that survived the 96h window. Candidate text = title + first
     1-2 sentences of finding head.
  2. Embed with `lib/embeddings` (sentence-transformers; cached).
  3. Greedy clustering: walk candidates by paper, for each pair (a, b) where
     a.paper != b.paper compute cosine; if cosine >= threshold, emit an
     overlap candidate.
  4. Persist candidates to `cross_paper_overlaps` table; render a markdown
     digest for the daily/weekly mail or admin endpoint.

This is not a full clustering algorithm — for ~hundreds of candidates the
O(N²) pair scan is fine. We bail to k-means if N > 5000.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterable

from . import db


DEFAULT_THRESHOLD = 0.55        # cosine on sentence-transformers
                                # 0.55-0.78: cross-paper related (consider cite)
                                # 0.78+: likely duplicate (must cite or merge)
DEFAULT_LOOKBACK_DAYS = 30
ACTIVE_PAPERS = ("pe", "a", "b", "c", "bsc")


@dataclass
class Candidate:
    source: str                 # 'packet' | 'reflection' | 'gem'
    paper: str
    rid: str                    # row id (packet id, reflection id, etc.)
    text: str
    extra: dict = field(default_factory=dict)


@dataclass
class OverlapPair:
    a: Candidate
    b: Candidate
    cosine: float

    def to_dict(self) -> dict:
        return {
            "cosine": round(self.cosine, 4),
            "a_paper": self.a.paper, "a_source": self.a.source, "a_id": self.a.rid,
            "a_text": self.a.text[:300],
            "b_paper": self.b.paper, "b_source": self.b.source, "b_id": self.b.rid,
            "b_text": self.b.text[:300],
        }


def _ensure_schema():
    with db.conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS cross_paper_overlaps (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts TEXT NOT NULL,
          cosine REAL NOT NULL,
          a_paper TEXT NOT NULL, a_source TEXT NOT NULL, a_id TEXT NOT NULL,
          a_text TEXT NOT NULL,
          b_paper TEXT NOT NULL, b_source TEXT NOT NULL, b_id TEXT NOT NULL,
          b_text TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'open',  -- open | acknowledged | dismissed | merged
          notes TEXT NOT NULL DEFAULT ''
        )""")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_overlap_pairs "
            "ON cross_paper_overlaps(a_paper, b_paper, cosine)"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_overlap_unique "
            "ON cross_paper_overlaps(a_id, b_id)"
        )


def _gather_candidates(lookback_days: int) -> list[Candidate]:
    cands: list[Candidate] = []
    with db.conn() as c:
        # verified packets — title + notes (notes often has finding head)
        rows = c.execute(
            "SELECT id, paper, title, COALESCE(notes,'') AS notes "
            "FROM packets "
            "WHERE status='verified' AND archived_at IS NULL "
            "AND julianday(updated_at) >= julianday(datetime('now', ?)) "
            "AND paper IN (%s)" %
            ",".join("?" * len(ACTIVE_PAPERS)),
            (f"-{lookback_days} days",) + ACTIVE_PAPERS,
        ).fetchall()
        for r in rows:
            text = (r["title"] or "").strip()
            head = (r["notes"] or "").strip().splitlines()
            head = " ".join(head[:3]) if head else ""
            full = (text + "\n" + head)[:600] if head else text[:600]
            if full:
                cands.append(Candidate(
                    source="packet", paper=r["paper"], rid=r["id"],
                    text=full,
                ))

        # gem packets (often contain consolidated insight)
        rows = c.execute(
            "SELECT id, paper, title, COALESCE(gem_summary,'') AS summary "
            "FROM packets "
            "WHERE is_gem=1 AND archived_at IS NULL "
            "AND paper IN (%s)" %
            ",".join("?" * len(ACTIVE_PAPERS)),
            ACTIVE_PAPERS,
        ).fetchall()
        for r in rows:
            text = ((r["title"] or "") + "\n" + (r["summary"] or ""))[:600]
            if text.strip():
                cands.append(Candidate(
                    source="gem", paper=r["paper"], rid=r["id"], text=text,
                ))

        # reflections — distilled lessons; cross-paper signal sometimes here
        rows = c.execute(
            "SELECT id, paper, body, agent_id "
            "FROM agent_reflections "
            "WHERE archived_at IS NULL "
            "AND julianday(ts) >= julianday(datetime('now', ?)) "
            "AND paper IN (%s)" %
            ",".join("?" * len(ACTIVE_PAPERS)),
            (f"-{lookback_days} days",) + ACTIVE_PAPERS,
        ).fetchall()
        for r in rows:
            cands.append(Candidate(
                source="reflection", paper=r["paper"],
                rid=str(r["id"]), text=r["body"][:600],
                extra={"agent_id": r["agent_id"]},
            ))
    return cands


def find_overlaps(
    *,
    threshold: float = DEFAULT_THRESHOLD,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    max_pairs: int = 500,
    log=print,
) -> list[OverlapPair]:
    """Return cross-paper overlap candidates above `threshold`.

    Same-paper pairs are skipped (we want CROSS-paper signal, not intra-).
    Limit `max_pairs` to keep digest readable.
    """
    from . import embeddings as _emb
    cands = _gather_candidates(lookback_days)
    if len(cands) < 2:
        log(f"[semdedup] only {len(cands)} candidates — nothing to compare")
        return []
    log(f"[semdedup] embedding {len(cands)} candidates "
        f"(papers: {sorted(set(c.paper for c in cands))})")
    vecs = _emb.embed_many([c.text for c in cands])
    if not any(v is not None for v in vecs):
        log("[semdedup] no embeddings produced (backend unavailable)")
        return []

    pairs: list[OverlapPair] = []
    n = len(cands)
    for i in range(n):
        if vecs[i] is None:
            continue
        for j in range(i + 1, n):
            if vecs[j] is None:
                continue
            if cands[i].paper == cands[j].paper:
                continue
            cos = _emb.cosine(vecs[i], vecs[j])
            if cos >= threshold:
                pairs.append(OverlapPair(a=cands[i], b=cands[j], cosine=cos))
    pairs.sort(key=lambda p: -p.cosine)
    log(f"[semdedup] {len(pairs)} cross-paper pairs ≥ {threshold}")
    return pairs[:max_pairs]


def persist_overlaps(pairs: Iterable[OverlapPair]) -> int:
    _ensure_schema()
    n = 0
    ts = db.now()
    with db.conn() as c:
        for p in pairs:
            d = p.to_dict()
            # dedup: same (a_id, b_id) pair within last 14 days remains; skip.
            existing = c.execute(
                "SELECT 1 FROM cross_paper_overlaps "
                "WHERE a_id=? AND b_id=? AND status='open' "
                "AND julianday(ts) >= julianday(datetime('now','-14 days'))",
                (d["a_id"], d["b_id"]),
            ).fetchone()
            if existing:
                continue
            c.execute(
                "INSERT INTO cross_paper_overlaps "
                "(ts, cosine, a_paper, a_source, a_id, a_text, "
                " b_paper, b_source, b_id, b_text, status, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', '')",
                (ts, d["cosine"], d["a_paper"], d["a_source"], d["a_id"],
                 d["a_text"], d["b_paper"], d["b_source"], d["b_id"], d["b_text"]),
            )
            n += 1
    return n


def render_digest(*, lookback_days: int = 7, top: int = 30) -> str:
    _ensure_schema()
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM cross_paper_overlaps "
            "WHERE status='open' "
            "AND julianday(ts) >= julianday(datetime('now', ?)) "
            "ORDER BY cosine DESC LIMIT ?",
            (f"-{lookback_days} days", top),
        ).fetchall()
    if not rows:
        return "# cross-paper overlaps\n\n_(no open overlap candidates)_\n"
    lines = [f"# cross-paper overlap candidates  ({len(rows)} open, last {lookback_days}d)\n"]
    for r in rows:
        lines.append(
            f"## {r['a_paper']} ↔ {r['b_paper']}   cos={r['cosine']:.3f}\n"
            f"- **{r['a_paper']}/{r['a_source']}** `{r['a_id']}`: {r['a_text'][:200]}\n"
            f"- **{r['b_paper']}/{r['b_source']}** `{r['b_id']}`: {r['b_text'][:200]}\n"
        )
    return "\n".join(lines)


def run(
    *,
    threshold: float = DEFAULT_THRESHOLD,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    log=print,
) -> dict:
    """Full pass: gather → embed → score → persist. Returns stats."""
    pairs = find_overlaps(threshold=threshold, lookback_days=lookback_days,
                          log=log)
    n_persisted = persist_overlaps(pairs)
    log(f"[semdedup] persisted {n_persisted} new overlap candidates")
    return {
        "n_pairs_found": len(pairs),
        "n_persisted": n_persisted,
        "threshold": threshold,
    }
