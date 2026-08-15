"""papers-net dashboard server.

Endpoints:
  GET /api/graph[?paper=bsc]    -> {nodes:[...], edges:[...]} for cytoscape
  GET /api/packet/{id}          -> packet metadata + runs[]
  GET /api/finding/{run_id}     -> rendered markdown HTML
  GET /api/stats                -> aggregate counters
  GET /                         -> index.html
"""
import datetime as dt
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import markdown as md  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse  # noqa: E402

from lib import db, providers, usage  # noqa: E402

app = FastAPI(title="papers-net")
STATIC = ROOT / "server" / "static"
STATE = ROOT / "state"
STATE.mkdir(exist_ok=True)
POWER_FILE = STATE / "power-profile"

# v3.9.4 (8 Jul 2026): PROVIDER_QUOTA no longer hardcodes limits — lib/usage.py
# QUOTA is the single source of truth (it drives warn/throttle/halt in the
# engine). The old duplicate here had drifted (claude_sub 6.1M vs the engine's
# 3.5M), so the dashboard rings showed ~57% of what the engine acted on.
# window_hours/limit/unit come from usage.QUOTA; only presentation metadata
# (label/source/tz for the usage-popover ring labels) lives here.
_QUOTA_DISPLAY = {
    "claude_sub": {"label": "5h rolling (tokens)", "source": "lib/usage.py — papers-net share of Max window"},
    "openai":     {"label": "3h rolling",  "source": "official"},
    "gemini":     {"label": "daily PT",    "source": "official", "tz": "PT"},
    "deepseek":   {"label": "balance",     "source": "n/a"},
    "openrouter": {"label": "24h spend",   "source": "pay-per-use"},
}
PROVIDER_QUOTA = {
    prov: {**q, **_QUOTA_DISPLAY.get(prov, {})}
    for prov, q in usage.QUOTA.items()
}

VALID_POWER = {"night", "shared", "paused"}


def _read_env_key(name: str) -> str | None:
    p = ROOT / ".env"
    if not p.exists():
        return None
    for line in p.read_text().splitlines():
        line = line.strip()
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def read_power() -> str:
    if not POWER_FILE.exists():
        return "night"
    val = POWER_FILE.read_text().strip()
    # Backwards-compat with the original "idle" naming.
    if val == "idle":
        return "night"
    return val if val in VALID_POWER else "night"


def write_power(profile: str) -> None:
    if profile not in VALID_POWER:
        raise ValueError(f"invalid power profile {profile!r}")
    POWER_FILE.write_text(profile)


def _windowed_count(provider: str, hours: int) -> tuple[int, int]:
    """Return (count, reset_in_seconds) for runs in the last `hours` hours.
    reset_in_seconds = when the oldest run in window will fall out.

    v3.9.2 (6 May): for 'openai' we ALSO include openrouter:gpt-* runs
    (transport vs. family — UI counts them as openai)."""
    with db.conn() as c:
        if provider == "openai":
            where = ("(provider='openai' OR (provider='openrouter' AND model LIKE 'gpt-%') "
                     "OR (provider='openrouter' AND model LIKE 'openai/%'))")
            cnt = c.execute(
                f"SELECT COUNT(*) FROM runs WHERE {where} "
                f"AND julianday(started_at) > julianday(datetime('now', ?))",
                (f"-{hours} hours",),
            ).fetchone()[0]
            oldest = c.execute(
                f"SELECT MIN(started_at) FROM runs WHERE {where} "
                f"AND julianday(started_at) > julianday(datetime('now', ?))",
                (f"-{hours} hours",),
            ).fetchone()[0]
        else:
            cnt = c.execute(
                "SELECT COUNT(*) FROM runs WHERE provider=? "
                "AND julianday(started_at) > julianday(datetime('now', ?))",
                (provider, f"-{hours} hours"),
            ).fetchone()[0]
            oldest = c.execute(
                "SELECT MIN(started_at) FROM runs WHERE provider=? "
                "AND julianday(started_at) > julianday(datetime('now', ?))",
                (provider, f"-{hours} hours"),
            ).fetchone()[0]
    reset_in = 0
    if oldest:
        try:
            oldest_dt = dt.datetime.fromisoformat(oldest.replace("Z", "+00:00"))
            if oldest_dt.tzinfo is None:
                oldest_dt = oldest_dt.replace(tzinfo=dt.timezone.utc)
            reset_in = max(0, int((oldest_dt + dt.timedelta(hours=hours)
                                   - dt.datetime.now(dt.timezone.utc)).total_seconds()))
        except Exception:
            pass
    return cnt, reset_in


def _windowed_tokens(provider: str, hours: int) -> tuple[int, int]:
    """Return (token_sum, call_count) for runs in the last `hours` hours.
    Legacy rows with no token data fall back to a per-call estimate so the
    reading doesn't drop artificially after the upgrade."""
    LEGACY_TOKENS_PER_CALL = 25_000
    with db.conn() as c:
        row = c.execute(
            "SELECT "
            "  COALESCE(SUM(tokens_in + tokens_out), 0) AS tk, "
            "  COUNT(*) AS n, "
            "  SUM(CASE WHEN tokens_in = 0 AND tokens_out = 0 THEN 1 ELSE 0 END) AS legacy "
            "FROM runs WHERE provider=? AND julianday(started_at) > julianday(datetime('now', ?))",
            (provider, f"-{hours} hours"),
        ).fetchone()
    if not row:
        return 0, 0
    total = int((row["tk"] or 0) + (row["legacy"] or 0) * LEGACY_TOKENS_PER_CALL)
    return total, int(row["n"] or 0)


def _pt_midnight_reset_seconds() -> int:
    """Seconds until next 00:00 Pacific Time (PDT, UTC-7 — May is in DST)."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    pt_offset = dt.timedelta(hours=-7)
    now_pt = now_utc + pt_offset
    next_midnight_pt = now_pt.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
    return int((next_midnight_pt - now_pt).total_seconds())


def _gemini_runs_since_pt_midnight() -> int:
    """Runs whose started_at is on or after today's PT midnight (in UTC)."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    pt_offset = dt.timedelta(hours=-7)
    now_pt = now_utc + pt_offset
    today_midnight_pt = now_pt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_midnight_utc = today_midnight_pt - pt_offset
    iso = today_midnight_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    with db.conn() as c:
        return c.execute(
            "SELECT COUNT(*) FROM runs WHERE provider='gemini' AND started_at >= ?",
            (iso,),
        ).fetchone()[0]


def _sparkline(provider: str, minutes: int = 60, buckets: int = 12) -> list[int]:
    """Bucket count per provider over the last `minutes` minutes.
    Returns oldest-to-newest list of length `buckets`."""
    width = max(1, (minutes * 60) // buckets)  # seconds per bucket
    with db.conn() as c:
        rows = c.execute(
            f"SELECT CAST((strftime('%s', 'now') - strftime('%s', started_at)) / {width} AS INT) "
            "FROM runs WHERE provider=? AND julianday(started_at) > julianday(datetime('now', ?))",
            (provider, f"-{minutes} minutes"),
        ).fetchall()
    bins = [0] * buckets
    for (b,) in rows:
        if 0 <= b < buckets:
            bins[b] += 1
    return list(reversed(bins))


def _deepseek_spend_24h() -> float:
    with db.conn() as c:
        return float(c.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM runs "
            "WHERE provider='deepseek' AND julianday(started_at) > julianday(datetime('now', '-24 hours'))"
        ).fetchone()[0])


_balance_cache: dict = {"value": None, "ts": 0.0}


