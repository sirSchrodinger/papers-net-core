"""PAL — Program-Aided Language Models for numerical claim verification.

Reference: Gao et al. "PAL: Program-Aided Language Models" (arXiv:2211.10435).
NL problem → executable Python → interpreter result. SOTA on 12 reasoning
benchmarks at the time (notably GSM8K, ASDiv, AQuA, COIN); flawless arithmetic
because the math is done by the interpreter, not the LLM.

In papers-net: when a worker primary contains a numerical claim ("the
coefficient is 1/16", "the integral evaluates to π/4", "m_φ = 3.82 meV"), we
ask an LLM to RECOMPUTE the same quantity in Python (sympy / numpy / scipy /
mpmath) and compare. Numerical hallucination — Sakana v1's #1 failure mode
(Beel arXiv:2502.14297) — is closed by this loop.

Sandbox model:
  - subprocess.run with a heavily-restricted env (no network, no filesystem
    writes outside /tmp/pal-*, hard CPU + memory limits via resource.setrlimit)
  - timeout 30s default
  - we forward stdout / stderr verbatim for audit. The LAST line of stdout
    that parses as a Python literal is the "computed value".
  - allow only sympy / numpy / scipy / mpmath / math / fractions imports;
    refuse if any other top-level import is detected (lightweight static
    check; not a full sandbox — claude_sub already runs in user-space).

Caveats:
  - This is NOT a maximally-secure sandbox. claude_sub itself is the agent
    writing code; if the agent goes rogue the OS sandbox above (systemd
    user, OOM protection, no root) is the actual safety net. We add a
    blocklist + resource caps to keep typical accidents (infinite loops,
    huge memory) from taking down the daemon.
"""
from __future__ import annotations

import json
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import providers, brains, db


CODER_SYSTEM = (
    "You are a NUMERICAL VERIFIER. Given a single quantitative claim, write "
    "a SHORT, SELF-CONTAINED Python program that recomputes the claim from "
    "first principles using sympy / numpy / scipy / mpmath, and prints the "
    "result on the LAST line of stdout in a parseable form (a Python "
    "literal: int, float, Fraction, or sympy.Rational).\n\n"
    "Rules:\n"
    "  - One file. ≤60 lines.\n"
    "  - Allowed imports ONLY: sympy, numpy, scipy, mpmath, math, fractions, "
    "    decimal, cmath. NO os, sys, subprocess, requests, file I/O.\n"
    "  - Use exact arithmetic (sympy / Fraction) where possible. Floats only "
    "    when the claim is float (physical constants, decimal expansions).\n"
    "  - The LAST `print(...)` MUST emit ONLY the computed value — no label, "
    "    no units, no commentary. The harness parses LAST stdout line.\n"
    "  - If the claim cannot be computed without external data (e.g. it "
    "    references CODATA constants you don't have to ≥6 sig figs in your "
    "    weights), print `print('ABSTAIN: <why>')` instead and stop. Don't "
    "    fabricate.\n\n"
    "Output a SINGLE ```python fence containing the full script. No prose "
    "outside the fence."
)

REVIEWER_SYSTEM = (
    "You are comparing a CLAIMED numerical value to an INDEPENDENTLY computed "
    "Python result. Decide AGREE / DISAGREE / UNCLEAR.\n\n"
    "AGREE if the values match to a tolerance reasonable for the context "
    "(exact integers/rationals must match exactly; floats: relative error "
    "≤ 1e-6 unless the claim itself was given to fewer sig figs).\n\n"
    "DISAGREE if values differ beyond tolerance.\n\n"
    "UNCLEAR if the script abstained or returned non-numeric output.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"verdict": "AGREE|DISAGREE|UNCLEAR", '
    '"claimed": "<the claimed value as written>", '
    '"computed": "<the computed value or null>", '
    '"relative_error": "<as a decimal or null>", '
    '"note": "<≤1 sentence — the specific source of agreement or mismatch>"}'
)


# Static safety check — refuse code that imports forbidden modules.
ALLOWED_TOP_LEVEL_MODULES = {
    "sympy", "numpy", "scipy", "mpmath", "math", "fractions",
    "decimal", "cmath", "itertools", "functools", "operator",
}
FORBIDDEN_PATTERN = re.compile(
    r"\b(?:os|sys|subprocess|requests|urllib|socket|shutil|pathlib|"
    r"importlib|__import__|open|exec|eval|compile|input)\b"
)


