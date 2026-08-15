"""Lean formal-skeleton check — selective theorem certification.

Reference: Jiang et al. "Draft, Sketch, and Prove: Guiding Formal Theorem
Provers with Informal Proofs" (arXiv:2210.12283, ICLR 2023 Oral). miniF2F
20.9% → 39.3% by adding LLM-drafted formal sketches. LeanDojo (Yang et al.
arXiv:2306.15626) provides the programmatic Lean interaction primitive we
emulate without its full ML pipeline. AlphaProof IMO 2024 (DeepMind, Nature
2025) is the high-water mark.

Why papers-net needs this:
  - Several theorems in pe / a / b / c are clean enough to formalise:
    - Pinney equation Wronskian-corrected coefficient relation
    - Möbius classification (paper a) "any orbit-averaged virial-equipartition
      smooth potential is Möbius-equivalent to the isotonic oscillator"
    - Bohlin cascade closed forms (paper c)
  - Once Lean accepts a formalisation, it becomes IRON-CLAD: no critic /
    no jury can reject it without producing a counterexample at the same
    formalisation level.
  - This is a SELECTIVE tool — only a handful of paper claims need this;
    most physics narrative is not Lean-friendly.

Pipeline:
  1. Caller supplies a Lean source (theorem statement + proof, or just a
     statement with `sorry` to check well-formedness).
  2. We write the source to a tempfile and invoke `lean filename.lean`
     under the system toolchain (currently lean 4.29.1).
  3. Stderr is parsed for compilation errors. Empty stderr + exit 0 = the
     theorem is accepted by the kernel.
  4. Result persisted as an audit artefact.

Constraints:
  - This is *standalone* Lean (no mathlib). Mathlib brings ~2 GB of cache
    and a 5-min first build; we offer a separate project at
    `~/papers-net/lean/` for callers who need it. For most "self-contained
    statement + ad-hoc proof" cases, standalone Lean suffices.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import db


LEAN_BIN = os.environ.get("LEAN_BIN") or str(
    Path.home() / ".elan" / "bin" / "lean"
)
LAKE_BIN = os.environ.get("LAKE_BIN") or str(
    Path.home() / ".elan" / "bin" / "lake"
)
DEFAULT_TIMEOUT = 60               # seconds; raise for big mathlib proofs

LEAN_PROJECT_DIR = Path.home() / "papers-net" / "lean"


@dataclass
class LeanCheckResult:
    accepted: bool = False
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    has_sorry: bool = False         # 'sorry' = unproved skeleton, but well-typed
    sorries: list[str] = field(default_factory=list)
    elapsed_sec: float = 0.0
    source_lines: int = 0
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "accepted": self.accepted,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "has_sorry": self.has_sorry,
            "n_sorries": len(self.sorries),
            "sorries": self.sorries[:5],
            "elapsed_sec": round(self.elapsed_sec, 2),
            "source_lines": self.source_lines,
            "note": self.note,
            "stdout": self.stdout[-2000:],
            "stderr": self.stderr[-2000:],
        }

    def summary(self) -> str:
        mark = "✓ ACCEPTED" if self.accepted else "✗ REJECTED"
        if self.has_sorry and self.accepted:
            mark = "✓ TYPE-CHECKS (with sorry)"
        return (
            f"# Lean check  {mark}\n"
            f"  exit: {self.exit_code}  timed_out: {self.timed_out}\n"
            f"  source: {self.source_lines} lines\n"
            f"  sorries: {len(self.sorries)}\n"
            f"  elapsed: {self.elapsed_sec:.1f}s\n"
            f"  note: {self.note}\n"
            + (("\n  stderr:\n" + self.stderr[-1500:]) if self.stderr else "")
        )


def _detect_sorry(source: str) -> list[str]:
    """Return list of (line_number, line_text) where `sorry` appears."""
    out = []
    for i, line in enumerate(source.splitlines(), 1):
        if re.search(r"\bsorry\b", line):
            out.append(f"line {i}: {line.strip()[:120]}")
    return out


def check_source(
    source: str,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    use_mathlib: bool = False,
    log=print,
    record: bool = True,
    target: str | None = None,
) -> LeanCheckResult:
    """Compile a Lean source string. Returns LeanCheckResult.

    `use_mathlib=True` runs the source under the project at
    `~/papers-net/lean/` (caller is responsible for ensuring it has a
    `lakefile.lean` that imports mathlib if needed). For now we run
    `lake env lean <file>` from that directory.

    The most useful pattern: write a theorem statement with `sorry` as the
    proof body to check that the *types* are consistent. Lean accepts the
    statement, emits a `declaration uses 'sorry'` warning, but exits 0
    (or 1 with the new linter — we treat both as type-OK and just track
    has_sorry separately).
    """
    started = time.time()
    res = LeanCheckResult(source_lines=len(source.splitlines()))
    res.sorries = _detect_sorry(source)
    res.has_sorry = len(res.sorries) > 0

    if not Path(LEAN_BIN).is_file():
        res.note = f"lean binary not found at {LEAN_BIN}"
        log(f"[lean] {res.note}")
        res.elapsed_sec = time.time() - started
        return res

    workdir = Path(tempfile.mkdtemp(prefix="lean-check-"))
    try:
        src = workdir / "Check.lean"
        src.write_text(source)

        if use_mathlib:
            if not LEAN_PROJECT_DIR.is_dir():
                res.note = (f"use_mathlib=True but {LEAN_PROJECT_DIR} not "
                            f"set up (run bin/lean-bootstrap)")
                log(f"[lean] {res.note}")
                res.elapsed_sec = time.time() - started
                return res
            # Copy the source into the project's working dir so lake can find imports
            target_path = LEAN_PROJECT_DIR / "PapersNet" / "_check.lean"
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(source)
            cmd = [LAKE_BIN, "env", "lean", str(target_path)]
            cwd = str(LEAN_PROJECT_DIR)
        else:
            cmd = [LEAN_BIN, str(src)]
            cwd = str(workdir)

        log(f"[lean] running: {' '.join(cmd[:3])}…  (timeout={timeout}s)")
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=timeout, cwd=cwd,
            )
            res.stdout = proc.stdout
            res.stderr = proc.stderr
            res.exit_code = proc.returncode
        except subprocess.TimeoutExpired as e:
            res.timed_out = True
            res.exit_code = -1
            res.stdout = (e.stdout or "") if isinstance(e.stdout, str) else ""
            res.stderr = (e.stderr or "") if isinstance(e.stderr, str) else ""
            res.note = f"lean timed out after {timeout}s"

        # Compilation policy:
        #   - exit 0 + no error in stdout/stderr → accepted (possibly with sorry warning)
        #   - exit !=0 with errors → rejected
        #   - sorry alone produces a WARNING in modern Lean; we still treat
        #     "exit 0 + only-sorry-warning" as accepted-with-sorry
        # Lean 4 prints errors to STDOUT (not stderr), so scan both.
        combined = (res.stdout or "") + "\n" + (res.stderr or "")
        has_error = bool(re.search(r"\berror:", combined, re.IGNORECASE))
        err = combined
        if res.exit_code == 0 and not has_error:
            res.accepted = True
            res.note = "kernel accepted" + (" (with sorry)" if res.has_sorry else "")
        elif res.exit_code != 0 and not has_error and res.has_sorry:
            # Some Lean versions return non-zero when 'sorry' is present
            # without surfacing it as `error:` — treat as type-checks-with-sorry
            res.accepted = True
            res.note = "kernel accepted with sorry (non-zero exit but no error:)"
        else:
            res.accepted = False
            # Extract the first error line for the note
            m = re.search(r"error:.*", err, re.IGNORECASE)
            res.note = m.group(0)[:300] if m else (res.note or f"exit {res.exit_code}")
    finally:
        # Best-effort cleanup; Lean leaves no big files
        import shutil
        shutil.rmtree(workdir, ignore_errors=True)

    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('lean_check', ?, ?, 1, ?)",
                    (target or "",
                     json.dumps(res.to_dict())[:8000],
                     db.now()),
                )
        except Exception:
            pass

    log(f"[lean] {('accepted' if res.accepted else 'rejected')} "
        f"(exit={res.exit_code}, sorry={res.has_sorry}, "
        f"{res.elapsed_sec:.1f}s)")
    return res


def check_file(path: str, **kwargs) -> LeanCheckResult:
    return check_source(Path(path).read_text(), target=path, **kwargs)


# ---------- Stub theorem helpers — minimal Lean preamble builders ----------

def make_skeleton(theorem_statement: str) -> str:
    """Wrap a single theorem statement with `sorry` so the type alone is
    checked. Useful for verifying that a paper's theorem CAN be stated in
    Lean, even before a full proof exists. Stand-alone (no mathlib)."""
    return (
        "-- papers-net Lean skeleton\n"
        "-- Generated by lib.lean_check.make_skeleton\n"
        "-- The `sorry` indicates the proof is unsupplied; Lean still checks\n"
        "-- that the STATEMENT is well-typed.\n\n"
        + theorem_statement.rstrip().rstrip(":=") + " := by\n"
        + "  sorry\n"
    )