def _deepseek_balance() -> float | None:
    if time.time() - _balance_cache["ts"] < 60 and _balance_cache["value"] is not None:
        return _balance_cache["value"]
    key = os.environ.get("DEEPSEEK_API_KEY") or _read_env_key("DEEPSEEK_API_KEY")
    if not key:
        return None
    try:
        req = urllib.request.Request(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": f"Bearer {key}"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read())
        bal = sum(float(b.get("total_balance", 0)) for b in data.get("balance_infos", []))
        _balance_cache["value"] = bal
        _balance_cache["ts"] = time.time()
        return bal
    except Exception:
        return _balance_cache["value"]


@app.get("/api/graph")
def api_graph(paper: str | None = None, phase: str | None = None, status: str | None = None):
    rows = db.list_packets(paper=paper)
    rows = [r for r in rows if r["status"] != "archived"]
    if phase:
        rows = [r for r in rows if (r["phase"] or "_") == phase]
    if status:
        wanted = {s.strip() for s in status.split(",") if s.strip()}
        if wanted:
            rows = [r for r in rows if r["status"] in wanted]

    nodes = []
    edges = []
    seen_papers: set[str] = set()

    # "Active" = currently doing real work (NOT just "ticked recently"). Edges
    # animate ONLY if at least one endpoint is genuinely mid-flight, so the
    # dashboard glow is a real signal of cross-talk, not perpetual decoration.
    active_pids: set[str] = set()
    with db.conn() as c:
        for x in c.execute(
            "SELECT id FROM packets WHERE status IN ('running','verifying')"
        ).fetchall():
            active_pids.add(x["id"])
    # Brains are "active" only while a packet they spawned (or a legacy
    # packet they own) is mid-flight — so the animation tracks real work.
    active_brains: set[str] = set()
    with db.conn() as c:
        for x in c.execute(
            "SELECT id, paper, spawned_by FROM packets "
            "WHERE status IN ('running','verifying')"
        ).fetchall():
            sb = (x["spawned_by"] or "").strip()
            if sb.startswith("director:") or sb.startswith("critic:"):
                kind, paper_id = sb.split(":", 1)
                if paper_id == "bsc":
                    active_brains.add("master::root")
                else:
                    active_brains.add(f"{kind}::{paper_id}")
            else:
                # legacy packet → owned by paper director
                pid_paper = x["paper"]
                if pid_paper == "bsc":
                    active_brains.add("master::root")
                else:
                    active_brains.add(f"director::{pid_paper}")

    def _edge_active(src: str, tgt: str) -> bool:
        return (src in active_brains) or (tgt in active_brains) or \
               (src in active_pids) or (tgt in active_pids)

    # Packets — parented to their paper compound (rectangle box per paper).
    # v3 (3 May ikindi) fix: respect cluster ownership over spawning history.
    # If a packet was spawned by critic:bsc (legacy umbrella) but the packet
    # now lives in a sub-cluster like bsc-postulates, the edge must go from
    # the cluster director (director::bsc-postulates) to the packet, NOT from
    # master::root. Master should only reach packets via director hops.
    def _brain_id(kind_label: str, paper_id: str) -> str:
        if paper_id == "bsc":
            return "master::root"
        return f"{kind_label}::{paper_id}"

    # Pre-compute which papers have a director row (any status) so we know
    # who owns each packet today (independent of legacy spawned_by).
    _director_owners = {d["paper"] for d in db.list_directors(active_only=False)
                        if d["role"] == "director" and d["status"] != "sleep"}

    # v3.9.1 (6 May): paper → project_id map, used both by packet emit
    # below AND by paper-compound parent assignment further down. Build
    # ONCE here so order doesn't matter.
    paper_to_project: dict[str, str] = {}
    try:
        with db.conn() as c:
            # v3.10 (6 May): director rows take precedence over critic rows
            # for the paper→project map. Without this, a stale specialised
            # critic with a wrong project_id (e.g. left over from a prior
            # cluster) overwrites the correct director value via last-write-
            # wins. Order: directors first, then critics only if missing.
            director_rows = list(c.execute(
                "SELECT paper, project_id FROM directors WHERE role IN ('director','master')"
            ).fetchall())
            critic_rows = list(c.execute(
                "SELECT paper, project_id FROM directors WHERE role='critic'"
            ).fetchall())
            for r in director_rows:
                paper_to_project[r["paper"]] = r["project_id"] or "bsc"
            import re as _re_p2p
            for r in critic_rows:
                pf = r["paper"]
                m = _re_p2p.match(r"^(.+?)-critic(?:-(.+))?$", pf)
                if m:
                    pf = m.group(1)
                # Only set from critic if no director has spoken for this paper.
                if pf not in paper_to_project:
                    paper_to_project[pf] = r["project_id"] or "bsc"
    except Exception:
        pass

    legacy_pids_by_paper: dict[str, list[str]] = {}
    for r in rows:
        p = r["paper"]
        seen_papers.add(p)
        nodes.append({
            "data": {
                "id": r["id"],
                "label": r["title"],
                "paper": p,
                "phase": r["phase"] or "_",
                "type": r["type"],
                "status": r["status"],
                "assigned_to": r["assigned_to"],
                "verify_by": r["verify_by"],
                "spawned_by": r["spawned_by"] or "",
                "kind": "packet",
                "project_id": paper_to_project.get(p, "bsc"),
                # v3.9.1: bare-bsc packets (no sub-paper) parent project::bsc;
                # everything else parents to its paper:: compound (which itself
                # parents to project::<key>).
                "parent": (f"project::{paper_to_project.get(p, 'bsc')}"
                           if p == "bsc" else f"paper::{p}"),
            }
        })
        for dep in (r["depends_on"] or "").split(","):
            dep = dep.strip()
            if dep:
                edges.append({
                    "data": {"id": f"{dep}->{r['id']}", "source": dep,
                             "target": r["id"], "kind": "depends"}
                })
        sb = (r["spawned_by"] or "").strip()
        # v3.7 (5 May, Alperen): brain → packet edges within the same paper
        # compound are visually redundant (cytoscape compound already groups
        # them inside paper::{p}). Skip same-paper "owned" + "spawned" edges.
        # Keep cross-compound spawned edges (e.g. master spawned a packet that
        # now lives in a sub-paper) and packet→packet "depends" edges
        # (untouched above) and brain↔brain edges (federation/satellite).
        if p in _director_owners and p != "bsc":
            pass  # same-paper director→packet — implicit via compound
        elif sb.startswith("director:") or sb.startswith("critic:"):
            kind_label, paper_id = sb.split(":", 1)
            if paper_id != p:
                # Cross-compound: packet was spawned by a brain in a DIFFERENT
                # paper (e.g. legacy split). Keep this edge — visual link
                # would otherwise be lost.
                brain_id = _brain_id(kind_label, paper_id)
                edges.append({
                    "data": {"id": f"{brain_id}->{r['id']}", "source": brain_id,
                             "target": r["id"], "kind": "spawned"}
                })
        else:
            legacy_pids_by_paper.setdefault(p, []).append(r["id"])

    # MASTER — Claude brain that IS the BSC centre (parented inside paper::bsc
    # if BSC is present). Visually replaces a separate "BSC director" node:
    # one apex brain at the heart of the umbrella theorem.
    master_row = db.get_master()
    if master_row:
        master_node = {
            "id": "master::root", "label": "master", "kind": "master",
            "assigned_to": master_row["model"],
            "status": "active",
            "tick_count": master_row["tick_count"],
            "current_priority": master_row["current_priority"] or "",
            "dream_mode": master_row["dream_mode"],
        }
        # v3.9.1: master::root is the apex of the bsc project. Always parent
        # to project::bsc compound (which is always emitted from projects
        # table, regardless of whether bsc has live packets).
        master_node["parent"] = "project::bsc"
        master_node["project_id"] = "bsc"
        nodes.append({"data": master_node})

    # v3.9.1 (6 May): per-project masters (master::<key>). Each non-bsc
    # project has its own apex master, parented to project::<key>.
    with db.conn() as c:
        proj_masters = c.execute(
            "SELECT paper, model, status, project_id FROM directors "
            "WHERE role='master' AND project_id != 'bsc' AND status != 'sleep'"
        ).fetchall()
    for m in proj_masters:
        proj_key = m["project_id"]
        nodes.append({
            "data": {
                "id": f"master::{proj_key}",
                "label": "master",
                "kind": "master",
                "project_id": proj_key,
                "parent": f"project::{proj_key}",
                "assigned_to": m["model"],
                "status": m["status"],
            }
        })
        # v3.9.2 (6 May, Alperen "master-director arası çizgi olsun"):
        # federation edge from project master to every director in same project.
        # Mirrors the bsc master::root federation pattern below.
        with db.conn() as c2:
            sub_directors = c2.execute(
                "SELECT paper FROM directors WHERE role='director' AND project_id=? AND status != 'sleep'",
                (proj_key,),
            ).fetchall()
        for d in sub_directors:
            sub_paper = d["paper"]
            edges.append({
                "data": {
                    "id": f"master::{proj_key}->director::{sub_paper}",
                    "source": f"master::{proj_key}",
                    "target": f"director::{sub_paper}",
                    "kind": "federation",
                }
            })

    # v3.9.1 (6 May): PROJECT COMPOUNDS — outermost grouping. Each project
    # has its own master::<key> apex; paper compounds nest inside their
    # project compound. BSC is the legacy project (master::root + paper::bsc
    # + pe/a/b/c/bsc-postulates/perturbations/relic all nest inside it).
    # New projects (mass-gap-1d, etc.) get their own project compound so
    # the cytoscape graph keeps them visually separate even though they
    # share state.db / workers / cost pool.
    project_rows = []
    try:
        with db.conn() as c:
            project_rows = [dict(r) for r in c.execute(
                "SELECT key, name, status FROM projects ORDER BY created_at"
            ).fetchall()]
    except Exception:
        pass
    # paper_to_project already built above (line ~280)
    # Emit project compound nodes (only those that have visible content)
    project_keys_in_play = set(paper_to_project.values()) | {p["key"] for p in project_rows
                                                              if p["status"] == "active"}
    # Always emit bsc + every project that has at least one director
    for p in project_rows:
        if p["key"] not in project_keys_in_play:
            continue
        nodes.append({
            "data": {
                "id": f"project::{p['key']}",
                "label": (p["name"] or p["key"]).upper(),
                "kind": "project",
                "project_id": p["key"],
                "status": p["status"],
            }
        })

    # PAPER COMPOUNDS — BSC is the umbrella theorem; PE/A/B/C are nested
    # INSIDE BSC because they are sub-papers / derivative results that BSC
    # carries. Master federation edges go to the DIRECTOR brains (top of each
    # paper), not to the compound box.
    seen_papers |= {d["paper"] for d in db.list_directors(active_only=False)
                    if d["role"] == "director"}
    # v3.9.1 (6 May): paper compounds parent directly to project::<key>.
    # Old "paper::bsc" umbrella layer dropped — project::bsc IS the umbrella.
    # All bsc sub-papers (pe/a/b/c/bsc-postulates/...) nest inside
    # project::bsc; non-bsc papers nest inside their own project::<key>.
    project_keys = {pp["key"] for pp in project_rows}
    for p in sorted(seen_papers):
        # Don't emit paper::bsc compound — it's redundant with project::bsc now.
        if p == "bsc":
            continue
        if p.startswith("bsc-"):
            label = "BSC · " + p[4:].upper()
        else:
            label = p.upper()
        proj = paper_to_project.get(p, "bsc")
        compound = {"id": f"paper::{p}", "label": label, "kind": "paper",
                    "project_id": proj}
        if proj in project_keys:
            compound["parent"] = f"project::{proj}"
        nodes.append({"data": compound})
    # Master federation: master IS BSC's apex brain. Arrows go to every
    # BSC director (new projects' directors federate with their own master,
    # not bsc — see proj_masters loop above for non-bsc federation).
    # v3.9.2 (6 May): filter by project_id='bsc' so master::root edges
    # don't accidentally cross over to mass-gap-1d-main / future projects.
    if master_row:
        with db.conn() as c2:
            bsc_dir_papers = {r["paper"] for r in c2.execute(
                "SELECT paper FROM directors WHERE role='director' "
                "AND project_id='bsc' AND status != 'sleep'"
            ).fetchall()}
        targets = sorted(seen_papers & bsc_dir_papers)
        for p in targets:
            edges.append({
                "data": {"id": f"master->director::{p}",
                         "source": "master::root",
                         "target": f"director::{p}",
                         "kind": "federation"}
            })

    # Director + critic + referee nodes. v3 (3 May ikindi): we now emit
    # 'paused' directors too (BSC alt-cluster gem hosts) so they remain
    # visibly bound to master. Only 'sleep' (legacy) is still skipped.
    for d in db.list_directors(active_only=False):
        kind = d["role"]
        if d["status"] == "sleep":
            continue
        # v3.9.1: 'master' role rows are emitted separately above (bsc:
        # master::root via master_row branch; non-bsc projects via the
        # proj_masters loop). Skip here to avoid duplicates.
        if kind == "master":
            continue
        raw = d["paper"]
        # paper_id strips "-critic[-focus]"/"-referee" suffixes
        # patterns: "{paper}-critic", "{paper}-critic-{focus}", "{paper}-referee"
        paper_id = raw
        focus = ""
        import re as _re_critic
        m = _re_critic.match(r"^(.+?)-critic(?:-(.+))?$", raw)
        if m and kind == "critic":
            paper_id, focus = m.group(1), (m.group(2) or "")
        elif raw.endswith("-referee") and kind == "referee":
            paper_id = raw[:-len("-referee")]
        elif kind == "director":
            paper_id = raw
        if paper_id not in seen_papers:
            continue
        if kind == "director" and paper_id == "bsc":
            continue
        if kind == "director":
            label = paper_id.upper()
            node_id = f"director::{paper_id}"
        elif kind == "critic":
            label = focus[:1].upper() if focus else ""   # "M" for math, etc
            node_id = f"critic-{focus}::{paper_id}" if focus else f"critic::{paper_id}"
        else:
            label = ""
            node_id = f"{kind}::{paper_id}"
        nodes.append({
            "data": {
                "id": node_id,
                "label": label,
                "kind": kind,
                "paper": paper_id,
                "focus": focus,
                "assigned_to": d["model"],
                "status": d["status"],
                "goal": d["goal"] or "",
                "tick_count": d["tick_count"],
                "spawn_count": d["spawn_count"],
                "verified_count": d["verified_count"],
                "cost_usd_24h": d["cost_usd_24h"],
                "parent": f"paper::{paper_id}",
                # v3.9.2 (6 May): project_id so applyProjectFilter doesn't
                # hide director/critic nodes that lack it.
                "project_id": paper_to_project.get(paper_id, "bsc"),
            }
        })
        if kind == "critic":
            src = "master::root" if paper_id == "bsc" else f"director::{paper_id}"
            target_id = f"critic-{focus}::{paper_id}" if focus else f"critic::{paper_id}"
            edges.append({
                "data": {"id": f"{src}->{target_id}",
                         "source": src,
                         "target": target_id,
                         "kind": "satellite"}
            })
        if kind == "referee":
            # referee satellites off director (or master if bsc), like critic
            src = "master::root" if paper_id == "bsc" else f"director::{paper_id}"
            edges.append({
                "data": {"id": f"{src}->referee::{paper_id}",
                         "source": src,
                         "target": f"referee::{paper_id}",
                         "kind": "satellite"}
            })

    # Legacy packets: implicit brain→packet edge. For bsc it's master, others director.
    director_papers = {d["paper"] for d in db.list_directors(active_only=False)
                       if d["role"] == "director"}
    for paper_id, pids in legacy_pids_by_paper.items():
        if paper_id not in director_papers and paper_id != "bsc":
            continue
        src = "master::root" if paper_id == "bsc" else f"director::{paper_id}"
        for pid in pids:
            edges.append({
                "data": {"id": f"{src}-legacy->{pid}",
                         "source": src,
                         "target": pid, "kind": "legacy"}
            })

    # Annotate edges: active = work-in-flight OR recent peer message between
    # the same pair. Real cross-talk → animated; everything else still.
    # 30min window (was 15) so the dashboard remembers conversations long
    # enough to actually be visible as the user watches it.
    from lib import mailbox as _mb
    # v3.6.1 (4 May): 30→90 min so a director↔director consult sent an
    # hour ago doesn't visually disappear from the graph.
    pairs = _mb.recent_active_pairs(window_min=90)
    pair_idx: dict[tuple[str, str], dict] = {(p["from_agent"], p["to_agent"]): p
                                             for p in pairs}
    # Pair set ignoring direction — used to light up structural edges
    # (federation, satellite) whenever ANY message has flowed either way.
    pair_set_undirected: set[tuple[str, str]] = set()
    for (frm, to) in pair_idx.keys():
        pair_set_undirected.add(tuple(sorted([frm, to])))
    # v3.6.1 (4 May): a separate undirected set for FRESH pairs (last 5 min).
    # Animation layer flows dashes only on these — edges visible-but-old
    # stay frozen so user can spot the channels actually moving NOW.
    import datetime as _dt
    _now_utc = _dt.datetime.now(_dt.timezone.utc)
    fresh_pair_set_undirected: set[tuple[str, str]] = set()
    # v3.6.1: also track packet ids that had a worker finding in last 5 min
    # → frontend uses this for the "packet just got worker contact" ping
    fresh_packet_ids: set[str] = set()
    for p in pairs:
        lt = p.get("last_ts")
        if not lt: continue
        try:
            t = _dt.datetime.fromisoformat(lt.replace("Z", "+00:00"))
            if (_now_utc - t).total_seconds() <= 600:  # 10 min
                fresh_pair_set_undirected.add(
                    tuple(sorted([p["from_agent"], p["to_agent"]]))
                )
        except Exception:
            pass
    # ping: packets touched by a worker run-completion in last 5 min
    with db.conn() as _c:
        rows = _c.execute(
            "SELECT DISTINCT packet_id FROM runs "
            "WHERE julianday(completed_at) >= julianday(datetime('now','-5 minutes')) "
            "AND status='success'"
        ).fetchall()
        for r in rows:
            fresh_packet_ids.add(r["packet_id"])

    # Build mailbox edges. Skip pairs that already have a structural edge
    # (federation / satellite) — those carry the boost via msg_recent. Only
    # genuinely cross-cutting messages (e.g. director↔director peer) get
    # their own edge to avoid visual duplication.
    structural_pair_keys: set[tuple[str, str]] = set()
    for e in edges:
        if e["data"].get("kind") in ("federation", "satellite"):
            structural_pair_keys.add(tuple(sorted([e["data"]["source"], e["data"]["target"]])))

    mb_edge_ids = set()
    seen_pair_keys: set[tuple[str, str]] = set()
    for (frm, to), info in pair_idx.items():
        if to == "broadcast":
            continue
        key = tuple(sorted([frm, to]))
        if key in seen_pair_keys:
            continue
        seen_pair_keys.add(key)
        # Already a structural edge here? Skip — boost goes to that edge.
        if key in structural_pair_keys:
            continue
        rev = pair_idx.get((to, frm))
        bidir = bool(rev)
        total_cnt = info["cnt"] + (rev["cnt"] if rev else 0)
        prio_rank = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
        candidate_prios = [info["last_priority"]]
        if rev: candidate_prios.append(rev["last_priority"])
        prio = min(candidate_prios, key=lambda p: prio_rank.get(p, 4))
        eid = f"mbox::{key[0]}↔{key[1]}" if bidir else f"mbox::{frm}->{to}"
        mb_edge_ids.add(eid)
        # Per-edge layout hints — pair gets pulled CLOSER, especially when
        # there's heavy traffic (count/priority both shorten the rest length).
        prio_pull = {"urgent": 30, "high": 50, "normal": 70, "low": 95}.get(prio, 90)
        rest_length = max(30, prio_pull - min(total_cnt * 5, 30))
        # Freshness flag: set True ONLY when the latest message in this pair
        # was within the last 5 min — that's what the JS animation layer
        # treats as "currently flowing". Older-but-still-in-window edges
        # render as static dashed lines (visible, not moving).
        FRESH_MIN = 10
        fresh = False
        last_ts_candidates = [info.get("last_ts")]
        if rev: last_ts_candidates.append(rev.get("last_ts"))
        try:
            import datetime as _dt
            now_utc = _dt.datetime.now(_dt.timezone.utc)
            for lt in last_ts_candidates:
                if not lt: continue
                try:
                    t = _dt.datetime.fromisoformat(lt.replace("Z", "+00:00"))
                except Exception:
                    continue
                age_min = (now_utc - t).total_seconds() / 60.0
                if age_min <= FRESH_MIN:
                    fresh = True; break
        except Exception:
            pass
        edges.append({
            "data": {
                "id": eid, "source": frm, "target": to,
                "kind": "message", "active": True,
                "msg_count": total_cnt,
                "msg_priority": prio,
                "msg_kind": info["last_kind"],
                "msg_recent": fresh,
                "bidir": bidir,
                "edge_length_hint": rest_length,
                "edge_elasticity_hint": 1.2,
            }
        })

    # Cross-paper RELATED edges from master broadcast_notes with 2-packet refs.
    # These are the visible cross-paper synergies the master discovered.
    pkt_ids_in_graph = {n["data"]["id"] for n in nodes if n["data"].get("kind") == "packet"}
    with db.conn() as c:
        rel_rows = c.execute(
            "SELECT subject, body, refs FROM agent_messages "
            "WHERE from_agent='master::root' AND kind='broadcast_note' "
            "AND archived_at IS NULL "
            "AND ts >= datetime('now', '-2 hours') "
            "ORDER BY ts DESC LIMIT 60"
        ).fetchall()
    seen_rel_pairs = set()
    for r in rel_rows:
        try:
            refs = json.loads(r["refs"]) if r["refs"] else []
        except Exception:
            continue
        if len(refs) != 2:
            continue
        a, b = refs[0], refs[1]
        if a not in pkt_ids_in_graph or b not in pkt_ids_in_graph:
            continue
        key = tuple(sorted([a, b]))
        if key in seen_rel_pairs:
            continue
        seen_rel_pairs.add(key)
        edges.append({
            "data": {
                "id": f"related::{key[0]}|{key[1]}",
                "source": a, "target": b,
                "kind": "related", "active": True,
                "reason": (r["subject"] or "")[:200],
            }
        })

    # Annotate existing structural edges (depends/spawned/etc) for activity.
    # Federation/satellite light up when ANY message has flowed between the
    # endpoint pair recently (regardless of direction).
    for e in edges:
        d = e["data"]
        if d.get("kind") == "message":
            continue
        pair_key = tuple(sorted([d["source"], d["target"]]))
        d["active"] = (
            _edge_active(d["source"], d["target"])
            or ((d["source"], d["target"]) in pair_idx)
            or pair_key in pair_set_undirected
        )
        # v3.6.1: msg_recent ONLY for pairs with traffic in last 5 min.
        # Pairs with traffic 5-90 min ago stay visible (active=True) but
        # don't animate dash flow.
        if pair_key in fresh_pair_set_undirected:
            d["msg_recent"] = True

    # Brain nodes flagged active for pulse
    for n in nodes:
        nid = n["data"]["id"]
        if nid in active_brains:
            n["data"]["active"] = True
    # v3.6.1: packet nodes that had a worker run complete in last 5 min get
    # `recently_touched` flag → frontend animates a brief ping pulse.
    for n in nodes:
        if n["data"].get("kind") == "packet" and n["data"]["id"] in fresh_packet_ids:
            n["data"]["recently_touched"] = True

    # FINAL SAFETY: drop edges whose source or target node isn't in the
    # emitted set. Anything past this point would crash cytoscape's cy.add().
    valid_node_ids = {n["data"]["id"] for n in nodes}
    pre = len(edges)
    edges = [e for e in edges
             if e["data"]["source"] in valid_node_ids
             and e["data"]["target"] in valid_node_ids]
    dropped = pre - len(edges)
    if dropped:
        import sys as _sys
        print(f"[graph] dropped {dropped} dangling edges (hallucinated/missing-node refs)",
              file=_sys.stderr)

    return {"nodes": nodes, "edges": edges}


@app.get("/api/packet/{pid}")
def api_packet(pid: str):
    p = db.get_packet(pid)
    if not p:
        raise HTTPException(404, "not found")
    runs = [dict(r) for r in db.runs_for(pid)]
    prompt_path = ROOT / p["prompt_path"]
    prompt_text = prompt_path.read_text() if prompt_path.exists() else ""
    return {
        "packet": dict(p),
        "runs": runs,
        "prompt_text": prompt_text,
    }


@app.get("/api/brain")
def api_brain(node_id: str):
    """v3.6 (4 May): brain detail panel — model, stats, reflections, inbox.

    The frontend calls this when a master / director / critic node is
    single-clicked. Surfaces what model the dot uses (the user noticed v3.6
    spawned new specialised critics whose model wasn't visible from the
    graph alone).
    """
    # node_id formats:
    #   master::root, director::pe, critic::pe, critic-lit::pe, referee::pe
    if "::" not in node_id:
        raise HTTPException(400, "node_id must be 'role::tail'")
    role, _, tail = node_id.partition("::")

    paper_field = None         # the directors.paper column value
    paper_key = None           # canonical paper key
    focus = ""
    if role == "master":
        out = {"role": "master", "id": node_id}
        m = db.get_master()
        if m:
            out.update({
                "paper": "(all)",
                "model": m["model"],
                "status": "active",
                "tick_count": m["tick_count"],
                "last_tick_at": m["last_tick_at"],
                "current_priority": m["current_priority"],
                "notes": (m["notes"] or "")[:1500],
            })
        return out
    elif role == "director":
        paper_key = tail
        paper_field = tail
    elif role == "critic":
        # node_id like critic::pe  OR  critic-lit::pe (then role='critic-lit')
        # Already partitioned: role='critic', tail='pe' for default;
        # for specialised, role='critic-lit', tail='pe'.
        paper_key = tail
        paper_field = f"{tail}-critic"
    elif role.startswith("critic-"):
        focus = role[len("critic-"):]
        paper_key = tail
        paper_field = f"{tail}-critic-{focus}"
        role = "critic"
    elif role == "referee":
        paper_key = tail
        paper_field = f"{tail}-referee"
    else:
        raise HTTPException(400, f"unknown role {role!r}")

    with db.conn() as c:
        d = c.execute(
            "SELECT * FROM directors WHERE paper=?", (paper_field,)
        ).fetchone()
    if not d:
        raise HTTPException(404, f"no brain row at directors.paper={paper_field!r}")

    # Recent reflections written BY this brain
    with db.conn() as c:
        refl = [dict(r) for r in c.execute(
            "SELECT id, ts, scope, packet_id, outcome, body, source "
            "FROM agent_reflections "
            "WHERE agent_id=? AND archived_at IS NULL "
            "ORDER BY ts DESC LIMIT 8",
            (node_id,),
        ).fetchall()]
        # Open inbox messages for this brain
        inbox = [dict(r) for r in c.execute(
            "SELECT id, ts, from_agent, kind, priority, subject, body "
            "FROM agent_messages "
            "WHERE to_agent=? AND replied=0 AND archived_at IS NULL "
            "ORDER BY ts DESC LIMIT 8",
            (node_id,),
        ).fetchall()]
        # Recent mailbox emits BY this brain
        emits = [dict(r) for r in c.execute(
            "SELECT id, ts, to_agent, kind, priority, subject "
            "FROM agent_messages "
            "WHERE from_agent=? AND archived_at IS NULL "
            "ORDER BY ts DESC LIMIT 8",
            (node_id,),
        ).fetchall()]
        # Active packets owned by this paper
        packets_open = c.execute(
            "SELECT COUNT(*) FROM packets "
            "WHERE paper=? AND status IN ('pending','primary_done','verifying','conflict') "
            "AND archived_at IS NULL",
            (paper_key,),
        ).fetchone()[0]

    return {
        "id": node_id,
        "role": role,
        "focus": focus,
        "paper": paper_key,
        "paper_field": paper_field,
        "model": d["model"],
        "status": d["status"],
        "goal": d["goal"] or "",
        "tick_count": d["tick_count"],
        "spawn_count": d["spawn_count"],
        "verified_count": d["verified_count"],
        "cost_usd_24h": d["cost_usd_24h"],
        "last_tick_at": d["last_tick_at"],
        "created_at": d["created_at"],
        "packets_open": packets_open,
        "reflections": refl,
        "inbox": inbox,
        "recent_emits": emits,
    }


@app.get("/api/finding/{run_id}")
def api_finding(run_id: int):
    with db.conn() as c:
        row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row or not row["result_path"]:
        raise HTTPException(404, "no finding")
    text = (ROOT / row["result_path"]).read_text()
    html = md.markdown(text, extensions=["fenced_code", "tables"])
    return JSONResponse({
        "html": html,
        "text": text,
        "provider": row["provider"],
        "model": row["model"],
        "role": row["role"],
        "cost_usd": row["cost_usd"],
        "duration_sec": row["duration_sec"],
    })


@app.get("/api/usage")
def api_usage():
    cfg = providers.load_models()
    out: dict = {}
    for prov_name, p_cfg in cfg["providers"].items():
        q = PROVIDER_QUOTA.get(prov_name, {})
        rec: dict = {
            "family": p_cfg.get("family"),
            "auth": p_cfg["type"],
            "label": q.get("label", ""),
            "limit_source": q.get("source"),
            "models": list(p_cfg["models"].keys()),
            "sparkline": _sparkline(prov_name),
        }
        # Status / quota
        if prov_name == "claude_sub":
            # Token-weighted to mirror Anthropic dashboard reality.
            # Also expose call count for human reference.
            used_tokens, calls = _windowed_tokens(prov_name, q["window_hours"])
            _, reset = _windowed_count(prov_name, q["window_hours"])
            rec.update({
                "status": "subscription",
                "window_hours": q["window_hours"],
                "used": used_tokens,
                "limit": q["limit"],
                "unit": "tokens",
                "calls": calls,
                "reset_in_seconds": reset,
            })
        elif prov_name == "openai":
            used, reset = _windowed_count(prov_name, q["window_hours"])
            rec.update({
                "status": "subscription",
                "window_hours": q["window_hours"],
                "used": used,
                "limit": q["limit"],
                "reset_in_seconds": reset,
            })
        elif prov_name == "gemini":
            used = _gemini_runs_since_pt_midnight()
            reset = _pt_midnight_reset_seconds()
            rec.update({
                "status": "subscription",
                "window_hours": 24,
                "used": used,
                "limit": q["limit"],
                "reset_in_seconds": reset,
            })
        elif prov_name == "deepseek":
            spend24 = _deepseek_spend_24h()
            bal = _deepseek_balance()
            days_left = None
            if bal is not None and spend24 > 0:
                days_left = round(bal / spend24, 1)
            rec.update({
                "status": "active" if _read_env_key("DEEPSEEK_API_KEY") else "no_key",
                "balance_usd": bal,
                "spend_24h": round(spend24, 4),
                "days_left": days_left,
            })
        elif prov_name == "openrouter":
            with db.conn() as c:
                row = c.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0) AS c, COUNT(*) AS n FROM runs "
                    "WHERE provider='openrouter' AND julianday(started_at) > julianday(datetime('now', '-24 hours'))"
                ).fetchone()
            spend24 = float(row["c"] or 0.0)
            calls24 = int(row["n"] or 0)
            # Live balance from OpenRouter API
            bal_total = None
            bal_used = None
            try:
                k = _read_env_key("OPENROUTER_API_KEY")
                if k:
                    import urllib.request, urllib.error
                    req = urllib.request.Request(
                        "https://openrouter.ai/api/v1/credits",
                        headers={"Authorization": f"Bearer {k}"},
                    )
                    with urllib.request.urlopen(req, timeout=4) as resp:
                        d = json.loads(resp.read().decode("utf-8"))
                    data = d.get("data", d)
                    bal_total = float(data.get("total_credits") or 0)
                    bal_used = float(data.get("total_usage") or 0)
            except Exception:
                pass
            balance_left = (bal_total - bal_used) if (bal_total is not None and bal_used is not None) else None
            rec.update({
                "status": "active" if _read_env_key("OPENROUTER_API_KEY") else "no_key",
                "spend_24h": round(spend24, 4),
                "calls_24h": calls24,
                "balance_usd": round(balance_left, 4) if balance_left is not None else None,
                "balance_total": round(bal_total, 4) if bal_total is not None else None,
                "balance_used": round(bal_used, 6) if bal_used is not None else None,
                "models": ["qwen3-max", "qwen-2.5-max", "gpt-5", "mistral-large"],
            })
        else:
            rec["status"] = "unknown"
        out[prov_name] = rec
    return {"providers": out, "power": read_power(), "updated_at": time.time()}


# v3.9 (6 May): multi-project endpoints. Each project has its own
# master::<key> apex; UI tab bar driven from /api/projects.
@app.get("/api/projects")
def api_list_projects():
    from lib import projects as _proj
    out = _proj.list_projects(active_only=False)
    # Counts per project — total directors / packets — for tab badges
    with db.conn() as c:
        for p in out:
            n_dir = c.execute(
                "SELECT COUNT(*) AS n FROM directors WHERE project_id=?",
                (p["key"],),
            ).fetchone()["n"]
            n_pkt_active = c.execute(
                "SELECT COUNT(*) AS n FROM packets p JOIN directors d "
                "ON (d.paper=p.paper OR d.paper=p.paper||'-critic' "
                "OR d.paper LIKE p.paper||'-critic-%') "
                "WHERE d.project_id=? AND p.status NOT IN ('archived','verified')",
                (p["key"],),
            ).fetchone()["n"]
            p["n_directors"] = n_dir
            p["n_active_packets"] = n_pkt_active
    return {"projects": out}


@app.post("/api/projects")
async def api_create_project(req: Request):
    """Body: {"key": "...", "name": "...", "prompt": "..."}.
    Creates the project + master::<key> + initial planning packet."""
    from lib import projects as _proj
    data = await req.json() or {}
    key = (data.get("key") or "").strip()
    name = (data.get("name") or "").strip()
    prompt = (data.get("prompt") or "").strip()
    if not key or not name or not prompt:
        raise HTTPException(400, "key, name, prompt required")
    try:
        p = _proj.create_project(key, name=name, prompt=prompt)
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return p


