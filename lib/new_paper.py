"""Bootstrap a new paper-cluster from a problem statement.

Creates everything the v3.6 pipeline expects so the system can start
working on a fresh research question:

  1. papers/<key>/main.tex            — minimal article skeleton
  2. papers/<key>/constitution.md     — problem statement + invariants +
                                         self-citation rule + acceptance criteria
  3. directors row                    — director::<key>, claude_sub:fresh_opus
  4. directors row                    — critic::<key>,  claude_sub:fresh_opus
  5. initial seed packet              — explore-direction first-step prompt
  6. master_state.notes annotation    — yeni paper added timestamp + topic

Once these exist, the daemon's normal cadence (director debounce +
periodic-brain sweep) picks up the new cluster and starts spawning
explore/find-novelty packets. Faz 1+2 gates (jury/PAL/Lean/dim/smt) apply
the same way as for pe/a/b/c.

This is a manual entry point — "hoca'nın problemi" use case. The
auto-discovery alternative (propose_new_paper mailbox via cluster-detect
cron) covers organic emergence; this covers human-driven topic seeding.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Optional

from . import db, providers, brains


ROOT = Path(__file__).resolve().parent.parent
PAPER_ASSETS = ROOT / "templates" / "paper-assets"  # icml2026.sty + paper_style.py


# Default scaffold = Alperen's two-column publication template (see
# ~/Templates/article-twocolumn + memory reference_default_paper_template):
# ICML/PMLR two-column, full-width single-column abstract, [preprint] (NO false
# conference footer). Inline sections + thebibliography are kept because the
# worker citation-gate and integrator operate on them. Placeholders:
# __TITLE__ / __RUNNING__ / __ABSTRACT_PLACEHOLDER__ / __INTRO_PLACEHOLDER__.
MAIN_TEX_TEMPLATE = r"""\documentclass{article}
\usepackage[utf8]{inputenc}
\usepackage{microtype}
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{amsmath,amssymb,amsthm,mathtools}
\usepackage{hyperref}
\newcommand{\theHalgorithm}{\arabic{algorithm}}

% Two-column style. [preprint] shows the author and prints NO conference
% footer. Do NOT use [accepted] -- it falsely claims ICML acceptance.
\usepackage[preprint]{template/icml2026}
% clear the style's hard-coded ICML pdf metadata
\hypersetup{pdfsubject={Preprint}}
% icml loads natbib in author-year mode, which REJECTS bare \bibitem{key}
% (the format the worker cite-gate emits). Force numeric so they compile.
\setcitestyle{numbers}

\theoremstyle{plain}
\newtheorem{theorem}{Theorem}[section]
\newtheorem{lemma}[theorem]{Lemma}
\newtheorem{proposition}[theorem]{Proposition}
\newtheorem{corollary}[theorem]{Corollary}
\theoremstyle{definition}
\newtheorem{definition}[theorem]{Definition}
\theoremstyle{remark}
\newtheorem*{remark}{Remark}

\icmltitlerunning{__RUNNING__}

\begin{document}
\frenchspacing

