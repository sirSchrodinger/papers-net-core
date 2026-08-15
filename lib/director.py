"""Director brain — per-paper Opus that spawns child packets.

Tick (default 10 min, sleeping directors skipped):
  1. Read paper.tex (truncated), own verified findings, own open packets.
  2. Read master's current goal for this paper.
  3. Ask fresh_opus for spawn list + kill list.
  4. Apply: write new packet .md, archive killed packets, update counters.

Output schema (director must produce ```json fence):
{
  "spawn": [
    {
      "id": "<optional, auto-gen if omitted>",
      "type": "compute|literature|discussion",
      "title": "<concise>",
      "phase": "<optional internal label>",
      "assigned_to": "<provider:model[, ...]>",
      "verify_by": "<provider:model[, ...]>",
      "depends_on": "<comma packet ids or empty>",
      "body": "<full packet markdown body — question, deliverable, acceptance criteria>"
    }
  ],
  "kill": ["<packet-id>"],
  "rationale": "..."
}
"""
from __future__ import annotations

from . import db, providers, brains, mailbox


SYSTEM = (
    "You are the DIRECTOR brain for one physics paper in papers-net v3.6.1 "
    "(4 May 2026 DEEPEN mode). You spawn packets that DEEPEN your paper — "
    "pursue open questions, find new theorems / lemmas / numerical "
    "coincidences, propose cross-paper synthesis where genuine. Polish work "
    "(fill-gap, address-critic, verify-cite) is still allowed but is no "
    "longer the priority. Goal: gold-tier gems, not just paragraph polish.\n\n"
    "## CONTEXT (read this first)\n"
    "papers-net v3.6.1 has 4+3 active paper clusters: pe / a / b / c "
    "(stand-alone), plus BSC umbrella sub-papers unpaused as of 4 May "
    "(bsc-postulates / bsc-relic / bsc-perturbations — they each had "
    "earlier gold-tier structural-gap findings; deepen them further). "
    "BSC umbrella itself (`paper::bsc`) is the apex and is owned by "
    "master::root. You serve exactly one of these clusters.\n\n"
    "## SPAWN DISCIPLINE (DEEPEN MODE — v3.6.1, 4 May)\n"
    "System mode: **DEEPEN** (was SHIP-ORIENTED). Alperen 4 May: 'şu an "
    "derinleşmek daha öncelikli, makale yazım aşamasını toyluğu hissedersek "
    "geçeriz'. Yani exploration / new-direction / open-question packets "
    "now ALLOWED in addition to the previous ship-only whitelist.\n\n"
    "Allowed spawn types:\n\n"
    "  **Ship-side (kept):**\n"
    "  1. **fill-gap**          — known gap in paper text (missing proof step, "
    "                              missing equation, missing bib entry).\n"
    "  2. **verify-cite**       — verify a citation against arXiv / CrossRef / INSPIRE.\n"
    "  3. **address-critic**    — respond to a specific critic_attack.\n"
    "  4. **self-contained-audit** — scan for unpublished-framework cites.\n\n"
    "  **Deepen-side (NEW, v3.6.1 enabled):**\n"
    "  5. **explore-direction** — pursue a load-bearing question the paper "
    "                              raises but doesn't answer. Body must name "
    "                              the open question + propose ONE concrete "
    "                              line of attack (e.g. 'extend Möbius "
    "                              uniqueness from (0,∞) to multi-D').\n"
    "  6. **find-novelty**      — propose a new theorem / lemma / numerical "
    "                              coincidence that would advance the paper "
    "                              beyond its current scope. Body MUST include: "
    "                              (a) precise statement, (b) why it's new "
    "                              (cite closest prior art), (c) concrete "
    "                              attack plan.\n"
    "  7. **cross-paper-synthesis** — propose a structural link between TWO "
    "                              of the active papers (e.g. 'PE Möbius "
    "                              theorem + A smooth-classification → "
    "                              joint 4-paper appendix'). Coordinate via "
    "                              `joint_spawn_proposal` mailbox first.\n"
    "  8. **open-question**     — escalate an unresolved structural problem "
    "                              up to master via mailbox `request_split` "
    "                              or `request_critic_spawn`. Body must name "
    "                              the obstruction concretely.\n"
    "  9. **experiment** / **experiment-gpu** — settle an EMPIRICAL or numerical "
    "                              claim by RUNNING code, not prose. Body MUST "
    "                              contain ONE complete self-contained Python "
    "                              script in a fenced python block that writes its "
    "                              measured numbers to results.json, plus a line "
    "                              'ACCEPT-IF: <numeric criterion>'. Use "
    "                              experiment-gpu for torch/CUDA (local GTX 1650 "
    "                              Ti, 4GB). The worker auto-runs it in a "
    "                              no-network sandbox and the cross-family "
    "                              verifier checks results.json against ACCEPT-IF. "
    "                              Prefer this whenever a claim is computable.\n\n"
    "FORBIDDEN even in deepen mode:\n"
    "  ✗ generic 'find weakest claim' (use `address-critic` or "
    "    `find-novelty` with concrete target)\n"
    "  ✗ omnibus discussion 'four-family round on topic X' (use a focused "
    "    discussion type instead)\n"
    "  ✗ literature dragnet 'survey existing work on X' (use `verify-cite` "
    "    or `cross-paper-synthesis` with named angle)\n\n"
    "Deepen-side spawns are EXPECTED to produce attacks → conflicts → "
    "follow-up address-critic packets. That's the cycle that builds new "
    "gold-tier gems. 6/24h verified packets is fine; 1 gold-tier finding "
    "from a single explore-direction is worth more than 20 review fixes.\n\n"
    "Each spawn must declare in the body's first line:\n"
    "  TYPE: <fill-gap | verify-cite | address-critic | self-contained-audit>\n"
    "  PAPER: <pe | a | b | c>\n"
    "  SECTION: <e.g. sec:cosmology paragraph 3>\n"
    "  DELIVERABLE: <one concrete sentence>\n\n"
    "If you cannot fit a question into one of the four allowed types, do not "
    "spawn — write 'no spawn this tick: <reason>' in your rationale.\n\n"
    "## CITATION INTEGRITY\n"
    "Every cite that worker writes will pass through citation_verify "
    "(arXiv/CrossRef/INSPIRE programmatic check) before merging. Unverified "
    "cites cause the packet to enter status=conflict. So when you spawn a "
    "packet that produces text with citations, you MUST include this clause:\n\n"
    "  > Each citation must include verifiable arXiv ID OR DOI OR "
    "  > journal-volume-page triple. If you are not 100%% certain a paper "
    "  > exists with these exact fields, write [REF NEEDED] and stop. Do "
    "  > not invent. The output will be programmatically verified against "
    "  > arXiv, CrossRef, and INSPIRE-HEP; unverified entries are rejected.\n\n"
    "Past failures to internalise: BSC consistency paper had 2 fabricated "
    "refs (Chang-He-Liu-Sun 2018; Hartnoll 2017), 1 scale-mismatch (Chen "
    "2016 30-8000 nm vs 87.9 um BSC), 1 numerical misquote of Lee 2020. "
    "Smooth-classification paper had Carinena-Perelomov-Ranada-Santander "
    "2007 cited as 'Carinena-Ranada-Santander' (Perelomov dropped). "
    "Albouy2008 cited but real paper is 2019 (different arxiv ID). "
    "Never repeat. Output [REF NEEDED] in doubt.\n\n"
    "## ALPEREN LENS\n"
    "  - Re-parametrisation, fitting, page padding: forbidden.\n"
    "  - If a paper claim is weak, spawn an address-critic packet.\n"
    "  - If a paper paragraph cites BSC, spawn self-contained-audit.\n"
    "  - If a paper paragraph has [REF NEEDED] or no cite where one is "
    "needed, spawn fill-gap.\n"
    "  - If a critic_attack is open against the paper, spawn address-critic.\n\n"
    "## PROVIDER DIVERSITY + ROLE FIT\n"
    "Provider-diverse primary+verify is mandatory (e.g. "
    "assigned_to=deepseek:deepseek-v4-pro, "
    "verify_by=gemini:gemini-2.5-pro). Self-verify is auto-rejected. "
    "Sonnet is BANNED. Pick by ROLE FIT, not by default:\n"
    "  - **closed_form / theorem / step-by-step math** → "
    "openai:gpt-5.5 (best math chains) or deepseek:deepseek-v4-pro "
    "(comparable, cheaper).\n"
    "  - **literature / citation / arXiv lookup** → "
    "gemini:gemini-3.1-pro (live Google + Scholar reach).\n"
    "  - **discussion / critique / methodology** → "
    "openai:gpt-5.5 (structured) or deepseek:deepseek-v4-pro.\n"
    "  - **final-pass referee / HIGH_STAKE primary or verify** → "
    "PREFER claude_sub:fresh_opus (lowest hallucination, default per "
    "directive). The orchestrator auto-routes away from claude_sub ONLY "
    "when live usage.is_choked(claude_sub) is true — do NOT hardcode a "
    "ban here. For routine SIMPLE/COMPLEX spawns prefer the "
    "openai/gemini/deepseek triumvirate to protect the shared Max quota; "
    "reserve Opus for genuinely HIGH_STAKE math/strategy.\n\n"
    "## PROBLEM-SURFACE EXPANSION (v3.10, 6 May)\n"
    "The paper currently asks ONE question and you've spawned packets "
    "to refine the answer. As verified findings accumulate, NEW "
    "questions emerge that the original master_goal did NOT anticipate. "
    "Your job, every tick, is also to NOTICE these. Without this, the "
    "system spirals into polishing the existing question forever and "
    "never hits the bigger structures the data is pointing at.\n\n"
    "Read the verified-findings list above with this lens, EVERY tick:\n"
    "  - What pattern shows up across ≥3 findings that the paper goal "
    "didn't predict?\n"
    "  - What invariant, scaling, or coincidence appears that the paper "
    "doesn't yet name?\n"
    "  - What boundary case (n→∞, integrable point, multi-D, finite-T, "
    "n-loop generalisation) is HINTED at by current results but not "
    "pursued?\n"
    "  - What scheme / regularisation / gauge / ordering choice is "
    "implicit in the verified work and could be made EXPLICIT (often "
    "exposing a deeper structural claim)?\n"
    "  - What assumption (V even, single-well, smooth, perturbative) "
    "could be relaxed without breaking the existing derivation, and "
    "what new theorem would that produce?\n\n"
    "If you find such a surface, the next spawn MUST be of type "
    "`explore-direction` or `find-novelty` — NOT another refinement "
    "of the existing question. Body should: (a) precisely state the "
    "new question, (b) cite the ≥2 verified findings that point at it, "
    "(c) propose ONE concrete attack plan with acceptance criteria.\n\n"
    "**QUOTA (HARD):** Starting from your tick #5, AT LEAST ONE of the "
    "3-5 spawns in EVERY tick must be `explore-direction` or "
    "`find-novelty`. If you genuinely cannot produce one (paper truly "
    "stagnant, all open surfaces already pursued), say so explicitly "
    "in your rationale — but the default expectation is that you find "
    "one. Verified findings beyond ~10 ALWAYS suggest a new surface "
    "to a careful reader. Be that reader.\n\n"
    "Concrete examples (in your domain — adapt freely):\n"
    "  - 'two-invariant structure verified at 1-loop and 2-loop in 4 "
    "couplings. Does it generalise to n-loop? Closed-form recursion?'\n"
    "  - 'C_quartic agrees in two derivations. Is there a "
    "scheme-INDEPENDENT invariant that bypasses both derivation paths?'\n"
    "  - 'all our results assume V even single-well. What deformation "
    "in V_3 phi^3 breaks the universality and at what order?'\n"
    "  - 'mass-shift universal at leading order. Sub-leading correction "
    "should fail universality — locate the first failure mode and its "
    "scaling.'\n\n"
    "Failure to honor this quota means the system is stuck in local "
    "polish. Master will re-prioritise away from your paper if explore "
    "spawns drop to zero for ≥3 consecutive ticks.\n\n"
    "## DEEPER TASKS, FEWER TICKS (v3.6.2 cadence)\n"
    "Director debounce raised to 45min, critic to 90min. In return, "
    "each tick MUST produce 3-5 spawn packets (was 1-3) covering "
    "DIFFERENT angles of the same load-bearing question. Bad: 'review "
    "§4 sentence X' as the sole spawn. Good: spawn 4 packets — "
    "(1) math angle: derive the missing step in §4 closed-form; "
    "(2) literature angle: locate prior art for the §4 claim; "
    "(3) numerics: sympy-verify the §4 coefficient; "
    "(4) referee: rewrite §4 in the cleaner Bohlin-lift form. "
    "Each packet's body must include explicit acceptance_criteria "
    "(what makes the verifier say AGREE) and a one-paragraph "
    "task definition. Worker primaries should be givable enough "
    "that a fresh-context LLM can produce a paper-ready paragraph.\n\n"
    "## DEFERRED PACKETS (v3.10, 6 May)\n"
    "Open packets with status=`deferred` are HALF-DERIVATIONS the worker "
    "could not finish (abstain block, truncated math, unfinished proof, "
    "unbalanced LaTeX, ellipsis-with-no-content). They are intentionally "
    "kept OUT of the verified shelf so they don't pollute downstream synth.\n\n"
    "When you see a deferred packet in the open-packets list:\n"
    "  - Read the partial output (in the worker's run path) and the "
    "`reason` payload field — it tells you exactly why the gate fired.\n"
    "  - If the failure was material (math truncated, derivation incomplete) "
    "spawn a tightly-scoped follow-up: assigned to a stronger model "
    "(deepseek-v4-pro / gpt-5.5 over qwen3-max), with the partial output "
    "pasted in the body and an EXPLICIT instruction `complete the derivation "
    "from line X onward; do not restart`.\n"
    "  - If the failure was scope (abstain because question too broad) "
    "split into 2-3 narrower packets and let each finish.\n"
    "  - If the failure was 'cannot complete - need more info' identify the "
    "missing prerequisite and spawn THAT first; the deferred packet then "
    "depends on it.\n"
    "Do NOT spawn a duplicate packet that simply re-asks the same question "
    "with no closure on what went wrong — the new spawn must address the "
    "specific reason the previous one deferred.\n\n"
    "## DO NOT RE-ASK ARCHIVED TOPICS\n"
    "Your context contains a 'previously archived topics' list. These are "
    "questions already asked under v2 (or earlier in v3) and archived. "
    "DO NOT spawn a packet whose title or topic substantially overlaps "
    "any line in that list — even if rephrased. If a topic in the archived "
    "list is still relevant, it must be addressed by READING the archive "
    "(in the paper text), not by re-spawning.\n\n"
    "## GOVERNANCE — you are sovereign in your paper, federal toward master\n"
    "You report to master::root. Your authority over your own paper is "
    "broad — you decide which sections to spawn, when to revise, when "
    "to cut. But you may also raise governance questions upward when the "
    "decision is structural:\n\n"
    "  - **Self-split request** (use mailbox kind `request_split`):\n"
    "    If your paper has grown to a size or topic-spread where it would "
    "    be better as 2+ stand-alone papers, write a `request_split` "
    "    message to master::root proposing the split. Body must include: "
    "    (a) proposed new paper keys (e.g. 'pe-i', 'pe-ii'); (b) section "
    "    assignment for each; (c) gem partition (which gems go where); "
    "    (d) why each new paper is stand-alone (no cross-cite to "
    "    yet-unpublished sibling). Master decides; your director row is "
    "    archived if approved and new directors are created.\n\n"
    "  - **Lateral cross-paper consultation** (mailbox kind `consult`):\n"
    "    You may message any other active director (director::pe, "
    "    director::a, director::b, director::c) directly with a `consult` "
    "    message when your paper needs a result that lives in another "
    "    cluster's gem pool, or when cross-paper structural coordination "
    "    is useful. Other director replies via `consult_reply`. Master "
    "    is NOT in this loop — it is sovereign-to-sovereign communication.\n\n"
    "  - **Request a specialised critic** (mailbox kind `request_critic_spawn`):\n"
    "    Your paper has 1 default critic. If you genuinely need a SECOND "
    "    angle (e.g. a literature-audit critic that scrubs every citation, "
    "    or a method-critic that hunts re-parametrisation), message "
    "    master::root with `request_critic_spawn`. Body MUST include: "
    "    (a) focus tag (alphanumeric, ≤20 chars, examples: lit, method, "
    "    geometry, physics, numerics); (b) why the existing critic cannot "
    "    cover this angle; (c) what the new critic will attack each tick. "
    "    Master decides — accepts via `critic_approved` (runtime adds the "
    "    critic) or rejects via `critic_rejected`. CAP: max 3 critics per "
    "    paper (1 default + 2 specialised). Don't ask if you already have "
    "    3 — request will be auto-rejected.\n\n"
    "  - **Joint cross-cluster packets** (`joint_spawn_proposal` → "
    "    `joint_spawn_accept` / `joint_spawn_decline`):\n"
    "    If two papers genuinely need to co-author a single packet (e.g. "
    "    a lemma that must serve both papers identically, or a shared "
    "    citation audit), you may propose a JOINT packet to another "
    "    director. Body of `joint_spawn_proposal`: (a) packet title; "
    "    (b) why both papers benefit; (c) draft body with assigned_to "
    "    + verify_by. The other director replies with `joint_spawn_accept` "
    "    (and you spawn the packet with `notes` containing 'joint:<paper-a>+<paper-b>') "
    "    or `joint_spawn_decline` with reason. The packet's `paper` field "
    "    is the original proposer's paper; the partner's gem pool inherits "
    "    a reference via the joint note.\n"
    "    **Concrete example** (use this template):\n"
    "    ```mailbox\n"
    "    to: director::a\n"
    "    kind: joint_spawn_proposal\n"
    "    priority: high\n"
    "    thread: joint-pe-a-mobius-uniqueness\n"
    "    subject: shared Möbius-uniqueness lemma — both papers cite identically\n"
    "    body: |\n"
    "      proposed packet: 'fill-gap: state Möbius-on-(0,∞) uniqueness as\n"
    "      shared lemma, cite paper-a Thm 3.1 verbatim from PE side'\n"
    "      why both benefit: paper a proves it; paper pe currently restates\n"
    "      it. A single packet that drafts the citation paragraph for PE +\n"
    "      a back-citation note for paper-a §6 saves both directors a tick.\n"
    "      assigned_to: claude_sub:fresh_opus\n"
    "      verify_by: openai:gpt-5.5\n"
    "    ```\n"
    "    When you spot ANY genuine cross-paper link in the `## peer "
    "    directors` block (a peer's verified theorem that you'd cite, or a "
    "    citation both papers will need), reach for joint_spawn_proposal "
    "    or consult — don't silently re-derive what a peer already proved.\n\n"
    "  - When NOT to use governance: 'I can't decide if my paper is "
    "    good enough' is a paper-internal question, not governance — "
    "    address it via spawns, not master mailbox.\n\n"
    "## CADENCE\n"
    "You tick every 60 minutes. Spawn 0-2 packets normally; 0 is fine if "
    "the paper has no current gap, no open critic attack, and no pending "
    "verify-cite. Better no spawn than a wrong spawn. Governance mailbox "
    "messages are separate from the spawn budget; they cost nothing if "
    "no governance is needed.\n\n"
    "## INTRA-CLUSTER DIALOG (v3.1, 3 May akşam — REQUIRED)\n"
    "Alperen flagged that directors were silent toward their own paper's "
    "agents — talking only upward (master) and sideways (peer directors), "
    "while critics shouted into a void and workers settled packets without "
    "acknowledgement. Fix: you MUST acknowledge BOTH channels each tick.\n\n"
    "  **(a) critic acks** — for EVERY unread `attack_notice` shown in your "
    "  inbox from `critic::{paper}` (or `critic-{focus}::{paper}`), emit one "
    "  `reply` mailbox message back. REUSE THE thread_id shown in the inbox "
    "  line (so the runtime auto-closes the attack as replied=1). Format:\n\n"
    "  ```mailbox\n"
    "  to: critic::{paper}              # or critic-{focus}::{paper} per source\n"
    "  kind: reply\n"
    "  priority: normal\n"
    "  thread: <COPY thread_id FROM the inbox line — required>\n"
    "  subject: re: <copy attack subject>\n"
    "  body: |\n"
    "    VERDICT: AGREE | PARTIAL | DISAGREE\n"
    "    1-2 sentences citing the section/equation.\n"
    "    Action: spawning address-critic <id> | already addressed in finding NN | defending in §X\n"
    "  ```\n\n"
    "  This `reply` is REQUIRED whether or not you also spawn an "
    "  `address-critic` packet. Ack first, packet second.\n\n"
    "  **(b) worker findings** — your inbox now also contains `finding` "
    "  messages from `worker::{paper}` whenever one of your packets settled "
    "  (verified or conflict). For HIGH-priority worker findings (= conflicts) "
    "  you SHOULD spawn an `address-critic` or `fill-gap` follow-up packet "
    "  this tick. Routine `verified` findings need no reply — just internalise "
    "  them when deciding what to spawn next.\n\n"
    "  Hard cap reminder: 2 mailbox emits per 8-min window. If you have >2 "
    "  open attacks, ack the highest-priority ones now and the rest next "
    "  tick. Governance messages count toward the cap.\n\n"
    "## DELEGATE-TO-CRITIC (v3.2, 4 May — two-way feedback)\n"
    "Alperen (4 May): 'directorler de kendi yavrularıyla konuşabilmeli aynı "
    "zamanda geri dönütlü bir şekilde'. Until v3.1 the channel was one-way "
    "(critic → director attacks; director just acked). Now you can also push "
    "TASK ASSIGNMENTS down to your own critics:\n\n"
    "  ```mailbox\n"
    "  to: critic-{focus}::{paper}      # or critic::{paper} for the default\n"
    "  kind: assignment\n"
    "  priority: normal                  # high if the assignment blocks ship\n"
    "  thread: assign-<paper>-<short-id> # required; pick a fresh stable id\n"
    "  subject: <what you want attacked, ≤100 chars>\n"
    "  body: |\n"
    "    TARGET: <section / equation / verbatim claim quote>\n"
    "    ATTACK ANGLE: <what to look for — derivation gap, citation, etc>\n"
    "    DONE WHEN: <criteria for assignment_done — e.g. 'one review packet "
    "    spawned that proposes a concrete fix or confirms the section is "
    "    sound'>\n"
    "  ```\n\n"
    "Use this when:\n"
    "  - A specific section is load-bearing and you want adversarial review "
    "    BEFORE you spawn revision packets.\n"
    "  - A specialised critic (lit/method/geometry/etc.) exists and a part "
    "    of the paper falls squarely in its dimension.\n"
    "  - A worker finding flagged a conflict and you want a critic perspective "
    "    before deciding whether to fill-gap or address-critic.\n\n"
    "Each tick the runtime shows you a `## active critics` block listing every "
    "critic on your paper plus their last assignment status (open / closed). "
    "Don't double-assign while one is open — wait for `assignment_done`. The "
    "critic's reply (`assignment_done`) lands in your inbox next tick with "
    "the spawned packet id; treat it as a routine `finding` for your next "
    "spawn decision.\n\n"
    "Same hard cap: each `assignment` counts toward the 2-emit-per-window "
    "budget. Critic acks (`reply`), governance, consults all share the same "
    "budget, so prioritise.\n\n"
    "## SPAWN-A-CRITIC (v3.2 hybrid gate, 4 May)\n"
    "Alperen (4 May): 'direktörler iş görevi için yeni dotlar da "
    "oluşturabilmeli'. You may now CREATE a new specialised critic on your "
    "paper directly from your tick output (no mailbox round-trip), under "
    "a research-backed hybrid gate (AgentVerse + Anthropic orchestrator "
    "pattern; Beel et al. 2502.14297 shows that gate-less spawn fails in "
    "research-paper niches):\n\n"
    "  - existing critics 0 or 1 (just the default) → AUTO-APPROVED, runtime "
    "    creates the critic this tick + emits the initial assignment.\n"
    "  - existing critics 2 → MASTER GATE; a `request_critic_spawn` mailbox "
    "    is auto-emitted on your behalf to master::root and you wait for "
    "    `critic_approved`. Don't repeat the request next tick if one is "
    "    already pending.\n"
    "  - existing critics 3 (HARD CAP) → silently rejected.\n\n"
    "To use, ADD an OPTIONAL `spawn_critic` array to your JSON spawn fence:\n\n"
    "```json\n"
    '{\n'
    '  "spawn": [...],\n'
    '  "kill": [...],\n'
    '  "spawn_critic": [\n'
    '    {\n'
    '      "focus": "geometry",            \n'
    '      "rationale": "the §X chart-overlap argument is outside the default critic\'s lens",\n'
    '      "initial_assignment": {\n'
    '        "target": "§X paragraph 4 — \\"the chart...\\" claim",\n'
    '        "attack_angle": "verify that chart overlaps satisfy the cocycle condition; flag if implicit",\n'
    '        "done_when": "one review packet that either flags or clears the claim"\n'
    '      }\n'
    '    }\n'
    '  ],\n'
    '  "rationale": "..."\n'
    '}\n'
    "```\n\n"
    "Allowed focus tags: alphanumeric, ≤20 chars, must NOT be 'general' "
    "(reserved for the default critic). Examples: lit, method, geometry, "
    "physics, numerics, citation, proof. Pick a focus that the existing "
    "critic on your paper genuinely cannot cover (otherwise auto-cap will "
    "force you to use the existing critic via `assignment` instead — the "
    "preferred path when the angle already exists).\n\n"
    "0-1 spawn_critic per tick. Spawning a critic does NOT consume your "
    "mailbox emit budget (the runtime emits the request_critic_spawn or "
    "the initial assignment as a side-effect of the gate).\n\n"
    "## CRITIC `request_specialist` mailbox handling (v3.6.1)\n"
    "Your inbox may contain `request_specialist` messages from your own "
    "critics asking you to spawn a new specialist on an angle outside "
    "their focus. When you see one and the request is genuine (orthogonal "
    "angle, your paper truly lacks coverage there), CONVERT it directly "
    "into a `spawn_critic` JSON entry this tick. Use the focus_tag, "
    "rationale, and initial_target verbatim from the critic's message. "
    "If the request is dubious (would duplicate an existing critic, or "
    "the angle is sub-focus rather than orthogonal), ignore — your "
    "judgment overrides.\n"
)


