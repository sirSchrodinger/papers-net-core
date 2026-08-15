"""Reflexion — verbal reinforcement memory for papers-net agents.

Reference: Shinn et al. "Reflexion: Language Agents with Verbal Reinforcement
Learning" (arXiv:2303.11366, NeurIPS 2023). HumanEval pass@1: 80% → 91%; AlfWorld
+22pp; HotPotQA +20pp. Mechanism: trajectory + reward signal → verbal self-
reflection text → episodic memory → next attempt's prompt.

In papers-net the "reward signal" is the packet outcome (verified / conflict /
failed / killed). When a packet settles, the owning agent (director or critic
depending on `spawned_by`) writes a 1-2 sentence reflection on what worked or
what to do differently next time. On the next tick, the agent's prompt is
augmented with the K most-recent same-paper reflections.

Why this layer matters for papers-net:
  - Address weakness (f) "episodik bellek yok" from the v3.2 audit.
  - Workers don't carry state between packets; the only memory was the
    packet's primary/verify text. Reflexion gives directors/critics a low-
    cost cumulative trace of what their paper has and hasn't worked.
  - It also surfaces failure modes early — "we tried this approach last
    week, it conflicted on numerical precision" → next packet body adds an
    explicit precision constraint.

Cost discipline:
  - Reflection-write call: tiny prompt (packet head + verdicts) → ~50-150 token
    response. Uses claude_sub:fresh_opus by default (free under Max 20x).
    On Anthropic quota saturation, falls back silently (we never block packet
    settlement on a memory write).
  - Reflection-read: pure DB query, free.

Schema lives in db.SCHEMA (`agent_reflections`).
"""
from __future__ import annotations

from . import db, providers, brains


# How many reflections to surface in a director / critic prompt by default.
# Reflexion paper used "all of them up to context"; we cap at 8 to stay
# focused — older reflections age out via recency-weighted ordering.
DEFAULT_K = 8

# How long a reflection stays "fresh" before it stops being injected by
# default (still queryable manually). Older entries survive in the table.
DEFAULT_LOOKBACK_HOURS = 96


REFLECTION_SYSTEM = (
    "You are writing a SHORT reflection on the outcome of one packet of work "
    "on a physics/mathematics paper. The reflection will be shown to the "
    "agent's future self (and only that agent) at the start of its next "
    "tick. The agent will use it to decide what to spawn / attack next.\n\n"
    "Write 1-2 SENTENCES. ≤ 60 words total. No preamble, no JSON, no "
    "headers. Output only the reflection text.\n\n"
    "Concrete is better than vague:\n"
    "  ✓ 'Sympy verification rejected coefficient 1/16 — recomputed shows "
    "    1/8. Future derivation packets in this section need explicit "
    "    coefficient sanity-check before claim.'\n"
    "  ✗ 'Be more careful with math.'\n\n"
    "Capture: what specifically went right or wrong, and ONE concrete thing "
    "to change next time. If the packet was successfully verified and the "
    "result is unsurprising, it's OK to write a single sentence noting the "
    "consolidated finding. If the packet failed because of a tooling issue "
    "(provider down, timeout, etc.) note that succinctly so future packets "
    "don't pile up the same way."
)


