"""Tree-of-Thoughts planner for director spawn decisions.

Reference: Yao et al. "Tree of Thoughts: Deliberate Problem Solving with
Large Language Models" (arXiv:2305.10601, NeurIPS 2023). Game of 24 GPT-4
CoT 4% → ToT 74% (paper Tablo 2). Mechanism: generate multiple thought
candidates, evaluate, search.

Adaptation for papers-net director: instead of generating ONE spawn plan
per tick, the director generates N=3 alternative plans, an evaluator
scores each on (ship-impact, novelty, constitution-fitness, dependency
risk), and the highest-scored plan is committed.

This costs ~3x more LLM calls per director tick (acceptable: directors
tick every 60 min, claude_sub free under Max 20x).

Opt-in via env DIRECTOR_TOT=1. When OFF (default), the director's run_tick
behaves exactly as before — single plan, no scoring.

Pipeline:
  1. Generate N alternative plans, in parallel, by varying the planner
     prompt with a "lens" (e.g. "lens=ship-fastest", "lens=critic-attack-
     prioritised", "lens=citation-cleanup-first").
  2. Evaluate each plan on a 0-5 rubric (ship-impact, novelty, constitution
     fitness, dependency risk, mailbox-budget cost).
  3. Pick the plan with the highest sum.
  4. Persist the alternatives + scores to master_decisions for audit.
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from . import providers, brains, db


DEFAULT_N_PLANS = 3
DEFAULT_PLANNER = "claude_sub:fresh_opus"
DEFAULT_EVALUATOR = "openai:gpt-5.5"     # cross-family scoring


PLAN_LENSES = [
    ("ship-fastest",
     "Prioritise spawns that close the most-unblocking gap to arXiv "
     "submission. If a single fill-gap or verify-cite would unblock the "
     "next section, that comes first."),
    ("critic-attack-first",
     "Prioritise address-critic spawns that respond to open critic_attack "
     "notices. Defending the paper from an open attack outranks fresh "
     "exploration."),
    ("citation-cleanup",
     "Prioritise verify-cite and self-contained-audit spawns. Clean "
     "bibliography first, then content. A paper with hallucinated cites "
     "ships nothing."),
]

EVAL_SYSTEM = (
    "You are evaluating a candidate spawn plan for a multi-agent paper-"
    "writing system. The plan was produced under a specific 'lens' (e.g. "
    "ship-fastest, critic-attack-first, citation-cleanup). Score the plan "
    "on five 0-5 axes:\n\n"
    "  - ship_impact:   how much closer to arXiv-ready does this move "
    "                    the paper? 0 = no impact, 5 = unblocks shipping.\n"
    "  - novelty:        does this surface new gaps / new attack surface "
    "                    or just rehash known issues? 0 = pure rehash, "
    "                    5 = surfaces a load-bearing gap not yet on the "
    "                    table.\n"
    "  - constitution_fit: how well does the plan respect the paper's "
    "                    constitution (inviolable claims, citation rules, "
    "                    forbidden moves)? 0 = explicit violation, "
    "                    5 = airtight.\n"
    "  - dependency_risk: are spawned packets cleanly orderable, or do "
    "                    they create loops / unrunnable deps? 5 = clean, "
    "                    0 = unrunnable.\n"
    "  - mailbox_cost:    does this plan stay within the 2-emit-per-window "
    "                    cap? 5 = well under, 0 = will get throttled.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"scores": {"ship_impact": 0-5, "novelty": 0-5, '
    '"constitution_fit": 0-5, "dependency_risk": 0-5, '
    '"mailbox_cost": 0-5}, "total": 0-25, "note": "<≤2 sentences>"}\n\n'
    "Sycophancy guard: if the plan is generic ('verify random cite, "
    "address random critic'), score harshly on novelty and ship_impact. "
    "Inflated 5s with no evidence are auto-flagged."
)


@dataclass
class PlanCandidate:
    lens: str
    plan_json: dict
    raw_text: str = ""
    cost_usd: float = 0.0
    score_total: int = 0
    score_breakdown: dict = field(default_factory=dict)
    note: str = ""


@dataclass
class ToTResult:
    candidates: list[PlanCandidate] = field(default_factory=list)
    chosen_index: int = -1
    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0

    def chosen(self) -> PlanCandidate | None:
        if 0 <= self.chosen_index < len(self.candidates):
            return self.candidates[self.chosen_index]
        return None


def is_enabled() -> bool:
    return os.environ.get("DIRECTOR_TOT", "0") in ("1", "true", "yes", "on")


def _propose(prompt_system: str, prompt_user: str, lens: str,
             planner_model: str, log) -> PlanCandidate:
    """Generate one plan candidate under a given lens."""
    lens_name, lens_desc = next(((n, d) for n, d in PLAN_LENSES if n == lens),
                                (lens, ""))
    user = (
        f"{prompt_user}\n\n---\n\n"
        f"## planner lens: `{lens_name}`\n{lens_desc}\n\n"
        f"Apply this lens when deciding what to spawn / kill / ack. Stay "
        f"within the SYSTEM's hard rules (whitelist, governance, "
        f"intra-cluster dialog, etc.). Output the SAME JSON schema."
    )
    cand = PlanCandidate(lens=lens_name, plan_json={})
    try:
        r = providers.call(planner_model, prompt_system, user)
        cand.raw_text = r.get("text", "")
        cand.cost_usd = float(r.get("cost_usd", 0.0))
        parsed = brains.parse_json_block(cand.raw_text) or {}
        if isinstance(parsed, dict):
            cand.plan_json = parsed
        log(f"  [tot] lens={lens_name}: spawn={len(parsed.get('spawn') or [])}"
            f" kill={len(parsed.get('kill') or [])} (${cand.cost_usd:.4f})")
    except Exception as e:
        log(f"  [tot] lens={lens_name} planner failed: {e}")
    return cand


def _evaluate(cand: PlanCandidate, paper: str, evaluator_model: str,
              log) -> PlanCandidate:
    """Score one plan."""
    if not cand.plan_json or not isinstance(cand.plan_json, dict):
        return cand
    constitution = brains.read_constitution(paper)
    user = (
        f"## paper: {paper}\n"
        f"## planner lens: {cand.lens}\n\n"
        f"## constitution (paper-specific rules)\n"
        f"{constitution[:3000] if constitution else '(none)'}\n\n"
        f"## candidate spawn plan\n```json\n"
        f"{json.dumps(cand.plan_json, ensure_ascii=False, indent=2)[:4000]}\n```\n\n"
        f"Score the plan per the schema."
    )
    try:
        r = providers.call(evaluator_model, EVAL_SYSTEM, user)
        cand.cost_usd += float(r.get("cost_usd", 0.0))
        parsed = brains.parse_json_block(r.get("text", "")) or {}
        scores = parsed.get("scores") or {}
        # Coerce to ints
        clean = {}
        total = 0
        for k in ("ship_impact", "novelty", "constitution_fit",
                  "dependency_risk", "mailbox_cost"):
            v = scores.get(k, 0)
            try:
                v = max(0, min(5, int(v)))
            except Exception:
                v = 0
            clean[k] = v
            total += v
        cand.score_breakdown = clean
        cand.score_total = total
        cand.note = (parsed.get("note") or "").strip()[:300]
    except Exception as e:
        log(f"  [tot] eval failed for lens={cand.lens}: {e}")
    return cand


def deliberate(
    *,
    paper: str,
    prompt_system: str,
    prompt_user: str,
    n_plans: int = DEFAULT_N_PLANS,
    planner_model: str = DEFAULT_PLANNER,
    evaluator_model: str = DEFAULT_EVALUATOR,
    log,
    record: bool = True,
) -> ToTResult:
    """Generate N plans under different lenses, evaluate, return chosen.

    The chosen plan's `plan_json` should be substituted for the agent's
    naive single-plan output. All N candidates + scores persisted to
    master_decisions for audit.
    """
    started = time.time()
    res = ToTResult()
    lenses = [name for name, _ in PLAN_LENSES][:n_plans]

    # 1) propose in parallel
    log(f"[tot] proposing {n_plans} plans for paper={paper}")
    with ThreadPoolExecutor(max_workers=n_plans) as ex:
        futs = {ex.submit(_propose, prompt_system, prompt_user,
                          lens, planner_model, log): lens
                for lens in lenses}
        for f in as_completed(futs):
            res.candidates.append(f.result())

    # 2) evaluate in parallel
    log(f"[tot] evaluating {len(res.candidates)} plans via {evaluator_model}")
    with ThreadPoolExecutor(max_workers=len(res.candidates)) as ex:
        futs = {ex.submit(_evaluate, c, paper, evaluator_model, log): c
                for c in res.candidates}
        # Mutates in place; just consume
        for f in as_completed(futs):
            f.result()

    res.cost_usd_total = sum(c.cost_usd for c in res.candidates)

    # 3) pick the highest-scoring plan with a non-empty plan_json
    valid = [(i, c) for i, c in enumerate(res.candidates)
             if c.plan_json and isinstance(c.plan_json, dict)]
    if valid:
        valid.sort(key=lambda ic: -ic[1].score_total)
        res.chosen_index = valid[0][0]
    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('tot_deliberate', ?, ?, 1, ?)",
                    (paper,
                     json.dumps({
                         "chosen_lens": res.chosen().lens if res.chosen() else None,
                         "candidates": [
                             {"lens": c.lens, "score_total": c.score_total,
                              "score_breakdown": c.score_breakdown,
                              "note": c.note,
                              "spawn_count": len(c.plan_json.get("spawn") or []),
                              "kill_count": len(c.plan_json.get("kill") or [])}
                             for c in res.candidates
                         ],
                         "cost_usd_total": round(res.cost_usd_total, 4),
                         "elapsed_sec": round(res.elapsed_sec, 2),
                     })[:6000],
                     db.now()),
                )
        except Exception as e:
            log(f"  [tot] record failed: {e}")

    chosen = res.chosen()
    log(f"[tot] paper={paper} chosen lens={chosen.lens if chosen else 'NONE'} "
        f"score={chosen.score_total if chosen else 0}/25 "
        f"({res.elapsed_sec:.1f}s, ${res.cost_usd_total:.4f})")
    return res
