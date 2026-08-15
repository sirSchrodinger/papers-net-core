"""Provider routing.

Two backends:
  1. claude_sub      → spawn `claude -p` subprocess (subscription, $0).
  2. api_litellm     → call litellm.completion (OpenAI / Gemini / DeepSeek).

Each call returns a dict: {text, model, cost_usd, duration_sec}.
"""
import os
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml

from . import toolguard

ROOT = Path(__file__).resolve().parent.parent
MODELS_PATH = ROOT / "models.yaml"


def load_models() -> dict[str, Any]:
    with open(MODELS_PATH) as f:
        return yaml.safe_load(f)


# v3.6 (4 May) — drift-tolerant aliases. Directors / strategist sometimes
# emit spawn bodies with non-canonical provider keys (e.g. `claude:opus-4-5`
# instead of the only valid Anthropic alias `claude_sub:fresh_opus`). The
# spawn would otherwise fail at worker.run_primary with "unknown provider".
# We resolve drift here so the work still runs; the original drift is logged
# upstream by `apply_spawns` so the constitution / self-critique can flag it.
PROVIDER_ALIAS = {
    "claude":    "claude_sub",
    "anthropic": "claude_sub",
    "chatgpt":   "openai",
    "google":    "gemini",
}

# Per-provider model alias: when an unknown model is named under a known
# provider, fall back to the family's "default" choice rather than failing.
MODEL_DEFAULT = {
    "claude_sub": "fresh_opus",
    "openai":     "gpt-5.5",
    "gemini":     "gemini-2.5-pro",
    "deepseek":   "deepseek-v4-pro",
}


def resolve(target: str) -> tuple[str, str, dict]:
    """Resolve 'provider:model' → (provider, model, cfg). Tolerates common
    LLM drift via PROVIDER_ALIAS / MODEL_DEFAULT."""
    if ":" not in target:
        raise ValueError(f"target must be 'provider:model', got {target!r}")
    prov, model = target.split(":", 1)
    prov = PROVIDER_ALIAS.get(prov, prov)
    cfg = load_models()
    if prov not in cfg["providers"]:
        raise ValueError(f"unknown provider {prov!r}")
    p = cfg["providers"][prov]
    if model not in p["models"]:
        # Try a model-name alias too: 'opus*' / 'sonnet*' / 'haiku*' under
        # claude_sub all collapse to fresh_opus / sonnet / haiku.
        m_lo = model.lower()
        if prov == "claude_sub":
            if "opus" in m_lo and "fresh_opus" in p["models"]:
                model = "fresh_opus"
            elif "haiku" in m_lo and "haiku" in p["models"]:
                model = "haiku"
            elif "sonnet" in m_lo and "sonnet" in p["models"]:
                model = "sonnet"
        if model not in p["models"]:
            fallback = MODEL_DEFAULT.get(prov)
            if fallback and fallback in p["models"]:
                model = fallback
            else:
                raise ValueError(f"unknown model {prov}:{model}")
    return prov, model, {"provider": p, "model": p["models"][model]}


def call(target: str, system: str, user: str, max_tokens: int = 8000) -> dict:
    prov, model, cfg = resolve(target)
    p_cfg = cfg["provider"]
    m_cfg = cfg["model"]
    if p_cfg["type"] == "subprocess":
        dialect = p_cfg.get("dialect", "claude")
        if dialect == "claude":
            return _call_claude_sub(model, system, user, m_cfg)
        if dialect == "codex":
            return _call_codex(model, system, user, m_cfg)
        if dialect == "gemini":
            return _call_gemini_cli(model, system, user, m_cfg)
        raise ValueError(f"unknown subprocess dialect {dialect!r}")
    elif p_cfg["type"] == "api_litellm":
        return _call_litellm(prov, model, system, user, p_cfg, m_cfg, max_tokens)
    raise ValueError(f"unknown provider type {p_cfg['type']!r}")


def _compose_prompt(system: str, user: str) -> str:
    """Codex and gemini-cli have no native system-prompt flag; we prepend it
    so it still steers the response."""
    if not system:
        return user
    return f"{system}\n\n---\n\n{user}"


