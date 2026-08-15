"""Generate a short explanation article for a pinned gem.

User clicks a gem → fetch summary. If cached, return immediately. Otherwise
fire fresh_opus to write a 1-page structured explanation, cache it, return.

Output structure (markdown):
  ## one-line claim
  ## why it matters (3-5 sentences)
  ## how it was derived
  ## what it unblocks (which other packets / claims rely on this)
  ## confidence + caveats
  ## next step (1 sentence — what should happen on top of this gem)
"""
from __future__ import annotations
from . import db, providers, brains


SYSTEM = (
    "You are writing a short explanation article for a pinned 'gem' — a "
    "verified finding the author wants to remember as significant. The "
    "audience is the author themselves coming back to this in a week and "
    "asking 'what was this about?'. Be precise, cite section/eq numbers "
    "from the linked paper, no hand-waving, no marketing prose. Output "
    "FORMATTED MARKDOWN under the section headers given in the user prompt — "
    "no extra prose outside.\n\n"
    "Use full Opus reasoning depth — the user is on max plan and explicitly "
    "asked for quality. Read the packet prompt and ALL primary/verify "
    "results word-by-word before writing."
)


def build_prompt(packet: dict, runs: list[dict]) -> str:
    chunks = [f"# gem: `{packet['id']}`\n"]
    chunks.append(f"- title: {packet['title']}")
    chunks.append(f"- paper: {packet['paper']}")
    chunks.append(f"- type: {packet['type']}")
    chunks.append(f"- status: {packet['status']}")
    chunks.append(f"- gem_tier: {packet.get('gem_tier', 1)}")
    if packet.get("gem_note"):
        chunks.append(f"- author note: {packet['gem_note']}")
    chunks.append(f"- spawned_by: {packet.get('spawned_by') or '(seed)'}")
    chunks.append(f"- depends_on: {packet.get('depends_on') or '(none)'}")

    # packet prompt
    from pathlib import Path
    pp = Path(packet.get("prompt_path") or "")
    if pp.exists():
        chunks.append("\n## packet prompt (verbatim)\n```markdown")
        chunks.append(pp.read_text()[:5000])
        chunks.append("```")

    # all runs (primary + verify)
    chunks.append("\n## runs\n")
    for r in runs:
        chunks.append(f"\n### [{r['role']}] {r['provider']}:{r['model']} status={r['status']}")
        if r.get("result_path"):
            from pathlib import Path
            rp = Path(r["result_path"])
            if rp.exists():
                chunks.append("```\n" + rp.read_text()[:4000] + "\n```")
        elif r.get("error"):
            chunks.append(f"  error: {r['error'][:300]}")

    chunks.append(
        "\n---\n\n# task — write the gem explanation\n"
        "Output markdown with EXACTLY these H2 sections, in order:\n\n"
        "## one-line claim\n"
        "(One precise sentence — what this gem actually proved/showed/ruled out.)\n\n"
        "## why it matters\n"
        "(3-5 sentences. What changes in the paper because of this? Which conjecture is now closer to settled?)\n\n"
        "## how it was derived\n"
        "(Sketch the derivation with key equations. Cite specific verify-vs-primary agreement points.)\n\n"
        "## what it unblocks\n"
        "(Which downstream packets / sections / claims now have a stronger foundation?)\n\n"
        "## confidence + caveats\n"
        "(Who verified, was it AGREE/PARTIAL? Any limitations or assumptions worth flagging?)\n\n"
        "## next step\n"
        "(One concrete sentence — the obvious follow-up packet or paper section that should be written on top of this.)\n"
    )
    return "\n".join(chunks)


def generate_for(packet_id: str, log=print) -> str | None:
    """Generate (or return cached) summary. Persists to packets.gem_summary."""
    p = db.get_packet(packet_id)
    if not p or not p["is_gem"]:
        return None
    if p["gem_summary"]:
        return p["gem_summary"]
    runs = [dict(r) for r in db.runs_for(packet_id)]
    user = build_prompt(dict(p), runs)
    try:
        result = providers.call("claude_sub:fresh_opus", SYSTEM, user)
    except Exception as e:
        log(f"[gem_summary] fail {packet_id}: {e}")
        return None
    text = (result["text"] or "").strip()
    if not text:
        return None
    with db.conn() as c:
        c.execute(
            "UPDATE packets SET gem_summary=?, gem_summary_at=? WHERE id=?",
            (text, db.now(), packet_id),
        )
    log(f"[gem_summary] {packet_id} ✓ {result['duration_sec']}s ${result['cost_usd']:.4f}")
    return text


def invalidate(packet_id: str) -> None:
    """Clear cache so next fetch regenerates (e.g. after manual updates)."""
    with db.conn() as c:
        c.execute("UPDATE packets SET gem_summary=NULL, gem_summary_at=NULL WHERE id=?", (packet_id,))
