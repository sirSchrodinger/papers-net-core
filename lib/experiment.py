"""run-experiment executor (2026-06-24): run a self-contained Python experiment in a
bubblewrap sandbox (no network, confined filesystem, CPU/memory/file-size caps) and capture
results.json + figure_*.png + provenance. Generalises the lib/pal.py single-scalar verifier
into a multi-artifact runner so papers-net can settle EMPIRICAL claims (sklearn/pandas/numeric),
not just symbolic ones — closing the ideation-execution gap.

Threat model: code is authored by our own claude_sub, not adversarial internet input. The real
risks are infinite loops, accidental network/host-FS access, and OOM — so namespace+seccomp+rlimit
(bubblewrap) is the right strength; VM-grade isolation is over-built. GPU is supported via the
``gpu=True`` / ``--gpu`` flag: it binds the host /dev/nvidia* nodes into the sandbox (the driver
.so live under /usr, already ro-bound; torch+CUDA ships in the venv). Default stays CPU-only.

The experiment should write its measured numbers to ``results.json`` and any plots to
``figure_*.png`` in its working directory. Only the stderr/stdout tail + results.json are fed
back to the LLM (keeps token cost tiny; the AI-Scientist-v1 lesson).

CLI:  ./.venv/bin/python lib/experiment.py <script.py|-> [--timeout S] [--workdir DIR] [--keep]
"""
from __future__ import annotations
import argparse, hashlib, json, resource, shutil, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
VENV_PY = VENV / "bin" / "python"
HAVE_BWRAP = shutil.which("bwrap") is not None
DEFAULT_TIMEOUT = 600
MAX_AS = 3 * (1 << 30)        # 3 GiB address space
MAX_FSIZE = 256 * (1 << 20)   # 256 MiB max single file
TAIL = 2000                   # chars of std{out,err} fed back
PREAMBLE = "import matplotlib\nmatplotlib.use('Agg')\n"  # headless figures by default


def _rlimits(timeout: int):
    resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout + 5))
    resource.setrlimit(resource.RLIMIT_AS, (MAX_AS, MAX_AS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FSIZE, MAX_FSIZE))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


NVIDIA_NODES = ("/dev/nvidia0", "/dev/nvidiactl", "/dev/nvidia-uvm",
                "/dev/nvidia-uvm-tools", "/dev/nvidia-modeset")


def _bwrap_cmd(work: Path, script: Path, gpu: bool = False) -> list[str]:
    binds = ["--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc",
             "--ro-bind", str(VENV), str(VENV)]
    for p in ("/bin", "/lib", "/lib64", "/sbin"):
        if Path(p).exists():
            binds += ["--ro-bind", p, p]
    gpu_binds = []
    if gpu:
        # Pass the GPU device nodes through the fresh --dev tmpfs. The driver .so
        # (libcuda / libnvidia-ml) live under /usr, already ro-bound, so torch+CUDA resolve.
        for node in NVIDIA_NODES:
            if Path(node).exists():
                gpu_binds += ["--dev-bind", node, node]
    # GPU compute needs no network, so --unshare-all (incl. --unshare-net) is kept.
    return (["bwrap", "--unshare-all", "--die-with-parent", "--new-session",
             "--proc", "/proc", "--dev", "/dev"] + binds + gpu_binds +
            ["--bind", str(work), str(work), "--chdir", str(work),
             str(VENV_PY), "-I", str(script)])


def run_experiment(code: str, *, timeout: int = DEFAULT_TIMEOUT,
                   workdir: str | None = None, keep: bool = False,
                   gpu: bool = False) -> dict:
    """Execute ``code`` in a sandbox; return a dict with ok/exit/results/artifacts/provenance.
    ``gpu=True`` exposes the host NVIDIA GPU (torch.cuda) inside the sandbox."""
    work = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="pnet-exp-"))
    work.mkdir(parents=True, exist_ok=True)
    script = work / "experiment.py"
    script.write_text(PREAMBLE + code)
    code_hash = hashlib.sha256(code.encode()).hexdigest()[:16]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "MPLBACKEND": "Agg",
           "OPENBLAS_NUM_THREADS": "2", "OMP_NUM_THREADS": "2"}
    if gpu:
        env["CUDA_VISIBLE_DEVICES"] = "0"
    if HAVE_BWRAP:
        cmd, preexec = _bwrap_cmd(work, script, gpu=gpu), None
    else:
        cmd, preexec = [str(VENV_PY), "-I", str(script)], (lambda: _rlimits(timeout))
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              cwd=str(work), preexec_fn=preexec, env=env)
        rc, out, err, timed_out = proc.returncode, proc.stdout, proc.stderr, False
    except subprocess.TimeoutExpired as e:
        rc, out, err, timed_out = -1, (e.stdout or ""), (e.stderr or "") + f"\n[timeout {timeout}s]", True
    except Exception as e:  # bwrap/exec failure
        rc, out, err, timed_out = -2, "", f"[executor error: {e}]", False
    wall = round(time.time() - t0, 2)
    results = {}
    rj = work / "results.json"
    if rj.exists():
        try:
            results = json.loads(rj.read_text())
        except Exception as ex:
            err += f"\n[results.json parse error: {ex}]"
    figs = sorted({str(p) for p in list(work.glob("figure_*.png")) + list(work.glob("*.png"))})
    res = {
        "ok": rc == 0 and not timed_out,
        "exit_code": rc, "timed_out": timed_out, "wall_s": wall,
        "results": results,
        "stdout_tail": (out or "")[-TAIL:], "stderr_tail": (err or "")[-TAIL:],
        "artifacts": figs,
        "provenance": {"code_sha256_16": code_hash,
                       "sandbox": ("bwrap" if HAVE_BWRAP else "subprocess+rlimit") + ("+gpu" if gpu else ""),
                       "gpu": gpu,
                       "venv": str(VENV_PY), "workdir": str(work), "wall_s": wall},
    }
    if not keep and not workdir and not figs and not results:
        shutil.rmtree(work, ignore_errors=True)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Run a self-contained Python experiment in a sandbox.")
    ap.add_argument("script", help="path to a .py file, or '-' for stdin")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--gpu", action="store_true", help="expose the NVIDIA GPU (torch.cuda) in the sandbox")
    a = ap.parse_args()
    src = sys.stdin.read() if a.script == "-" else Path(a.script).read_text()
    print(json.dumps(run_experiment(src, timeout=a.timeout, workdir=a.workdir, keep=a.keep, gpu=a.gpu), indent=2))
