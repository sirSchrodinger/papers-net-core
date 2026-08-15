"""Per-provider usage tracking + backoff levels.

Levels (sliding-window utilization):
  ok        : <70% — full speed
  warn      : 70-85% — strategist gets a heads-up; new spawns nudge to other providers
  throttle  : 85-95% — worker.claim_next skips packets routed to this provider
  halt      : >=95% — provider effectively quarantined; only finish in-flight, no new

Sources of truth:
  claude_sub  : sum of (tokens_in + tokens_out) on `runs` in last 5h, weighted
                against ~4.5M token Max-20x ceiling. Anthropic accounting is
                token-weighted, NOT call-count: a 2-line call still costs ~44K
                cache-creation tokens (CLAUDE.md auto-memory). Old runs without
                token data fall back to a per-call estimate so the window
                doesn't read artificially low during transition.
  openai      : `runs` count in last 3h (ChatGPT Plus 160/3h, official, count-based)
  gemini      : `runs` count since PT midnight (free tier 1000/day, count-based)
  deepseek    : live wallet balance (cached probe) + 24h spend soft budget
  openrouter  : live credits remaining (cached probe) + 24h spend soft budget

This module is the single chokepoint. Worker, policy.score_packet, and the
strategist prompt all read from `state(prov)`.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
import urllib.request
from typing import Literal

from . import db


# Mirror PROVIDER_QUOTA from server/app.py — keep in sync.
# claude_sub: token-weighted (5h sum of tokens_in+tokens_out); others: call-count.
QUOTA = {
    # Anthropic Max 20x token ceiling per 5h: empirical anchor is
    #   51 calls * ~80K tokens/call = 4.08M tokens at 84% Anthropic-reported.
    # 100% ≈ 4.86M tokens. We set the soft cap at 4.5M to leave headroom
    # before warn fires, since calls are bursty.
    "claude_sub": {"window_hours": 5,  "limit": 3_000_000, "unit": "tokens"},   # 2026-07-10 (ev-server): 3.5M->3.0M — papers-net counts only its own runs, blind to interactive Claude Code+/chat on the shared ~6.1M/5h Max window; 3.0M (x0.85=2.55M burn) leaves ~3.55M headroom so a heavy interactive session can't breach the shared cap. 2026-06-01: papers-net's SHARE (~57%) of the real ~6.1M/5h Max window — NOT the full window. The shared subscription also feeds Claude Code + karpathy + /chat (not counted here), so capping papers-net here leaves them headroom. At 0.85 throttle this rotates papers-net to cheap ≈3.0M/5h. Raise toward 6.1M only if papers-net should dominate the window.
    "openai":     {"window_hours": 3,  "limit": 160,       "unit": "calls"},
    "gemini":     {"window_hours": 24, "limit": 1000,      "unit": "calls"},
    "deepseek":   {"window_hours": None, "limit": None,    "unit": None},
    "openrouter": {"window_hours": 24, "limit": None,      "unit": "spend_usd"},  # v3.9.1 (6 May): pay-per-use, soft daily budget
}

# When a `runs` row has no token data (legacy rows from before token tracking),
# assume this many *cache-weighted* tokens per call so the 5h sliding window
# doesn't underread during the transitional 5h after the upgrade.
# Calibrated to match Alperen's "real ~20%" observation right after upgrade:
# 55 legacy fresh_opus calls / ~20% / 4.5M ≈ 16K weighted tokens/call.
# We round up slightly to 25K to stay conservative.
LEGACY_TOKENS_PER_CALL = 25_000

# Anthropic weekly caps. Same token-weighted reality: estimated lower than
# call-count would suggest, since each papers-net call is heavy.
WEEKLY_QUOTA = {
    "claude_sub_total":   {"window_hours": 168, "limit": 12000},  # 2026-06-01: 1400→12000 runaway-backstop only; the 5h token window above is the real governor
    "claude_sub_opus":    {"window_hours": 168, "limit": 5000},   # 2026-06-01: 250→5000 — the old 250/wk was the artificial choke that starved the PREFERRED Opus brain for weeks
}

DEFAULT_DEEPSEEK_BALANCE_USD = 5.0   # if env var lookup fails

WARN_THRESHOLD = 0.70
THROTTLE_THRESHOLD = 0.85
HALT_THRESHOLD = 0.95


def _windowed_count(prov: str, hours: int) -> int:
    # v3.9.2 (6 May): openrouter is a transport, not a family. When counting
    # 'openai' calls we ALSO include openrouter:gpt-* runs (same family,
    # different billing). Same for claude/gemini (in case the user routes
    # those via openrouter too).
    with db.conn() as c:
        if prov == "openai":
            sql = ("SELECT COUNT(*) AS n FROM runs "
                   "WHERE julianday(started_at) >= julianday(datetime('now', '-' || ? || ' hours')) "
                   "AND (provider='openai' OR (provider='openrouter' AND model LIKE 'gpt-%') "
                   "OR (provider='openrouter' AND model LIKE 'openai/%'))")
            row = c.execute(sql, (hours,)).fetchone()
        elif prov == "claude_sub":
            # claude_sub is token-windowed elsewhere; this path is for fallback
            sql = ("SELECT COUNT(*) AS n FROM runs "
                   "WHERE julianday(started_at) >= julianday(datetime('now', '-' || ? || ' hours')) "
                   "AND (provider='claude_sub' OR (provider='openrouter' AND model LIKE 'claude%') "
                   "OR (provider='openrouter' AND model LIKE 'anthropic/%'))")
            row = c.execute(sql, (hours,)).fetchone()
        else:
            row = c.execute(
                "SELECT COUNT(*) AS n FROM runs "
                "WHERE provider=? AND julianday(started_at) >= julianday(datetime('now', '-' || ? || ' hours'))",
                (prov, hours),
            ).fetchone()
    return row["n"] if row else 0


def _windowed_tokens(prov: str, hours: int) -> int:
    """Sum of tokens_in + tokens_out on runs in the last N hours.

    Legacy rows with both token columns at 0 are estimated at
    LEGACY_TOKENS_PER_CALL each so the rolling window doesn't drop sharply
    when the upgrade lands. Once those rows age out of the window
    (~5h after install), the estimate is unused and accounting is exact.
    """
    with db.conn() as c:
        row = c.execute(
            "SELECT "
            "  COALESCE(SUM(tokens_in + tokens_out), 0) AS tk, "
            "  SUM(CASE WHEN tokens_in = 0 AND tokens_out = 0 THEN 1 ELSE 0 END) AS legacy_n "
            "FROM runs "
            "WHERE provider=? AND julianday(started_at) >= julianday(datetime('now', '-' || ? || ' hours'))",
            (prov, hours),
        ).fetchone()
    if not row:
        return 0
    return int((row["tk"] or 0) + (row["legacy_n"] or 0) * LEGACY_TOKENS_PER_CALL)


def _gemini_count_today_pt() -> int:
    """Approximate: count runs since UTC-7 midnight (PT)."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    pt_now = now_utc - dt.timedelta(hours=7)
    pt_midnight = pt_now.replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff_utc = pt_midnight + dt.timedelta(hours=7)
    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM runs WHERE provider='gemini' AND started_at >= ?",
            (cutoff_utc.isoformat(timespec="seconds"),),
        ).fetchone()
    return row["n"] if row else 0


def _deepseek_24h_spend_usd() -> float:
    with db.conn() as c:
        row = c.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS c FROM runs "
            "WHERE provider='deepseek' AND julianday(started_at) >= julianday(datetime('now','-24 hours'))"
        ).fetchone()
    return float(row["c"] or 0.0)


def _openrouter_24h_spend_usd() -> float:
    with db.conn() as c:
        row = c.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS c FROM runs "
            "WHERE provider='openrouter' AND julianday(started_at) >= julianday(datetime('now','-24 hours'))"
        ).fetchone()
    return float(row["c"] or 0.0)


def _weekly_count(prov: str, *, opus_only: bool = False) -> int:
    sql = ("SELECT COUNT(*) AS n FROM runs WHERE provider=? "
           "AND julianday(started_at) >= julianday(datetime('now','-168 hours'))")
    args: list = [prov]
    if opus_only:
        sql += " AND model LIKE '%opus%'"
    with db.conn() as c:
        row = c.execute(sql, args).fetchone()
    return row["n"] if row else 0


# v3.9.4 (8 Jul 2026): balance-aware routing for the two PAID providers.
# On 4 Jul the router kept sending work to deepseek ($0.30 left) and
# openrouter (credits exhausted) because nothing here ever looked at the
# wallet — 295 failed runs. _live_balance() probes the billing endpoints
# (the only network this module is allowed) and caches the result both
# in-process and in state/balance_cache.json: every tick is a FRESH
# subprocess, so without the disk cache each tick would re-hit the APIs.
# FAIL-OPEN by design: any error (missing key, timeout, bad payload) yields
# None and callers fall back to the spend-window accounting below.
BALANCE_FLOOR_USD = {"deepseek": 0.50, "openrouter": 0.50}
BALANCE_CACHE_TTL_S = 45 * 60          # 45 min — ticks run every few minutes
BALANCE_FAIL_TTL_S = 5 * 60            # after a FAILED probe, don't re-probe for 5 min
BALANCE_PROBE_TIMEOUT_S = 5            # never block a tick on a slow endpoint
BALANCE_CACHE_PATH = db.ROOT / "state" / "balance_cache.json"

_BALANCE_ENDPOINTS = {
    "deepseek": "https://api.deepseek.com/user/balance",
    "openrouter": "https://openrouter.ai/api/v1/credits",
}

_balance_mem: dict[str, tuple[float, float | None]] = {}  # prov -> (ts, balance_usd | None=probe failed)


def _env_key(name: str) -> str | None:
    """Env var first, then the repo .env — mirrors server/app.py:_read_env_key."""
    val = os.environ.get(name)
    if val:
        return val
    p = db.ROOT / ".env"
    if not p.exists():
        return None
    for line in p.read_text().splitlines():
        line = line.strip()
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _probe_balance(prov: str) -> float | None:
    """One live GET against the provider's billing endpoint. May raise."""
    key_name = "DEEPSEEK_API_KEY" if prov == "deepseek" else "OPENROUTER_API_KEY"
    key = _env_key(key_name)
    if not key:
        return None
    req = urllib.request.Request(
        _BALANCE_ENDPOINTS[prov],
        headers={"Authorization": f"Bearer {key}"},
    )
    with urllib.request.urlopen(req, timeout=BALANCE_PROBE_TIMEOUT_S) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if prov == "deepseek":
        # mirrors server/app.py:_deepseek_balance
        return sum(float(b.get("total_balance", 0)) for b in data.get("balance_infos", []))
    d = data.get("data", data)
    total, used = d.get("total_credits"), d.get("total_usage")
    if total is None or used is None:
        return None
    return float(total) - float(used)


def _balance_cache_read() -> dict:
    try:
        return json.loads(BALANCE_CACHE_PATH.read_text())
    except Exception:
        return {}


def _balance_cache_write(prov: str, ts: float, bal: float) -> None:
    try:
        cache = _balance_cache_read()
        cache[prov] = {"ts": ts, "balance_usd": bal}
        BALANCE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = BALANCE_CACHE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, indent=1))
        tmp.replace(BALANCE_CACHE_PATH)  # atomic — concurrent ticks never see partial JSON
    except Exception:
        pass  # cache is best-effort; next process just re-probes


def _live_balance(prov: str) -> float | None:
    """Remaining USD for a paid provider, or None if unknown (→ fail open).

    Lookup order: in-process cache → state/balance_cache.json → live probe.
    A successful probe refreshes both caches.
    """
    if prov not in _BALANCE_ENDPOINTS:
        return None
    now = time.time()
    hit = _balance_mem.get(prov)
    if hit:
        ts, bal = hit
        if bal is None:
            # v3.9.4b (8 Jul 2026): negative caching — a failed probe is
            # remembered for BALANCE_FAIL_TTL_S so a hung endpoint costs one
            # 5s stall per process per 5 min, not one per utilization() call
            # (snapshot()/policy scoring call this in tight loops).
            if now - ts < BALANCE_FAIL_TTL_S:
                return None
        elif now - ts < BALANCE_CACHE_TTL_S:
            return bal
    disk = _balance_cache_read().get(prov)
    if isinstance(disk, dict):
        try:
            ts = float(disk["ts"])
            raw = disk.get("balance_usd")
            if raw is None:
                if now - ts < BALANCE_FAIL_TTL_S:
                    _balance_mem[prov] = (ts, None)
                    return None
            else:
                bal = float(raw)
                if now - ts < BALANCE_CACHE_TTL_S:
                    _balance_mem[prov] = (ts, bal)
                    return bal
        except Exception:
            pass
    try:
        bal = _probe_balance(prov)
    except Exception:
        bal = None
    if bal is None:
        _balance_mem[prov] = (now, None)
        _balance_cache_write(prov, now, None)
        return None  # FAIL-OPEN: spend-window logic takes over
    _balance_mem[prov] = (now, bal)
    _balance_cache_write(prov, now, bal)
    return bal