def _call_codex(model: str, system: str, user: str, m_cfg: dict) -> dict:
    """OpenAI Codex CLI — auths via ChatGPT Plus/Pro OAuth (no API key).

    ChatGPT-account codex only allows a small whitelist of models (e.g.
    gpt-5.5) plus the implicit default. If cli_id is empty or "default", we
    omit -m and let codex pick what the plan allows.
    """
    cli_id = m_cfg.get("cli_id", "")
    prompt = _compose_prompt(system, user)
    # v3.9.1 (6 May): pipe prompt via STDIN (codex help: "If not provided
    # as an argument, instructions are read from stdin"). Argv-based prompt
    # was hitting "Reading additional input from stdin..." exit 1 on long
    # prompts (≥ ~3KB observed); stdin path is the documented fallback.
    cmd = ["codex", "exec", "--skip-git-repo-check"]
    if cli_id and cli_id != "default":
        cmd += ["-m", cli_id]
    # NOTE: no prompt arg — read from stdin
    start = time.time()
    env = toolguard.guarded_env({**os.environ, "TERM": "dumb", "NO_COLOR": "1"})
    # v3.9.3 (7 Jul): run_capped = prlimit --data ceiling on the whole child
    # tree + process-group kill on timeout (see lib/toolguard.py, the 4 Jul
    # 9.3GB runaway-grep incident).
    proc = toolguard.run_capped(
        cmd, input=prompt, timeout=3600, cwd="/tmp", env=env,
    )
    elapsed = int(time.time() - start)
    # v3.9.1 (6 May): codex sometimes exits 0 but writes "ERROR: usage
    # limit" to stderr (ChatGPT account quota hit). Detect that path
    # and either fall back to OpenAI direct API (if key set) or surface
    # a clean RuntimeError.
    combined = (proc.stderr or "") + "\n" + (proc.stdout or "")
    usage_limit_hit = ("usage limit" in combined.lower()
                       or "hit your usage limit" in combined.lower())
    if usage_limit_hit:
        # Fallback chain when codex Plus quota hit:
        #   1) OPENAI_API_KEY → direct OpenAI API
        #   2) OPENROUTER_API_KEY → OpenRouter route to gpt-5 (token-priced)
        #   3) raise (no fallback path available)
        if os.environ.get("OPENAI_API_KEY"):
            return _call_openai_api(model, system, user, m_cfg)
        # v3.9.5 (8 Jul 2026): OpenRouter spillover REMOVED — owner retired
        # OpenRouter (cost). On codex quota the call now raises; the worker
        # level handles it: pre-call is_choked reroutes openai→deepseek
        # (FALLBACK_BY_PROVIDER) and in-call failures hit the choke-requeue
        # path (no attempt burned). 'usage limit' must stay in this message —
        # worker's choke-marker matching keys off it.
        raise RuntimeError(f"codex usage limit hit: {combined[:300].strip()}")
    if proc.returncode != 0:
        raise RuntimeError(f"codex exit {proc.returncode}: {proc.stderr[:500]}")
    return {
        "text": proc.stdout.strip(),
        "model": cli_id,
        "cost_usd": 0.0,
        "duration_sec": elapsed,
        "tokens_in": 0,
        "tokens_out": 0,
    }


# Gemini CLI hard timeout per attempt. The CLI can hang for many minutes-to-forever
# (observed 1263s+ in a 15 Jun cross-family run); the old 3600s let one hung call
# block a whole tick. 150s/attempt + clean error => graceful family-degradation.
# NOTE (verified 15 Jun 2026): the legacy `gemini` CLI is deprecated 18 Jun 2026 and
# its hosted response path stops responding for Free/AI-Pro/AI-Ultra accounts; migrate
# to the Antigravity CLI (binary rename + GEMINI_API_KEY -> AV_API_KEY). Until then,
# expect hangs/limits; this timeout keeps the panel alive by skipping gemini fast.
GEMINI_TIMEOUT_SEC = 150


