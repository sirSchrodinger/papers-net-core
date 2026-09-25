# papers-net-core

The orchestration layer of a multi-provider research system: it takes a research
question, fans it out across several LLM families, makes them argue, and then tries
hard to prove the surviving answer wrong before keeping it.

This repository is **infrastructure only**. The papers, findings, prompts and the
working database this system produces are unpublished research and are not included.

---

## The problem it was built for

A single model asked a hard question will produce something fluent and often wrong,
and it will cite sources that do not exist. Asking five models does not fix this by
itself — you get five fluent answers and no way to choose. So most of this codebase
is not about generating text. It is about **refusing to keep text that has not
survived something.**

| module | what it refuses |
|---|---|
| `citation_verify.py` | citations that cannot be resolved against arXiv/CrossRef — hallucinated references never enter the record |
| `cove.py` | chain-of-verification: the claim is re-derived independently before it counts |
| `lean_check.py` | a formal statement that Lean will not accept |
| `dimcheck.py` | a physics result whose dimensions do not balance |
| `conformal.py` | a confidence claim without calibrated coverage |
| `critic.py`, `referee.py`, `self_critique.py` | a draft that has not been attacked by a *different* model family than the one that wrote it |
| `jury.py`, `moa.py` | a winner picked without a scored, anonymised vote |
| `governance.py`, `auditor.py` | a run whose own claims about itself have not been audited |

`gem_score.py` / `gem_integration_filter.py` are the retention gate: a candidate
result ("gem") has to pass a four-tier audit before it is allowed to be integrated
into a paper. Most do not.

## Structure

```
lib/brains.py      provider abstraction over five families
lib/dispatcher.py  routing, budget, retry
lib/director.py    per-project direction; decides what to work on next
lib/master.py      cross-project tick
lib/blackboard.py  shared state the agents read and write
lib/discussion.py  multi-agent discussion with turn control
lib/memory.py      what carries across runs
lib/embeddings.py  similarity and dedup
lib/experiment.py  registered experiments, so a result has a protocol
lib/lit_search.py  literature retrieval
server/app.py      dashboard and API
bin/               CLI: dispatch, tick, audit, cite-jury, cove-check, lean-pipeline…
```

Scale: 9,403 runs between May and July 2026 across five providers
(DeepSeek, GPT, Gemini, Claude, OpenRouter), 4,817 of them successful.
The pipeline stopped in July 2026.

## Why the verification layers exist

Because the first version did not have them, and it was confidently wrong in a way
that took a long time to notice. Fluent output is not evidence. Every gate in the
table above was added after something got through that should not have.

The same principle shows up in the sibling repositories: an evaluation that cannot
fail is not measuring anything.

## Running it

```bash
cp .env.example .env    # any subset of provider keys
pip install -r requirements-lock.txt
bin/dispatch --help
```

## Status

Research infrastructure, extracted from a live system. Interfaces move.
Some comments are in Turkish.

## License

MIT.
