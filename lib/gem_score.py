"""Gem scoring — single source of truth for bin/auto-gem and dashboard.

v2 (3 May 2026): metadata-only heuristic replaced with discrete-gate model.
The old baseline-30 + type-weight + critic-bonus + deps×6 formula produced
78% silver and capped at 73 — no stratification, no diamonds. The new model
uses four explicit gates so a tier MEANS something concrete.

Gates
-----
G1 pivotal type           : type ∈ {closed_form, theorem, citation_check,
                                    numerical_coincidence}
G2 verifier independence  : # distinct LLM families that ran role='verify'
                            with status='success'. Family map per models.yaml.
G3 downstream weight      : # packets whose depends_on contains this id.
G4 paper-anchored         : packet is integrated into a TeX file. Currently
                            a placeholder (always False) until manual or
                            citation-graph anchoring is added.

Score (0-100, capped)
---------------------
  20  baseline (any verified packet)
+ 30  if G1 (pivotal type)            # heavy: pivotal is required for gold+
+ 10 × max(0, G2-1), capped at +30    # 1=+0, 2=+10, 3=+20, 4=+30
+ 5  × G3, capped at +20
+ 5  if critic-spawned & verified     # productive critique completed
+ 10 if G4 (paper-anchored)

Tier mapping
------------
  ≥90 ✦ diamond — pivotal + 4 family verified + ≥4 dependents (rare by design)
  ≥70 ★ gold    — pivotal + ≥2 fam + ≥2 deps (must be pivotal — non-pivotal
                  critic-attacks max around 60 even with 4-family rounds)
  ≥40 ◆ silver  — pivotal verified, OR multi-family critic discussion
   ≥1 ● bronze  — verified but non-pivotal single-thread
    0 skip      — not verified
"""
from __future__ import annotations

PIVOTAL_TYPES = {"closed_form", "theorem", "citation_check", "numerical_coincidence"}


def gem_kind_for(p) -> str:
    """Return 'audit' for review:-prefixed critic notes, 'content' otherwise.
    Audit gems are valuable feedback (specific section + actionable verb) but
    aren't paper-content; the dashboard treats them as a separate bucket."""
    title = (p["title"] or "").strip().lower()
    if title.startswith("review:") or title.startswith("attack:"):
        return "audit"
    return "content"

# Provider -> family. Mirrors models.yaml. Update if a new provider is added.
PROVIDER_FAMILY = {
    "claude_sub": "anthropic",
    "openai":     "openai",
    "gemini":     "google",
    "deepseek":   "deepseek",
}


def count_dependents(c, pid: str) -> int:
    """SQL connection `c`. Counts packets whose depends_on field
    explicitly contains the given packet id."""
    rows = c.execute(
        "SELECT id, depends_on FROM packets WHERE depends_on LIKE ?",
        (f"%{pid}%",),
    ).fetchall()
    n = 0
    for r in rows:
        deps = {d.strip() for d in (r["depends_on"] or "").split(",") if d.strip()}
        if pid in deps:
            n += 1
    return n


def count_verifier_families(c, pid: str) -> int:
    """Distinct LLM families that produced a successful run on this packet.

    Counts across all roles — `verify`, `round-1`/`round-2` (debate rounds
    used for discussion-type critic packets), and `primary` (the originator
    family is itself a vote of confidence). What matters for independence
    is how many DIFFERENT families saw the work and didn't reject it.
    """
    rows = c.execute(
        "SELECT DISTINCT provider FROM runs WHERE packet_id=? AND status='success'",
        (pid,),
    ).fetchall()
    fams = {PROVIDER_FAMILY.get(r["provider"], r["provider"]) for r in rows}
    return len(fams)


def is_paper_anchored(c, p) -> bool:
    """Placeholder for G4. Returns True only when the packet has been
    explicitly anchored to a paper section (manual flag or citation graph).
    Today: always False — wire to a real signal when one exists."""
    return False


_ORGANIC_ID_RE = None
def is_organic(p) -> bool:
    """A packet is 'organic' if the system itself created it: either via the
    standard director-spawn id pattern `<paper>-d-<unix-ts>-<title-slug>`,
    or with a non-empty `spawned_by` (critic/director/master). Manually
    seeded packets (e.g. early BSC seeds `bsc-f2-pert-eqs`) have neither —
    they are author-supplied skeletons, not discoveries, and shouldn't be
    eligible for the GOLD tier on first-pass auto-pin.

    Capping seed packets at SILVER prevents the day-1 phenomenon where
    a freshly imported scaffold gets six GOLDs the moment auto-gem runs."""
    global _ORGANIC_ID_RE
    if _ORGANIC_ID_RE is None:
        import re as _re
        _ORGANIC_ID_RE = _re.compile(r"^[a-z0-9-]+-d-\d{9,}-")
    if (p["spawned_by"] or "").strip():
        return True
    return bool(_ORGANIC_ID_RE.match((p["id"] or "")))


def score_packet(p, dependent_count: int, c=None, pinned: bool = False) -> int:
    """0-100 score for a verified packet.

    `c` is an open sqlite3 connection. If None, verifier-family count and
    paper-anchor signal default to 1 and False respectively (legacy callers
    don't crash, but their scores are slight underestimates).

    `pinned` (3 Jun): when True, the caller is scoring an ALREADY-pinned gem
    for display/rescan — the pin is itself proof the packet was verified, so a
    transient non-verified status (a packet re-opened mid debate/critic round)
    must NOT collapse the score to 0. Without this, the dashboard flashed
    earned gems to "score 0 / looks deleted" whenever their packet was briefly
    re-verifying. The classification path (auto-gem deciding what to pin) keeps
    pinned=False so a genuinely non-verified packet is never pinned.

    v3 rule (3 May ikindi): titles starting with 'attack:' are paper-author
    audit notes, NOT paper-content. They get score=0 → tier=0 → is_gem=0,
    which removes them from the gem pool. Verified status is preserved; the
    packet is still queryable as an open-question / audit-todo item but does
    not pollute the 'paper-ready content' view.
    """
    if p["status"] != "verified" and not pinned:
        return 0
    title = (p["title"] or "").strip().lower()
    if title.startswith("attack:"):
        return 0  # audit notes are not paper-content gems
    typ = (p["type"] or "").lower()
    sb = (p["spawned_by"] or "")

    s = 20  # verified baseline

    if typ in PIVOTAL_TYPES:
        s += 30

    fams = count_verifier_families(c, p["id"]) if c is not None else 1
    s += min(max(0, fams - 1) * 10, 30)

    s += min(dependent_count * 5, 20)

    if sb.startswith("critic:") or sb.startswith("critic-"):
        s += 5

    if c is not None and is_paper_anchored(c, p):
        s += 10

    # Seed cap: hand-imported scaffolds max at silver until they earn gold
    # via downstream traction (critic survival, deeper dependent chains).
    if not is_organic(p):
        s = min(s, 65)

    return min(s, 100)


def tier_for_score(s: int) -> int:
    """0=skip, 1=bronze, 2=silver, 3=gold, 4=diamond."""
    if s <= 0:    return 0
    if s >= 90:   return 4
    if s >= 70:   return 3
    if s >= 40:   return 2
    return 1
