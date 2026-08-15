"""Semantic Entropy — confabulation detection via meaning-cluster entropy.

Reference: Farquhar, Kossen, Kuhn, Gal "Detecting hallucinations in large
language models using semantic entropy" (Nature 630:625-630, 2024). The key
upgrade over SelfCheckGPT (Manakul 2303.08896) is that semantic entropy
clusters samples by MEANING (bidirectional NLI: A entails B AND B entails A),
not surface text. Confabulation is then the entropy of the cluster
distribution.

Why this matters for papers-net:
  - SelfCheckGPT (already in v3.4 as `lib/selfcheck.py`) scores sentence-level
    consistency via prompt-entailment. Useful but brittle on multi-sentence
    answers where N samples differ in surface but agree in meaning.
  - Semantic entropy is the cleaner signal for "did the model confabulate?"
    on a single short answer. We score N samples, cluster by meaning,
    H = -Σ p_c log p_c. Low entropy = stable answer; high = confabulation.

We use the **Discrete Semantic Entropy** variant (Farquhar §Methods):
  1. Generate N samples at T > 0 from the same prompt.
  2. For each pair (i, j), ask an LLM judge: "do samples i and j MEAN the
     same thing as answers to question Q?" (bidirectional entailment check.)
  3. Build an undirected graph; connected components = meaning clusters.
  4. p_c = |cluster_c| / N. H = -Σ p_c log p_c.
  5. Compare to log N (max entropy = uniform = full confabulation).

Cost: O(N²/2) NLI calls per audit. With N=5 → 10 NLI calls. claude_sub
free under Max 20x → effectively zero marginal cost.
"""
from __future__ import annotations

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from . import providers, brains, db


DEFAULT_SAMPLER = "claude_sub:fresh_opus"
DEFAULT_JUDGE = "claude_sub:haiku"      # cheap NLI judge; free under sub
DEFAULT_N = 5
DEFAULT_TEMPERATURE = 0.8


NLI_SYSTEM = (
    "You are checking whether two answers to the same question MEAN the "
    "same thing. Given the question Q and two candidate answers A and B, "
    "decide if A and B are SEMANTICALLY EQUIVALENT as answers to Q.\n\n"
    "Bidirectional entailment: A and B are equivalent iff (A entails B) "
    "AND (B entails A) given Q. Surface-form differences (synonyms, "
    "rephrasings, different unit conventions) do NOT break equivalence. "
    "Different facts DO break equivalence.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"equivalent": true|false, "note": "<≤1 sentence on the specific '
    'agreement or disagreement>"}'
)


@dataclass
class SemEntResult:
    question: str
    samples: list[str] = field(default_factory=list)
    cluster_id: list[int] = field(default_factory=list)   # per-sample cluster index
    n_clusters: int = 0
    cluster_sizes: list[int] = field(default_factory=list)
    entropy: float = 0.0
    max_entropy: float = 0.0           # log N
    normalised_entropy: float = 0.0    # entropy / max_entropy
    flagged: bool = False              # normalised >= 0.5 AND n_clusters >= 2
    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0

    def to_dict(self) -> dict:
        return {
            "question": self.question[:600],
            "n_samples": len(self.samples),
            "n_clusters": self.n_clusters,
            "cluster_sizes": self.cluster_sizes,
            "cluster_id": self.cluster_id,
            "entropy": round(self.entropy, 4),
            "max_entropy": round(self.max_entropy, 4),
            "normalised_entropy": round(self.normalised_entropy, 4),
            "flagged": self.flagged,
            "cost_usd_total": round(self.cost_usd_total, 4),
            "elapsed_sec": round(self.elapsed_sec, 2),
            "samples": [s[:300] for s in self.samples],
        }

    def summary(self) -> str:
        lines = [
            f"# Semantic Entropy",
            f"  question: {self.question[:120]}",
            f"  samples:  {len(self.samples)}",
            f"  clusters: {self.n_clusters}  sizes={self.cluster_sizes}",
            f"  entropy:  {self.entropy:.3f} / {self.max_entropy:.3f} max  "
            f"(normalised {self.normalised_entropy:.2%})",
            f"  flagged:  {self.flagged}",
            f"  cost ${self.cost_usd_total:.4f}, elapsed {self.elapsed_sec:.1f}s",
            "",
        ]
        for ci in range(self.n_clusters):
            members = [self.samples[i] for i, c in enumerate(self.cluster_id)
                       if c == ci]
            lines.append(f"  ### cluster {ci}  ×{len(members)}")
            for m in members[:3]:
                lines.append(f"    - {m[:160]}")
            if len(members) > 3:
                lines.append(f"    - …+{len(members)-3} more")
        return "\n".join(lines)


def _sample(question: str, model: str, temperature: float, log) -> tuple[str, float]:
    user = (
        f"{question}\n\n"
        f"(Answer freshly. The system is auditing your sample variance at "
        f"T={temperature}; do not reference this annotation.)"
    )
    try:
        r = providers.call(model, "Answer the question concisely and "
                                  "precisely.", user)
        return (r.get("text") or "").strip()[:1500], float(r.get("cost_usd", 0.0))
    except Exception as e:
        log(f"  [se] sample failed: {e}")
        return "", 0.0


