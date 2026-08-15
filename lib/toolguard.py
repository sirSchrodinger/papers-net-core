"""toolguard — hard caps for external processes papers-net spawns.

Born from the 2026-07-04 runaway: a `claude -p` (Opus) worker subagent still
had the permission-free built-in search tools available (`--allowedTools ""`
only skips permission PRE-APPROVAL — it does not remove tools from the model),
went looking for context in ~/.claude/projects/**/agent-*.jsonl transcripts
and issued bounded-repetition regexes like

    .{0,600}true cross.{0,400}

over multi-MB single-line JSONL files. One search process reached 9.3 GB RSS
and ate a full core; the whole net had to be frozen (see memory note
project_papers_karpathy_freeze_2026_07_04).

Three independent layers — any ONE of which stops that incident:

  L1  tool removal       providers._call_claude_sub now passes `--tools ""`
                         (+ --disallowedTools belt). Brains are pure
                         stdin→JSON text functions; they get NO built-in
                         tools, so no Grep/Glob/Bash at all.
  L2  resource ceiling   every external CLI spawn (claude / codex / agy) is
                         wrapped `prlimit --data=<cap>` (inherited by all
                         descendants — each process individually capped) and
                         run in its own session; run_capped() kills the WHOLE
                         process group on timeout. Plain
                         subprocess.run(timeout=) only kills the direct child
                         and orphans grandchildren — a runaway grep would
                         have survived it.
  L3  search-binary shim bin/toolguard/{grep,egrep,fgrep,rg,ugrep} shadow the
                         real binaries on the spawned processes' PATH:
                         pattern-complexity guard (this module's
                         pattern_risk), per-invocation timeout + memory cap,
                         and agent-*.jsonl / transcript exclusion. Matters
                         for agy (`--dangerously-skip-permissions` → can run
                         arbitrary shell) and any future tool-enabled spawn.

Nothing in the papers-net pipeline legitimately searches Claude Code
transcripts (verified 2026-07-07: zero references to `.claude/projects` or
`agent-*.jsonl` under bin/ lib/ server/), so the shim drops those targets
unconditionally.

Env knobs (all optional):
  PAPERSNET_SUBAGENT_DATA_MB   per-process RLIMIT_DATA for spawned CLIs
                               (default 6144 — node 24 + claude 2.1.202
                               verified OK under this; the 9.3GB runaway
                               would have died at 6GB)
  TOOLGUARD_TIMEOUT            per-grep-invocation wall clock seconds (30)
  TOOLGUARD_MEM_MB             per-grep-invocation RLIMIT_DATA MB (1024)
  TOOLGUARD_ALLOW=1            bypass the pattern-complexity REJECT only;
                               timeout + memory caps still apply
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHIM_DIR = ROOT / "bin" / "toolguard"

DEFAULT_DATA_MB = int(os.environ.get("PAPERSNET_SUBAGENT_DATA_MB", "6144"))

# Total chars of bounded-repetition window allowed on broad atoms before a
# pattern is rejected. `.{0,600}X.{0,400}` sums to 1000 → rejected;
# `Hwang.{0,4}Noh` (gem_integration_filter style) sums to 4 → fine.
MAX_BOUNDED_WINDOW = 100
# {m,} / {m,unbounded} counts as this much window.
UNBOUNDED_WINDOW_COST = 4096
MAX_PATTERN_LEN = 1000
MAX_UNBOUNDED_WILDCARDS = 4

# broad atom: `.`  or a shorthand class  or a bracket class — followed by a
# {m,n} counted repetition. Literal-char repetitions like `a{0,500}` are
# cheap (no window explosion) and not counted.
_BOUNDED_REP = re.compile(
    r"(?:\.|\\[sSwWdDbB]|\[[^\]]*\])\{(\d*)(?:(,)(\d*))?\}"
)
_UNBOUNDED_WILDCARD = re.compile(r"(?:\.|\\[sSwW]|\[[^\]]*\])[*+]")


def pattern_risk(pattern: str) -> str | None:
    """Return a human-readable reason if `pattern` is dangerous, else None.

    Heuristic, deliberately conservative: catches the observed runaway class
    (large bounded-repetition context windows over broad atoms) plus obvious
    blowups. Literal / fixed-string patterns always pass.
    """
    if pattern is None:
        return None
    if len(pattern) > MAX_PATTERN_LEN:
        return f"pattern length {len(pattern)} > {MAX_PATTERN_LEN}"
    window = 0
    for m in _BOUNDED_REP.finditer(pattern):
        lo, comma, hi = m.group(1), m.group(2), m.group(3)
        if hi:                      # {m,n} / {,n}
            window += int(hi)
        elif comma:                 # {m,} open-ended
            window += UNBOUNDED_WINDOW_COST
        elif lo:                    # {n} exact
            window += int(lo)
    if window > MAX_BOUNDED_WINDOW:
        return (f"bounded-repetition window total {window} chars > "
                f"{MAX_BOUNDED_WINDOW} (the 2026-07-04 runaway class)")
    n_wild = len(_UNBOUNDED_WILDCARD.findall(pattern))
    if n_wild > MAX_UNBOUNDED_WILDCARDS:
        return (f"{n_wild} unbounded wildcard repetitions (.*/.+/…) > "
                f"{MAX_UNBOUNDED_WILDCARDS}")
    return None


_LITERAL_RUN = re.compile(r"[A-Za-z0-9_ @/'\"-]{4,}")


def longest_literal(pattern: str) -> str:
    """Longest plain-literal run inside a regex — offered as the safe
    fixed-string (-F) fallback in rejection messages."""
    runs = _LITERAL_RUN.findall(pattern or "")
    return max(runs, key=len) if runs else ""


def guarded_env(base: dict | None = None) -> dict:
    """Copy of `base` (default os.environ) with the toolguard shim dir
    prepended to PATH so grep/rg/ugrep invocations in the child tree resolve
    to the guarded wrappers."""
    env = dict(base if base is not None else os.environ)
    path = env.get("PATH", "/usr/bin:/bin")
    shim = str(SHIM_DIR)
    if not path.startswith(shim + ":"):
        env["PATH"] = shim + ":" + path
    return env


def _prlimit_prefix(data_mb: int) -> list[str]:
    if shutil.which("prlimit"):
        return ["prlimit", f"--data={data_mb * 1024 * 1024}", "--"]
    return []  # degrade gracefully; L1/L3 still hold


def run_capped(
    cmd: list[str],
    *,
    input: str | None = None,
    timeout: float,
    cwd: str | None = None,
    env: dict | None = None,
    stdin=None,
    data_mb: int | None = None,
) -> subprocess.CompletedProcess:
    """Drop-in for subprocess.run(capture_output=True, text=True) that

      1. wraps `cmd` with `prlimit --data=<cap>` (inherited by every
         descendant — each process is individually capped), and
      2. starts the child in its OWN session, so on timeout the ENTIRE
         process group is killed (TERM, 5s grace, KILL). Plain
         subprocess.run(timeout=) kills only the direct child; on 4 Jul the
         runaway greps were grandchildren and survived exactly that way.

    Raises subprocess.TimeoutExpired (like subprocess.run) after the group
    is dead, so existing retry paths keep working.
    """
    mb = data_mb if data_mb is not None else DEFAULT_DATA_MB
    full = _prlimit_prefix(mb) + list(cmd)
    if env is None:
        env = guarded_env()
    popen_kwargs: dict = dict(
        cwd=cwd, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    if input is not None:
        popen_kwargs["stdin"] = subprocess.PIPE
    elif stdin is not None:
        popen_kwargs["stdin"] = stdin
    proc = subprocess.Popen(full, **popen_kwargs)
    try:
        out, err = proc.communicate(input=input, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        raise subprocess.TimeoutExpired(cmd, timeout)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _kill_group(proc: subprocess.Popen, grace: float = 5.0) -> None:
    """TERM the child's whole process group, then KILL survivors."""
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.time() + grace
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass
