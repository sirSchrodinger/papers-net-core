"""Gem integration filter — three deterministic tests applied BEFORE a gem
gets pasted into a paper.

Empirical motivation (4 May 2026): the bare gem-score filter (silver/gold tier
+ multi-family verify + dependents count) selects packets that are
SYSTEM-internally good but not necessarily PAPER-internally additive. A fresh
opus review of the PE paper after gem integration flagged three classes of
content that the gem filter passed but should have been rejected:

  - "numerical observation, not derived prediction" (the gem author's own
    caveat) added as a section, padding the paper.
  - Standard textbook results (canonical scalar anisotropic stress = 0)
    rebranded as paper-internal lemmas.
  - "Structural reformulation" framings that, on close reading, did not
    rederive the cited result and therefore overpromised.

This module runs three tests on each candidate gem before allowing it into
an integration patch:

  T1 (caveat scan)     — body/notes contain author hedges that say "this is
                         not derived" / "numerical observation" / "future
                         work" / "not from first principles".
                         FAIL → reject.
  T2 (standard scan)   — body/notes mention well-known authors/results
                         (Hu, Hwang, Marsh, Calogero, Asorey, etc.) without
                         a counter-claim that this gem extends them.
                         FLAG → demote to remark, not subsection.
  T3 (thesis test)     — title/body must mention at least one of the
                         paper's load-bearing keywords (paper-specific
                         allowlist). Otherwise the gem may be valid but
                         off-topic.
                         FAIL → reject.

Returns a verdict dict for each candidate. The integrator (human or LLM) then
decides; this module is advisory, not enforcing — the goal is to surface the
flag, not to gate hard."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Structural caveats: gem author admitting the CLAIM isn't load-bearing.
# These are REJECT-level signals — content shouldn't enter the paper as-is.
STRUCTURAL_CAVEATS = [
    r"numerical (?:observation|coincidence)",
    r"not (?:a |an )?derived (?:prediction|result)",
    r"(?:does not|do not|no claim) (?:propose|derive|claim|provide)",
    r"presented as such",
    r"(?:not|never) (?:from|derived from) first principles",
    r"(?:requires|needs) (?:additional|further) (?:postulate|assumption|input)",
    r"(?:gap|shortfall) remains? open",
    r"we (?:therefore )?retract",
    r"structurally (?:wrong|incorrect)",
    r"obstacle is absent",   # often a hedge for "we glossed over the obstacle"
    r"the (?:claim|argument) (?:is|seems) (?:incomplete|gestural|hand-?wav)",
]

# Fill-later TODOs: gem has placeholders to be resolved (cite-IDs, theorem
# numbers, sympy values). DEMOTE-level signal — the content can be integrated
# but only after the missing data is filled.
FILL_LATER_PATTERNS = [
    r"\[REF NEEDED",
    r"\bTBD\b",
    r"\bTODO\b",
    r"placeholder",
    r"(?:future|subsequent) work",
    r"left to (?:future|subsequent) work",
]

# Standard-result author/result fingerprints.
STANDARD_FINGERPRINTS = {
    "anisotropic_stress": [r"\bHu\s+\(19[89]\d\)?", r"Hwang.{0,4}Noh",
                           r"canonical (?:minimally )?coupled scalar",
                           r"linear order anisotropic stress"],
    "ULDM_dust":          [r"Turner\s+\(?198[34]\)?", r"Marsh\s+\(?20\d\d\)?",
                           r"\(n-2\)/\(n\+2\)",
                           r"axion misalignment"],
    "isochronicity":      [r"Bohlin.{0,4}(?:Arnold|Vassiliev)",
                           r"Calogero(?:'s)? (?:monograph|Isochronous)"],
    "virial":             [r"Asorey.{0,4}Cari\\?[~n]ena.{0,4}Marmo",
                           r"isoperiodic"],
    "smooth_classification": [r"Cari\\?[~n]ena.{0,4}Ra\\?[~n]ada.{0,4}Santander",
                              r"quasi-harmonic"],
}

# Load-bearing keywords per paper (the thesis test). A gem must mention at
# least one to count as on-topic.
PAPER_THESIS_KEYWORDS = {
    "pe": [
        "isotonic", "Pinney", "Ermakov", "isochronous", "Bohlin",
        "orbit-average", "orbit average", "equipartition", r"\\langle V\\rangle",
        r"V = E/2", "self-dual", r"x\^2 \+ x\^\{?-2\}?", "Z_2", "centrifugal",
    ],
    "a": [
        "smooth", "Möbius", "Mobius", "classification", "arcsine",
        "tetrahedron", "Schwarzian", "equipartition", "Bohlin chart",
    ],
    "b": [
        "Bohlin-natural", "quantum", "disparity", "Schwarzian",
        r"a\^?\{?2\}?\\hbar\^?\{?2\}?/8", "shape invariance", "SWKB",
        "sinh-Gordon",
    ],
    "c": [
        "cot-doubling", "cascade", "Bohlin", "Möbius", "iteration",
        "arcsine", "double-well",
    ],
    "bsc-postulates": [
        "postulate", "A1", "A2", "A3", "A4", "Z_2", "self-duality",
        "scale axis", "log-cylinder", "w-field", "boundary",
    ],
    "bsc-perturbations": [
        "perturbation", "FLRW", "FRW", "linear", "Weyl", "Jordan",
        "Einstein frame", "delta w", "Gibbons-Hawking", "horizon",
        "primordial",
    ],
    "bsc-relic": [
        "relic", "abundance", "misalignment", "defect", "inflaton",
        "Kibble", "isocurvature", "Z_2 wall", "Mechanism",
    ],
}


def _scan_text(text: str, patterns: list[str]) -> list[str]:
    text_lc = text.lower()
    hits = []
    for p in patterns:
        if re.search(p, text_lc, re.IGNORECASE):
            hits.append(p)
    return hits


def _read_packet_body(prompt_path: str | None) -> str:
    """Body file content (truncated). Empty string if missing."""
    if not prompt_path:
        return ""
    f = ROOT / prompt_path if not prompt_path.startswith("/") else Path(prompt_path)
    if not f.exists():
        return ""
    try:
        return f.read_text(errors="ignore")[:16000]
    except Exception:
        return ""


def _read_findings(packet_id: str, paper: str) -> str:
    """Concatenate primary+verify findings text for a packet."""
    findings_dir = ROOT / "findings" / paper
    if not findings_dir.exists():
        return ""
    out = []
    for f in findings_dir.rglob(f"{packet_id}-primary*.md"):
        try:
            out.append(f.read_text(errors="ignore")[:8000])
        except Exception:
            pass
    for f in findings_dir.rglob(f"{packet_id}-verify*.md"):
        try:
            out.append(f.read_text(errors="ignore")[:4000])
        except Exception:
            pass
    return "\n\n".join(out)


def evaluate_gem(packet: dict, target_paper: str | None = None) -> dict:
    """Run the 3 tests on a packet (active row dict from `packets` table).

    Returns a verdict dict:
        {'verdict': 'KEEP'|'DEMOTE'|'REJECT',
         'tests': {'caveat': bool, 'standard': str|None, 'thesis': bool},
         'notes': [str, ...]}
    """
    if not target_paper:
        target_paper = packet.get("paper")

    title = (packet.get("title") or "").strip()
    notes = packet.get("notes") or ""
    body = _read_packet_body(packet.get("prompt_path"))
    findings = _read_findings(packet.get("id") or "", target_paper)
    full_text = "\n".join([title, notes, body, findings])

    tests: dict = {}
    issues: list[str] = []

    # T1a — structural caveats (REJECT-level)
    structural_hits = _scan_text(full_text, STRUCTURAL_CAVEATS)
    tests["structural_caveat"] = bool(structural_hits)
    if structural_hits:
        issues.append(
            "T1a structural caveat: gem author admits the claim isn't "
            f"load-bearing ({len(structural_hits)} hedges, e.g. "
            f"{structural_hits[0]!r})"
        )

    # T1b — fill-later TODOs (DEMOTE-level — not blocking, but resolve first)
    fill_hits = _scan_text(full_text, FILL_LATER_PATTERNS)
    tests["fill_later"] = bool(fill_hits)
    if fill_hits:
        issues.append(
            f"T1b fill-later TODO: {len(fill_hits)} placeholders "
            f"(e.g. {fill_hits[0]!r}); resolve before integrating"
        )

    # T2 — standard-result scan (mention of well-known result without counter)
    standard_class = None
    for cls, patterns in STANDARD_FINGERPRINTS.items():
        if _scan_text(full_text, patterns):
            standard_class = cls
            break
    tests["standard"] = standard_class
    if standard_class:
        issues.append(
            f"T2 standard-result: matches {standard_class} fingerprint "
            "(textbook ULDM/scalar-DM); demote to remark with a citation"
        )

    # T3 — thesis test (paper-specific load-bearing keyword required)
    thesis_kw = PAPER_THESIS_KEYWORDS.get(target_paper or "", [])
    thesis_hits = _scan_text(full_text, thesis_kw) if thesis_kw else []
    tests["thesis"] = bool(thesis_hits)
    if thesis_kw and not thesis_hits:
        issues.append(
            f"T3 thesis: no load-bearing {target_paper!r} keyword found "
            f"(searched {len(thesis_kw)} terms); off-topic for this paper"
        )

    # Verdict synthesis: structural-caveat or off-topic → REJECT.
    # standard-result or fill-later → DEMOTE. Otherwise KEEP.
    if tests["structural_caveat"] or (thesis_kw and not tests["thesis"]):
        verdict = "REJECT"
    elif tests["standard"] or tests["fill_later"]:
        verdict = "DEMOTE"
    else:
        verdict = "KEEP"

    return {
        "verdict": verdict,
        "tests": tests,
        "notes": issues,
        "packet_id": packet.get("id"),
        "title": title,
        "paper": target_paper,
    }


def evaluate_gem_id(packet_id: str, target_paper: str | None = None) -> dict:
    """Wrapper: load packet by id from db, then evaluate."""
    from . import db
    with db.conn() as c:
        row = c.execute(
            "SELECT * FROM packets WHERE id=?", (packet_id,)
        ).fetchone()
    if not row:
        return {"verdict": "REJECT", "notes": [f"packet {packet_id!r} not found"]}
    return evaluate_gem(dict(row), target_paper)


# ----------- CLI usage -----------

def _cli():
    import argparse, json
    ap = argparse.ArgumentParser(description="Gem integration filter (advisory)")
    ap.add_argument("packet_ids", nargs="+", help="packet IDs to evaluate")
    ap.add_argument("--paper", default=None,
                    help="target paper (defaults to packet.paper)")
    ap.add_argument("--json", action="store_true",
                    help="JSON output (default: human-readable)")
    args = ap.parse_args()

    results = [evaluate_gem_id(pid, args.paper) for pid in args.packet_ids]
    if args.json:
        print(json.dumps(results, indent=2))
        return
    for r in results:
        print(f"\n=== {r.get('packet_id', '?')} → {r['verdict']} ===")
        print(f"  paper: {r.get('paper', '(?)')}")
        print(f"  title: {r.get('title', '')[:100]}")
        for n in r.get("notes", []):
            print(f"  • {n}")
        if not r.get("notes"):
            print(f"  • all tests passed; safe to integrate")


if __name__ == "__main__":
    _cli()
