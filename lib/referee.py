"""Referee — holistic peer-review per paper. Different from critic.

Critic = "find the SINGLE WEAKEST claim, design an attack packet"
Referee = "assume this paper just landed at PRD/JCAP/CMP — would you accept?"

Weekly cadence (or force via `bin/tick --force-referee <paper>`).
Output is a structured journal-style review saved to `reports` table with
scope `referee:<paper>` so it shows in the dashboard reports popover.

The referee never spawns packets. It writes a long structured report with:
  - Novelty
  - Soundness (math, logic, internal consistency)
  - Presentation (clarity, structure, completeness)
  - Falsifiability (concrete tests, deadline-relevant observables)
  - Missing references / under-cited prior work
  - Verdict: ACCEPT | MINOR REVISION | MAJOR REVISION | REJECT
  - Top-5 specific revision requests, ranked by criticality

All in one Opus call (~$0.10-0.20 per paper per week).
"""
from __future__ import annotations

import json
from . import db, providers, brains, mailbox


SYSTEM = (
    "You are a STRICT but FAIR referee assigned by a top physics journal "
    "(PRD / JCAP / CMP). The author has submitted this paper. Your task is "
    "a full review as if you have one shot to recommend acceptance. You "
    "do NOT design follow-up experiments or open new research threads — "
    "that's the director's job. You write a focused, structured review.\n\n"
    "Write IN ENGLISH so the report can be shared verbatim with collaborators.\n\n"
    "Apply the Alperen lens at maximum strength: re-parametrisations, "
    "fitting, page padding, hand-waving steps, missing derivations, "
    "factor-of-X errors, hallucinated citations — call them out by section "
    "and equation number. Be concrete. \"Eq. 14 introduces a free parameter "
    "with no physical motivation\" beats \"the parameterisation feels ad hoc\".\n\n"
    "**No token caps.** Read the full paper.tex word-by-word. Read every "
    "verified finding. Take your time. Better an over-thorough correct "
    "review than a hasty unjust one. Multi-pass: first read for structure, "
    "second pass for soundness, third pass for falsifiability and refs."
)


def build_prompt(paper: str) -> str:
    chunks = [f"# referee context — paper `{paper}` ({brains.PAPER_LABELS.get(paper, paper)})\n"]
    tex = brains.read_paper(paper)
    if tex:
        chunks.append(f"## paper source (truncated to ~12k tokens)\n```latex\n{tex}\n```")
    chunks.append("\n" + brains.gather_verified_findings(paper))
    chunks.append(
        "\n---\n\n# task — full peer review\n"
        "Output a SINGLE structured markdown review with these sections "
        "in this exact order. Use H2 headings (## ...).\n\n"
        "## verdict\n"
        "ACCEPT | MINOR REVISION | MAJOR REVISION | REJECT — one of these "
        "verbatim, on its own line.\n\n"
        "## summary of the paper (1 paragraph, in YOUR words)\n\n"
        "## novelty\n"
        "What's actually new here? What overlaps with prior literature?\n\n"
        "## soundness\n"
        "Is the math correct? Are derivations rigorous or hand-wavy? List "
        "every problem by section/equation number. Be brutal but specific.\n\n"
        "## presentation\n"
        "Is the structure clear? Notation consistent? Any sections missing "
        "or out-of-order? Does the abstract match the conclusions?\n\n"
        "## falsifiability\n"
        "What concrete observable predictions does the paper make? Are they "
        "near-term testable (DESI Y3, Euclid Y1, Roman, LIGO O5)? If "
        "predictions are vague or post-hoc, say so.\n\n"
        "## missing references / under-cited prior work\n"
        "Which papers should be cited but aren't? Be specific (author + year + "
        "what they did). Note any fishy or non-existent citations.\n\n"
        "## top-5 revision requests (ranked, criticality first)\n"
        "Numbered list. Each item: precise location (section/eq) + what to "
        "change + why it matters. Author should be able to act on each.\n\n"
        "## reviewer's confidence\n"
        "1-5 scale + one sentence (e.g., '4/5 — I am an expert in this "
        "subfield and reproduced the key derivation').\n"
    )
    return "\n".join(chunks)


def run_paper(paper: str, log) -> bool:
    log(f"[referee:{paper}] tick start")
    user = build_prompt(paper)
    try:
        result = providers.call("claude_sub:fresh_opus", SYSTEM, user)
    except Exception as e:
        log(f"[referee:{paper}] call failed: {e}")
        return False
    text = result["text"].strip()
    if not text:
        log(f"[referee:{paper}] empty response")
        return False

    # Save as a report
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO reports (generated_at, scope, content) VALUES (?, ?, ?)",
            (db.now(), f"referee:{paper}", text),
        )
        rid = cur.lastrowid

    # Update the per-paper referee director's tick metadata
    refid = f"{paper}-referee"
    with db.conn() as c:
        c.execute(
            "UPDATE directors SET last_tick_at=?, tick_count=tick_count+1, updated_at=? "
            "WHERE paper=?",
            (db.now(), db.now(), refid),
        )

    # Notify the matching director of a new review (so they can act on revisions)
    target = "master::root" if paper == "bsc" else f"director::{paper}"
    # Extract verdict line for the inbox subject
    verdict = "REVIEW READY"
    for ln in text.splitlines():
        s = ln.strip().upper()
        if s in ("ACCEPT", "MINOR REVISION", "MAJOR REVISION", "REJECT"):
            verdict = s
            break
    mailbox.emit(
        f"referee::{paper}", target, "finding",
        f"referee verdict on {paper}: {verdict}",
        f"Full peer review written. Top revision requests in report #{rid}. "
        f"Action: read, then route 1-2 high-impact revisions through the next "
        f"director tick.",
        priority="high" if verdict in ("REJECT", "MAJOR REVISION") else "normal",
        refs=[f"report:{rid}"],
    )

    # Email the user — they may not be at the dashboard. Only email on
    # interesting verdicts (skip ACCEPT to avoid noise; small revisions are
    # routine signal vs. major/reject which need attention).
    if verdict in ("MAJOR REVISION", "REJECT", "MINOR REVISION", "ACCEPT"):
        try:
            from . import notify
            # Pull a short excerpt — first ~1500 chars after the verdict line
            excerpt = ""
            in_summary = False
            buf = []
            for ln in text.splitlines():
                if "## summary" in ln.lower():
                    in_summary = True; continue
                if in_summary and ln.startswith("## "):
                    break
                if in_summary:
                    buf.append(ln)
            excerpt = "\n".join(buf).strip()[:1500] or text[:1500]
            notify.notify_referee_verdict(paper, verdict, rid, excerpt)
        except Exception as e:
            log(f"[referee:{paper}] email failed: {e}")

    log(f"[referee:{paper}] ✓ report #{rid} {verdict} (${result['cost_usd']:.4f}, {result['duration_sec']}s)")
    return True