def _call_gemini_cli(model: str, system: str, user: str, m_cfg: dict) -> dict:
    """Google Gemini via the Antigravity CLI (`agy`) on the Google-OAuth tier — the old
    gemini CLI's free backend was shut down 18 Jun 2026. Needs a one-time `agy` login."""
    cli_id = m_cfg.get("cli_id") or ""
    prompt = _compose_prompt(system, user)
    # 2026-06-24: the free-OAuth gemini CLI backend was shut down (18 Jun 2026; the binary
    # now hangs/410s for free-individual OAuth). Migrated to the Antigravity CLI ("agy"),
    # which carries the free Google-OAuth tier forward. ONE-TIME interactive login required:
    # run `agy` once and sign in with Google. We omit --model so agy uses whatever the free
    # tier allows (default Gemini 3.5 Flash).
    import shutil
    agy = os.path.expanduser("~/.local/bin/agy")
    if not os.path.exists(agy):
        agy = shutil.which("agy") or "agy"
    cmd = [agy, "-p", prompt, "--dangerously-skip-permissions"]
    if cli_id:
        # 2026-07-02: pin the model explicitly via the agy display-name string
        # (e.g. "Gemini 3.1 Pro (High)"). Previously --model was omitted, so agy
        # silently served its tier default (Gemini 3.5 Flash) and every named model
        # in models.yaml — including default_critique's gemini-2.5-pro — was inert.
        # Empty cli_id still falls through to agy's tier default.
        cmd += ["--model", cli_id]
    start = time.time()
    # v3.9.3 (7 Jul): guarded_env prepends bin/toolguard to PATH. agy runs with
    # --dangerously-skip-permissions (it CAN shell out), so the grep-family
    # shim + run_capped's prlimit/process-group-kill matter most here.
    env = toolguard.guarded_env(
        {**os.environ, "TERM": "dumb", "NO_COLOR": "1",
         "PATH": os.path.expanduser("~/.local/bin") + ":" + os.environ.get("PATH", "/usr/bin:/bin")})
    # Up to 2 attempts: the gemini CLI intermittently exits non-zero under
    # concurrent tick load (OAuth/rate/transient blip). One backed-off retry
    # recovers it instead of failing the packet (mirrors the claude_sub retry).
    proc = None
    for _attempt in range(2):
        try:
            proc = toolguard.run_capped(
                cmd, timeout=GEMINI_TIMEOUT_SEC,
                cwd="/tmp", stdin=subprocess.DEVNULL, env=env,
            )
        except subprocess.TimeoutExpired:
            if _attempt == 0:
                time.sleep(2.0)
                continue
            raise RuntimeError(
                f"Antigravity CLI (agy) timed out after {GEMINI_TIMEOUT_SEC}s x2 — "
                f"check `agy` login (run `agy` once) and Gemini quota")
        if proc.returncode == 0:
            break
        if _attempt == 0:
            time.sleep(2.0)
    elapsed = int(time.time() - start)
    if proc.returncode != 0:
        raise RuntimeError(f"gemini exit {proc.returncode}: {proc.stderr[:1500]}")
    return {
        "text": proc.stdout.strip(),
        "model": cli_id,
        "cost_usd": 0.0,
        "duration_sec": elapsed,
        "tokens_in": 0,
        "tokens_out": 0,
    }