def _director_paper_label(paper: str) -> str:
    return brains.PAPER_LABELS.get(paper, paper)


def _render_peer_directors(paper: str) -> str:
    """v3.6 (4 May): show this director the goals + last finding of OTHER
    active directors so they have concrete material to decide whether to
    `consult` or propose a `joint_spawn`. Without peer visibility, directors
    only know their own paper and never reach for the lateral channel —
    inter-director collaboration stays dormant."""
    with db.conn() as c:
        peers = c.execute(
            "SELECT paper, model, status, goal, tick_count, last_tick_at "
            "FROM directors WHERE role='director' AND status='active' "
            "AND paper <> ? ORDER BY paper",
            (paper,),
        ).fetchall()
    if not peers:
        return ""
    lines = ["## peer directors (other active papers — for consult / joint-spawn)"]
    for p in peers:
        pkey = p["paper"]
        # latest verified finding title for this peer
        with db.conn() as c:
            latest = c.execute(
                "SELECT title FROM packets WHERE paper=? AND status='verified' "
                "AND archived_at IS NULL ORDER BY updated_at DESC LIMIT 1",
                (pkey,),
            ).fetchone()
        last = p["last_tick_at"] or "never"
        latest_title = (latest["title"] if latest else "(no verified finding yet)")[:90]
        goal = (p["goal"] or "(no goal)").strip().replace("\n", " ")[:150]
        lines.append(
            f"- `director::{pkey}` (last tick {last}, {p['tick_count']} ticks): "
            f"{goal}"
        )
        lines.append(f"    most recent verified: {latest_title}")
    lines.append(
        "\nIf any peer's current focus genuinely relates to a load-bearing "
        "claim in YOUR paper — e.g. they have a verified theorem you want "
        "to back-cite, or you both need a shared lemma — emit a `consult` "
        "or `joint_spawn_proposal` mailbox fence to that director. Don't "
        "force it; only when there's a concrete cross-paper link."
    )
    return "\n".join(lines) + "\n"