@app.post("/api/projects/{key}/toggle")
async def api_toggle_project(key: str, req: Request):
    """Body: {"status": "active"|"paused"} — propagates to directors."""
    from lib import projects as _proj
    data = await req.json() or {}
    status = data.get("status", "paused")
    p = _proj.toggle_project(key, status)
    if p is None:
        raise HTTPException(404, f"project '{key}' not found")
    return p


@app.get("/api/power")
def api_get_power():
    return {"profile": read_power()}


@app.post("/api/power")
async def api_set_power(req: Request):
    data = await req.json()
    profile = (data or {}).get("profile", "idle")
    if profile not in VALID_POWER:
        raise HTTPException(400, f"invalid profile, must be one of {sorted(VALID_POWER)}")
    write_power(profile)
    return {"profile": profile}


@app.post("/api/dispatch/now")
def api_dispatch_now():
    """Trigger the systemd user dispatch service immediately."""
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "start", "papers-dispatch.service"],
            capture_output=True, text=True, timeout=5,
        )
        if proc.returncode != 0:
            return JSONResponse(
                {"ok": False, "error": (proc.stderr or proc.stdout)[:200]},
                status_code=500,
            )
        return {"ok": True, "started_at": time.time()}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=500)


DISPATCH_INTERVAL_SEC = 180  # papers-dispatch.timer OnUnitActiveSec=3min


def _parse_systemd_time(s: str) -> dt.datetime | None:
    """systemd prints e.g. 'Sat 2026-05-02 18:39:59 +03'. Python's %z needs
    a 4-digit offset, so pad short offsets like '+03' → '+0300'."""
    s = s.strip()
    if not s or s == "n/a":
        return None
    parts = s.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].startswith(("+", "-")) and len(parts[1]) == 3:
        s = f"{parts[0]} {parts[1]}00"
    try:
        return dt.datetime.strptime(s, "%a %Y-%m-%d %H:%M:%S %z")
    except Exception:
        return None


@app.get("/api/scheduler")
def api_scheduler():
    """Last/next dispatch fire times. systemd's NextElapseUSecRealtime is empty
    for monotonic-only timers, so we infer next = last + interval."""
    info: dict = {"next_seconds": None, "last_seconds": None}
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "show", "papers-dispatch.timer",
             "--property=LastTriggerUSec"],
            capture_output=True, text=True, timeout=5,
        )
        for line in proc.stdout.splitlines():
            if not line.startswith("LastTriggerUSec="):
                continue
            v = line.split("=", 1)[1]
            last = _parse_systemd_time(v)
            if last is None:
                continue
            now = dt.datetime.now(dt.timezone.utc)
            elapsed = max(0, int((now - last).total_seconds()))
            info["last_seconds"] = elapsed
            info["next_seconds"] = max(0, DISPATCH_INTERVAL_SEC - elapsed)
    except Exception:
        pass
    return info