def _call_claude_sub(model: str, system: str, user: str, m_cfg: dict) -> dict:
    """Call the local `claude` CLI in headless print-mode (subscription).

    Notes:
      - `--bare` would isolate from CLAUDE.md/memory but disables OAuth and
        forces ANTHROPIC_API_KEY auth. We need subscription, so we omit it.
        Static auto-memory (~11k tokens) loads but is acceptable: it's facts,
        not the orchestrator's live reasoning chain.
      - `--system-prompt` REPLACES the default to inject a role-specific
        prompt; useful for verifier/critic roles.
      - We chdir to /tmp so cwd-keyed CLAUDE.md auto-discovery doesn't pull
        anything project-specific.
    """
    cli_model = "opus" if model == "fresh_opus" else model
    cmd = [
        "claude", "-p",
        "--model", cli_model,
        "--no-session-persistence",
        "--output-format", "json",
        # v3.9.3 (7 Jul) — ROOT-CAUSE FIX for the 4 Jul runaway grep:
        # `--allowedTools ""` only skips permission PRE-APPROVAL; the
        # permission-free built-ins (Grep/Glob/Read) stayed available and an
        # Opus verifier grepped agent-*.jsonl transcripts with
        # `.{0,600}…{0,400}` windows → 9.3GB RSS. Brains are pure stdin→JSON
        # text functions: `--tools ""` removes ALL built-in tools from the
        # model; --disallowedTools is belt-and-braces on top.
        "--tools", "",
        "--allowedTools", "",
        "--disallowedTools",
        "Bash,Grep,Glob,Read,Edit,Write,Task,WebFetch,WebSearch,NotebookEdit",
        "--disable-slash-commands",
        "--exclude-dynamic-system-prompt-sections",
    ]
    if system:
        cmd += ["--system-prompt", system]
    start = time.time()
    # run_capped: prlimit --data ceiling inherited by every descendant +
    # whole-process-group kill on timeout (subprocess.run(timeout=) orphans
    # grandchildren — that's how the 4 Jul ugrep survived its parent).
    proc = toolguard.run_capped(
        cmd, input=user, timeout=3600, cwd="/tmp",
        env=toolguard.guarded_env(),
    )
    elapsed = int(time.time() - start)
    if proc.returncode != 0:
        raise RuntimeError(f"claude CLI exit {proc.returncode}: {proc.stderr[:500]}")
    tokens_in = 0
    tokens_out = 0
    try:
        payload = json.loads(proc.stdout)
        text = payload.get("result", "")
        cost = float(payload.get("total_cost_usd") or 0.0)
        # Anthropic plan accounting is token-weighted, but cache reads cost
        # ~10x less than fresh input or cache creation (and so consume far
        # less of the 5h budget). We mirror that pricing weight here so a
        # papers-net call that reuses 80K of cached paper context doesn't
        # blow up the meter the way a fresh 80K context call would.
        u = payload.get("usage") or {}
        fresh_in = int(u.get("input_tokens") or 0)
        cache_create = int(u.get("cache_creation_input_tokens") or 0)
        cache_read = int(u.get("cache_read_input_tokens") or 0)
        tokens_in = fresh_in + cache_create + (cache_read // 10)
        tokens_out = int(u.get("output_tokens") or 0)
    except json.JSONDecodeError:
        text = proc.stdout
        cost = 0.0
    return {
        "text": text,
        "model": f"claude-{cli_model}",
        "cost_usd": cost,
        "duration_sec": elapsed,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }


def _call_litellm_simple(api_model: str, system: str, user: str,
                          max_tokens: int = 8000) -> dict:
    """Generic litellm call for fallback paths (codex usage_limit → openrouter).
    Bypasses the m_cfg lookup since the caller already chose the route."""
    import litellm
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": user})
    start = time.time()
    resp = litellm.completion(
        model=api_model, messages=msgs, max_tokens=max_tokens, timeout=1800,
    )
    elapsed = int(time.time() - start)
    text = resp.choices[0].message.content or ""
    cost = float(getattr(resp, "_hidden_params", {}).get("response_cost") or 0.0)
    usage = getattr(resp, "usage", None) or {}
    def _g(k):
        v = usage.get(k) if isinstance(usage, dict) else getattr(usage, k, 0)
        return int(v or 0)
    return {
        "text": text, "model": api_model, "cost_usd": cost,
        "duration_sec": elapsed,
        "tokens_in": _g("prompt_tokens"),
        "tokens_out": _g("completion_tokens"),
    }


def _call_openai_api(model: str, system: str, user: str, m_cfg: dict) -> dict:
    """OpenAI direct API fallback when codex CLI usage_limit hit.
    Requires OPENAI_API_KEY env var. Token-priced (gpt-5 ~$2.50/$10 per M)."""
    import litellm
    cli_id = m_cfg.get("cli_id", "gpt-5") or "gpt-5"
    # Map common cli_ids to actual API model names. gpt-5.5 cli alias may
    # not exist as API model; route to gpt-5 (most-capable available).
    api_model = {
        "gpt-5.5": "gpt-5",
        "gpt-5":   "gpt-5",
        "default": "gpt-5",
    }.get(cli_id, cli_id)
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": user})
    start = time.time()
    resp = litellm.completion(
        model=api_model, messages=msgs, max_tokens=8000, timeout=1800,
    )
    elapsed = int(time.time() - start)
    text = resp.choices[0].message.content or ""
    cost = float(getattr(resp, "_hidden_params", {}).get("response_cost") or 0.0)
    usage = getattr(resp, "usage", None) or {}
    def _g(k):
        v = usage.get(k) if isinstance(usage, dict) else getattr(usage, k, 0)
        return int(v or 0)
    return {
        "text": text,
        "model": api_model,
        "cost_usd": cost,
        "duration_sec": elapsed,
        "tokens_in": _g("prompt_tokens"),
        "tokens_out": _g("completion_tokens"),
    }


def _call_litellm(
    prov: str, model: str, system: str, user: str,
    p_cfg: dict, m_cfg: dict, max_tokens: int,
) -> dict:
    import litellm
    env_key = p_cfg.get("env_key")
    if env_key and not os.environ.get(env_key):
        raise RuntimeError(f"missing env var {env_key} for {prov}")
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": user})
    start = time.time()
    resp = litellm.completion(
        model=m_cfg["litellm_id"],
        messages=msgs,
        max_tokens=max_tokens,
        timeout=1800,
    )
    elapsed = int(time.time() - start)
    text = resp.choices[0].message.content or ""
    cost = float(getattr(resp, "_hidden_params", {}).get("response_cost") or 0.0)
    usage = getattr(resp, "usage", None) or {}
    def _g(k):
        v = usage.get(k) if isinstance(usage, dict) else getattr(usage, k, 0)
        return int(v or 0)
    tokens_in = _g("prompt_tokens")
    tokens_out = _g("completion_tokens")
    return {
        "text": text,
        "model": m_cfg["litellm_id"],
        "cost_usd": cost,
        "duration_sec": elapsed,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }
