"""Chain-of-Verification (CoVe) — fresh-thread independent verification.

Reference: Dhuliawala et al. "Chain-of-Verification Reduces Hallucination in
Large Language Models" (arXiv:2309.11495, ACL 2024 Findings).

The hallucination snowballing failure mode (Zhang, Press, Merrill, Liu, Smith
arXiv:2305.13534) shows ChatGPT/GPT-4 recognise %67/%87 of their OWN
hallucinations when asked in a separate session — the model "knows" it was
wrong but stays consistent with prior cues in the same context. CoVe weaponises
this: after a draft is generated, plan N verification questions, ask each in
its OWN fresh context (no chain history), then compare answers to the draft.

Pipeline (Dhuliawala §3, "Factor + Revise" variant — best in their paper):
  1. Baseline draft (already exists in papers-net as worker primary output).
  2. Plan verifications: extract 5 atomic verification questions whose answers
     should follow directly from the draft if it is correct.
  3. Execute verifications: each question runs as an INDEPENDENT call. No prior
     draft context, no other verification context. This is the part that defeats
     snowballing.
  4. Cross-check: compare each verification answer to what the draft implies.
     Flag mismatches.
  5. Final revised output (optional): generate a corrected draft that retracts
     or qualifies the mismatched claims.

Reported gains (Dhuliawala Tablo 3): Wikidata list questions hallucination
~%50 reduction; MultiSpanQA + longform also drop.

Where this slots into papers-net:
  - On-demand CLI: `bin/cove-check <finding-or-text>` — run before publishing.
  - Critic can invoke programmatically before issuing a high-priority attack:
    if CoVe says the draft passes 5/5 questions, the attack is downgraded.
  - Director can request a `cove-verify` packet body marker that worker
    routes through this module (future hook; not auto-firing).
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from . import providers, brains, db


DEFAULT_VERIFIER_PANEL = (
    "claude_sub:fresh_opus",
    "openai:gpt-5.5",
    "gemini:gemini-2.5-pro",
)
DEFAULT_PLANNER = "claude_sub:fresh_opus"
DEFAULT_REVISER = "claude_sub:fresh_opus"

PLANNER_SYSTEM = (
    "You are an editorial verifier planning a Chain-of-Verification audit "
    "(Dhuliawala 2309.11495) of a draft passage. Your job: read the draft "
    "and produce 5 ATOMIC, FACTOID-LEVEL verification questions whose "
    "answers each follow directly from the draft IF the draft is correct.\n\n"
    "Each question must be:\n"
    "  - Atomic: one fact per question. Not 'is X true and does Y hold?'.\n"
    "  - Self-contained: answerable without seeing the draft. The question "
    "    text must include enough context for a fresh verifier with no "
    "    prior session.\n"
    "  - Falsifiable: a wrong answer would prove the draft has an error.\n"
    "  - Diverse: cover different load-bearing claims (citations, "
    "    coefficients, derivation steps, definitions). Don't repeat the "
    "    same axis twice.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"questions": [{"id": "q1", "question": "...", "expected": "..."}, ...], '
    '"rationale": "<one sentence on what would expose the draft\'s biggest risk>"}\n\n'
    "The `expected` field is what the DRAFT implies as the answer. The "
    "verifier will ignore your expected and answer fresh — we only use it "
    "to mechanically compare. ≤5 questions; pick the 5 most load-bearing."
)

VERIFIER_SYSTEM = (
    "You are an INDEPENDENT verifier answering ONE atomic question. You "
    "have NO context from any prior session, draft, or chain. Reason from "
    "first principles + your training knowledge ONLY.\n\n"
    "If you do not know with high confidence, say so plainly and explain "
    "what evidence would let you answer. Do NOT speculate to fill the gap. "
    "Output a SINGLE ```json fence:\n"
    '  {"answer": "<your independent answer>", "confidence": "low|medium|high", '
    '"justification": "<≤2 sentences citing your reasoning or the source>"}\n\n'
    "Sycophancy is a capital offense. If the question hints at a desired "
    "answer (e.g. 'is it true that ...'), evaluate the hint critically — "
    "the asker may be wrong."
)

CROSSCHECK_SYSTEM = (
    "You are auditing whether each independent verifier answer agrees with "
    "what the original draft implied. For each (question, draft_expected, "
    "verifier_answer) triple, decide AGREE / DISAGREE / UNCLEAR.\n\n"
    "Bias toward DISAGREE when there is any factual mismatch — the entire "
    "point of CoVe is to surface hidden hallucination, not to paper over "
    "subtle differences.\n\n"
    "Output a SINGLE ```json fence:\n"
    '  {"verdicts": [{"id": "q1", "verdict": "AGREE|DISAGREE|UNCLEAR", '
    '"note": "<≤1 sentence on the specific mismatch or confirmation>"}, ...]}'
)

REVISER_SYSTEM = (
    "You are revising a draft so that every claim contradicted by an "
    "independent verifier is either (a) retracted, (b) hedged with explicit "
    "uncertainty, or (c) rewritten to match the verifier's answer when the "
    "verifier is clearly correct. Keep claims the verifiers AGREE'd with "
    "verbatim — do not over-edit. Output the revised draft as plain text "
    "(no fence). Mark every change with a leading >>> at the start of the "
    "modified line so the diff is visible."
)


@dataclass
class VerifQuestion:
    id: str
    question: str
    expected: str = ""


@dataclass
class VerifAnswer:
    qid: str
    answer: str
    confidence: str
    justification: str
    verifier: str
    cost_usd: float = 0.0
    duration_sec: float = 0.0
    error: str | None = None


@dataclass
class CoVeResult:
    draft: str
    questions: list[VerifQuestion] = field(default_factory=list)
    answers: list[VerifAnswer] = field(default_factory=list)
    verdicts: list[dict] = field(default_factory=list)   # [{id, verdict, note}]
    revised_draft: str | None = None
    n_disagree: int = 0
    n_unclear: int = 0
    cost_usd_total: float = 0.0
    elapsed_sec: float = 0.0

    def summary(self) -> str:
        out = [
            f"# CoVe report",
            f"  questions: {len(self.questions)}",
            f"  disagreements: {self.n_disagree}",
            f"  unclear: {self.n_unclear}",
            f"  cost: ${self.cost_usd_total:.4f}",
            f"  elapsed: {self.elapsed_sec:.1f}s",
            "",
        ]
        for q, a, v in zip(self.questions, self.answers,
                           [v for v in self.verdicts]):
            mark = {"AGREE": "✓", "DISAGREE": "✗", "UNCLEAR": "?"}.get(
                v.get("verdict", "UNCLEAR"), "?")
            out.append(f"  {mark} [{q.id}] {q.question[:90]}")
            out.append(f"      expected: {q.expected[:90]}")
            out.append(f"      verifier ({a.verifier}, {a.confidence}): {a.answer[:90]}")
            out.append(f"      verdict: {v.get('verdict','?')} — {v.get('note','')[:90]}")
        return "\n".join(out)

    def to_dict(self) -> dict:
        return {
            "draft": self.draft[:2000],
            "questions": [vars(q) for q in self.questions],
            "answers": [vars(a) for a in self.answers],
            "verdicts": self.verdicts,
            "revised_draft": self.revised_draft,
            "n_disagree": self.n_disagree,
            "n_unclear": self.n_unclear,
            "cost_usd_total": round(self.cost_usd_total, 4),
            "elapsed_sec": round(self.elapsed_sec, 2),
        }


def _plan(draft: str, *, model: str, log) -> tuple[list[VerifQuestion], float]:
    user = (
        f"## draft to audit\n\n```\n{draft.strip()[:8000]}\n```\n\n"
        f"## task\n"
        f"Produce 5 atomic verification questions per the JSON schema."
    )
    result = providers.call(model, PLANNER_SYSTEM, user)
    parsed = brains.parse_json_block(result.get("text", "")) or {}
    raw_qs = parsed.get("questions") or []
    qs: list[VerifQuestion] = []
    for i, q in enumerate(raw_qs[:5]):
        qid = (q.get("id") or f"q{i+1}").strip()
        question = (q.get("question") or "").strip()
        expected = (q.get("expected") or "").strip()
        if question:
            qs.append(VerifQuestion(id=qid, question=question, expected=expected))
    log(f"[cove] planner produced {len(qs)} questions (${result.get('cost_usd',0):.4f})")
    return qs, float(result.get("cost_usd", 0.0))


def _verify_one(question: VerifQuestion, *, verifier: str, log) -> VerifAnswer:
    """ONE call, ZERO prior context. This is the snowballing-defeating part:
    each verifier runs in its own providers.call which spawns a fresh
    subprocess (claude_sub) or fresh API request (litellm). No system memory
    bleeds across questions."""
    user = (
        f"## one independent question\n\n"
        f"{question.question}\n\n"
        f"Answer per the JSON schema. Do not assume anything not stated above."
    )
    t0 = time.time()
    try:
        result = providers.call(verifier, VERIFIER_SYSTEM, user)
        parsed = brains.parse_json_block(result.get("text", "")) or {}
        ans = VerifAnswer(
            qid=question.id,
            answer=(parsed.get("answer") or "").strip()[:600],
            confidence=(parsed.get("confidence") or "medium").lower(),
            justification=(parsed.get("justification") or "").strip()[:400],
            verifier=verifier,
            cost_usd=float(result.get("cost_usd", 0.0)),
            duration_sec=float(result.get("duration_sec", time.time() - t0)),
        )
        if not ans.answer:
            ans.error = "empty answer"
        log(f"  [cove:{verifier}] {question.id}: {ans.answer[:80]}")
        return ans
    except Exception as e:
        log(f"  [cove:{verifier}] {question.id} FAILED: {e}")
        return VerifAnswer(qid=question.id, answer="", confidence="low",
                           justification="", verifier=verifier,
                           cost_usd=0.0, duration_sec=time.time() - t0,
                           error=str(e)[:200])


def _crosscheck(questions, answers, *, model: str, log) -> tuple[list[dict], float]:
    triples = []
    for q, a in zip(questions, answers):
        triples.append({
            "id": q.id,
            "question": q.question,
            "draft_expected": q.expected,
            "verifier_answer": a.answer,
            "verifier_confidence": a.confidence,
            "verifier_justification": a.justification,
        })
    user = (
        f"## crosscheck input\n```json\n{json.dumps(triples, ensure_ascii=False, indent=2)[:6000]}\n```\n\n"
        f"## task\nFor each id, output the verdict per the schema."
    )
    result = providers.call(model, CROSSCHECK_SYSTEM, user)
    parsed = brains.parse_json_block(result.get("text", "")) or {}
    verdicts = parsed.get("verdicts") or []
    log(f"[cove] crosscheck verdicts: "
        f"{ {v.get('verdict','?'): sum(1 for x in verdicts if x.get('verdict')==v.get('verdict')) for v in verdicts} }")
    return verdicts, float(result.get("cost_usd", 0.0))


def _revise(draft: str, questions, answers, verdicts, *, model: str, log) -> tuple[str, float]:
    bullet = []
    for q, a, v in zip(questions, answers, verdicts):
        if v.get("verdict") in ("DISAGREE", "UNCLEAR"):
            bullet.append(
                f"- {q.id}: question={q.question}\n"
                f"     draft said: {q.expected}\n"
                f"     verifier ({a.verifier}, {a.confidence}): {a.answer}\n"
                f"     mismatch: {v.get('note','')}"
            )
    if not bullet:
        return draft, 0.0
    user = (
        f"## original draft\n\n{draft.strip()}\n\n"
        f"## mismatches to repair\n" + "\n".join(bullet) + "\n\n"
        f"Produce the revised draft. Mark every changed line with leading "
        f">>> so the diff is visible."
    )
    result = providers.call(model, REVISER_SYSTEM, user)
    return (result.get("text") or "").strip(), float(result.get("cost_usd", 0.0))


def run(
    draft: str,
    *,
    panel: tuple[str, ...] = DEFAULT_VERIFIER_PANEL,
    planner: str = DEFAULT_PLANNER,
    reviser: str = DEFAULT_REVISER,
    crosscheck_model: str = DEFAULT_PLANNER,
    revise: bool = True,
    log=print,
    record: bool = True,
    target: str | None = None,
) -> CoVeResult:
    """Full Factor+Revise CoVe pipeline. Returns CoVeResult.

    Each verifier in `panel` answers one question. We rotate so the same
    verifier doesn't see all 5 questions in a row (cross-family, parallel).
    With panel=3 and 5 questions: 5 calls to mixed verifiers.

    `record=True` persists a summary into master_decisions for audit.
    """
    started = time.time()
    res = CoVeResult(draft=draft.strip()[:4000])

    # 1) plan
    questions, cost_plan = _plan(draft, model=planner, log=log)
    if not questions:
        log("[cove] no parseable questions — aborting")
        res.cost_usd_total += cost_plan
        res.elapsed_sec = time.time() - started
        return res
    res.questions = questions
    res.cost_usd_total += cost_plan

    # 2) verify each in parallel, rotating verifiers across the panel
    answers: list[VerifAnswer] = [None] * len(questions)  # type: ignore
    with ThreadPoolExecutor(max_workers=min(len(questions), 6)) as ex:
        futs = {}
        for i, q in enumerate(questions):
            verifier = panel[i % len(panel)]
            futs[ex.submit(_verify_one, q, verifier=verifier, log=log)] = i
        for f in as_completed(futs):
            i = futs[f]
            answers[i] = f.result()
    res.answers = answers
    res.cost_usd_total += sum(a.cost_usd for a in answers)

    # 3) crosscheck
    verdicts, cost_xc = _crosscheck(questions, answers,
                                    model=crosscheck_model, log=log)
    res.verdicts = verdicts
    res.cost_usd_total += cost_xc
    # Pad verdicts if model dropped any
    by_id = {v.get("id"): v for v in verdicts}
    res.verdicts = [by_id.get(q.id, {"id": q.id, "verdict": "UNCLEAR", "note": "missing in crosscheck output"})
                    for q in questions]
    res.n_disagree = sum(1 for v in res.verdicts if v.get("verdict") == "DISAGREE")
    res.n_unclear = sum(1 for v in res.verdicts if v.get("verdict") == "UNCLEAR")

    # 4) revise (optional)
    if revise and res.n_disagree + res.n_unclear > 0:
        revised, cost_rev = _revise(draft, questions, answers, res.verdicts,
                                    model=reviser, log=log)
        res.revised_draft = revised
        res.cost_usd_total += cost_rev

    res.elapsed_sec = time.time() - started

    if record:
        try:
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('cove_audit', ?, ?, 1, ?)",
                    (target or "",
                     json.dumps({k: v for k, v in res.to_dict().items() if k != "draft"})[:8000],
                     db.now()),
                )
        except Exception as e:
            log(f"  [cove] record failed: {e}")

    log(f"[cove] {res.n_disagree} disagree, {res.n_unclear} unclear "
        f"({res.elapsed_sec:.1f}s, ${res.cost_usd_total:.4f})")
    return res