def utilization(prov: str) -> float:
    """0..1+ utilization. >1.0 means we've blown past the soft estimate.

    For claude_sub returns the MAX of (5h token sliding, weekly total calls,
    weekly Opus calls) so the dashboard surfaces the tightest real bottleneck.
    The 5h dimension is token-weighted to mirror Anthropic's own accounting;
    the weekly dimensions stay call-count because that's how Anthropic's
    weekly cap is exposed in the official Max-plan docs.
    """
    if prov == "claude_sub":
        used_tk = _windowed_tokens("claude_sub", QUOTA["claude_sub"]["window_hours"])
        u_5h = used_tk / max(QUOTA["claude_sub"]["limit"], 1)
        used_wk = _weekly_count("claude_sub")
        u_wk = used_wk / max(WEEKLY_QUOTA["claude_sub_total"]["limit"], 1)
        used_op = _weekly_count("claude_sub", opus_only=True)
        u_op = used_op / max(WEEKLY_QUOTA["claude_sub_opus"]["limit"], 1)
        return max(u_5h, u_wk, u_op)
    if prov == "openai":
        used = _windowed_count("openai", QUOTA["openai"]["window_hours"])
        return used / max(QUOTA["openai"]["limit"], 1)
    if prov == "gemini":
        used = _gemini_count_today_pt()
        return used / max(QUOTA["gemini"]["limit"], 1)
    if prov == "deepseek":
        # 2026-07-10 (ev-server): DeepSeek costs 2x during TRT peak windows
        # (04:00-07:00 and 09:00-13:00, TRT = UTC+3). The box runs 24/7, so halt
        # deepseek entirely during peak — the 3 free families (claude/openai/gemini)
        # cover cross-family verify, so a rare paid verify simply waits for off-peak.
        # Toggle with PAPERSNET_DEEPSEEK_PEAK_BLOCK=0. This is the peak half of the
        # durable money gate; the is_choked() consumer path was also fixed in
        # worker.run_verifies (10 Jul) so verifies now honour this, not just primaries.
        if os.environ.get("PAPERSNET_DEEPSEEK_PEAK_BLOCK", "1") not in ("0", "", "false", "False"):
            trt_hour = (time.gmtime().tm_hour + 3) % 24
            if (4 <= trt_hour < 7) or (9 <= trt_hour < 13):
                return 1.0
        # v3.9.4 (8 Jul 2026): check the actual wallet first — an empty wallet
        # means halted no matter how quiet the 24h spend window looks.
        bal = _live_balance("deepseek")
        if bal is not None and bal < BALANCE_FLOOR_USD["deepseek"]:
            return 1.0
        spend = _deepseek_24h_spend_usd()
        # Fallback when balance is unknown: treat balance as a 24h budget,
        # rough budget = $5 / month → ~$0.17/day soft cap.
        soft_daily_budget = 0.20
        return min(spend / soft_daily_budget, 1.5)
    if prov == "openrouter":
        # v3.9.4 (8 Jul 2026): same wallet check as deepseek. Credits can go
        # negative on OpenRouter, which the spend window never sees.
        bal = _live_balance("openrouter")
        if bal is not None and bal < BALANCE_FLOOR_USD["openrouter"]:
            return 1.0
        spend = _openrouter_24h_spend_usd()
        # Soft 24h budget for openrouter. Pay-per-use, no hard quota; $2/day
        # default lets Qwen-3-Max + occasional GPT-5 fallback run heavy.
        soft_daily_budget = float(os.environ.get("OPENROUTER_DAILY_BUDGET", "2.0"))
        return min(spend / soft_daily_budget, 1.5)
    return 0.0


State = Literal["ok", "warn", "throttle", "halt"]


def state(prov: str) -> State:
    u = utilization(prov)
    if u >= HALT_THRESHOLD:
        return "halt"
    if u >= THROTTLE_THRESHOLD:
        return "throttle"
    if u >= WARN_THRESHOLD:
        return "warn"
    return "ok"