@dataclass
class PalResult:
    claim: str
    code: str = ""
    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    timed_out: bool = False
    last_line: str = ""
    parsed_value: Any = None
    abstained: bool = False
    verdict: str = "UNCLEAR"
    claimed_value: str = ""
    computed_value: str = ""
    relative_error: str | None = None
    note: str = ""
    cost_usd: float = 0.0
    elapsed_sec: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "claim": self.claim,
            "verdict": self.verdict,
            "claimed_value": self.claimed_value,
            "computed_value": self.computed_value,
            "relative_error": self.relative_error,
            "note": self.note,
            "abstained": self.abstained,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "stdout": self.stdout[-2000:],
            "stderr": self.stderr[-1000:],
            "code": self.code,
            "cost_usd": round(self.cost_usd, 4),
            "elapsed_sec": round(self.elapsed_sec, 2),
            "error": self.error,
        }


def _extract_python(text: str) -> str:
    """Pull the first ```python ... ``` fence."""
    m = re.search(r"```python\s*\n(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    # fallback: any code fence
    m = re.search(r"```\s*\n(.*?)```", text, re.DOTALL)
    return m.group(1).strip() if m else text.strip()


def _safety_scan(code: str) -> str | None:
    """Return None if code looks safe, else an error string."""
    # block obvious escape hatches
    bad = FORBIDDEN_PATTERN.search(code)
    if bad:
        return f"forbidden token in code: {bad.group(0)!r}"
    # check imports against allowlist
    for line in code.splitlines():
        line = line.strip()
        if line.startswith("import "):
            mod = line[len("import "):].split()[0].split(".")[0].rstrip(",")
            if mod not in ALLOWED_TOP_LEVEL_MODULES:
                return f"forbidden import: {mod!r}"
        elif line.startswith("from "):
            mod = line[len("from "):].split()[0].split(".")[0]
            if mod not in ALLOWED_TOP_LEVEL_MODULES:
                return f"forbidden import: {mod!r}"
    return None


def _exec_in_sandbox(code: str, *, timeout: int = 30) -> dict:
    """Run code in a subprocess with resource limits. Returns
    {stdout, stderr, exit_code, timed_out}."""
    workdir = Path(tempfile.mkdtemp(prefix="pal-"))
    try:
        script_path = workdir / "claim.py"
        script_path.write_text(code)

        def _set_limits():
            # CPU seconds (soft = hard = timeout)
            resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout + 5))
            # Address space: 1 GiB
            resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
            # File size: 16 MiB (no big writes)
            resource.setrlimit(resource.RLIMIT_FSIZE, (16 << 20, 16 << 20))
            # No core dump
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        env = {
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": str(workdir),
            "TMPDIR": str(workdir),
            "LANG": "C.UTF-8",
            "PYTHONPATH": "",
            "PYTHONUNBUFFERED": "1",
        }
        try:
            # -I = isolated mode (ignores PYTHONPATH, user site, script dir).
            # -S would skip site.py entirely, but we NEED site.py to load the
            # venv's sympy/numpy/scipy from .venv/lib/.../site-packages, so we
            # drop -S. -I alone is sufficient isolation since the env dict we
            # pass already strips PYTHONPATH and the safety_scan blocks
            # forbidden imports.
            proc = subprocess.run(
                [sys.executable, "-I", str(script_path)],
                capture_output=True, text=True, timeout=timeout,
                env=env, cwd=str(workdir),
                preexec_fn=_set_limits,
            )
            return {
                "stdout": proc.stdout, "stderr": proc.stderr,
                "exit_code": proc.returncode, "timed_out": False,
            }
        except subprocess.TimeoutExpired as e:
            return {
                "stdout": (e.stdout or "") if isinstance(e.stdout, str) else "",
                "stderr": (e.stderr or "") if isinstance(e.stderr, str) else "",
                "exit_code": -1, "timed_out": True,
            }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _last_meaningful_line(stdout: str) -> str:
    for line in reversed(stdout.strip().splitlines()):
        s = line.strip()
        if s:
            return s
    return ""


def _parse_value(line: str) -> tuple[Any, bool]:
    """Returns (value, abstained)."""
    if line.startswith("ABSTAIN"):
        return None, True
    # Try Fraction
    if "/" in line and re.fullmatch(r"-?\d+/\d+", line):
        try:
            from fractions import Fraction
            return Fraction(line), False
        except Exception:
            pass
    # Try int
    try:
        return int(line), False
    except ValueError:
        pass
    # Try float
    try:
        return float(line), False
    except ValueError:
        pass
    return line, False