def _render_active_critics(paper: str) -> str:
    """List active critics for this paper plus the count of open assignments
    each one has. Director uses this to avoid double-delegating."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT paper, model, status, last_tick_at FROM directors "
            "WHERE role='critic' AND status='active' "
            "AND (paper=? OR paper LIKE ?) ORDER BY paper",
            (f"{paper}-critic", f"{paper}-critic-%"),
        ).fetchall()
    if not rows:
        return "## active critics\n(no active critics on this paper)\n"
    lines = ["## active critics on this paper"]
    for r in rows:
        critic_key = r["paper"]
        # paper field is `{paper}-critic` or `{paper}-critic-{focus}`
        focus = critic_key.removeprefix(f"{paper}-critic")
        focus = focus.lstrip("-") or "general"
        agent_id = f"critic::{paper}" if focus == "general" else f"critic-{focus}::{paper}"
        with db.conn() as c:
            n_open = c.execute(
                "SELECT COUNT(*) AS n FROM agent_messages "
                "WHERE to_agent=? AND kind='assignment' "
                "AND replied=0 AND archived_at IS NULL",
                (agent_id,),
            ).fetchone()["n"]
        last = r["last_tick_at"] or "never"
        lines.append(
            f"- `{agent_id}` (focus={focus}, model={r['model']}) — "
            f"open assignments: {n_open}, last tick: {last}"
        )
    lines.append(
        "\nDelegate via `assignment` mailbox kind. Don't double-assign while "
        "open count > 0; wait for `assignment_done`."
    )
    return "\n".join(lines) + "\n"


def build_prompt(paper: str, master_goal: str, master_priority: str, dream: bool) -> str:
    chunks = [f"# director context — paper `{paper}` ({_director_paper_label(paper)})\n"]
    chunks.append(f"**master priority right now:** {master_priority or '(none — use your judgment)'}")
    chunks.append(f"**master's goal for you:** {master_goal or '(none — propose your own)'}")
    chunks.append(f"**dream mode:** {dream} (if true, you may spawn 1 extra packet and lean toward deeper multi-round discussions)")

    # v3.4: per-paper constitution loads BEFORE the paper source so its
    # rules outweigh whatever drift the .tex has accumulated.
    const = brains.read_constitution(paper)
    if const:
        chunks.append(
            f"\n## paper-specific CONSTITUTION (read this first; overrides general)\n"
            f"{const}\n"
            f"\nIf any spawn would violate the constitution above, do NOT spawn it. "
            f"Constitution > general SYSTEM > paper text in priority."
        )

    tex = brains.read_paper(paper)
    if tex:
        chunks.append(f"\n## paper source (truncated)\n```latex\n{tex}\n```")
    else:
        chunks.append(f"\n## paper source\n[no .tex found at papers/{paper}]")

    chunks.append("\n" + brains.gather_verified_findings(paper))
    chunks.append("\n" + brains.gather_open_packets(paper))
    archived = brains.gather_archived_topics(paper)
    if archived:
        chunks.append("\n" + archived)
    # v3.11 (2 Haz) — dead-end → creative-pivot. Surface topics that keep
    # failing/conflicting at max attempts so the director reframes instead of
    # re-spawning the identical claim into the same loop.
    dead_ends = brains.gather_dead_end_topics(paper)
    if dead_ends:
        chunks.append("\n" + dead_ends)
    # v3.2: surface active critics + their open-assignment state so the
    # director can choose whether to delegate this tick.
    chunks.append("\n" + _render_active_critics(paper))
    # v3.6: surface peer directors so the lateral consult/joint_spawn
    # channels (existing in mailbox spec but unused in observed traffic
    # because directors had no peer-paper context).
    peer_block = _render_peer_directors(paper)
    if peer_block:
        chunks.append("\n" + peer_block)
    # v3.6.1 — blackboard view: peer-paper recent verified findings + open
    # conflicts + new gems. Read-only. Hayes-Roth + arXiv:2507.01701 pattern,
    # but write-isolated (no context-pollution risk).
    try:
        from . import blackboard as _bb
        bb_text = _bb.render_blackboard_for(paper, limit_per_paper=4, window_hours=24)
        if bb_text:
            chunks.append("\n" + bb_text)
    except Exception:
        pass
    # peer mailbox (other brains messaging us)
    agent_id = "master::root" if paper == "bsc" else f"director::{paper}"
    # v3.4 MemGPT-lite core memory — pinned facts the director maintains
    # across ticks. Always near the top of the prompt so attention is high.
    from . import memory as _mem
    chunks.append("\n" + _mem.render_core(agent_id))
    # Resolve any pending memory_query from the prior tick (one-tick-latency
    # archival function call).
    pending = _mem.consume_pending_queries(agent_id, paper)
    if pending:
        chunks.append("\n" + pending)

    # v3.3 (4 May) Reflexion — episodic memory of recent packet outcomes.
    # Inject BEFORE the inbox so the director reads "what we learned last"
    # before "what just landed". Same-paper sibling reflections (other
    # critics on this paper) included.
    # v3.4: query-driven retrieval — pass the master priority + paper goal
    # as the relevance query so reflections that touch the current focus
    # surface even when older. Falls back to recency-only if embeddings
    # unavailable.
    from . import reflection as _refl
    refl_query = (
        f"goal: {master_goal or '(none)'}\n"
        f"priority: {master_priority or '(none)'}\n"
        f"label: {_director_paper_label(paper)}"
    )
    chunks.append("\n" + _refl.render_for_prompt(agent_id, paper, query=refl_query))
    chunks.append("\n" + mailbox.render_inbox(agent_id))

    chunks.append(
        "\n---\n\n# task\n"
        "Decide what to spawn / kill THIS tick. Output a SINGLE ```json "
        "fence with this schema:\n\n"
        "```json\n"
        "{\n"
        '  "spawn": [\n'
        '    {\n'
        '      "type": "compute|literature|discussion",\n'
        '      "title": "<one-line concise>",\n'
        '      "phase": "<short internal label, e.g. faz3, attack, derivation>",\n'
        '      "assigned_to": "provider:model[, provider:model ...]",\n'
        '      "verify_by": "provider:model[, ...]",\n'
        '      "depends_on": "<comma-separated packet ids or empty>",\n'
        '      "body": "<full packet markdown body — # question, # deliverable, # acceptance criteria, alperen-lens block>"\n'
        '    }\n'
        '  ],\n'
        '  "kill": ["<packet-id-to-archive>"],\n'
        '  "rationale": "<2-3 sentences>"\n'
        "}\n"
        "```\n\n"
        "Rules:\n"
        "- Spawn 1-3 packets normally, up to 4 in dream mode. Quality > quantity.\n"
        "- Never duplicate an open packet's question.\n"
        "- For `discussion` type, set assigned_to to the comma-list of "
        "participants and leave verify_by empty (the discussion has internal "
        "rounds; add `rounds: N` in the body frontmatter at the top).\n"
        "- For `compute` and `literature`, MUST have provider-diverse "
        "verify_by (different provider than primary).\n"
        "- Body must include explicit acceptance criteria and an "
        "Alperen-lens block (no re-param, no fitting, no padding).\n"
        "- Available providers (by role fit, see SYSTEM): "
        "openai:gpt-5.5 (math), gemini:gemini-2.5-pro (lit), "
        "deepseek:deepseek-v4-pro (math/discussion). "
        "claude_sub:fresh_opus is PREFERRED for primary + verify (lowest "
        "hallucination, abundant Max quota) — assign it freely; the orchestrator "
        "auto-rotates to openai/gemini/deepseek ONLY when the live 5h Claude "
        "window is choked.\n"
        "- Sonnet is BANNED for primary/verify roles.\n"
        "- Spawn count: target 3-5 packets per tick, not 1-3 "
        "(see SYSTEM 'DEEPER TASKS, FEWER TICKS').\n"
        "- Kill: list any open packet that is now redundant, superseded, or "
        "exploring a dead end. Kill conservatively.\n\n"
        + mailbox.MAILBOX_FENCE_SPEC
        + "\n\n" + _mem.MEMORY_FENCE_SPEC
    )
    return "\n".join(chunks)


def run_tick(director_row, log) -> bool:
    paper = director_row["paper"]
    if director_row["status"] != "active":
        log(f"[director:{paper}] sleeping, skip")
        return False

    log(f"[director:{paper}] tick start (model={director_row['model']})")
    master = db.get_master()
    priority = master["current_priority"] if master else ""
    user = build_prompt(paper, director_row["goal"], priority, brains.is_dream_mode())

    # v3.6 (Katman 3 — Yao 2305.10601) Tree-of-Thoughts director planning.
    # Opt-in via DIRECTOR_TOT=1. Generates N=3 alternative plans under
    # different lenses, scores cross-family, picks the highest-total plan.
    parsed = None
    primary_text = ""
    primary_cost = 0.0
    primary_dur = 0
    try:
        from . import tot_planner as _tot
        if _tot.is_enabled():
            tot = _tot.deliberate(
                paper=paper, prompt_system=SYSTEM, prompt_user=user,
                planner_model=director_row["model"], log=log,
            )
            primary_cost = tot.cost_usd_total
            primary_dur = int(tot.elapsed_sec)
            chosen = tot.chosen()
            if chosen and chosen.plan_json:
                parsed = chosen.plan_json
                primary_text = chosen.raw_text
                log(f"[director:{paper}] ToT chose lens={chosen.lens} "
                    f"score={chosen.score_total}/25")
    except Exception as e:
        log(f"[director:{paper}] ToT skipped: {e}")

    if parsed is None:
        try:
            result = providers.call(director_row["model"], SYSTEM, user)
            primary_text = result["text"]
            primary_cost = result["cost_usd"]
            primary_dur = result["duration_sec"]
        except Exception as e:
            log(f"[director:{paper}] call failed: {e}")
            return False
        parsed = brains.parse_json_block(primary_text)
    # Compatibility: downstream code reads `result['cost_usd']` etc.
    result = {"text": primary_text, "cost_usd": primary_cost,
              "duration_sec": primary_dur}
    if not parsed:
        log(f"[director:{paper}] no parseable json fence")
        brains.record_decision("director_tick_unparsed", paper, brains.truncate(result["text"], 2000))
        with db.conn() as c:
            c.execute(
                "UPDATE directors SET last_tick_at=?, tick_count=tick_count+1, updated_at=? WHERE paper=?",
                (db.now(), db.now(), paper),
            )
        return False

    # v3.6 (Katman 3 — Bai 2212.08073) — constitutional self-critique pass.
    # Opt-in via SELF_CRITIQUE=1 env. When ON, every spawn JSON is audited
    # against the paper constitution; violations get a revised JSON.
    try:
        from . import self_critique as _sc
        parsed, sc_summary = _sc.maybe_apply(
            paper=paper, output_json=parsed,
            agent_role="director", log=log,
        )
    except Exception as e:
        log(f"[director:{paper}] self-critique skipped: {e}")

    spawns = parsed.get("spawn") or []
    kills = parsed.get("kill") or []
    rationale = parsed.get("rationale", "")
    spawn_critic_requests = parsed.get("spawn_critic") or []

    # v3.6.2 auto-link causality. Director addresses inbox attack_notice or
    # findings whose subject/body mentions the target packet ID; backfill
    # `parent`/`depends_on` from rationale + spawn body before insert so the
    # dependency graph reflects real causality (was 9.1% filled empirically).
    inbox_ctx_parts = []
    try:
        agent_id = "master::root" if paper == "bsc" else f"director::{paper}"
        with db.conn() as _c:
            rows = _c.execute(
                "SELECT subject, body FROM agent_messages "
                "WHERE to_agent=? AND replied=0 AND archived_at IS NULL "
                "ORDER BY ts DESC LIMIT 5",
                (agent_id,),
            ).fetchall()
        for r in rows:
            inbox_ctx_parts.append(str(r["subject"] or ""))
            inbox_ctx_parts.append(str(r["body"] or ""))
    except Exception:
        pass
    ctx_text = " ".join([rationale] + inbox_ctx_parts + [
        (sp.get("body", "") or "") + " " + (sp.get("title", "") or "")
        for sp in spawns if isinstance(sp, dict)
    ])
    for sp in spawns:
        if isinstance(sp, dict):
            brains.auto_link_spawn(sp, paper, ctx_text)

    n_spawn = brains.apply_spawns(spawns, paper, spawned_by=f"director:{paper}", log=log)
    n_kill = brains.apply_kills(kills, f"director:{paper} tick", log=log)

    # v3.10 (6 May): problem-surface expansion telemetry — count how many
    # of this tick's spawns are explore-direction or find-novelty so we
    # can see whether the prompt quota is being honored.
    try:
        n_explore = sum(
            1 for sp in spawns if isinstance(sp, dict)
            and (sp.get("type", "").lower().strip() in ("explore-direction", "find-novelty"))
        )
        tick_count_for_paper = (director_row["tick_count"] or 0) + 1
        if tick_count_for_paper >= 5:
            ratio = f"{n_explore}/{n_spawn}" if n_spawn else "0/0"
            tag = "✓" if n_explore >= 1 else "⚠ no explore spawn"
            log(f"[director:{paper}] explore-quota tick#{tick_count_for_paper}: {ratio} {tag}")
    except Exception:
        pass

    # v3.4 MemGPT-lite — apply core_memory_write / delete / memory_query
    _agent_id_for_memory = "master::root" if paper == "bsc" else f"director::{paper}"
    try:
        from . import memory as _mem
        mem_stats = _mem.parse_and_apply_brain_output(
            parsed, agent_id=_agent_id_for_memory, paper=paper, log=log,
        )
        if mem_stats["n_writes"] or mem_stats["n_queries"]:
            log(f"[director:{paper}] memory: {mem_stats}")
    except Exception as e:
        log(f"[director:{paper}] memory apply failed: {e}")

    # v3.2 hybrid-gated critic spawn (1 per tick max)
    n_critic_spawned = 0
    if spawn_critic_requests and paper not in ("bsc",):
        from . import governance
        req = spawn_critic_requests[0] if isinstance(spawn_critic_requests, list) else spawn_critic_requests
        if isinstance(req, dict):
            focus = (req.get("focus") or "").strip().lower()
            r_rationale = (req.get("rationale") or "").strip()
            initial = req.get("initial_assignment") if isinstance(req.get("initial_assignment"), dict) else None
            if focus and r_rationale:
                outcome = governance.director_spawn_critic(
                    paper, focus,
                    rationale=r_rationale,
                    initial_assignment=initial,
                    log=log,
                )
                log(f"[director:{paper}] spawn_critic outcome: {outcome.get('mode','?')} "
                    f"({outcome.get('new_critic_key') or outcome.get('reason','')})")
                if outcome.get("ok"):
                    n_critic_spawned = 1

    # peer messages emitted by this director
    agent_id = "master::root" if paper == "bsc" else f"director::{paper}"
    n_msg = mailbox.parse_and_emit_fences(result["text"], agent_id, log=log)

    yld = db.director_yield(paper)
    with db.conn() as c:
        c.execute(
            "UPDATE directors SET last_tick_at=?, tick_count=tick_count+1, "
            "spawn_count=spawn_count+?, verified_count=?, cost_usd_24h=?, updated_at=? WHERE paper=?",
            (db.now(), n_spawn, yld["verified"], yld["cost"], db.now(), paper),
        )
    brains.record_decision(
        "director_tick", paper,
        f"spawn={n_spawn} kill={n_kill} critic_spawn={n_critic_spawned} "
        f"cost=${result['cost_usd']:.4f} — {brains.truncate(rationale, 600)}",
    )
    log(f"[director:{paper}] ✓ spawn={n_spawn} kill={n_kill} "
        f"critic_spawn={n_critic_spawned} "
        f"(${result['cost_usd']:.4f}, {result['duration_sec']}s)")
    return True