% NB: the whole \twocolumn[{...}] argument is brace-wrapped so a ] inside the
% abstract math (e.g. \left[...\right]) does not close the optional arg early.
\twocolumn[{%
  \icmltitle{__TITLE__}
  \begin{icmlauthorlist}
  \icmlauthor{Alperen U\u{g}ur Erden}{bilkent}
  \end{icmlauthorlist}
  \icmlaffiliation{bilkent}{\.{I}hsan Do\u{g}ramac{\i} Bilkent University, Ankara, T\"urkiye}
  \icmlcorrespondingauthor{Alperen U\u{g}ur Erden}{<corresponding-author-email>}
  \vskip 0.3in
  \begin{abstract}
  __ABSTRACT_PLACEHOLDER__
  \end{abstract}
  \vskip 0.2in
}]
\printAffiliationsAndNotice{}

\section{Introduction}
\label{sec:intro}

__INTRO_PLACEHOLDER__

\section{Setup}
\label{sec:setup}

\section{Main result}
\label{sec:main}

\section{Discussion}
\label{sec:discussion}

\begin{thebibliography}{99}
\end{thebibliography}

\end{document}
"""


def _running_title(title: str, limit: int = 48) -> str:
    """Short running head (the style replaces an over-long one with a placeholder)."""
    out = ""
    for w in title.split():
        if out and len(out) + 1 + len(w) > limit:
            break
        out = f"{out} {w}".strip()
    return out or title[:limit]


def render_main_tex(title: str, abstract: str = "", intro: str = "") -> str:
    """Two-column main.tex for a fresh paper. title/abstract/intro are inserted
    verbatim (caller escapes LaTeX specials if needed)."""
    t = MAIN_TEX_TEMPLATE
    t = t.replace("__TITLE__", title)
    t = t.replace("__RUNNING__", _running_title(title))
    t = t.replace("__ABSTRACT_PLACEHOLDER__",
                  abstract or "% Abstract drafted by the system.")
    t = t.replace("__INTRO_PLACEHOLDER__",
                  intro or "% Introduction drafted by the system.")
    return t


def copy_paper_assets(paper_dir: Path) -> None:
    """Vendor the LaTeX style + figure toolkit into a new paper dir so it
    compiles standalone (template/icml2026.sty, figures/paper_style.py)."""
    (paper_dir / "template").mkdir(exist_ok=True)
    (paper_dir / "figures").mkdir(exist_ok=True)
    sty = PAPER_ASSETS / "icml2026.sty"
    if sty.exists():
        shutil.copy(sty, paper_dir / "template" / "icml2026.sty")
    for f in ("paper_style.py", "FIGURE_GUIDE.md"):
        src = PAPER_ASSETS / f
        if src.exists():
            shutil.copy(src, paper_dir / "figures" / f)


# Two-column formatting guidance injected into every new paper's constitution
# (raw string so LaTeX backslashes/braces survive; inserted as one f-string field).
_FORMATTING_BLOCK = r"""## Formatting (two-column publication template)

This paper uses the two-column ICML/PMLR layout (`template/icml2026.sty`,
`[preprint]`). When drafting or integrating content:

- **Wide figures/tables** (need full page width) -> `figure*` / `table*`; a
  single column is only ~3.25in. Single-column -> plain `figure` / `table`.
- **Wide display equations overflow a column SILENTLY** (the class sets
  `\sloppy`). Break long `=`-chains: single equation -> `equation`+`aligned`
  (keeps ONE number); `align` row -> break with `\notag\\` (no renumbering).
  Detect with `LC_ALL=C grep -a "Overfull \hbox" main.log`.
- **Plots**: use `figures/paper_style.py` (`import paper_style as ps; ps.use()`)
  for serif / Okabe-Ito colorblind-safe / vector-PDF figures; see
  `figures/FIGURE_GUIDE.md`. Put an invariant-check `assert` in the plot script
  ("it renders" is not "it is correct").
- Bibliography stays `\begin{thebibliography}` (inline `\bibitem`, cite-gate).
- The abstract lives inside `\twocolumn[{ ... }]`; keep the outer braces (a `]`
  in abstract math otherwise closes the optional argument early).

"""


def _constitution_template(key: str, topic: str, problem: str, goal: str,
                            field: str, source: str) -> str:
    """Compose a paper-specific constitution.md with the standard
    inviolables (no self-citation, stand-alone, Opus-review discipline)
    plus the user-supplied problem-specific scaffold."""
    return f"""# Constitution — {topic}

Paper key: `{key}`. Created from a fresh problem statement (5 May 2026).
Both director and critic read this file at every tick.

## Problem (binding)

**Field:** {field}

**Statement:** {problem.strip()}

**Goal / deliverable:** {goal.strip()}

**Source / origin:** {source.strip()}

## Inviolable: stand-alone paper, NO self-citation

This paper is a stand-alone arXiv submission. It MUST NOT cite, reference,
or rely on:

- Any other Alperen Uğur Erden / A. U. Erden / Alperen Erden paper
  (the parallel pe / a / b / c / BSC umbrella, smooth-classification,
  Bohlin cascade, universal-disparity).
- "In preparation" / "to appear" / forthcoming work by the same author.

`worker.py` cite-gate auto-rejects bibitem entries whose `author=` field
matches Erden/Alperen patterns. Director and critic must not re-introduce
such cites.

## Inviolable: no gem-padding, no overclaim

Apply the 5 May 2026 Opus-review discipline to every spawn:

1. **Honest novelty calibration.** If a result is a known textbook fact
   re-framed, mark it as such in the prose; do not "rebrand" standard
   results as new theorems.
2. **No "numerical observation, not derived prediction" hedges in
   load-bearing claims.** If you have only a numerical coincidence, file
   it as a `remark`, not a section.
3. **No overstatement of structural connections.** "Exhibits the same
   structure as X" is acceptable; "is a dimensional reduction of X"
   requires an actual derivation.
4. **All bibliographic details (year, journal, page) must be verifiable
   against arXiv / CrossRef / INSPIRE-HEP.** Worker cite-gate enforces
   this; do not commit unverified citations to the bibliography.
5. **Confidence discipline.** Every spawn body ends with a `## confidence`
   block (LOW/MEDIUM/HIGH + falsifiable reason) or `## abstain`. Vague
   HIGH is downgraded by the critic.

## Acceptance criteria (when is the paper "done")

- The main result (per Goal above) is stated as a theorem with a fully
  worked derivation, not a sketch.
- All citations pass `worker.py` programmatic verify + jury attribution
  spot-check.
- Numerical coincidences either upgraded to derivations (PAL sympy
  re-execute) or demoted to remarks.
- 5-axis NovBench rubric averages ≥ 3.0 (originality + significance +
  soundness + clarity + contribution).
- FaStfact factuality score ≥ 0.85 on a 12-claim sample.
- Self-citation count = 0.

{_FORMATTING_BLOCK}
## Director cadence

- Spawn 1-2 packets per tick (60 min debounce).
- Whitelist spawn types: `explore-direction` / `find-novelty` /
  `verify-cite` / `address-critic` / `fill-gap`.
- Use cross-family verifier on every primary (Opus + GPT-5.5 + DeepSeek
  rotation; Sonnet / Haiku primary or verify is forbidden).

## Critic cadence

- 90 min debounce, 5-axis structured review per spawn.
- Cross-family same-paper debate when two critics disagree.
- Soft-warn from `dim_check` / `smt_check` should be adjudicated, not
  auto-rejected — they have known false-positive modes (Δ-symbols,
  paper-spec dimensionless coefficients).
"""


def _initial_seed_packet_body(topic: str, problem: str, goal: str,
                               field: str, source: str) -> str:
    return f"""# explore-direction: structural decomposition of {topic}

## context
This packet seeds a fresh research cluster. The problem comes from
{source.strip()}. Read constitution.md first.

## problem
{problem.strip()}

## goal
{goal.strip()}

## first-step prompt (your task this packet)
Produce a structural decomposition of the problem space. Specifically:

1. List 3-5 known approaches in {field} that bear on this problem.
   Cite real prior work (programmatic verify will run on bibitems).
2. Identify which sub-problem is most likely to admit a closed-form
   answer first. Justify with a 2-3 sentence argument.
3. List 2-3 mathematical / computational tools that would attack the
   identified sub-problem (e.g. perturbation theory + symbolic algebra
   + Lean for the proof skeleton).
4. State the FIRST testable conjecture — a single sentence the next
   packet round can either prove or refute.

## acceptance
Output is acceptable when:
- 3-5 prior-work entries with verifiable bibitem authors
- One sub-problem identified + 2-3 tools chosen
- One testable conjecture stated (not "we expect a connection",
  but "we conjecture that X equals Y under condition Z")

## confidence discipline
End with `## confidence` (LOW/MEDIUM/HIGH + falsifiable reason) or
`## abstain {{what_i_would_need, partial}}`.
"""


def create_new_paper(
    key: str,
    *,
    topic: str,
    problem: str,
    goal: str,
    field: str = "",
    source: str = "user-seeded",
    director_model: str = "claude_sub:fresh_opus",
    critic_model: str = "claude_sub:fresh_opus",
    log=print,
) -> dict:
    """Create everything needed for the daemon to start working on a new
    paper-cluster. Returns dict with paths + db ids + seed packet id.

    Idempotent on key: if `papers/<key>/` exists, refuses to overwrite."""
    if not key or not key.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"key must be alphanumeric (with - or _ ok): {key!r}")
    paper_dir = ROOT / "papers" / key
    if paper_dir.exists():
        raise FileExistsError(f"papers/{key}/ already exists; pick a fresh key "
                               f"or rm -r the directory first")
    paper_dir.mkdir(parents=True)

    # 1. main.tex skeleton (two-column publication template) + vendored assets
    main_tex = render_main_tex(
        topic,
        abstract=f"% Abstract will be drafted by the system. Problem: {problem.strip()[:200]}",
        intro=f"% Introduction will be drafted by the system. Goal: {goal.strip()[:200]}",
    )
    (paper_dir / "main.tex").write_text(main_tex)
    copy_paper_assets(paper_dir)
    log(f"[new-paper] wrote {paper_dir / 'main.tex'} ({len(main_tex)} chars) + template/ + figures/")

    # 2. constitution.md
    constitution = _constitution_template(key, topic, problem, goal, field, source)
    (paper_dir / "constitution.md").write_text(constitution)
    log(f"[new-paper] wrote {paper_dir / 'constitution.md'} ({len(constitution)} chars)")

    # 3 + 4. director + critic rows in `directors` table
    ts = db.now()
    with db.conn() as c:
        c.execute(
            "INSERT INTO directors (paper, model, role, status, goal, "
            "tick_count, spawn_count, verified_count, cost_usd_24h, "
            "created_at, updated_at) "
            "VALUES (?, ?, 'director', 'active', ?, 0, 0, 0, 0, ?, ?)",
            (key, director_model, goal[:240], ts, ts),
        )
        c.execute(
            "INSERT INTO directors (paper, model, role, status, goal, "
            "tick_count, spawn_count, verified_count, cost_usd_24h, "
            "created_at, updated_at) "
            "VALUES (?, ?, 'critic', 'active', ?, 0, 0, 0, 0, ?, ?)",
            (f"{key}-critic", critic_model,
             f"adversarial review of {key}: {topic[:120]}", ts, ts),
        )

    # 5. initial seed packet
    seed_body = _initial_seed_packet_body(topic, problem, goal, field, source)
    seed_id = f"{key}-d-{int(time.time())}-explore-direction-seed"
    prompt_path = f"prompts/{key}/seed.md"
    abs_prompt = ROOT / prompt_path
    abs_prompt.parent.mkdir(parents=True, exist_ok=True)
    # Frontmatter packet body
    pkt_text = (
        "---\n"
        f"system_prompt: \"You are the seed worker for paper {key}. "
        f"Read constitution.md, follow Opus-review discipline, output a "
        f"structural decomposition.\"\n"
        "---\n\n"
        + seed_body
    )
    abs_prompt.write_text(pkt_text)

    with db.conn() as c:
        c.execute(
            "INSERT INTO packets (id, paper, phase, type, title, prompt_path, "
            "assigned_to, depends_on, verify_by, status, attempts, notes, "
            "created_at, updated_at, parent_packet_id, spawned_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, 'pending', 0, '', ?, ?, NULL, ?)",
            (seed_id, key, "seed", "discussion",
             f"explore-direction: structural decomposition of {topic[:120]}",
             prompt_path,
             # multi-family discussion (cross-family seed)
             "claude_sub:fresh_opus,openai:gpt-5.5,deepseek:deepseek-v4-pro",
             "deepseek:deepseek-v4-pro",
             ts, ts, f"director:{key}"),
        )

    # 6. master_state.notes annotation
    note = f"\n[NEW PAPER {db.now()[:10]}] key={key}, topic={topic[:80]}, source={source[:60]}"
    with db.conn() as c:
        c.execute(
            "UPDATE master_state SET notes = COALESCE(notes,'') || ?, updated_at=? WHERE id=1",
            (note, ts),
        )

    log(f"[new-paper] director::{key} + critic::{key} + seed packet {seed_id} created")
    return {
        "key": key,
        "paper_dir": str(paper_dir),
        "main_tex": str(paper_dir / "main.tex"),
        "constitution": str(paper_dir / "constitution.md"),
        "seed_packet_id": seed_id,
        "director_model": director_model,
        "critic_model": critic_model,
    }