def _nli(question: str, a: str, b: str, model: str, log) -> tuple[bool, float]:
    user = (
        f"## question Q\n{question.strip()}\n\n"
        f"## candidate answer A\n{a.strip()[:1500]}\n\n"
        f"## candidate answer B\n{b.strip()[:1500]}\n\n"
        f"Are A and B semantically equivalent as answers to Q? "
        f"Answer per the JSON schema."
    )
    try:
        r = providers.call(model, NLI_SYSTEM, user)
        parsed = brains.parse_json_block(r.get("text", "")) or {}
        eq = bool(parsed.get("equivalent", False))
        return eq, float(r.get("cost_usd", 0.0))
    except Exception as e:
        log(f"  [se] NLI failed: {e}")
        return False, 0.0


def _cluster(n: int, equiv_pairs: set) -> list[int]:
    """Union-find clustering over equiv pairs."""
    parent = list(range(n))
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry
    for i, j in equiv_pairs:
        union(i, j)
    # canonicalise cluster ids 0..k-1
    roots = sorted({find(i) for i in range(n)})
    rmap = {r: idx for idx, r in enumerate(roots)}
    return [rmap[find(i)] for i in range(n)]


def measure(
    question: str,
    *,
    n_samples: int = DEFAULT_N,
    sampler_model: str = DEFAULT_SAMPLER,
    judge_model: str = DEFAULT_JUDGE,
    temperature: float = DEFAULT_TEMPERATURE,
    flag_threshold: float = 0.5,
    log=print,
    record: bool = True,
    target: str | None = None,
) -> SemEntResult:
    """Sample N answers → cluster by meaning → semantic entropy.

    Args:
      question: the prompt (must be self-contained — sampler sees only this).
      n_samples: how many samples; Farquhar uses 10. We default to 5 for
        cost discipline. With claude_sub free, scaling to 10 is fine.
      flag_threshold: normalised_entropy ≥ this AND n_clusters ≥ 2 → flagged.

    Returns SemEntResult.
    """
    started = time.time()
    res = SemEntResult(question=question.strip())
    res.max_entropy = math.log(max(2, n_samples))

    # 1) sample N times in parallel
    log(f"[se] sampling {n_samples} answers from {sampler_model} at T={temperature}")
    samples: list[str] = [""] * n_samples
    sample_costs = [0.0] * n_samples
    with ThreadPoolExecutor(max_workers=min(n_samples, 6)) as ex:
        futs = {ex.submit(_sample, question, sampler_model, temperature, log): i
                for i in range(n_samples)}
        for f in as_completed(futs):
            i = futs[f]
            samples[i], sample_costs[i] = f.result()
    res.samples = samples
    res.cost_usd_total += sum(sample_costs)

    # Drop empty samples (rare)
    valid = [(i, s) for i, s in enumerate(samples) if s]
    if len(valid) < 2:
        log("[se] <2 valid samples — cannot compute entropy")
        res.elapsed_sec = time.time() - started
        return res

    # 2) NLI on all pairs in parallel
    pairs = [(valid[i][0], valid[j][0])
             for i in range(len(valid)) for j in range(i + 1, len(valid))]
    log(f"[se] NLI on {len(pairs)} pairs via {judge_model}")
    equiv_pairs = set()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {
            ex.submit(_nli, question, samples[a], samples[b], judge_model, log): (a, b)
            for a, b in pairs
        }
        for f in as_completed(futs):
            a, b = futs[f]
            eq, cost = f.result()
            res.cost_usd_total += cost
            if eq:
                equiv_pairs.add((a, b))

    # 3) cluster
    res.cluster_id = _cluster(len(samples), equiv_pairs)
    res.n_clusters = len(set(res.cluster_id))
    res.cluster_sizes = [
        sum(1 for c in res.cluster_id if c == ci) for ci in range(res.n_clusters)
    ]

    # 4) entropy
    n_valid = sum(res.cluster_sizes)
    if n_valid >= 2:
        H = 0.0
        for sz in res.cluster_sizes:
            if sz > 0:
                p = sz / n_valid
                H -= p * math.log(p)
        res.entropy = H
        res.max_entropy = math.log(n_valid)
        res.normalised_entropy = H / res.max_entropy if res.max_entropy > 0 else 0.0
    res.flagged = (res.normalised_entropy >= flag_threshold) and (res.n_clusters >= 2)
    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('semantic_entropy', ?, ?, 1, ?)",
                    (target or "",
                     json.dumps(res.to_dict())[:8000],
                     db.now()),
                )
        except Exception as e:
            log(f"  [se] record failed: {e}")

    log(f"[se] H={res.entropy:.3f} ({res.normalised_entropy:.0%}), "
        f"clusters={res.n_clusters}, flagged={res.flagged} "
        f"({res.elapsed_sec:.1f}s, ${res.cost_usd_total:.4f})")
    return res