@app.get("/api/gems")
def api_gems_list(kind: str = "content", project: str = ""):
    """v3.6.2: `kind` query param filters audit (review:-prefix critic notes)
    from content (paper-ready findings). Default 'content' so the dashboard
    no longer mixes audit notes into the paper-content view. Use kind=audit
    for the review-bucket, kind=all for the union, kind=content for default.

    v3.10 (6 May): `project` query param scopes results to one project's
    paper keys (resolved via directors.project_id, fallback paper LIKE
    '<project>%'). Empty = all projects (legacy)."""
    from lib.gem_score import score_packet, count_dependents, tier_for_score
    # Resolve project → paper-key whitelist (if filter requested)
    paper_keys: list[str] = []
    if project:
        with db.conn() as c:
            paper_keys = [r["paper"] for r in c.execute(
                "SELECT DISTINCT paper FROM directors WHERE project_id=?",
                (project,),
            ).fetchall()]
            if not paper_keys:
                paper_keys = [r["paper"] for r in c.execute(
                    "SELECT DISTINCT paper FROM packets WHERE paper LIKE ?",
                    (f"{project}%",),
                ).fetchall()]
    paper_set = set(paper_keys) if project else None
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, paper, title, type, status, spawned_by, gem_pinned_at, "
            "gem_note, gem_tier, gem_kind, priority_score FROM packets WHERE is_gem=1"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if kind != "all" and (d.get("gem_kind") or "content") != kind:
                continue
            if paper_set is not None and d["paper"] not in paper_set:
                continue
            ndep = count_dependents(c, r["id"])
            # pinned=True: don't zero an earned gem whose packet is transiently
            # non-verified (mid debate/critic round). Display tier upgrades live
            # to the score it now merits, never below the stored tier — so a
            # gem that grew dependents/verifiers since pinning stops being
            # buried at a stale bronze badge until the next auto-gem rescan.
            d["score"] = score_packet(r, ndep, c, pinned=True)
            d["gem_tier"] = max(d.get("gem_tier") or 0, tier_for_score(d["score"]))
            d["dependents"] = ndep
            d["section_opener"] = ndep >= 4   # PE-style "opens a research direction"
            out.append(d)
    # Sort: tier DESC, score DESC, dependents DESC, pinned_at DESC.
    out.sort(key=lambda g: (g.get("gem_pinned_at") or ""), reverse=True)
    out.sort(key=lambda g: (
        -(g.get("gem_tier") or 0),
        -(g.get("score") or 0),
        -(g.get("dependents") or 0),
    ))
    # Cluster signal per paper: silver+ count, top score, section-opener count.
    # "Hot" cluster = top_score>=70 OR ≥2 section_openers OR ≥5 silver+.
    by_paper: dict = {}
    for g in out:
        if (g.get("gem_tier") or 0) < 2:
            continue
        p = g["paper"]
        cur = by_paper.setdefault(p, {"paper": p, "silver_plus_count": 0,
                                      "top_score": 0, "openers": 0})
        cur["silver_plus_count"] += 1
        cur["top_score"] = max(cur["top_score"], g.get("score") or 0)
        if g.get("section_opener"): cur["openers"] += 1
    clusters = []
    for c in by_paper.values():
        c["hot"] = (c["top_score"] >= 70) or (c["openers"] >= 2) or (c["silver_plus_count"] >= 5)
        if c["silver_plus_count"] >= 3:
            clusters.append(c)
    clusters.sort(key=lambda x: (-x["top_score"], -x["openers"], -x["silver_plus_count"]))
    return {"count": len(out), "gems": out, "clusters": clusters, "kind": kind}


@app.post("/api/gems/{pid}")
async def api_gems_pin(pid: str, req: Request):
    body = {}
    try:
        body = await req.json()
    except Exception:
        pass
    note = (body.get("note") or "").strip()[:500] if isinstance(body, dict) else ""
    tier = 1
    if isinstance(body, dict):
        try: tier = max(1, min(4, int(body.get("tier") or 1)))
        except (ValueError, TypeError): tier = 1
    p = db.get_packet(pid)
    if not p:
        raise HTTPException(404, "packet not found")
    with db.conn() as c:
        c.execute(
            "UPDATE packets SET is_gem=1, gem_pinned_at=?, gem_note=?, gem_tier=? WHERE id=?",
            (db.now(), note, tier, pid),
        )
    try:
        from lib import notify
        notify.notify_gem_pinned(dict(p), note)
    except Exception as e:
        print(f"gem email failed: {e}")
    return {"ok": True, "pid": pid, "tier": tier}


@app.delete("/api/gems/{pid}")
def api_gems_unpin(pid: str):
    with db.conn() as c:
        c.execute(
            "UPDATE packets SET is_gem=0, gem_pinned_at=NULL, gem_note=NULL WHERE id=?",
            (pid,),
        )
    return {"ok": True, "pid": pid}


@app.get("/api/gems/{pid}/summary")
def api_gems_summary(pid: str, regenerate: bool = False):
    """Lazy-generate (or return cached) gem summary article via Opus."""
    from lib import gem_summary as _gs
    from lib.gem_score import score_packet, count_dependents
    if regenerate:
        _gs.invalidate(pid)
    text = _gs.generate_for(pid)
    if text is None:
        raise HTTPException(404, "not a gem or generation failed")
    p = db.get_packet(pid)
    score = None
    ndep = None
    if p:
        with db.conn() as c:
            ndep = count_dependents(c, pid)
            # this endpoint only runs for is_gem=1 packets (generate_for would
            # have returned None otherwise), so score as a pinned gem.
            score = score_packet(p, ndep, c, pinned=True)
    return {
        "pid": pid,
        "title": p["title"] if p else "",
        "tier": (p["gem_tier"] if p else 1),
        "score": score,
        "dependents": ndep,
        "generated_at": p["gem_summary_at"] if p else None,
        "summary_md": text,
        "summary_html": md.markdown(text, extensions=["fenced_code", "tables"]),
    }


@app.get("/api/activity")
def api_activity(project: str = ""):
    """Live activity counter. What's the system doing RIGHT NOW?
    If `project` query param is supplied, all packet/gem/run counters are
    scoped to packets whose `paper` belongs to that project (matched via
    paper LIKE '<project>%' AND directors.project_id check)."""
    from lib import usage as _usage
    # Project-scoped filter clauses + params. Empty project = all projects.
    proj_packet_clause = ""
    proj_run_clause = ""
    proj_params: tuple = ()
    proj_run_params: tuple = ()
    if project:
        # Resolve all paper keys belonging to this project.
        with db.conn() as c:
            paper_keys = [r["paper"] for r in c.execute(
                "SELECT DISTINCT paper FROM directors WHERE project_id=?",
                (project,),
            ).fetchall()]
            # Fallback: if directors table has no rows yet, match by prefix.
            if not paper_keys:
                paper_keys = [
                    r["paper"] for r in c.execute(
                        "SELECT DISTINCT paper FROM packets WHERE paper LIKE ?",
                        (f"{project}%",),
                    ).fetchall()
                ]
        if paper_keys:
            ph = ",".join("?" * len(paper_keys))
            proj_packet_clause = f" AND paper IN ({ph})"
            proj_params = tuple(paper_keys)
            proj_run_clause = (
                f" AND packet_id IN (SELECT id FROM packets WHERE paper IN ({ph}))"
            )
            proj_run_params = tuple(paper_keys)
    with db.conn() as c:
        # last 30min
        r30 = c.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd),0) AS cost, "
            "COALESCE(SUM(duration_sec),0) AS dur "
            "FROM runs WHERE julianday(started_at) >= julianday(datetime('now','-30 minutes'))"
            + proj_run_clause,
            proj_run_params,
        ).fetchone()
        spawn30 = c.execute(
            "SELECT COUNT(*) AS n FROM packets WHERE created_at >= datetime('now','-30 minutes')"
            + proj_packet_clause,
            proj_params,
        ).fetchone()
        # right-now packets in flight: status running/verifying OR a recent
        # run that hasn't completed yet (covers discussion-type packets which
        # run in parallel agent rounds without flipping status to 'running').
        running = c.execute(
            "SELECT COUNT(DISTINCT p.id) AS n FROM packets p "
            "LEFT JOIN runs r ON r.packet_id=p.id "
            "WHERE (p.status IN ('running','verifying') "
            "OR (r.completed_at IS NULL AND julianday(r.started_at) >= julianday(datetime('now','-10 minutes'))))"
            + (f" AND p.paper IN ({','.join('?'*len(paper_keys))})" if project and paper_keys else ""),
            tuple(paper_keys) if project and paper_keys else (),
        ).fetchone()["n"]
        pending = c.execute(
            "SELECT COUNT(*) AS n FROM packets WHERE status='pending'"
            + proj_packet_clause,
            proj_params,
        ).fetchone()["n"]
        verified = c.execute(
            "SELECT COUNT(*) AS n FROM packets WHERE status='verified'"
            + proj_packet_clause,
            proj_params,
        ).fetchone()["n"]
        conflict = c.execute(
            "SELECT COUNT(*) AS n FROM packets WHERE status='conflict'"
            + proj_packet_clause,
            proj_params,
        ).fetchone()["n"]
        # mailbox activity (NOT project-scoped — the agent_messages don't
        # have a project column, and inter-director chatter is global)
        msgs30 = c.execute(
            "SELECT COUNT(*) AS n FROM agent_messages WHERE ts >= datetime('now','-30 minutes')"
        ).fetchone()["n"]
        gems_count = c.execute(
            "SELECT COUNT(*) AS n FROM packets WHERE is_gem=1"
            + proj_packet_clause,
            proj_params,
        ).fetchone()["n"]
        gems_top_tier = c.execute(
            "SELECT MAX(gem_tier) AS t FROM packets WHERE is_gem=1"
            + proj_packet_clause,
            proj_params,
        ).fetchone()["t"] or 1
        # master state
        m = c.execute("SELECT current_priority, last_tick_at, dream_mode, tick_count FROM master_state WHERE id=1").fetchone()
        # 24h cumulative (matters for "i'm pushing harder" comparisons)
        r24 = c.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd),0) AS cost "
            "FROM runs WHERE julianday(started_at) >= julianday(datetime('now','-24 hours'))"
            + proj_run_clause,
            proj_run_params,
        ).fetchone()
    return {
        "last_30min": {
            "runs": r30["n"], "cost_usd": float(r30["cost"]),
            "compute_sec": int(r30["dur"]),
            "packets_spawned": spawn30["n"], "messages": msgs30,
        },
        "last_24h": {"runs": r24["n"], "cost_usd": float(r24["cost"])},
        "now": {"running": running, "pending": pending,
                "verified": verified, "conflict": conflict,
                "gems": gems_count, "gems_top_tier": gems_top_tier},
        "master": {
            "priority": m["current_priority"] if m else "",
            "tick_count": m["tick_count"] if m else 0,
            "dream_mode": bool(m["dream_mode"]) if m else False,
            "last_tick_at": m["last_tick_at"] if m else None,
        },
        "usage": _usage.snapshot(),
    }


@app.get("/api/stats")
def api_stats():
    with db.conn() as c:
        by_status = dict(c.execute(
            "SELECT status, COUNT(*) FROM packets GROUP BY status"
        ).fetchall())
        by_paper = dict(c.execute(
            "SELECT paper, COUNT(*) FROM packets GROUP BY paper"
        ).fetchall())
        total_runs = c.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        total_cost = c.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM runs"
        ).fetchone()[0]
        by_provider = dict(c.execute(
            "SELECT provider, COUNT(*) FROM runs GROUP BY provider"
        ).fetchall())
    return {
        "by_status": by_status,
        "by_paper": by_paper,
        "by_provider": by_provider,
        "total_runs": total_runs,
        "total_cost_equiv_usd": total_cost,
    }


@app.get("/api/papers")
def api_papers():
    """Aggregate packet counts per paper × phase × status. Includes all
    papers symlinked under papers/ — even those with zero packets — so
    the sections chip row shows every paper the user owns."""
    out: dict = {}
    # 1. seed from filesystem so empty papers still show up
    papers_dir = ROOT / "papers"
    if papers_dir.exists():
        for p in sorted(papers_dir.iterdir()):
            if p.is_symlink() or p.is_dir():
                out[p.name] = {"phases": {}, "by_status": {}, "total": 0}
    # 2. add packet counts
    with db.conn() as c:
        rows = c.execute(
            "SELECT paper, COALESCE(NULLIF(phase, ''), '_') AS phase, "
            "status, COUNT(*) AS cnt "
            "FROM packets GROUP BY paper, phase, status"
        ).fetchall()
    for r in rows:
        p, ph, st, cnt = r["paper"], r["phase"], r["status"], r["cnt"]
        out.setdefault(p, {"phases": {}, "by_status": {}, "total": 0})
        out[p]["phases"].setdefault(ph, {"by_status": {}, "total": 0})
        out[p]["phases"][ph]["by_status"][st] = cnt
        out[p]["phases"][ph]["total"] += cnt
        out[p]["by_status"][st] = out[p]["by_status"].get(st, 0) + cnt
        out[p]["total"] += cnt
    return out


