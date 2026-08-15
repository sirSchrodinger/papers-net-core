"""Mixture-of-Agents (MoA) — layered cross-family generation for high-stakes text.

Reference: Wang et al. "Mixture-of-Agents Enhances Large Language Model
Capabilities" (arXiv:2406.04692). N-layer × M-agent: each agent in layer
ℓ+1 sees all agents' outputs from layer ℓ as auxiliary context. Reported:
AlpacaEval 2.0 GPT-4o 57.5% → MoA OSS-only 65.1% / full 65.8% (Tablo 2).

Where this fits in papers-net:
  - High-stakes paragraphs whose phrasing carries the paper's reputation:
    abstract, introduction, conclusion, theorem statements.
  - We do NOT auto-fire MoA on every packet; the worker pipeline produces
    a single primary + cross-family verifies, and that's already strong
    for derivation packets. MoA is for the prose that gets read first.

Pipeline:
  Layer 1 (proposers): 3 agents (claude_sub:fresh_opus, openai:gpt-5.5,
                       gemini:gemini-2.5-pro) independently produce a
                       candidate paragraph in parallel. Same prompt.
  Layer 2 (refiners):  Same 3 agents. Each refiner sees ALL three Layer 1
                       proposals as auxiliary context, plus the original
                       prompt, and produces a refined candidate. Parallel.
  Aggregator:          One designated agent (default claude_sub:fresh_opus)
                       reads the 3 Layer 2 outputs and emits the final
                       synthesised version. Includes the v3.3 confidence
                       block.

We use 2 layers + 1 aggregator (Wang's smallest "MoA-Lite" config that
already beats single GPT-4o).
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from . import providers, db


DEFAULT_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)
DEFAULT_AGGREGATOR = "claude_sub:fresh_opus"


PROPOSER_SYSTEM = (
    "You are one of three independent proposers writing a high-stakes "
    "paragraph for a physics/mathematics paper. Produce ONE candidate "
    "paragraph that is concise, technically precise, and free of "
    "sycophancy. End your response with a `## confidence` block per the "
    "v3.3 worker discipline (level + falsifiable reason)."
)

REFINER_SYSTEM = (
    "You are refining a paragraph for a high-stakes section. You have "
    "your own prior draft AND the drafts of two peers (different LLM "
    "families). Read all three. Produce ONE refined paragraph that "
    "consolidates the strongest technical points and removes the weakest. "
    "Disagree with your peers when their drafts contain factual or "
    "rigour errors — DO NOT average sycophantically. End with a "
    "`## confidence` block."
)

AGGREGATOR_SYSTEM = (
    "You are the final aggregator for a Mixture-of-Agents pipeline. "
    "Three refined drafts are below — synthesise the SINGLE best version. "
    "Resolve disagreements by picking the technically correct claim, NOT "
    "by averaging. If the three drafts genuinely disagree on a fact, "
    "the final draft must hedge that fact explicitly (e.g. 'the "
    "leading-order coefficient is 1/8 [refs], though 1/16 has been "
    "claimed in [...]') rather than silently picking one side. End with "
    "a `## confidence` block per the v3.3 worker discipline."
)


@dataclass
class MoAOutput:
    agent: str
    text: str
    cost_usd: float = 0.0
    duration_sec: float = 0.0
    error: str | None = None


@dataclass
class MoAResult:
    prompt: str
    layer1: list[MoAOutput] = field(default_factory=list)
    layer2: list[MoAOutput] = field(default_factory=list)
    final: MoAOutput | None = None
    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "prompt": self.prompt[:1000],
            "layer1": [vars(o) for o in self.layer1],
            "layer2": [vars(o) for o in self.layer2],
            "final": vars(self.final) if self.final else None,
            "cost_usd_total": round(self.cost_usd_total, 4),
            "elapsed_sec": round(self.elapsed_sec, 2),
        }


def _propose(prompt: str, agent: str, log) -> MoAOutput:
    t0 = time.time()
    try:
        r = providers.call(agent, PROPOSER_SYSTEM, prompt)
        return MoAOutput(
            agent=agent,
            text=(r.get("text") or "").strip(),
            cost_usd=float(r.get("cost_usd", 0.0)),
            duration_sec=float(r.get("duration_sec", time.time() - t0)),
        )
    except Exception as e:
        log(f"  [moa:L1:{agent}] FAILED: {e}")
        return MoAOutput(agent=agent, text="", error=str(e)[:200],
                         duration_sec=time.time() - t0)


def _refine(prompt: str, peer_drafts: list[MoAOutput],
            agent: str, log) -> MoAOutput:
    bullet = []
    for p in peer_drafts:
        if p.error or not p.text:
            continue
        bullet.append(f"### proposal from `{p.agent}`\n{p.text.strip()[:3000]}")
    user = (
        f"## original prompt\n{prompt}\n\n"
        f"## three independent proposals (your own + two peers')\n\n"
        + "\n\n".join(bullet) + "\n\n"
        f"## task\nProduce your refined version per the schema."
    )
    t0 = time.time()
    try:
        r = providers.call(agent, REFINER_SYSTEM, user)
        return MoAOutput(
            agent=agent,
            text=(r.get("text") or "").strip(),
            cost_usd=float(r.get("cost_usd", 0.0)),
            duration_sec=float(r.get("duration_sec", time.time() - t0)),
        )
    except Exception as e:
        log(f"  [moa:L2:{agent}] FAILED: {e}")
        return MoAOutput(agent=agent, text="", error=str(e)[:200],
                         duration_sec=time.time() - t0)


def _aggregate(prompt: str, layer2: list[MoAOutput],
               agent: str, log) -> MoAOutput:
    bullet = []
    for p in layer2:
        if p.error or not p.text:
            continue
        bullet.append(f"### refined draft from `{p.agent}`\n{p.text.strip()[:3000]}")
    user = (
        f"## original prompt\n{prompt}\n\n"
        f"## three refined drafts\n\n" + "\n\n".join(bullet) + "\n\n"
        f"## task\nWrite the FINAL synthesised paragraph per the schema."
    )
    t0 = time.time()
    try:
        r = providers.call(agent, AGGREGATOR_SYSTEM, user)
        return MoAOutput(
            agent=agent,
            text=(r.get("text") or "").strip(),
            cost_usd=float(r.get("cost_usd", 0.0)),
            duration_sec=float(r.get("duration_sec", time.time() - t0)),
        )
    except Exception as e:
        log(f"  [moa:final:{agent}] FAILED: {e}")
        return MoAOutput(agent=agent, text="", error=str(e)[:200],
                         duration_sec=time.time() - t0)


def run(
    prompt: str,
    *,
    panel: tuple[str, ...] = DEFAULT_PANEL,
    aggregator: str = DEFAULT_AGGREGATOR,
    log=print,
    record: bool = True,
    target: str | None = None,
) -> MoAResult:
    """Two-layer MoA + aggregator. Returns MoAResult with per-layer drafts +
    the final synthesised paragraph in `result.final.text`."""
    started = time.time()
    res = MoAResult(prompt=prompt.strip()[:4000])

    # Layer 1: parallel proposers
    log(f"[moa] layer 1 — {len(panel)} proposers in parallel")
    with ThreadPoolExecutor(max_workers=len(panel)) as ex:
        futs = {ex.submit(_propose, prompt, a, log): a for a in panel}
        for f in as_completed(futs):
            res.layer1.append(f.result())
    res.cost_usd_total += sum(o.cost_usd for o in res.layer1)

    # Layer 2: parallel refiners (each sees all of layer 1)
    log(f"[moa] layer 2 — {len(panel)} refiners in parallel")
    with ThreadPoolExecutor(max_workers=len(panel)) as ex:
        futs = {ex.submit(_refine, prompt, res.layer1, a, log): a for a in panel}
        for f in as_completed(futs):
            res.layer2.append(f.result())
    res.cost_usd_total += sum(o.cost_usd for o in res.layer2)

    # Aggregator
    log(f"[moa] aggregating with {aggregator}")
    res.final = _aggregate(prompt, res.layer2, aggregator, log)
    res.cost_usd_total += res.final.cost_usd
    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, "
                    "applied, ts) VALUES ('moa_synthesis', ?, ?, 1, ?)",
                    (target or "",
                     json.dumps(res.to_dict())[:8000],
                     db.now()),
                )
        except Exception as e:
            log(f"  [moa] record failed: {e}")

    log(f"[moa] done in {res.elapsed_sec:.1f}s, ${res.cost_usd_total:.4f}")
    return res