def verify(
    claim: str,
    *,
    coder_model: str = "claude_sub:fresh_opus",
    reviewer_model: str = "openai:gpt-5.5",
    timeout: int = 30,
    log=print,
    record: bool = True,
    target: str | None = None,
) -> PalResult:
    """Recompute a numerical claim via LLM-generated Python. Returns PalResult.

    The coder and reviewer should be DIFFERENT families (default:
    claude_sub:fresh_opus to write code, openai:gpt-5.5 to compare). Same-
    family setups risk shared blind spots.
    """
    started = time.time()
    res = PalResult(claim=claim.strip())

    # 1) generate code
    coder_user = (
        f"## numerical claim to verify\n\n{claim.strip()}\n\n"
        f"## task\n"
        f"Write a Python script per the schema above. Last line of stdout "
        f"must be ONLY the computed value (or `ABSTAIN: <reason>`)."
    )
    try:
        coder_result = providers.call(coder_model, CODER_SYSTEM, coder_user)
    except Exception as e:
        res.error = f"coder call failed: {e}"
        res.elapsed_sec = time.time() - started
        log(f"[pal] coder failed: {e}")
        return res
    res.cost_usd += float(coder_result.get("cost_usd", 0.0))
    code = _extract_python(coder_result.get("text", ""))
    res.code = code

    # 2) safety scan
    bad = _safety_scan(code)
    if bad:
        res.error = f"unsafe code: {bad}"
        res.note = res.error
        res.elapsed_sec = time.time() - started
        log(f"[pal] {bad} — refusing to execute")
        return res

    # 3) execute in sandbox
    sb = _exec_in_sandbox(code, timeout=timeout)
    res.stdout = sb["stdout"]
    res.stderr = sb["stderr"]
    res.exit_code = sb["exit_code"]
    res.timed_out = sb["timed_out"]
    log(f"[pal] sandbox: exit={res.exit_code} timed_out={res.timed_out} "
        f"stdout={len(res.stdout)}b stderr={len(res.stderr)}b")
    if res.timed_out:
        res.verdict = "UNCLEAR"
        res.note = f"sandbox timed out at {timeout}s"
        res.elapsed_sec = time.time() - started
        if record:
            _record(res, target)
        return res
    res.last_line = _last_meaningful_line(res.stdout)
    res.parsed_value, res.abstained = _parse_value(res.last_line)
    if res.abstained:
        res.verdict = "UNCLEAR"
        res.note = res.last_line
        res.computed_value = ""
    else:
        res.computed_value = str(res.parsed_value) if res.parsed_value is not None else res.last_line

    # 4) reviewer compares
    if not res.abstained and not res.error:
        reviewer_user = (
            f"## claim\n{claim.strip()}\n\n"
            f"## independently computed result\n"
            f"  last_line_of_stdout: {res.last_line!r}\n"
            f"  parsed_value: {res.parsed_value!r}\n"
            f"  exit_code: {res.exit_code}\n"
            f"  stderr_excerpt: {res.stderr[:400]!r}\n\n"
            f"Decide AGREE / DISAGREE / UNCLEAR per the JSON schema."
        )
        try:
            rev_result = providers.call(reviewer_model, REVIEWER_SYSTEM, reviewer_user)
            res.cost_usd += float(rev_result.get("cost_usd", 0.0))
            parsed = brains.parse_json_block(rev_result.get("text", "")) or {}
            res.verdict = (parsed.get("verdict") or "UNCLEAR").upper()
            res.claimed_value = (parsed.get("claimed") or "").strip()
            res.computed_value = (parsed.get("computed")
                                  or res.computed_value).strip()
            res.relative_error = parsed.get("relative_error")
            res.note = (parsed.get("note") or "").strip()
        except Exception as e:
            res.verdict = "UNCLEAR"
            res.note = f"reviewer failed: {e}"

    res.elapsed_sec = time.time() - started
    log(f"[pal] verdict={res.verdict} computed={res.computed_value!r} "
        f"({res.elapsed_sec:.1f}s, ${res.cost_usd:.4f})")
    if record:
        _record(res, target)
    return res


def _record(res: PalResult, target: str | None) -> None:
    try:
        with db.conn() as c:
            c.execute(
                "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                "VALUES ('pal_verify', ?, ?, 1, ?)",
                (target or "",
                 json.dumps(res.to_dict())[:8000],
                 db.now()),
            )
    except Exception:
        pass
