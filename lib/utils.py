"""Shared helpers used by bin/dispatch and lib/discussion."""
import re
from pathlib import Path

from . import db

ROOT = Path(__file__).resolve().parent.parent

_VERDICT_EXPLICIT = re.compile(
    r"\*?\*?\s*verdict\s*:?\s*\*?\*?\s*(AGREE|PARTIAL|DISAGREE)",
    re.IGNORECASE,
)
_VERDICT_LINE = re.compile(
    r"(?m)^\s*\*?\*?\s*(AGREE|PARTIAL|DISAGREE)\s*\*?\*?\s*$"
)
_VERDICT_ANY = re.compile(r"\b(AGREE|PARTIAL|DISAGREE)\b")


def parse_verdict(text: str | None) -> str:
    """Robustly find the verdict in a verifier's output.

    Strategy (most reliable first):
      1. Explicit "Verdict: X" / "**Verdict:** X" declaration.
      2. The LAST AGREE/PARTIAL/DISAGREE that sits alone on its own line
         (catches the common pattern where a model writes its first thought,
         self-corrects, and lands on the final verdict at the end).
      3. Fall back to the first AGREE/PARTIAL/DISAGREE token anywhere.
    """
    if not text:
        return "unknown"
    m = _VERDICT_EXPLICIT.search(text)
    if m:
        return m.group(1).lower()
    matches = list(_VERDICT_LINE.finditer(text))
    if matches:
        return matches[-1].group(1).lower()
    m = _VERDICT_ANY.search(text)
    return m.group(1).lower() if m else "unknown"


def gather_upstream_context(packet) -> str:
    """For each id in packet.depends_on, fetch the verified-primary finding
    and inline it. Without this, downstream packets can't actually read the
    equations / numbers they depend on, and silently fall back to placeholders."""
    deps = [d.strip() for d in (packet["depends_on"] or "").split(",") if d.strip()]
    if not deps:
        return ""
    chunks = [
        "## upstream context — verified outputs from dependencies",
        "(read these BEFORE answering; the question references their results)",
    ]
    for dep in deps:
        runs = db.runs_for(dep)
        primary = next(
            (r for r in runs if r["role"] == "primary" and r["status"] == "success"),
            None,
        )
        if primary and primary["result_path"]:
            p = ROOT / primary["result_path"]
            if p.exists():
                chunks.append(f"\n### `{dep}` — verified primary\n\n{p.read_text()}\n")
            else:
                chunks.append(f"\n### `{dep}` — primary file missing on disk\n")
        else:
            chunks.append(f"\n### `{dep}` — no successful primary run yet\n")
    chunks.append("\n---\n")
    return "\n".join(chunks) + "\n"