@app.get("/api/health")
def api_health():
    with db.conn() as c:
        running = c.execute("SELECT COUNT(*) FROM packets WHERE status='running'").fetchone()[0]
        verifying = c.execute("SELECT COUNT(*) FROM packets WHERE status='verifying'").fetchone()[0]
        zombie = c.execute(
            "SELECT COUNT(*) FROM packets "
            "WHERE status IN ('running', 'verifying') "
            "AND updated_at < datetime('now', '-5 minutes')"
        ).fetchone()[0]
    service_state = "unknown"
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "is-active", "papers-dispatch.service"],
            capture_output=True, text=True, timeout=3,
        )
        service_state = proc.stdout.strip() or "inactive"
    except Exception:
        pass
    return {
        "running": running,
        "verifying": verifying,
        "zombie": zombie,
        "service_state": service_state,
    }


@app.post("/api/control/halt")
def api_halt():
    """Soft halt: stop dispatch service, reset in-flight packets to pending.
    Lets the user reclaim control without manual SQL."""
    try:
        subprocess.run(
            ["systemctl", "--user", "stop", "papers-dispatch.service"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        pass
    with db.conn() as c:
        cur = c.execute(
            "UPDATE packets SET status='pending', updated_at=? "
            "WHERE status IN ('running', 'verifying')",
            (db.now(),),
        )
        reset = cur.rowcount
    return {"reset_count": reset}


@app.get("/api/reports")
def api_list_reports():
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, generated_at, scope FROM reports "
            "ORDER BY generated_at DESC LIMIT 50"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/reports/{rid}")
def api_get_report(rid: int):
    with db.conn() as c:
        row = c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "not found")
    return {
        "id": row["id"],
        "generated_at": row["generated_at"],
        "scope": row["scope"],
        "content": row["content"],
        "html": md.markdown(row["content"], extensions=["fenced_code", "tables"]),
    }


@app.post("/api/reports/generate")
def api_generate_report():
    """Compose a system-level data report (no LLM call) and persist it."""
    with db.conn() as c:
        runs_24h = c.execute(
            "SELECT provider, COUNT(*) FROM runs "
            "WHERE julianday(started_at) > julianday(datetime('now', '-24 hours')) "
            "GROUP BY provider"
        ).fetchall()
        verified = c.execute(
            "SELECT id, title FROM packets WHERE status='verified' "
            "AND updated_at > datetime('now', '-24 hours')"
        ).fetchall()
        conflict = c.execute(
            "SELECT id, title FROM packets WHERE status='conflict' "
            "AND updated_at > datetime('now', '-24 hours')"
        ).fetchall()
        failed = c.execute(
            "SELECT id, title FROM packets WHERE status='failed' "
            "AND updated_at > datetime('now', '-24 hours')"
        ).fetchall()
        run_errors = c.execute(
            "SELECT packet_id, provider, model, error FROM runs "
            "WHERE status='failed' AND julianday(started_at) > julianday(datetime('now', '-24 hours')) "
            "ORDER BY started_at DESC LIMIT 10"
        ).fetchall()
    nowts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = [f"# papers-net report — {nowts}", ""]
    body.append("## activity (last 24h)")
    body.append("")
    total_runs = sum(int(r[1]) for r in runs_24h) if runs_24h else 0
    body.append(f"- {total_runs} runs across {len(runs_24h)} providers")
    for prov, cnt in runs_24h:
        body.append(f"  - {prov}: {cnt}")
    body.append("")
    body.append("## packets")
    body.append(f"- {len(verified)} verified  ·  {len(conflict)} conflict  ·  {len(failed)} failed")
    if verified:
        body.append("\n### verified")
        for r in verified:
            body.append(f"- `{r['id']}` — {r['title']}")
    if conflict:
        body.append("\n### conflicts")
        for r in conflict:
            body.append(f"- `{r['id']}` — {r['title']}")
    if failed:
        body.append("\n### failures")
        for r in failed:
            body.append(f"- `{r['id']}` — {r['title']}")
    if run_errors:
        body.append("\n## recent run errors")
        for r in run_errors:
            err = (r["error"] or "").replace("\n", " ")[:120]
            body.append(f"- `{r['packet_id']}` via {r['provider']}:{r['model']} — {err}")
    md_text = "\n".join(body) + "\n"
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO reports (generated_at, scope, content) VALUES (?, ?, ?)",
            (db.now(), "system:24h", md_text),
        )
        rid = cur.lastrowid
    return {"id": rid, "generated_at": db.now()}


@app.get("/api/chat/{scope:path}")
def api_get_chat(scope: str):
    """Return conversation history for a scope. scope = 'global' or 'packet:X'."""
    with db.conn() as c:
        conv = c.execute(
            "SELECT * FROM conversations WHERE scope=?", (scope,)
        ).fetchone()
        if not conv:
            return {"scope": scope, "messages": []}
        msgs = c.execute(
            "SELECT id, role, content, ts FROM messages WHERE conversation_id=? "
            "ORDER BY ts",
            (conv["id"],),
        ).fetchall()
    return {"scope": scope, "id": conv["id"],
            "messages": [dict(m) for m in msgs]}


@app.post("/api/chat/{scope:path}")
async def api_post_chat(scope: str, req: Request):
    """Append a user message; spawn fresh Opus to respond; persist + return."""
    data = await req.json()
    content = (data or {}).get("content", "").strip()
    if not content:
        raise HTTPException(400, "empty content")

    with db.conn() as c:
        conv = c.execute(
            "SELECT id FROM conversations WHERE scope=?", (scope,)
        ).fetchone()
        if not conv:
            cur = c.execute(
                "INSERT INTO conversations (scope, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (scope, db.now(), db.now()),
            )
            conv_id = cur.lastrowid
        else:
            conv_id = conv["id"]
        c.execute(
            "INSERT INTO messages (conversation_id, role, content, ts) "
            "VALUES (?, ?, ?, ?)",
            (conv_id, "user", content, db.now()),
        )
        c.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?",
            (db.now(), conv_id),
        )
        history = c.execute(
            "SELECT role, content, ts FROM messages WHERE conversation_id=? "
            "ORDER BY ts",
            (conv_id,),
        ).fetchall()

    # Build context: cross-paper summary for global, packet detail for packet:X
    packet_ctx = ""
    if scope == "global":
        with db.conn() as c:
            rows = c.execute(
                "SELECT paper, COALESCE(NULLIF(phase, ''), '_') AS phase, "
                "status, COUNT(*) AS cnt FROM packets "
                "GROUP BY paper, phase, status"
            ).fetchall()
        if rows:
            by_pp: dict = {}
            for r in rows:
                by_pp.setdefault(r["paper"], {}).setdefault(r["phase"], {})[r["status"]] = r["cnt"]
            lines = ["\n\n## current project state (cross-paper)\n"]
            for paper, phases in by_pp.items():
                lines.append(f"\n### `{paper}`")
                for phase, statuses in phases.items():
                    parts = [f"{n} {s}" for s, n in statuses.items()]
                    lines.append(f"- {phase}: " + " · ".join(parts))
            packet_ctx = "\n".join(lines)
    elif scope.startswith("packet:"):
        pid = scope.split(":", 1)[1]
        p = db.get_packet(pid)
        if p:
            runs = db.runs_for(pid)
            lines = [
                "\n\n## packet under discussion\n",
                f"- id: `{p['id']}`",
                f"- title: {p['title']}",
                f"- type: {p['type']}",
                f"- status: {p['status']}",
                f"- assigned_to: {p['assigned_to']}",
                f"- verify_by: {p['verify_by']}",
                f"- depends_on: {p['depends_on']}",
                f"- attempts: {p['attempts']}",
            ]
            prompt_path = ROOT / p["prompt_path"]
            if prompt_path.exists():
                lines.append("\n### packet prompt\n")
                lines.append("```\n" + prompt_path.read_text()[:3000] + "\n```")
            for r in runs:
                lines.append(
                    f"\n### run [{r['role']}] {r['provider']}:{r['model']} "
                    f"status={r['status']} dur={r['duration_sec']}s"
                )
                if r["result_path"]:
                    rp = ROOT / r["result_path"]
                    if rp.exists():
                        lines.append("```\n" + rp.read_text()[:2500] + "\n```")
                if r["error"]:
                    lines.append(f"  error: {r['error'][:300]}")
            packet_ctx = "\n".join(lines)
    elif scope.startswith("brain:"):
        # User double-clicked a brain node (master/director::pe/critic::a/...).
        # Treat the brain as a first-class subject: who is it, current state,
        # last decisions, recent mailbox, recent packets it spawned.
        brain_id = scope.split(":", 1)[1]   # e.g. "critic::bsc" or "director::pe" or "master::root"
        if "::" in brain_id:
            kind, paper = brain_id.split("::", 1)
        else:
            kind, paper = "brain", brain_id
        # Resolve master alias: master::root IS the bsc apex brain.
        is_master = brain_id == "master::root"
        if is_master or kind == "director":
            db_paper = paper
        elif kind == "critic":
            db_paper = f"{paper}-critic"
        elif kind == "referee":
            db_paper = f"{paper}-referee"
        else:
            db_paper = paper
        with db.conn() as c:
            d_row = c.execute(
                "SELECT * FROM directors WHERE paper=?", (db_paper,)
            ).fetchone()
            m_row = c.execute("SELECT * FROM master_state WHERE id=1").fetchone()
        lines = [f"\n\n## brain under discussion: `{brain_id}`\n"]
        if is_master:
            lines.append("**role:** MASTER — the strategic Claude Opus that sets policy "
                         "for the federal multi-paper system. ALSO acts as the BSC "
                         "director (apex of the umbrella theorem).")
            if m_row:
                lines.append(f"- model: {m_row['model']}")
                lines.append(f"- last_tick_at: {m_row['last_tick_at']}")
                lines.append(f"- tick_count: {m_row['tick_count']}")
                lines.append(f"- current_priority: {m_row['current_priority']}")
                lines.append(f"- dream_mode: {bool(m_row['dream_mode'])}")
                if m_row["notes"]:
                    lines.append(f"- last rationale: {m_row['notes'][:600]}")
        elif d_row:
            role_label = {"director": "PAPER DIRECTOR — Claude Opus that owns one paper's research roadmap; spawns child packets, kills duplicates, applies Alperen lens.",
                          "critic":   "ADVERSARIAL CRITIC — Claude Opus independent of the director; finds the WEAKEST claim in the paper and files an attack packet.",
                          "referee":  "PEER-REVIEW REFEREE — Claude Opus reading the paper as if for journal submission; produces structured review with verdict ACCEPT/MINOR/MAJOR/REJECT."}
            lines.append(f"**role:** {role_label.get(d_row['role'], d_row['role'])}")
            lines.append(f"- model: {d_row['model']}")
            lines.append(f"- paper: `{paper}`")
            lines.append(f"- status: {d_row['status']}")
            lines.append(f"- goal: {d_row['goal'] or '(none yet)'}")
            lines.append(f"- last_tick_at: {d_row['last_tick_at']}")
            lines.append(f"- tick_count: {d_row['tick_count']}")
            lines.append(f"- spawn_count: {d_row['spawn_count']}")
            lines.append(f"- verified_count (24h): {d_row['verified_count']}")
            lines.append(f"- cost_usd_24h: ${d_row['cost_usd_24h']:.3f}")
        else:
            lines.append(f"(no director row found for `{brain_id}`)")

        # Last 5 decisions this brain made
        with db.conn() as c:
            decisions = c.execute(
                "SELECT ts, decision_type, target, reasoning FROM master_decisions "
                "WHERE (decision_type LIKE ? OR target = ? OR target LIKE ?) "
                "ORDER BY ts DESC LIMIT 5",
                (f"%{paper}%", paper, f"{paper}%"),
            ).fetchall()
        if decisions:
            lines.append(f"\n### last 5 decisions (this brain or about `{paper}`)")
            for d in decisions:
                lines.append(f"- {d['ts'][11:19]} **{d['decision_type']}** {d['target'] or ''}: {d['reasoning'][:180]}")

        # Recent packets this brain spawned (last 8)
        spawned_by_tag = (
            f"director:{paper}" if kind == "director" else
            f"critic:{paper}"   if kind == "critic" else
            "director:bsc"      # master alias
        )
        with db.conn() as c:
            spawned = c.execute(
                "SELECT id, title, status, type, created_at FROM packets "
                "WHERE spawned_by=? ORDER BY created_at DESC LIMIT 8",
                (spawned_by_tag,),
            ).fetchall()
        if spawned:
            lines.append(f"\n### recent packets spawned by this brain ({len(spawned)})")
            for s in spawned:
                lines.append(f"- `{s['id']}` [{s['status']}/{s['type']}] {s['title'][:80]}")

        # Recent mailbox traffic involving this brain
        with db.conn() as c:
            msgs = c.execute(
                "SELECT ts, from_agent, to_agent, kind, priority, subject FROM agent_messages "
                "WHERE (from_agent=? OR to_agent=?) AND ts >= datetime('now','-2 hours') "
                "ORDER BY ts DESC LIMIT 6",
                (brain_id, brain_id),
            ).fetchall()
        if msgs:
            lines.append("\n### recent mailbox messages (2h)")
            for m in msgs:
                arrow = "→" if m["from_agent"] == brain_id else "←"
                other = m["to_agent"] if m["from_agent"] == brain_id else m["from_agent"]
                lines.append(f"- {m['ts'][11:19]} {arrow} {other} [{m['kind']}/{m['priority']}]: {m['subject'] or ''}")

        packet_ctx = "\n".join(lines)

    system = (
        "You are the project director for papers-net, a multi-model "
        "orchestration system the user is using to write physics papers "
        "(primarily BSC — Boundary-Substrate Cosmology, but also "
        "Pinney-Ermakov, smooth classification, and Bohlin cascade papers).\n\n"
        f"This conversation is scoped to: `{scope}`. "
        "When scope is `global`, the user is asking about overall project "
        "status, architecture, decisions across papers. When scope is "
        "`packet:X`, focus the answer on packet X's content, results, and "
        "issues — the packet's full context is included below. When scope "
        "is `brain:X` (master/director/critic), the user clicked that brain "
        "node — speak AS THAT BRAIN about its own state, what it has done "
        "recently, what it's working on, what it sees in its inbox. The "
        "user has NOT given a packet id; assume questions are about THIS "
        "brain's activity unless otherwise specified.\n\n"
        "Tone: concise, blunt, technically grounded. The user explicitly "
        "prefers honest critique over politeness; no sycophancy. Cite packet "
        "ids and findings when relevant. Apply Alperen's lens: reject "
        "results that smell like re-parametrisation, reverse-engineering, or "
        "fitted parameters. Prefer postulate-clean derivations + "
        "geometric/philosophical interpretation."
        + packet_ctx
    )

    history_text = "\n\n".join(
        f"### {m['role']} ({m['ts']})\n{m['content']}" for m in history
    )
    user_prompt = (
        "# conversation so far\n\n"
        + history_text
        + "\n\n---\n\nRespond to the latest user message. Address the user "
        "directly; don't restate their question. Be specific and concrete."
    )

    result = providers.call("claude_sub:fresh_opus", system, user_prompt)
    assistant_text = result["text"]

    with db.conn() as c:
        c.execute(
            "INSERT INTO messages (conversation_id, role, content, ts) "
            "VALUES (?, ?, ?, ?)",
            (conv_id, "assistant", assistant_text, db.now()),
        )
        c.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?",
            (db.now(), conv_id),
        )

    return {
        "scope": scope,
        "id": conv_id,
        "assistant": assistant_text,
        "duration_sec": result["duration_sec"],
    }