# 2026-06-24: providers that are hard-down (not merely utilization-throttled). Add a provider
# key here to force is_choked True so the FALLBACK_BY_PROVIDER reroute fires. Currently empty:
# gemini re-routed via OpenRouter (CLI was dead), deepseek (direct) + openrouter both have
# credits again. Repopulate if a provider goes down (e.g. {"gemini"} if OpenRouter empties).
OFFLINE_PROVIDERS: set[str] = {"openrouter"}  # 2026-07-08: retired OpenRouter (cost). 2026-07-10 (ev-server): deepseek is BACK ONLINE as a gated 4th family — the durable money gate is now wired: utilization('deepseek') halts on balance<$0.50 AND during TRT peak (04-07/09-13), and worker.run_verifies now honours is_choked before calling a verifier (previously it didn't, so verifies bypassed the gate). deepseek therefore fires only off-peak, above the balance floor, and only as a cross-family verifier (FALLBACK_BY_PROVIDER never routes routine chokes to it). Brains reject spawns targeting offline providers (_tier_gate_target).


def is_choked(prov: str) -> bool:
    """True when worker should skip routing to this provider."""
    if prov in OFFLINE_PROVIDERS:
        return True
    return state(prov) in ("throttle", "halt")


def is_halted(prov: str) -> bool:
    return state(prov) == "halt"


def _next_drop_seconds(prov: str) -> int | None:
    """When does the OLDEST run in the sliding window age out? That's the
    soonest moment utilization will drop. None for non-windowed providers."""
    hrs = QUOTA.get(prov, {}).get("window_hours")
    if not hrs:
        return None
    with db.conn() as c:
        row = c.execute(
            "SELECT MIN(started_at) AS oldest FROM runs "
            "WHERE provider=? "
            "AND julianday(started_at) >= julianday(datetime('now', '-' || ? || ' hours'))",
            (prov, hrs),
        ).fetchone()
    if not row or not row["oldest"]:
        return 0
    try:
        t = dt.datetime.fromisoformat(row["oldest"].replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        drop_at = t + dt.timedelta(hours=hrs)
        rem = (drop_at - dt.datetime.now(dt.timezone.utc)).total_seconds()
        return max(0, int(rem))
    except Exception:
        return None


def snapshot() -> dict:
    """For dashboard / strategist — full state at a glance."""
    out = {}
    for prov in QUOTA.keys():
        u = utilization(prov)
        rec = {
            "utilization": round(u, 3),
            "state": state(prov),
            "choked": is_choked(prov),
            "next_drop_seconds": _next_drop_seconds(prov),
            "window_hours": QUOTA.get(prov, {}).get("window_hours"),
        }
        if prov == "claude_sub":
            # break down which window dominates so user knows whether
            # 5h or weekly is the binding constraint. 5h is now token-weighted.
            used_tk_5h = _windowed_tokens("claude_sub", QUOTA["claude_sub"]["window_hours"])
            calls_5h = _windowed_count("claude_sub", QUOTA["claude_sub"]["window_hours"])
            used_wk = _weekly_count("claude_sub")
            used_op = _weekly_count("claude_sub", opus_only=True)
            tk_limit = QUOTA["claude_sub"]["limit"]
            rec["windows"] = {
                "5h": {"used": used_tk_5h, "limit": tk_limit,
                        "pct": round(used_tk_5h / tk_limit, 3),
                        "unit": "tokens", "calls": calls_5h},
                "weekly_total": {"used": used_wk,
                                  "limit": WEEKLY_QUOTA["claude_sub_total"]["limit"],
                                  "pct": round(used_wk / WEEKLY_QUOTA["claude_sub_total"]["limit"], 3),
                                  "unit": "calls"},
                "weekly_opus": {"used": used_op,
                                 "limit": WEEKLY_QUOTA["claude_sub_opus"]["limit"],
                                 "pct": round(used_op / WEEKLY_QUOTA["claude_sub_opus"]["limit"], 3),
                                 "unit": "calls"},
            }
        out[prov] = rec
    return out


def render_for_prompt() -> str:
    """Markdown snippet for strategist/director prompts."""
    snap = snapshot()
    lines = ["## provider utilization (sliding window)"]
    for prov, info in snap.items():
        u = info["utilization"]
        bar = "█" * int(u * 10) + "░" * max(0, 10 - int(u * 10))
        lines.append(f"- **{prov}** {bar} {u*100:5.1f}%  → `{info['state']}`")
    return "\n".join(lines)