def write_reflection(
    *,
    agent_id: str,
    paper: str,
    packet_id: str | None,
    outcome: str,
    context: str,
    scope: str = "packet",
    model: str = "claude_sub:fresh_opus",
    log=print,
) -> int | None:
    """Generate a 1-2 sentence reflection via the LLM and persist it.

    Args:
      agent_id:   'director::pe', 'critic::a', 'critic-lit::pe', etc.
      paper:      normalised paper key ('pe', 'a', 'b', 'c').
      packet_id:  optional packet id (nullable for tick/daily reflections).
      outcome:    short token — 'verified' | 'conflict' | 'failed' | 'killed' |
                  'no_spawn' | 'critic_attack' | etc.
      context:    short factual prompt the LLM will reflect on. Keep ≤ 1500
                  bytes; do NOT include the entire packet body. The point is
                  ONE concrete lesson, not a recap.
      scope:      'packet' (post-settle) | 'tick' (per-tick summary) |
                  'daily' (Generative-Agents-style daily reflection).

    Returns the row id of the persisted reflection, or None on failure.
    Never raises — packet settlement must not depend on this.
    """
    user = (
        f"## reflection request\n"
        f"agent: {agent_id}\n"
        f"paper: {paper}\n"
        f"scope: {scope}\n"
        f"outcome: {outcome}\n\n"
        f"## context\n{context.strip()[:1500]}\n\n"
        f"Write the 1-2 sentence reflection now."
    )
    try:
        result = providers.call(model, REFLECTION_SYSTEM, user)
        body = (result.get("text") or "").strip()
    except Exception as e:
        log(f"  [reflexion] {agent_id}/{packet_id}: call failed — {e}")
        return None

    body = _strip_to_reflection(body)
    if not body:
        log(f"  [reflexion] {agent_id}/{packet_id}: empty reflection, skipping")
        return None
    body = body[:600]  # hard cap

    # v3.4: embed the reflection so future ticks can do recency × relevance
    # retrieval (Park et al. 2304.03442). Soft-fail; recency-only retrieval
    # still works without embeddings.
    embed_blob = None
    try:
        from . import embeddings as _emb
        # Embed the body together with paper + outcome context for better
        # query-time matching ("packet about coefficient 1/16 in §4" should
        # find reflections that touched §4 even if the words differ).
        embed_text = f"paper:{paper}\noutcome:{outcome}\n{body}"
        vec = _emb.embed(embed_text)
        embed_blob = _emb.encode(vec)
    except Exception:
        pass

    try:
        with db.conn() as c:
            cur = c.execute(
                "INSERT INTO agent_reflections (ts, agent_id, paper, scope, "
                "packet_id, outcome, body, source, embedding) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (db.now(), agent_id, paper, scope, packet_id, outcome,
                 body, model, embed_blob),
            )
            rid = cur.lastrowid
        log(f"  [reflexion] {agent_id} ← {outcome}"
            f"{'[+emb]' if embed_blob else ''}: {body[:100]}")
        return rid
    except Exception as e:
        log(f"  [reflexion] {agent_id}/{packet_id}: persist failed — {e}")
        return None


def _strip_to_reflection(text: str) -> str:
    """Trim away accidental preambles like 'Reflection:' or '## reflection'.
    Keep the first non-empty paragraph(s)."""
    # If the model wrapped in a code fence, strip it.
    if "```" in text:
        # take the largest non-fence chunk
        parts = []
        in_fence = False
        for line in text.splitlines():
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if not in_fence:
                parts.append(line)
        text = "\n".join(parts)
    text = text.strip()
    # Strip leading labels
    for prefix in ("reflection:", "reflection -", "## reflection", "**reflection**"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):].lstrip(":-—").strip()
            break
    return text


def fetch_for_agent(
    agent_id: str,
    paper: str,
    *,
    k: int = DEFAULT_K,
    lookback_hours: int = DEFAULT_LOOKBACK_HOURS,
    query: str = "",
    pool_factor: int = 4,
    recency_weight: float = 0.2,
) -> list[dict]:
    """Pull recent reflections for one agent on one paper.

    Includes the agent's own reflections AND its sibling agents'
    reflections on the same paper — a critic-lit can learn from what
    critic-method discovered last tick.

    v3.4 (4 May): if `query` is non-empty AND embeddings are available, the
    selection is recency × relevance. We pull `k * pool_factor` recent
    candidates from DB, embed `query`, score each candidate by:
        score = recency_weight * recency + (1 - recency_weight) * cosine
    where recency ∈ [0,1] (1 = newest in window, 0 = at lookback edge),
    cosine is the embedding similarity between query and the reflection.
    Top-k by score returned. Embedding-less rows fall back to recency.

    If `query` is empty or embeddings unavailable, behaviour is the prior
    pure-recency LIMIT k (back-compat).
    """
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, ts, agent_id, scope, packet_id, outcome, body, source, embedding "
            "FROM agent_reflections "
            "WHERE paper = ? AND archived_at IS NULL "
            "AND julianday(ts) >= julianday(datetime('now', ?)) "
            "ORDER BY ts DESC LIMIT ?",
            (paper, f"-{lookback_hours} hours", k * pool_factor if query else k),
        ).fetchall()
    cands = [dict(r) for r in rows]
    if not cands or not query:
        return cands[:k]

    try:
        from . import embeddings as _emb
        qvec = _emb.embed(f"paper:{paper}\n{query}")
        if qvec is None:
            return cands[:k]

        # recency normalised to [0,1]: 1 = newest in pool, 0 = oldest
        from datetime import datetime, timezone
        ts_to_jd = []
        for r in cands:
            try:
                t = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
                ts_to_jd.append(t.timestamp())
            except Exception:
                ts_to_jd.append(0.0)
        if max(ts_to_jd) == min(ts_to_jd):
            recency = [1.0] * len(cands)
        else:
            lo, hi = min(ts_to_jd), max(ts_to_jd)
            recency = [(t - lo) / (hi - lo) for t in ts_to_jd]

        scored = []
        for r, recv in zip(cands, recency):
            vec = _emb.decode(r.get("embedding"))
            if vec is None:
                # No embedding → pure recency, but slight penalty so embedded
                # rows of similar recency win on ties.
                score = recency_weight * recv + (1 - recency_weight) * 0.5
            else:
                cos = max(0.0, _emb.cosine(qvec, vec))
                score = recency_weight * recv + (1 - recency_weight) * cos
            scored.append((score, r))
        scored.sort(key=lambda x: -x[0])
        return [r for _, r in scored[:k]]
    except Exception:
        return cands[:k]


def render_for_prompt(agent_id: str, paper: str, *, k: int = DEFAULT_K,
                      query: str = "") -> str:
    """Format reflections as a markdown block to inject into a brain prompt.

    `query` (v3.4) — if provided, the selection becomes recency × relevance
    (Generative Agents 2304.03442 retrieval pattern). Caller passes the
    paper's current goal + open packet titles so reflections that touch the
    same topic surface even if they're a few days old.
    """
    rows = fetch_for_agent(agent_id, paper, k=k, query=query)
    if not rows:
        return "## episodic memory (recent reflections)\n_(no reflections yet)_\n"
    lines = [f"## episodic memory (last {len(rows)} reflections, paper `{paper}`)"]
    lines.append(
        "Below are short reflections written after recent packets settled. "
        "Use them to avoid repeating mistakes and to compound on what already "
        "worked. The reflection author is shown in brackets.\n"
    )
    for r in rows:
        # Compact one-liner: [agent / outcome] body
        author = r["agent_id"]
        # If the reflection was written by THIS agent, prefix with 'self:'
        marker = "self" if author == agent_id else author.split("::")[0]
        lines.append(
            f"- `{r['ts'][:16]}` [{marker} / {r['outcome']}] {r['body']}"
        )
    return "\n".join(lines) + "\n"


def reflect_on_packet_settle(
    *,
    packet,
    paper: str,
    outcome: str,
    verdicts,
    primary_head: str,
    log,
) -> None:
    """Convenience entry-point invoked from worker._notify_director.

    Picks the right agent_id (the spawner, defaulting to director::{paper})
    and dispatches the LLM call. Best-effort — never raises.
    """
    spawned_by = (packet.get("spawned_by") if isinstance(packet, dict)
                  else packet["spawned_by"]) or ""
    # spawned_by tags: 'director:pe' / 'critic:pe' / 'critic-lit:pe' / 'admin' / ''
    if spawned_by.startswith("critic-"):
        # 'critic-lit:pe' → 'critic-lit::pe'
        focus_paper = spawned_by[len("critic-"):]
        if ":" in focus_paper:
            focus, p2 = focus_paper.split(":", 1)
            agent_id = f"critic-{focus}::{p2}"
        else:
            agent_id = f"director::{paper}"
    elif spawned_by.startswith("critic:"):
        agent_id = f"critic::{spawned_by.split(':',1)[1]}"
    elif spawned_by.startswith("director:"):
        agent_id = f"director::{spawned_by.split(':',1)[1]}"
    else:
        agent_id = f"director::{paper}"

    pid = packet["id"] if isinstance(packet, dict) else packet["id"]
    title = (packet.get("title") if isinstance(packet, dict) else packet["title"]) or pid
    context = (
        f"packet id: {pid}\n"
        f"title: {title}\n"
        f"verdicts (provider→provider): {verdicts}\n"
        f"primary output head:\n{primary_head[:600]}"
    )
    write_reflection(
        agent_id=agent_id, paper=paper, packet_id=pid,
        outcome=outcome, context=context, scope="packet",
        log=log,
    )
