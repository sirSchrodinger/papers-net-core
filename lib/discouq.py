"""DiscoUQ — Disagreement-as-uncertainty signal for paper drafts.

Reference: arXiv:2603.20975 (Disagreement Geometry as Calibration Signal).
Treats inter-agent disagreement *geometry* (embedding distance + evidence
overlap + argument strength) as the calibration signal, not majority-vote
noise. Multi-agent disagreement contains structural information about
which claims are uncertain.

In papers-net (Faz 2 Tier A, 5 May 2026):
  - Aim: detect "gem-padding" failure mode where the system's verdicts
    converge prematurely (all reviewers pass a weak claim because the
    text is plausible-sounding). DiscoUQ flags claims where the panel
    disagrees with NON-RANDOM structure — telling us the claim is
    genuinely uncertain even when majority is "yes".
  - Pragmatic MVP: cross-family panel produces independent verdicts +
    evidence sentences for one claim. Compute:
      a) embedding cosine between evidence sentences (semantic agreement)
      b) verdict entropy (label disagreement)
      c) confidence variance (low if all "high", high if mix)
    Composite uncertainty score 0-1.
  - Output: DiscoUQResult with composite score + per-axis breakdown.
    Persisted in master_decisions(decision_type='discouq').

Cost: ~$0.05/claim (3-LLM panel + 1 embedding pass). Default OFF, opt-in
via env DISCOUQ_AUTO=1 (high-stakes packets only) or via CLI bin/discouq.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Optional

from . import providers, db, brains
from . import jury as _jury


DEFAULT_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)


@dataclass
class DiscoUQResult:
    claim: str
    panel: list[str] = field(default_factory=list)
    verdicts: list[str] = field(default_factory=list)
    confidences: list[str] = field(default_factory=list)
    evidence_texts: list[str] = field(default_factory=list)

    # axis 1: verdict entropy (Shannon, 0=unanimous, 1=maximum split)
    verdict_entropy: float = 0.0
    # axis 2: average pairwise embedding similarity of evidence (0=disjoint, 1=identical)
    evidence_cohesion: float = 0.0
    # axis 3: confidence variance (LOW=0, HIGH=1; std-dev of mapped values)
    confidence_variance: float = 0.0
    # composite uncertainty score 0..1 (1 = highly uncertain — flag)
    uncertainty_score: float = 0.0
    # decision: high uncertainty AND non-trivial verdict tally → "flag"
    flag: bool = False
    rationale: str = ""

    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0


def _shannon_entropy(labels: list[str]) -> float:
    if not labels:
        return 0.0
    from collections import Counter
    cnt = Counter(labels)
    total = sum(cnt.values())
    H = 0.0
    for n in cnt.values():
        if n > 0:
            p = n / total
            H -= p * math.log2(p)
    # normalize to [0, 1] by dividing by log2(|alphabet|), max=log2(panel_size)
    max_H = math.log2(len(cnt)) if len(cnt) > 1 else 1.0
    return H / max_H if max_H > 0 else 0.0


def _conf_to_num(c: str) -> float:
    return {"low": 0.2, "medium": 0.6, "high": 1.0}.get((c or "").lower(), 0.5)


def _conf_variance(confs: list[str]) -> float:
    if len(confs) < 2:
        return 0.0
    nums = [_conf_to_num(c) for c in confs]
    mean = sum(nums) / len(nums)
    var = sum((x - mean) ** 2 for x in nums) / len(nums)
    # cap at 0.16 (max variance for {0.2, 0.6, 1.0} mix); normalize
    return min(1.0, var / 0.16)


def _evidence_cohesion(evidences: list[str]) -> float:
    """Average pairwise cosine similarity over sentence-transformer embeddings.
    Falls back to 0.5 (neutral) if embeddings unavailable."""
    try:
        from . import embeddings as _emb
    except Exception:
        return 0.5
    valid = [e for e in evidences if e and len(e.strip()) >= 10]
    if len(valid) < 2:
        return 0.5
    try:
        vecs = [_emb.embed(e) for e in valid]
    except Exception:
        return 0.5
    vecs = [v for v in vecs if v]
    if len(vecs) < 2:
        return 0.5
    sims = []
    for i in range(len(vecs)):
        for j in range(i + 1, len(vecs)):
            try:
                sims.append(_emb.cosine(vecs[i], vecs[j]))
            except Exception:
                pass
    if not sims:
        return 0.5
    return sum(sims) / len(sims)


def assess_claim(
    claim: str,
    *,
    panel: tuple[str, ...] = DEFAULT_PANEL,
    paper: str = "",
    log=print,
    record: bool = True,
) -> DiscoUQResult:
    """Assess one claim's uncertainty by running the panel + computing the
    3-axis disagreement geometry. Returns DiscoUQResult with composite score.

    Combines with PoLL: PoLL gives the verdict, DiscoUQ gives the *confidence
    in the verdict*. A unanimous YES with low evidence cohesion is a yellow
    flag (panel agreed but for different reasons → fragile)."""
    started = time.time()
    res = DiscoUQResult(claim=claim, panel=list(panel))

    jr = _jury.vote(
        f"## claim\n{claim}\n\n## task\nAssess this claim. Answer YES, "
        f"PARTIAL, or NO with a one-sentence evidence statement.",
        allowed=_jury.TERNARY,
        panel=panel,
        decision_type="discouq_panel",
        target=f"{paper}:{claim[:60]}",
        log=lambda m: log(f"  [discouq:jury] {m}"),
    )
    res.cost_usd_total += jr.cost_usd_total

    for op in jr.opinions:
        res.verdicts.append((op.verdict or "").upper())
        res.confidences.append(op.confidence)
        res.evidence_texts.append(op.justification or "")

    # 3 axes
    res.verdict_entropy = _shannon_entropy(res.verdicts)
    res.evidence_cohesion = _evidence_cohesion(res.evidence_texts)
    res.confidence_variance = _conf_variance(res.confidences)

    # Composite: high uncertainty when verdicts split OR evidences disjoint
    # OR confidences vary. Weight: verdict_entropy dominates (0.55), evidence
    # disagreement secondary (0.30), confidence spread tertiary (0.15).
    # evidence_cohesion is HIGH = agreement → flip to (1 - cohesion).
    res.uncertainty_score = (
        0.55 * res.verdict_entropy
        + 0.30 * (1 - res.evidence_cohesion)
        + 0.15 * res.confidence_variance
    )

    # Flag rule: uncertainty ≥ 0.40 OR (unanimous YES + cohesion < 0.55).
    # The second case is the gem-padding pattern: verdict converges but
    # reviewers reasoned from disjoint evidence — fragile consensus.
    unanimous_yes = (
        all(v == "YES" for v in res.verdicts) if res.verdicts else False
    )
    fragile_consensus = unanimous_yes and res.evidence_cohesion < 0.55
    res.flag = (res.uncertainty_score >= 0.40) or fragile_consensus
    if fragile_consensus:
        res.rationale = (
            "Unanimous YES but evidence disjoint (cohesion="
            f"{res.evidence_cohesion:.2f}). Reviewers agreed for different "
            "reasons — possible gem-padding."
        )
    elif res.uncertainty_score >= 0.40:
        bits = []
        if res.verdict_entropy > 0.5:
            bits.append(f"verdicts split (H={res.verdict_entropy:.2f})")
        if res.evidence_cohesion < 0.5:
            bits.append(f"evidence disjoint ({res.evidence_cohesion:.2f})")
        if res.confidence_variance > 0.3:
            bits.append(f"confidence spread ({res.confidence_variance:.2f})")
        res.rationale = "Disagreement signal: " + "; ".join(bits) + "."
    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('discouq', ?, ?, 1, ?)",
                    (f"{paper}:{claim[:60]}",
                     json.dumps({
                         "claim": claim[:240],
                         "verdicts": res.verdicts,
                         "verdict_entropy": round(res.verdict_entropy, 3),
                         "evidence_cohesion": round(res.evidence_cohesion, 3),
                         "confidence_variance": round(res.confidence_variance, 3),
                         "uncertainty_score": round(res.uncertainty_score, 3),
                         "flag": res.flag,
                         "rationale": res.rationale,
                         "cost_usd": round(res.cost_usd_total, 4),
                         "elapsed_sec": round(res.elapsed_sec, 1),
                     }),
                     db.now()),
                )
        except Exception as e:
            log(f"[discouq] record failed: {e}")

    log(f"[discouq] u={res.uncertainty_score:.2f} (H_v={res.verdict_entropy:.2f} "
        f"coh_e={res.evidence_cohesion:.2f} σ_c={res.confidence_variance:.2f}) "
        f"flag={res.flag} {res.rationale[:80]}")
    return res