@app.get("/api/conversations")
def api_list_conversations():
    """List all conversations with last message preview."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT c.id, c.scope, c.updated_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS n_msgs "
            "FROM conversations c ORDER BY c.updated_at DESC LIMIT 50"
        ).fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/conversations/{conv_id}")
def api_delete_conversation(conv_id: int):
    """Drag-to-dismiss bubble → delete conversation entirely."""
    with db.conn() as c:
        c.execute("DELETE FROM messages WHERE conversation_id=?", (conv_id,))
        cur = c.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
    return {"deleted": cur.rowcount > 0}


@app.post("/api/reports/{rid}/send-email")
def api_send_report_email(rid: int):
    """Send a stored report by email via Gmail SMTP. Requires SMTP_USER and
    SMTP_APP_PASSWORD in .env (Gmail app password). Recipient defaults to
    REPORT_EMAIL_TO env var or the bilkent address."""
    import smtplib
    from email.mime.text import MIMEText

    with db.conn() as c:
        row = c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "report not found")

    smtp_user = _read_env_key("SMTP_USER") or os.environ.get("SMTP_USER")
    smtp_pass = _read_env_key("SMTP_APP_PASSWORD") or os.environ.get("SMTP_APP_PASSWORD")
    smtp_to = _read_env_key("REPORT_EMAIL_TO") or ""

    if not smtp_user or not smtp_pass:
        raise HTTPException(
            503,
            "SMTP not configured. Add SMTP_USER and SMTP_APP_PASSWORD to "
            "~/papers-net/.env. Generate a Gmail app password at "
            "https://myaccount.google.com/apppasswords",
        )

    msg = MIMEText(row["content"], "plain", "utf-8")
    msg["Subject"] = f"papers-net — {row['scope']} · {row['generated_at'][:16]}"
    msg["From"] = smtp_user
    msg["To"] = smtp_to

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
            s.login(smtp_user, smtp_pass)
            s.send_message(msg)
    except Exception as e:
        raise HTTPException(500, f"smtp send failed: {str(e)[:240]}")
    return {"sent": True, "to": smtp_to, "scope": row["scope"]}


# ====================================================================
# v3 governance + paper-pdf endpoints (added 3 May ikindi)
# ====================================================================

@app.post("/api/admin/split-paper")
async def api_admin_split_paper(req: Request):
    """Manually execute a paper split. Admin gate — call from a curl/UI button.

    Body JSON:
      { "paper": "pe",
        "new_papers": [
          {"key":"pe-i", "title":"...", "section_files":["sec_intro.tex"],
           "gem_packet_ids":["pe-d-...","pe-d-..."]},
          {"key":"pe-ii","title":"...", "section_files":["sec_uniqueness.tex"],
           "gem_packet_ids":["pe-d-..."]}
        ],
        "note": "rationale text"
      }
    """
    from lib import governance
    try:
        body = await req.json()
    except Exception as e:
        raise HTTPException(400, f"bad json: {e}")
    paper = body.get("paper")
    new_papers = body.get("new_papers") or []
    note = body.get("note", "")
    if not paper or not new_papers:
        raise HTTPException(400, "need paper + new_papers")
    try:
        result = governance.execute_split(paper, new_papers, actor="admin-api", note=note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"split failed: {e}")
    return result


@app.post("/api/lock")
def api_lock():
    """OS-level lock-session — Alperen 3 May ikindi (revize): 'kimse
    kurcalamasın, dock'a erişemesin, komut girse de çalışmasın.'
    Browser sandbox bunu yapamaz; loginctl lock-session OS lock screen'i
    açar. Linux account şifresiyle açılır. (CHANGE_ME ile açılmasını
    istersen `echo \"$USER:CHANGE_ME\" | sudo chpasswd` ile Linux user
    şifreni CHANGE_ME yapman gerek.)"""
    import subprocess
    try:
        out = subprocess.run(
            ["loginctl", "lock-session"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode == 0:
            return {"ok": True, "method": "loginctl"}
        out = subprocess.run(
            ["xdg-screensaver", "lock"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode == 0:
            return {"ok": True, "method": "xdg-screensaver"}
        return {"ok": False, "error": (out.stderr or out.stdout or "unknown")[:200]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


@app.post("/api/admin/add-critic")
async def api_admin_add_critic(req: Request):
    """Add a specialised critic to a paper. Body JSON:
       { "paper": "pe", "focus": "lit", "note": "lit-audit needed" }
    Caps: max 3 critics per paper. focus must be alphanumeric, not 'general'."""
    from lib import governance
    try:
        body = await req.json()
    except Exception as e:
        raise HTTPException(400, f"bad json: {e}")
    paper = body.get("paper")
    focus = body.get("focus")
    note = body.get("note", "")
    if not paper or not focus:
        raise HTTPException(400, "need paper + focus")
    try:
        return governance.add_critic(paper, focus, actor="admin-api", note=note)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/paper/{paper_key}/pdf")
def api_paper_pdf(paper_key: str):
    """Serve the current PDF of a paper, building it if a fresher .tex exists.
    Looks in (in order): papers/{key}/main.pdf, ~/{key}-paper/main.pdf."""
    from pathlib import Path as _P
    candidates = [
        ROOT / "papers" / paper_key / "main.pdf",
        _P.home() / f"{paper_key}-paper" / "main.pdf",
        _P.home() / f"{paper_key.replace('-paper','')}-paper" / "main.pdf",
    ]
    import subprocess
    for pdf in candidates:
        tex = pdf.parent / "main.tex"
        needs_build = tex.exists() and (
            not pdf.exists() or tex.stat().st_mtime > pdf.stat().st_mtime
        )
        if needs_build:
            try:
                subprocess.run(
                    ["pdflatex", "-interaction=nonstopmode",
                     "-output-directory", str(pdf.parent), str(tex)],
                    cwd=str(pdf.parent), timeout=120,
                    capture_output=True,
                )
            except Exception:
                pass  # fall through; serve old or 404 below
        if pdf.exists():
            return FileResponse(str(pdf), media_type="application/pdf")
    raise HTTPException(404, f"no pdf found for paper={paper_key}")


# v3.9.2 (6 May, Alperen): master right-click → project snapshot PDF.
# Compiles a "what-we-know-so-far" document from:
#   1. Project prompt (user's original input)
#   2. Master plan synth output (problem decomposition)
#   3. Verified packets' synth/primary outputs (current findings)
#   4. Pending hot questions (what we're still working on)
# Builds with pdflatex via TinyTeX (already installed).
@app.get("/api/project/{project_key}/snapshot.pdf")
def api_project_snapshot_pdf(project_key: str):
    from pathlib import Path as _P
    import subprocess, re
    snap_dir = ROOT / "papers" / f"_snapshot-{project_key}"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_tex = snap_dir / "main.tex"
    snap_pdf = snap_dir / "main.pdf"

    # Gather data
    with db.conn() as c:
        proj = c.execute("SELECT key, name, prompt, status FROM projects WHERE key=?",
                         (project_key,)).fetchone()
        if not proj:
            raise HTTPException(404, f"project '{project_key}' not found")
        # Master-plan synth (most recent)
        master_synth = c.execute(
            "SELECT result_path FROM runs r "
            "JOIN packets p ON p.id = r.packet_id "
            "WHERE p.paper=? AND p.phase='master-plan' AND r.role='synth' "
            "AND r.status='success' ORDER BY r.id DESC LIMIT 1",
            (project_key,),
        ).fetchone()
        # Verified packets (synth outputs)
        verified = c.execute(
            "SELECT p.id, p.title, p.phase, "
            "(SELECT result_path FROM runs WHERE packet_id=p.id AND role='synth' AND status='success' ORDER BY id DESC LIMIT 1) AS synth_path, "
            "(SELECT result_path FROM runs WHERE packet_id=p.id AND role='primary' AND status='success' ORDER BY id DESC LIMIT 1) AS primary_path "
            "FROM packets p "
            "WHERE p.paper LIKE ? AND p.status='verified' "
            "ORDER BY p.created_at",
            (f"{project_key}%",),
        ).fetchall()
        # Pending packets (open questions)
        pending = c.execute(
            "SELECT id, title, phase FROM packets "
            "WHERE paper LIKE ? AND status IN ('pending','running','primary_done','verifying','conflict') "
            "ORDER BY created_at",
            (f"{project_key}%",),
        ).fetchall()

    def _read(rel_path):
        if not rel_path:
            return ""
        try:
            return (ROOT / rel_path).read_text(errors="ignore")
        except Exception:
            return ""

    def _esc(s):
        """Light LaTeX-escape for prose. Keep it minimal — we want readable not perfect."""
        if not s:
            return ""
        s = s.replace("\\", r"\textbackslash{}")
        s = s.replace("&", r"\&").replace("%", r"\%").replace("$", r"\$")
        s = s.replace("#", r"\#").replace("_", r"\_").replace("{", r"\{").replace("}", r"\}")
        s = s.replace("^", r"\^{}").replace("~", r"\~{}")
        return s

    # Math-zone-aware escape: protects $...$, $$...$$, \(...\), \[...\],
    # and \begin{equation|align|gather}...\end{...} from _esc, so LLM math
    # output renders correctly instead of being escaped to plain text.
    _MATH_RE = re.compile(
        r'(\$\$.+?\$\$|\$[^\$\n]+?\$|\\\(.+?\\\)|\\\[.+?\\\]'
        r'|\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}'
        r'.*?\\end\{(?:equation|align|gather|multline|eqnarray)\*?\})',
        re.DOTALL,
    )

    def _esc_prose(s):
        """Escape prose, but pass math zones through verbatim."""
        if not s:
            return ""
        out = []
        last = 0
        for m in _MATH_RE.finditer(s):
            out.append(_esc(s[last:m.start()]))
            out.append(m.group(0))
            last = m.end()
        out.append(_esc(s[last:]))
        return "".join(out)

    # LLMs sometimes emit bare LaTeX equations without $...$ delimiters.
    # Detect heavily-math-looking lines and auto-wrap as display math.
    _LATEX_CMD = re.compile(
        r'\\(?:frac|phi|sigma|Sigma|delta|Delta|hbar|partial|mathcal|mathbb'
        r'|int|sum|prod|sqrt|alpha|beta|gamma|epsilon|varepsilon|Lambda|lambda'
        r'|omega|Omega|psi|Psi|chi|nabla|cdot|approx|to|rightarrow|infty|pi'
        r'|tau|theta|rho|mu|nu|xi|zeta|eta|kappa|langle|rangle|left|right'
        r'|cdots|ldots|quad|qquad|times|otimes|oplus|wedge|equiv|propto)\b'
    )
    _SUB_OR_SUP = re.compile(r'[\^_]\{')

    _STRUCT_CMD = re.compile(
        r'^\\(?:section|subsection|subsubsection|begin|end|noindent|textit|textbf'
        r'|maketitle|hrule|vfill|smallskip|bigskip|medskip|item|chapter'
        r'|paragraph|usepackage|documentclass|title|author|date)\b'
    )

    def _looks_like_naked_math(line: str) -> bool:
        if not line.strip():
            return False
        if "$" in line or "\\(" in line or "\\[" in line:
            return False
        s = line.lstrip()
        # Skip markdown headers and bullets, and LaTeX structural commands
        # (sectioning, environments, etc.) — but DO process bare math commands
        # like \sigma, \frac that may start a line.
        if s.startswith("#"):
            return False
        if _STRUCT_CMD.match(s):
            return False
        if re.match(r'^\s*[-*]\s+', line):
            return False
        cmd_count = len(_LATEX_CMD.findall(line))
        sub_count = len(_SUB_OR_SUP.findall(line))
        return cmd_count >= 2 or sub_count >= 3 or (cmd_count >= 1 and sub_count >= 1)

    def _md_to_tex(md):
        """Crude markdown → LaTeX. Headers, lists, code blocks, math zones.
        Math ($...$, $$...$$, \\(...\\), \\[...\\], equation/align envs) is
        passed through unescaped so LLM-emitted formulas render properly.
        Heuristic: lines that look like naked equations (multiple LaTeX
        commands, no $ delimiter) get auto-wrapped as \\[...\\]."""
        if not md:
            return ""
        out_lines = []
        in_code = False
        for line in md.splitlines():
            if line.strip().startswith("```"):
                if not in_code:
                    out_lines.append(r"\begin{verbatim}")
                    in_code = True
                else:
                    out_lines.append(r"\end{verbatim}")
                    in_code = False
                continue
            if in_code:
                out_lines.append(line)
                continue
            # headers
            if line.startswith("### "):
                out_lines.append(r"\subsubsection*{" + _esc_prose(line[4:].strip()) + "}")
            elif line.startswith("## "):
                out_lines.append(r"\subsection*{" + _esc_prose(line[3:].strip()) + "}")
            elif line.startswith("# "):
                out_lines.append(r"\section*{" + _esc_prose(line[2:].strip()) + "}")
            elif re.match(r"^\s*[-*]\s+", line):
                out_lines.append(r"\noindent\textbullet\ " + _esc_prose(re.sub(r"^\s*[-*]\s+", "", line)) + r"\\")
            elif _looks_like_naked_math(line):
                out_lines.append(r"\[" + line.strip() + r"\]")
            else:
                out_lines.append(_esc_prose(line))
        if in_code:
            out_lines.append(r"\end{verbatim}")
        return "\n".join(out_lines)

    # Compose LaTeX
    parts = [
        r"\documentclass[11pt]{article}",
        r"\usepackage[utf8]{inputenc}",
        r"\usepackage[T1]{fontenc}",
        r"\usepackage{lmodern}",
        r"\usepackage{amsmath,amssymb,amsthm}",
        r"\usepackage[margin=2.2cm]{geometry}",
        r"\usepackage{hyperref}",
        r"\usepackage{enumitem}",
        r"\usepackage{xcolor}",
        r"\setlength{\parskip}{0.5em}\setlength{\parindent}{0pt}",
        r"\title{" + _esc(proj["name"]) + r" \\ \large project snapshot}",
        r"\author{papers-net (master::" + _esc(proj["key"]) + ")}",
        r"\date{\today}",
        r"\begin{document}",
        r"\maketitle",
        r"\begin{center}\small status: " + _esc(proj["status"]) + r" \quad project key: \texttt{" + _esc(proj["key"]) + r"}\end{center}",
        r"\hrule",
        r"\section*{1. Original problem prompt}",
        r"\begin{quote}",
        _esc(proj["prompt"][:3000]) if proj["prompt"] else r"\textit{(no prompt recorded)}",
        r"\end{quote}",
    ]

    # Master plan synth
    if master_synth and master_synth["result_path"]:
        ms = _read(master_synth["result_path"])
        parts.append(r"\section*{2. Master plan (cross-family synth)}")
        parts.append(_md_to_tex(ms[:8000]))

    # Verified findings
    parts.append(r"\section*{3. Verified findings (" + str(len(verified)) + r" packets)}")
    if not verified:
        parts.append(r"\textit{(no verified packets yet)}")
    for r in verified:
        parts.append(r"\subsection*{\texttt{" + _esc(r["phase"]) + r"}: " + _esc(r["title"][:140]) + "}")
        path = r["synth_path"] or r["primary_path"]
        body = _read(path)[:5000]
        if body:
            parts.append(_md_to_tex(body))
        else:
            parts.append(r"\textit{(no output text)}")

    # Pending hot questions
    parts.append(r"\section*{4. Open questions (still working on)}")
    if not pending:
        parts.append(r"\textit{(none)}")
    else:
        parts.append(r"\begin{itemize}[leftmargin=1.2em]")
        for r in pending[:20]:
            parts.append(r"\item \texttt{[" + _esc(r["phase"][:20]) + r"]} " + _esc(r["title"][:200]))
        parts.append(r"\end{itemize}")

    parts.append(r"\vfill\hrule\smallskip")
    parts.append(r"\begin{center}\tiny generated by papers-net master::" + _esc(proj["key"]) + r"\\snapshot at \today\end{center}")
    parts.append(r"\end{document}")

    snap_tex.write_text("\n".join(parts), encoding="utf-8")

    # Build PDF (use TinyTeX pdflatex). Try twice (cross-refs) but tolerate first-fail.
    try:
        for _ in range(2):
            subprocess.run(
                ["pdflatex", "-interaction=nonstopmode",
                 "-output-directory", str(snap_dir), str(snap_tex)],
                cwd=str(snap_dir), timeout=60, capture_output=True,
            )
    except Exception:
        pass  # fall through to existence check → static fallback below
    if snap_pdf.exists():
        return FileResponse(str(snap_pdf), media_type="application/pdf",
                            headers={"Cache-Control": "no-cache"})
    # Snapshot compile failed (large papers: TeX memory exhaustion / raw-unicode
    # math chars in auto-assembled tex). Fall back to the last COMMITTED static
    # paper PDF so the master view still shows something. Flagged via header so the
    # caller knows it's the committed version, NOT the live snapshot.
    for _cand in (ROOT / "papers" / project_key / "main.pdf",
                  _P.home() / f"{project_key}-paper" / "main.pdf",
                  _P.home() / f"{project_key.replace('-paper','')}-paper" / "main.pdf"):
        if _cand.exists():
            return FileResponse(str(_cand), media_type="application/pdf",
                                headers={"Cache-Control": "no-cache",
                                         "X-Snapshot-Fallback": "static-committed-pdf"})
    raise HTTPException(500, "snapshot compile failed and no committed PDF found")


@app.get("/api/paper/{paper_key}/tex")
def api_paper_tex(paper_key: str):
    """Serve raw main.tex of a paper (for in-browser viewing or download)."""
    from pathlib import Path as _P
    candidates = [
        ROOT / "papers" / paper_key / "main.tex",
        _P.home() / f"{paper_key}-paper" / "main.tex",
    ]
    for tex in candidates:
        if tex.exists():
            return FileResponse(str(tex), media_type="text/plain")
    raise HTTPException(404, f"no tex found for paper={paper_key}")


@app.get("/")
def root():
    # Inject build timestamp so static assets bypass browser cache when we
    # change them. The HTML itself is never cached.
    html = (STATIC / "index.html").read_text()
    v = str(int(time.time()))
    return HTMLResponse(
        html.replace("{{V}}", v),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.middleware("http")
async def no_cache_static(request, call_next):
    """Static assets have ?v={ts} cache-buster on the URL but some browsers
    (looking at you, chrome --app) ignore that. Force no-store too."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
