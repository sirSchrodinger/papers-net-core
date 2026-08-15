"""Worker queue drain — runs primary + verify rounds for ready packets.

Extracted from bin/dispatch so both bin/dispatch and bin/tick can call it.
Status flow: pending → running → primary_done → verifying → verified|conflict|failed
"""
from __future__ import annotations

import json
import os
import re
import traceback
from pathlib import Path

from . import db, providers, discussion, utils, events as ev, usage, mailbox

ROOT = Path(__file__).resolve().parent.parent
SHARED_MEM_THRESHOLD_MB = 2048

# v3.7 (5 May): Faz 1 — auto-fire CLI-only modules from worker pipeline.
# Default ON but rate-capped via daily ceilings; .env can flip OFF.
# JURY    : PoLL attribution check after programmatic cite-verify pass
#           (closes OpenScholar 78-90% citation hallucination on
#           content-level: paper exists but does it support the claim?)
# PAL     : Program-Aided numerical re-execute on detected numerical claims
#           (Sakana v1's #1 failure mode, closed by sympy round-trip).
JURY_AUTO = os.getenv("JURY_AUTO", "1") == "1"
JURY_DAILY_CAP = int(os.getenv("JURY_DAILY_CAP", "30"))
JURY_PER_PACKET_CAP = int(os.getenv("JURY_PER_PACKET_CAP", "3"))
PAL_AUTO = os.getenv("PAL_AUTO", "1") == "1"
PAL_DAILY_CAP = int(os.getenv("PAL_DAILY_CAP", "40"))
# COVE: 5-Q fresh-thread audit; pahalı (~$0.15/draft, 5 verify call). Opt-in.
COVE_AUTO = os.getenv("COVE_AUTO", "0") == "1"
COVE_DAILY_CAP = int(os.getenv("COVE_DAILY_CAP", "10"))
# SELFCHECK: N×M sample-judge consistency; çok pahalı. Opt-in.
SELFCHECK_AUTO = os.getenv("SELFCHECK_AUTO", "0") == "1"
SELFCHECK_DAILY_CAP = int(os.getenv("SELFCHECK_DAILY_CAP", "8"))
# LEAN: local 0.5s skeleton check; default ON. Type error → conflict.
LEAN_AUTO = os.getenv("LEAN_AUTO", "1") == "1"
LEAN_DAILY_CAP = int(os.getenv("LEAN_DAILY_CAP", "60"))
# DIMCHECK: local SI-dimension scan, sub-millisecond, $0. Default ON.
# Faz 2 Tier A — physics-paper unique vulnerability (E = mℏ instead of E = mℏω
# style bugs). Conservative: never flags unknown symbols, only flags when
# both sides resolve to non-equal dimensions. Daily cap loose because cheap.
DIMCHECK_AUTO = os.getenv("DIMCHECK_AUTO", "1") == "1"
DIMCHECK_DAILY_CAP = int(os.getenv("DIMCHECK_DAILY_CAP", "200"))
DIMCHECK_MIN_MISMATCHES = int(os.getenv("DIMCHECK_MIN_MISMATCHES", "1"))
# SMT (Z3) inequality verifier — local 1-3ms per claim, $0. Default ON.
# Conservative: counterexamples are soft-warn (not hard conflict) since
# free-symbol claims can produce false positives (Δ-style modifier symbols
# treated as independent variables).
SMT_AUTO = os.getenv("SMT_AUTO", "1") == "1"
SMT_DAILY_CAP = int(os.getenv("SMT_DAILY_CAP", "200"))
SMT_TIMEOUT_MS = int(os.getenv("SMT_TIMEOUT_MS", "2000"))


def _calls_today(decision_type: str) -> int:
    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM master_decisions "
            "WHERE decision_type=? AND julianday('now') - julianday(ts) <= 1.0",
            (decision_type,),
        ).fetchone()
    return row["n"] if row else 0


# v3.9.4 (8 Jul): patterns were literal-hyphen substrings ('review-abstract')
# but real director titles read 'review: Abstract compact-signature…', so the
# jury / CoVe / min-verifier gates silently skipped them. Now compiled regexes
# tolerant to space/colon/underscore/hyphen separators (title is lowercased by
# the caller, so patterns stay lowercase). Conservative: title-only matching,
# no semantic guessing.
_HS_SEP = r"[\s:_\-]*"
_HIGH_STAKES_TITLE_PATTERNS = tuple(re.compile(p) for p in (
    rf"review{_HS_SEP}abstract",
    rf"review{_HS_SEP}intro",
    rf"review{_HS_SEP}conclusion",
    rf"find{_HS_SEP}novelty",
    rf"verify{_HS_SEP}citation",
    rf"verify{_HS_SEP}cite",
    r"theorem",
    r"closed[\s_\-]?form",
    rf"section{_HS_SEP}write",
    rf"address{_HS_SEP}critic",
))


def _is_high_stakes_packet(packet) -> bool:
    """Heuristic: is this packet worth a $0.03 jury attribution check?
    Match against title prefix/contains. Theorem statements, intro/abstract/
    conclusion section writes, novelty claims, address-critic responses.
    NOTE: packet may be a sqlite3.Row (no .get()) — use direct key access."""
    try:
        title = (packet["title"] or "").lower()
    except (KeyError, IndexError, TypeError):
        return False
    return any(pat.search(title) for pat in _HIGH_STAKES_TITLE_PATTERNS)


def _min_verifiers_required(packet) -> int:
    """v3.9.4 (8 Jul): enforce models.yaml verify_policy.high_stakes_min_verifiers.
    Declared in the policy since v3 but never enforced in code — high-stakes
    packets settled 'verified' with 0-1 verify runs. Returns the floor for
    high-stakes packets (type in verify_policy.high_stakes_types, OR title
    matching _HIGH_STAKES_TITLE_PATTERNS), 0 for everything else. Policy is
    read from models.yaml at call time; safe default floor is 2."""
    try:
        vp = (providers.load_models() or {}).get("verify_policy") or {}
    except Exception:
        vp = {}
    raw_types = vp.get("high_stakes_types") or [
        "closed_form", "citation_check", "numerical_coincidence", "theorem"]
    # Normalize hyphen/underscore so 'closed-form' packet rows match 'closed_form'.
    hs_types = {str(t).strip().lower().replace("-", "_") for t in raw_types}
    try:
        ptype = (packet["type"] or "").strip().lower().replace("-", "_")
    except (KeyError, IndexError, TypeError):
        ptype = ""
    if ptype not in hs_types and not _is_high_stakes_packet(packet):
        return 0
    try:
        return max(0, int(vp.get("high_stakes_min_verifiers", 2)))
    except (TypeError, ValueError):
        return 2


_CITE_KEY_RE = re.compile(r"\\cite[a-z]*\{([^}]+)\}")


def _extract_cite_context(text: str, key: str, *, window: int = 280) -> str:
    """Return a chunk of text around the first \\cite{key} occurrence — used as
    the 'claim being made' input for jury attribution check."""
    for m in _CITE_KEY_RE.finditer(text):
        keys = [k.strip() for k in m.group(1).split(",")]
        if key in keys:
            start = max(0, m.start() - window)
            end = min(len(text), m.end() + 60)
            return text[start:end]
    return ""


_NUM_TRIGGER_RE = re.compile(
    r"(?:=|\\approx|≈|\\sim)\s*[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?"
    r"|\\frac\{[^}]+\}\{[^}]+\}|\\sqrt\{[^}]+\}|\\int|\\sum|\\hbar|\\pi|\\omega"
)

# v3.7 (5 May): Self-citation guard. Stand-alone arXiv papers must not cite
# the parallel Alperen Uğur Erden papers. Pattern matches author-field strings
# in bibitem entries (case-insensitive). Triggers conflict before programmatic
# verify so the cite never gets to "verified".
_SELF_CITE_AUTHOR_PATTERNS = (
    "erden",          # surname (covers A. Erden, A. U. Erden, Erden, A.U.)
    "alperen u",      # first name + initial (avoids generic 'alperen')
)


def _bibitem_is_self_cite(entry) -> bool:
    raw = (getattr(entry, "raw", "") or "").lower()
    if not raw:
        return False
    for pat in _SELF_CITE_AUTHOR_PATTERNS:
        if pat in raw:
            return True
    return False


_THEOREM_RE = re.compile(
    r"\\begin\{(?:theorem|lemma|proposition|corollary)\*?\}(.*?)\\end\{(?:theorem|lemma|proposition|corollary)\*?\}",
    re.DOTALL,
)


def _detect_theorem_statement(text: str) -> str | None:
    """Find the first \\begin{theorem|lemma|...} block. Strip LaTeX so the
    Lean skeleton's stub_proof body has a NL comment of the claim."""
    m = _THEOREM_RE.search(text)
    if not m:
        return None
    body = m.group(1).strip()
    if not body or len(body) > 1200:
        return None
    return body


def _detect_numerical_claim(text: str) -> str | None:
    """Find one short, testable numerical sentence — first match wins."""
    sentences = re.split(r"(?<=[\.\!\?])\s+", text)
    for s in sentences:
        s = s.strip()
        if not (40 <= len(s) <= 380):
            continue
        # Must have an equality OR an arithmetic-looking operator AND a math token.
        if not _NUM_TRIGGER_RE.search(s):
            continue
        # Filter out pure prose: require either a number after = / ≈, or two math tokens.
        eq_num = re.search(r"(?:=|\\approx|≈)\s*[-+]?\d", s)
        math_tokens = len(re.findall(r"\\(?:frac|sqrt|int|sum|hbar|pi|omega|alpha|beta|gamma|nabla|partial)", s))
        if eq_num or math_tokens >= 2:
            return s
    return None


def load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def read_packet_prompt(prompt_path: str) -> tuple[str, str]:
    import frontmatter
    post = frontmatter.load(ROOT / prompt_path)
    return post.metadata.get("system_prompt", ""), post.content


# v3.3 (4 May): Verbalized confidence + abstain.
# Reference: Tian et al. "Just Ask for Calibration" (arXiv:2305.14975, EMNLP 2023).
# Verbalized confidence from RLHF models is BETTER calibrated than internal
# logit-prob — ECE relative ~50% reduction. Just appending this to every
# system prompt forces the discipline at the lowest cost.
#
# We require:
#   - one of {LOW, MEDIUM, HIGH}
#   - a one-sentence reason that is FALSIFIABLE (not "I think it's correct"
#     but "consistent with eqn X" or "could not verify constant Y")
#   - explicit ABSTAIN handling: if the model would otherwise produce a guess
#     for a section it cannot ground, it must instead emit an `## abstain`
#     block describing what it would need to answer.
# Critic checks for the block and flags missing/inconsistent confidence.
CONFIDENCE_DISCIPLINE = (
    "\n\n## verbalized confidence (REQUIRED — output discipline v3.3)\n"
    "Your reply MUST end with EITHER a `## confidence` block OR a `## abstain` "
    "block. No exceptions.\n\n"
    "  ```\n"
    "  ## confidence\n"
    "  level: <LOW | MEDIUM | HIGH>\n"
    "  reason: <ONE falsifiable sentence — cite which equation, source, or\n"
    "          internal cross-check makes you this certain. \"I am sure\"\n"
    "          is NOT acceptable; \"matches sympy expansion in step 3\" IS.>\n"
    "  caveats: <optional — any specific number/claim you are NOT certain of>\n"
    "  ```\n\n"
    "  Or, if the question cannot be answered with the evidence at hand:\n\n"
    "  ```\n"
    "  ## abstain\n"
    "  what_i_would_need: <minimal evidence/derivation/citation that would\n"
    "                       let you answer next round>\n"
    "  partial: <any partial result you DID derive, or empty>\n"
    "  ```\n\n"
    "Sycophancy guard: a HIGH confidence with a vague reason is auto-flagged "
    "by the critic and downgrades to LOW. Pad-padded confidence is worse "
    "than honest LOW. If the answer is wrong but you say HIGH, that is the "
    "single worst failure mode — it propagates into the paper. Prefer "
    "ABSTAIN over a low-quality guess."
)


def _looks_partial(primary_text: str) -> tuple[bool, str]:
    """Detect half-derivation / abstained / truncated primary outputs.
    Returns (is_partial, reason). Conservative — false positives hurt more
    than false negatives here because the LLM is upstream of human review."""
    import re as _re
    from collections import Counter
    if not primary_text or not primary_text.strip():
        return True, "empty primary"
    pt = primary_text
    if _re.search(r'^\s*##\s*abstain\b', pt, _re.MULTILINE | _re.IGNORECASE):
        return True, "abstain block"
    # Explicit truncation / continuation markers from the LLM
    if _re.search(r'\[(?:TRUNCATED|truncated|continued|cut off|incomplete|to be continued|fix me|TODO)\]', pt, _re.IGNORECASE):
        return True, "truncation marker"
    # Unmatched LaTeX environments
    begins = _re.findall(r'\\begin\{([^}]+)\}', pt)
    ends = _re.findall(r'\\end\{([^}]+)\}', pt)
    if Counter(begins) != Counter(ends):
        diff = Counter(begins) - Counter(ends)
        diff2 = Counter(ends) - Counter(begins)
        return True, f"unbalanced LaTeX env (extra begin {dict(diff)} / extra end {dict(diff2)})"
    # Unbalanced dollar math: every $...$ or $$...$$ must close. An odd
    # count of single-$ markers (after subtracting double-$) means a math
    # mode was opened and never closed — almost always a truncation.
    n_dd = pt.count("$$")
    n_single = pt.count("$") - 2 * n_dd
    if n_single % 2 != 0:
        return True, "unbalanced $...$ math (odd count)"
    if n_dd % 2 != 0:
        return True, "unbalanced $$...$$ math (odd count)"
    # Short output that explicitly punts. We only fire if the trailing
    # tokens of the body itself are "...", "etc.", or "and so on" — bare
    # mid-text "..." inside a citation like "[1, 2, ...]" is fine.
    stripped = pt.strip()
    tail = stripped[-80:]
    if len(stripped) < 220 and _re.search(
        r'(\.{3,}\s*$|\betc\.\s*$|\band so on\b\.?\s*$)',
        tail, _re.IGNORECASE,
    ):
        return True, "short reply ending in ellipsis/etc"
    # "I cannot / I am unable" combined with short output
    if len(pt.strip()) < 600 and _re.search(
        r'\b(I cannot complete|I am unable to|cannot complete this|insufficient (?:information|data)|need more (?:context|information))\b',
        pt, _re.IGNORECASE,
    ):
        return True, "explicit cannot-complete"
    return False, ""


def _attach_lit_context(packet, user: str, log) -> str:
    """For literature packets: hit Semantic Scholar / INSPIRE / OpenAlex /
    arXiv with a query derived from the packet, then prepend the top
    retrieved papers as grounded context. Failures are non-fatal — the
    LLM falls back to its training memory."""
    try:
        from lib import lit_search
    except Exception as e:
        log(f"  [lit-prefetch] import failed: {e}")
        return user
    # packet may be sqlite3.Row (no .get()); use [] indexing safely.
    def _field(name: str) -> str:
        try:
            v = packet[name]
        except (KeyError, IndexError):
            return ""
        return (v or "").strip() if isinstance(v, str) else ""
    query = _field("title")
    if not query:
        query = _field("phase").replace("-", " ").strip()
    if not query:
        return user
    try:
        papers = lit_search.search_by_topic(query, n=8)
    except Exception as e:
        log(f"  [lit-prefetch] search failed: {e}")
        return user
    if not papers:
        log(f"  [lit-prefetch] no results for {query!r}")
        return user
    context = lit_search.format_for_prompt(papers, max_abstract_chars=400)
    log(f"  [lit-prefetch] {len(papers)} papers retrieved for {query[:60]!r}")
    return (
        "## Grounded prior-art (auto-retrieved, treat as primary source)\n\n"
        f"Query: `{query}`\n\n"
        f"{context}\n\n"
        "Cite by arXiv ID or DOI when relevant. If your claim contradicts "
        "any of these abstracts, address it explicitly. If a relevant paper "
        "is missing from this list, say so — do not invent references that "
        "weren't retrieved.\n\n"
        "---\n\n"
    ) + user


def _attach_discipline(system: str) -> str:
    """Append the v3.3 discipline suffix once. Idempotent."""
    if not system:
        return CONFIDENCE_DISCIPLINE.lstrip()
    if "## verbalized confidence" in system or "## confidence" in system:
        out = system
    else:
        out = system + CONFIDENCE_DISCIPLINE
    if "## verifact-cot" not in out.lower():
        out = out + VERIFACT_COT_DISCIPLINE
    return out


# v3.8 (5 May, Faz 2 Tier A): VeriFact-CoT (arXiv:2509.05741) — verify
# claims atomically INSIDE the chain of thought before stating them. No
# extra LLM call: just a prompt patch that forces the worker to break
# down each citation/numerical claim into (1) state, (2) cross-check
# against a known fact / cited source / internal calc, (3) only then
# write it. Targets the systemic citation-hallucination failure that
# our post-hoc PoLL jury catches AFTER the fact.
VERIFACT_COT_DISCIPLINE = (
    "\n\n## VeriFact-CoT (REQUIRED — citation discipline, v3.8)\n"
    "Reference: arXiv:2509.05741 (VeriFact-CoT). Every citation, "
    "numerical claim, or named-result invocation in your reply MUST go "
    "through this 3-step in-line verification BEFORE you commit it to the "
    "final answer:\n\n"
    "  1. **State** — write the claim as you would normally\n"
    "      (e.g. \"Pinney 1950 superposition is AC - B² = c\").\n"
    "  2. **Cross-check** — IMMEDIATELY in the next paragraph, audit it:\n"
    "       - For citations: does the cited paper's actual content support\n"
    "         this claim (not just the title)? Is the year, journal, page\n"
    "         range correct? If you are extrapolating from training-time\n"
    "         knowledge, mark it `(unverified bibliographic detail)`.\n"
    "       - For numerical results: re-derive the constant in 1-2\n"
    "         lines OR mark `(unverified numerical constant)`.\n"
    "       - For named theorems: state the standard formulation and\n"
    "         confirm yours matches it.\n"
    "  3. **Commit or retract** — if the cross-check passes, write the\n"
    "      finalized form. If you found a discrepancy, write the corrected\n"
    "      claim AND a one-line note explaining the correction.\n\n"
    "Skipping the cross-check step is the worst failure mode for a\n"
    "physics paper — citations propagate into bibtex unchanged, where\n"
    "they trigger arXiv/CrossRef/INSPIRE programmatic verify, the PoLL\n"
    "attribution jury, and Lean type-checks. Catching errors at the\n"
    "writing stage is 10× cheaper than fixing them in revise rounds.\n\n"
    "When in doubt: ABSTAIN (use the `## abstain` block above) rather\n"
    "than commit a citation you cannot cross-check."
)


def write_finding(packet_id: str, role: str, idx: int, target: str,
                  paper: str, phase: str, text: str) -> str:
    safe_target = target.replace(":", "-").replace("/", "-")
    rel = f"findings/{paper}/{phase or '_'}/{packet_id}-{role}-{idx}-{safe_target}.md"
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    header = f"# {packet_id} :: {role}#{idx} :: {target}\n\n"
    p.write_text(header + text)
    return rel


def _notify_director(packet, status: str, verdicts, primary_path: str | None, log) -> None:
    """v3.1 (3 May akşam) — close the intra-cluster vertical channel.

    Workers were silent toward their paper's director; the only signal was a
    DB status flip. Now: at every verify settle (verified or conflict) we
    emit a `finding` mailbox from worker::{paper} → director::{paper} so the
    director sees its own packet stream as conversation, not background work.
    Cap-exempt (see mailbox._emit).

    v3.3 (4 May): the same hook also fires Reflexion (lib.reflection) so the
    spawning agent gets a one-line lesson written to agent_reflections.
    Best-effort — never blocks settlement."""
    pid = packet["id"]
    paper = packet["paper"]
    title = (packet.get("title") if isinstance(packet, dict) else packet["title"]) or pid
    head = ""
    if primary_path:
        try:
            text = (ROOT / primary_path).read_text()
            head = text[:600].replace("\n", " ").strip()
        except Exception:
            pass
    body_lines = [
        f"packet {pid} settled: {status}",
        f"verdicts: {verdicts}",
    ]
    if head:
        body_lines.append(f"primary head: {head[:500]}")
    try:
        mailbox.emit(
            from_agent=f"worker::{paper}",
            to_agent=f"director::{paper}",
            kind="finding",
            subject=f"{pid}: {status}",
            body="\n".join(body_lines),
            priority="high" if status == "conflict" else "normal",
            refs=[pid],
        )
    except Exception as e:
        log(f"  [notify] {pid} → director::{paper} failed: {e}")

    # v3.3 Reflexion write — best-effort, fully isolated from settlement path
    try:
        from . import reflection
        reflection.reflect_on_packet_settle(
            packet=packet, paper=paper, outcome=status,
            verdicts=verdicts, primary_head=head, log=log,
        )
    except Exception as e:
        log(f"  [reflexion] {pid} skipped: {e}")


FALLBACK_BY_PROVIDER = {
    # 2026-07-10 (ev-server): NO routine fallback may land on the PAID deepseek leg — the
    # old claude_sub/openai -> deepseek routing is the 4-Jul 295-failed-run drain pattern,
    # and on a $2 balance one choke event can pour primary_compute onto the paid API. Route
    # choked free subs to the OTHER free sub instead; deepseek is never a fallback target.
    "claude_sub": "openai:gpt-5.5",       # was deepseek:deepseek-v4-pro
    "openai":     "claude_sub:fresh_opus", # was deepseek:deepseek-v4-pro
    "gemini":     "openai:gpt-5.5",
    "deepseek":   "claude_sub:fresh_opus",
}

# 2026-07-10 (ev-server): ordered cross-family verify_high candidates used to TOP UP a
# packet's verifier set when it would otherwise dead-end at the min-verifier floor. Many
# old packets were spawned with a single verifier (verify_by=claude_sub:fresh_opus); the
# 8-Jul min-2 floor then loops them in 'insufficient_verifiers' conflict forever. With 3-4
# live families we add a 2nd verifier from a DIFFERENT family (skipping choked/gated ones),
# preserving the cross-family quality bar instead of lowering it. deepseek is last (gated
# off-peak). Free families first so top-up never spends money when a free family is available.
VERIFY_TOPUP_CANDIDATES = [
    "openai:gpt-5.5",
    "gemini:gemini-3.1-pro",
    "claude_sub:fresh_opus",
    "deepseek:deepseek-v4-pro",
]


# 2026-06-24: experiment packets carry a self-contained Python script that the worker
# executes in the bubblewrap sandbox (lib/experiment.py); the REAL results.json is appended
# to the finding so the cross-family verifier checks measured numbers against the body's
# ACCEPT-IF line. `-gpu` suffix (or 'gpu' in the title) routes to the NVIDIA GPU.
EXPERIMENT_TYPES = {"experiment", "experiment-gpu", "compute-run"}


def _extract_python_code(text: str) -> str:
    """Pull the largest fenced python block from an LLM finding (for experiment packets)."""
    blocks = re.findall(r"```(?:python|py)\s*\n(.*?)```", text or "", re.DOTALL)
    if not blocks:
        blocks = re.findall(r"```\s*\n(.*?)```", text or "", re.DOTALL)  # bare-fence fallback
    return max(blocks, key=len).strip() if blocks else ""


def _run_experiment_packet(packet, result, ptype, log) -> None:
    """Extract the script from the LLM finding, run it in the sandbox (GPU if requested),
    and append the executed results to result['text'] for the verifier."""
    code = _extract_python_code(result.get("text", ""))
    if not code:
        result["text"] += "\n\n## executed-experiment\n[no python block found — nothing to run]\n"
        log("  [experiment] no python block in finding")
        return
    try:
        title = packet["title"] or ""
    except (KeyError, IndexError):
        title = ""
    gpu = ptype.endswith("-gpu") or ("gpu" in title.lower())
    from . import experiment as _exp
    exp = _exp.run_experiment(code, gpu=gpu, timeout=600)
    summary = {k: exp.get(k) for k in
               ("ok", "exit_code", "timed_out", "wall_s", "results", "artifacts", "provenance")}
    result["text"] += ("\n\n## executed-experiment\n```json\n"
                       + json.dumps(summary, indent=2) + "\n```\n")
    if not exp.get("ok") and exp.get("stderr_tail"):
        result["text"] += f"\n[stderr tail]\n{exp['stderr_tail']}\n"
    log(f"  [experiment] ran gpu={gpu} ok={exp.get('ok')} "
        f"results={list((exp.get('results') or {}).keys())} wall={exp.get('wall_s')}s")


def _claim_transition(pid: str, new_status: str, expected: str,
                      bump_attempts: bool | None = None) -> bool:
    """v3.9.4 (8 Jul): atomic compare-and-set status claim. papers-tick
    (--dispatcher) and papers-dispatch are separate processes and db.claim_next
    is a bare SELECT — status only became 'running' later via set_status, so
    two ticks could execute the same packet (64 double-executed primaries,
    2 same-second pairs, one double-billed). The WHERE status=? guard makes
    the claim atomic: exactly one process gets rowcount==1; the loser must
    skip the packet. Mirrors db.set_status (same attempts bump on 'running')
    with the same connection pattern. bump_attempts=None keeps set_status
    semantics (bump iff new_status=='running'); the discussion path passes
    False because discussion.run_discussion's own set_status('running') still
    bumps once — net attempts per run stay unchanged."""
    if bump_attempts is None:
        bump_attempts = new_status == "running"
    with db.conn() as c:
        cur = c.execute(
            "UPDATE packets SET status=?, updated_at=?, attempts=attempts+? "
            "WHERE id=? AND status=?",
            (new_status, db.now(), 1 if bump_attempts else 0,
             pid, expected),
        )
        return cur.rowcount > 0


def run_primary(packet, log) -> bool:
    if packet["type"] == "discussion":
        # v3.9.4 (8 Jul): this early-return used to skip the atomic claim
        # entirely, so the pending→running double-claim race stayed open for
        # type='discussion' packets (discussion.run_discussion only does a
        # bare set_status). Claim first; the loser skips. bump_attempts=False:
        # run_discussion's own set_status('running') still bumps once.
        if not _claim_transition(packet["id"], "running", expected="pending",
                                 bump_attempts=False):
            log(f"[primary] {packet['id']} claim_lost — another process claimed it, skipping")
            return False
        return discussion.run_discussion(packet, write_finding, log)
    pid = packet["id"]
    target = packet["assigned_to"]
    prov, model = target.split(":", 1)
    # Usage-aware: if provider is choked, try a non-choked fallback first.
    # Only skip if both primary and fallback are choked.
    if usage.is_choked(prov):
        fb = FALLBACK_BY_PROVIDER.get(prov, "")
        if fb and ":" in fb:
            fb_prov = fb.split(":", 1)[0]
            if not usage.is_choked(fb_prov):
                log(f"[primary] {pid} REROUTE — {prov} choked, falling back to {fb}")
                target = fb
                prov, model = target.split(":", 1)
            else:
                u = usage.utilization(prov)
                log(f"[primary] {pid} SKIP — {prov} + fallback {fb_prov} both choked (util={u*100:.0f}%)")
                ev.emit("provider_circuit_open", paper=packet["paper"], packet_id=pid,
                        payload={"provider": prov, "utilization": round(u, 3)}, hot=True)
                return False
        else:
            u = usage.utilization(prov)
            log(f"[primary] {pid} SKIP — {prov} choked, no fallback (util={u*100:.0f}%)")
            ev.emit("provider_circuit_open", paper=packet["paper"], packet_id=pid,
                    payload={"provider": prov}, hot=True)
            return False
    # v3.9.4 (8 Jul): atomic claim — only the process that wins the
    # pending→running transition runs the packet (see _claim_transition).
    if not _claim_transition(pid, "running", expected="pending"):
        log(f"[primary] {pid} claim_lost — another process claimed it, skipping")
        return False
    log(f"[primary] {pid} → {target}")
    started = db.now()
    try:
        system, user = read_packet_prompt(packet["prompt_path"])
        system = _attach_discipline(system)
        upstream = utils.gather_upstream_context(packet)
        if upstream:
            user = upstream + user
        # Literature packets: pre-fetch grounded prior-art so the LLM
        # synthesises against real abstracts instead of training memory.
        # Use [] indexing — packet may be a sqlite3.Row which has no .get().
        try:
            ptype = packet["type"]
        except (KeyError, IndexError):
            ptype = ""
        if ptype == "literature":
            user = _attach_lit_context(packet, user, log)
        result = providers.call(target, system, user)
        if ptype in EXPERIMENT_TYPES:
            _run_experiment_packet(packet, result, ptype, log)
        rel = write_finding(pid, "primary", 0, target,
                            packet["paper"], packet["phase"], result["text"])
        db.add_run(pid, "primary", prov, model,
                   status="success", result_path=rel,
                   cost_usd=result["cost_usd"],
                   duration_sec=result["duration_sec"],
                   tokens_in=result.get("tokens_in", 0),
                   tokens_out=result.get("tokens_out", 0),
                   started_at=started)
        db.set_status(pid, "primary_done")
        ev.emit("packet_primary_done", paper=packet["paper"], packet_id=pid,
                payload={"provider": prov, "duration_sec": result["duration_sec"]})
        log(f"  ok primary in {result['duration_sec']}s cost=${result['cost_usd']:.4f}")
        return True
    except Exception as e:
        traceback.print_exc()
        db.add_run(pid, "primary", prov, model,
                   status="failed", error=str(e)[:1000],
                   started_at=started)
        # v3.9.4 (8 Jul 2026): provider-choke errors (quota window hit, empty
        # fallback wallet, 402/429) are NOT model failures — requeue WITHOUT
        # consuming an attempt. Before this, a codex-choke window with empty
        # deepseek/openrouter wallets permanently killed packets via
        # attempts_exhausted (36 openai runs died this way 01:00-02:00 today).
        _err = str(e).lower()
        if any(m in _err for m in ("usage limit", "requires more credits",
                                   "insufficient credits", "402", "429",
                                   "rate limit", "quota")):
            with db.conn() as c:
                c.execute("UPDATE packets SET status='pending', "
                          "attempts=MAX(attempts-1,0), updated_at=? WHERE id=?",
                          (db.now(), pid))
            log(f"  primary choked, requeued without attempt burn: {e}")
            return False
        if packet["attempts"] >= 2:
            db.set_status(pid, "failed")
            ev.emit("packet_failed", paper=packet["paper"], packet_id=pid,
                    payload={"reason": "attempts_exhausted", "error": str(e)[:200]}, hot=True)
            log(f"  fail primary permanently: {e}")
        else:
            db.set_status(pid, "pending")
            log(f"  fail primary (retry): {e}")
        return False


def run_verifies(packet, log) -> bool:
    pid = packet["id"]
    verifiers = [v.strip() for v in (packet["verify_by"] or "").split(",") if v.strip()]
    if not verifiers:
        # v3.9.4 (8 Jul): this empty-verify_by shortcut is the only path that
        # settles 'verified' with ZERO verify runs — the min-verifier floor
        # (verify_policy.high_stakes_min_verifiers) must gate it too.
        _min_req = _min_verifiers_required(packet)
        if _min_req > 0:
            db.set_status(pid, "conflict")
            ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                    payload={"reason": "insufficient_verifiers_high_stakes",
                             "n_verifiers": 0, "min_required": _min_req,
                             "surviving": []}, hot=True)
            log(f"  → conflict: 0 verifiers < high-stakes floor {_min_req}")
            _notify_director(packet, "conflict",
                             [f"insufficient_verifiers:0<{_min_req}"],
                             None, log)
            return False
        db.set_status(pid, "verified")
        log(f"[verify] {pid} no verifiers → verified")
        return True
    # v3.9.4 (8 Jul): atomic claim — guard primary_done→verifying the same
    # way as pending→running (see _claim_transition); the loser skips.
    if not _claim_transition(pid, "verifying", expected="primary_done"):
        log(f"[verify] {pid} claim_lost — another process claimed it, skipping")
        return False
    primary_run = next(
        (r for r in db.runs_for(pid)
         if r["role"] == "primary" and r["status"] == "success"),
        None,
    )
    if not primary_run or not primary_run["result_path"]:
        log(f"  fail {pid}: no primary result")
        db.set_status(pid, "failed")
        return False
    primary_text = (ROOT / primary_run["result_path"]).read_text()
    _, user_packet = read_packet_prompt(packet["prompt_path"])
    upstream = utils.gather_upstream_context(packet)
    if upstream:
        user_packet = upstream + user_packet
    verify_system = (
        "You are an independent verifier. Do NOT trust the primary's result; "
        "re-derive from scratch when possible. Be precise. If you cannot "
        "verify, say so explicitly. Do not be sycophantic. Your verdict word "
        "(AGREE / PARTIAL / DISAGREE) MUST appear at the top of your reply, "
        "alone on a line — the orchestrator parses it to gate the packet."
    )
    verify_system = _attach_discipline(verify_system)
    # v3.9.4 (8 Jul): verifier-target hardening. A colon-less verify_by entry
    # (e.g. 'deepseek') used to raise ValueError at the bare split inside the
    # run loop — abandoning the packet in 'verifying' forever AND aborting the
    # rest of that tick's verify loop (21 zombies). Malformed targets are now
    # logged and skipped; if ALL are malformed, conflict instead of crash.
    _valid = []
    for _t in verifiers:
        if ":" not in _t:
            log(f"  [bad_verifier_target] {_t!r} has no ':' — skipping")
            continue
        _valid.append(_t)
    if not _valid:
        db.set_status(pid, "conflict")
        ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                payload={"reason": "no_valid_verifier",
                         "verify_by": verifiers}, hot=True)
        log(f"  → conflict: no valid verifier target in {verifiers}")
        _notify_director(packet, "conflict",
                         [f"no_valid_verifier:{','.join(verifiers)}"],
                         primary_run["result_path"], log)
        return False
    verifiers = _valid
    # HARD family-separation guard (was soft prompt-only). Resolve primary +
    # each verifier to their RESOLVED family (post-alias) and drop any verifier
    # in the primary's family — a same-family verifier defeats the cross-family
    # hallucination defense. If NO distinct-family verifier survives, conflict
    # the packet rather than silently self-verify.
    # v3.9.4 (8 Jul 2026): per-model family override — a model entry may carry
    # its own 'family:' (e.g. openrouter gpt-5 → family: openai) so a
    # same-vendor pair routed through different transports can't pass as
    # cross-family (mirrors usage.py counting openrouter gpt-* inside openai).
    try:
        _, _, _pc = providers.resolve(
            f"{primary_run['provider']}:{primary_run['model']}")
        primary_family = (_pc["model"].get("family")
                          or _pc["provider"].get("family", primary_run["provider"]))
    except Exception:
        primary_family = primary_run["provider"]
    _kept = []
    for _t in verifiers:
        # 2026-07-10 (ev-server): drop CHOKED/gated verifiers up front, BEFORE the
        # min-verifier floor is counted. Otherwise a peak-gated deepseek (its money
        # gate) survives the floor check, then gets skipped in the run loop, leaving
        # an empty verdict list that falsely settles the packet 'verified'. Filtering
        # here means a packet whose only verifier is choked fails the floor -> conflict
        # -> requeued for a real cross-family verify off-peak, never blessed unchecked.
        _vprov = _t.split(":", 1)[0]
        if usage.is_choked(_vprov):
            log(f"  [choke-guard] dropping choked/gated verifier {_t} "
                f"(balance/peak/quota); will requeue if floor unmet")
            continue
        try:
            _, _, _vc = providers.resolve(_t)
            _vf = (_vc["model"].get("family")
                   or _vc["provider"].get("family", _t.split(":", 1)[0]))
        except Exception:
            _vf = _t.split(":", 1)[0]
        if _vf == primary_family:
            log(f"  [family-guard] dropping same-family verifier {_t} "
                f"(family={_vf} == primary)")
            continue
        _kept.append(_t)
    if not _kept:
        db.set_status(pid, "conflict")
        ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                payload={"reason": "no_cross_family_verifier",
                         "primary_family": primary_family,
                         "verify_by": verifiers}, hot=True)
        log(f"  → conflict: no cross-family verifier (primary_family={primary_family})")
        _notify_director(packet, "conflict",
                         [f"no_cross_family_verifier:{primary_family}"],
                         primary_run["result_path"], log)
        return False
    verifiers = _kept
    # v3.9.4 (8 Jul): enforce verify_policy.high_stakes_min_verifiers — the
    # floor was declared in models.yaml since v3 but never checked in code,
    # so high-stakes packets settled 'verified' off 0-1 verify runs. Counted
    # AFTER the family guard so only verifiers that will actually run count.
    _min_req = _min_verifiers_required(packet)
    # 2026-07-10 (ev-server): TOP UP with extra cross-family verifiers before conceding a
    # conflict. Old packets often carry a single verifier (verify_by=claude_sub:fresh_opus);
    # the min-2 floor then loops them in 'insufficient_verifiers' conflict forever. With 3-4
    # live families we add verifiers from families distinct from BOTH the primary and the
    # already-kept ones (skipping choked/gated providers), so the packet completes with a
    # genuine 2-family verification instead of stalling. Quality bar preserved, throughput up.
    if len(verifiers) < _min_req:
        _used = {primary_family}
        for _t in verifiers:
            try:
                _, _, _rc = providers.resolve(_t)
                _used.add(_rc["model"].get("family") or _rc["provider"].get("family", _t.split(":", 1)[0]))
            except Exception:
                _used.add(_t.split(":", 1)[0])
        for _cand in VERIFY_TOPUP_CANDIDATES:
            if len(verifiers) >= _min_req:
                break
            _cp = _cand.split(":", 1)[0]
            if _cand in verifiers or usage.is_choked(_cp):
                continue
            try:
                _, _, _cc = providers.resolve(_cand)
                _cf = _cc["model"].get("family") or _cc["provider"].get("family", _cp)
            except Exception:
                _cf = _cp
            if _cf in _used:
                continue
            verifiers.append(_cand)
            _used.add(_cf)
            log(f"  [verify-topup] +{_cand} (family {_cf}) to meet floor {_min_req}")
    if len(verifiers) < _min_req:
        db.set_status(pid, "conflict")
        ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                payload={"reason": "insufficient_verifiers_high_stakes",
                         "n_verifiers": len(verifiers),
                         "min_required": _min_req,
                         "surviving": verifiers}, hot=True)
        log(f"  → conflict: {len(verifiers)} verifier(s) < high-stakes floor {_min_req}")
        _notify_director(packet, "conflict",
                         [f"insufficient_verifiers:{len(verifiers)}<{_min_req}"],
                         primary_run["result_path"], log)
        return False
    verify_user = (
        f"{user_packet}\n\n---\n\n"
        f"An independent agent ({primary_run['provider']}:{primary_run['model']}) "
        f"produced the following result:\n\n"
        f"```\n{primary_text}\n```\n\n"
        f"Independently re-derive / re-check. Report, in this order:\n"
        f"1. **Verdict** on its own first line: AGREE / PARTIAL / DISAGREE.\n"
        f"2. Errors or discrepancies you found (if any).\n"
        f"3. Your own short derivation or justification.\n"
    )
    all_ok = True
    verdicts: list[str] = []
    for idx, target in enumerate(verifiers, 1):
        log(f"[verify {idx}/{len(verifiers)}] {pid} → {target}")
        started = db.now()
        # v3.9.4 (8 Jul): partition never raises (targets pre-validated above,
        # but keep the loop crash-proof regardless).
        prov, _, model = target.partition(":")
        # 2026-07-10 (ev-server): honour is_choked on the VERIFY path too. Before this,
        # run_verifies called providers.call unconditionally, so a verify targeting the
        # paid deepseek leg bypassed the balance-floor + TRT-peak gate (which only ran in
        # run_primary) — an unattended high-stakes verify could drain the wallet at 2x.
        # Now a choked/gated provider verifier is skipped; the min-verifier floor was
        # already enforced above, so dropping a gated verifier just yields fewer verdicts.
        if usage.is_choked(prov):
            log(f"  → skip verify {idx}: {prov} choked/gated (balance/peak/quota)")
            continue
        try:
            result = providers.call(target, verify_system, verify_user)
            verdict = utils.parse_verdict(result["text"])
            verdicts.append(verdict)
            rel = write_finding(pid, "verify", idx, target,
                                packet["paper"], packet["phase"], result["text"])
            db.add_run(pid, "verify", prov, model,
                       status="success", result_path=rel,
                       cost_usd=result["cost_usd"],
                       duration_sec=result["duration_sec"],
                       tokens_in=result.get("tokens_in", 0),
                       tokens_out=result.get("tokens_out", 0),
                       started_at=started)
            log(f"  ok verify {idx} verdict={verdict}")
        except Exception as e:
            traceback.print_exc()
            db.add_run(pid, "verify", prov, model,
                       status="failed", error=str(e)[:1000],
                       started_at=started)
            log(f"  fail verify {idx}: {e}")
            verdicts.append("error")
            all_ok = False

    if not all_ok:
        db.set_status(pid, "conflict")
        ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                payload={"reason": "call_failure", "verdicts": verdicts}, hot=True)
        log(f"  → conflict (call failures): verdicts={verdicts}")
        _notify_director(packet, "conflict", verdicts, primary_run["result_path"], log)
        return False
    if any(v in ("partial", "disagree") for v in verdicts):
        db.set_status(pid, "conflict")
        ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                payload={"verdicts": verdicts}, hot=True)
        log(f"  → conflict: verdicts={verdicts}")
        _notify_director(packet, "conflict", verdicts, primary_run["result_path"], log)
        return False

    # Inline citation gate (v3.10, 6 May): catch hallucinated arXiv IDs
    # and DOIs in prose BEFORE the bibitem gate (which only fires when the
    # LLM emits a \begin{thebibliography} block). Inline refs are the
    # dominant hallucination surface in prose-style findings.
    try:
        from lib.citation_verify import verify_inline_refs as _verify_inline
        inline_check = _verify_inline(primary_text, sleep_between=0.2)
        n_refs = len(inline_check["refs"])
        n_bad = len(inline_check["hallucinated"])
        if n_bad:
            log(f"  inline-cite-gate: {n_bad}/{n_refs} hallucinated: "
                + ", ".join(f"{h['kind']}:{h['value']}" for h in inline_check["hallucinated"][:5]))
            db.set_status(pid, "conflict")
            ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                    payload={"reason": "inline_cite_hallucinated",
                             "bad_refs": [(h["kind"], h["value"]) for h in inline_check["hallucinated"][:20]],
                             "n_total": n_refs},
                    hot=True)
            _notify_director(
                packet, "conflict",
                [f"inline_cite_hallucinated:{n_bad}/{n_refs}"],
                primary_run["result_path"], log,
            )
            return False
        elif n_refs:
            log(f"  inline-cite-gate: {n_refs}/{n_refs} verified")
    except Exception as e:
        log(f"  inline-cite-gate skipped (error: {e})")

    # Citation-integrity gate (v3, 3 May ikindi): if the primary output
    # contains \bibitem entries, programmatically verify each against
    # arXiv / CrossRef / INSPIRE-HEP. Unverified cites push the packet
    # to status=conflict so a human can resolve before the finding is
    # treated as solid.
    if "\\bibitem{" in primary_text:
        try:
            from lib.citation_verify import parse_thebibliography_text, verify_entry
            entries = parse_thebibliography_text(primary_text)
            # v3.7 (5 May): self-citation gate — stand-alone arXiv papers
            # must not cite parallel Alperen papers. Runs BEFORE programmatic
            # verify so a self-cite never reaches the "verified" branch.
            self_cites = [e.key for e in entries if _bibitem_is_self_cite(e)]
            if self_cites:
                db.set_status(pid, "conflict")
                ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                        payload={"reason": "self_citation_forbidden",
                                 "bad_keys": self_cites[:10],
                                 "n_total": len(entries)},
                        hot=True)
                log(f"  → conflict: self-citation in stand-alone paper: {self_cites[:5]}")
                _notify_director(
                    packet, "conflict",
                    [f"self_cite:{len(self_cites)}/{len(entries)}"],
                    primary_run["result_path"], log,
                )
                return False
            unverified = []
            for e in entries:
                r = verify_entry(e, sleep_between=0.3)
                if not r.verified:
                    unverified.append(e.key)
            log(f"  cite-gate: {len(entries)} cites, {len(unverified)} unverified")
            if unverified:
                db.set_status(pid, "conflict")
                ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                        payload={"reason": "cite_unverified",
                                 "bad_keys": unverified[:20],
                                 "n_total": len(entries)},
                        hot=True)
                log(f"  → conflict: unverified citations: {unverified[:5]}{'...' if len(unverified) > 5 else ''}")
                _notify_director(
                    packet, "conflict",
                    [f"cite_unverified:{len(unverified)}/{len(entries)}"],
                    primary_run["result_path"], log,
                )
                return False
        except Exception as e:
            log(f"  cite-gate skipped (error: {e})")

    # v3.7 (5 May): PoLL jury attribution check — only after programmatic
    # cite-verify pass, only on high-stakes packets, daily-capped. Closes the
    # OpenScholar 78-90% citation hallucination gap on the SEMANTIC layer
    # (paper exists, but does it support the claim it's used for?).
    if (JURY_AUTO and _is_high_stakes_packet(packet)
            and "\\bibitem{" in primary_text
            and _calls_today("cite_attribution") < JURY_DAILY_CAP):
        try:
            from lib.citation_verify import parse_thebibliography_text
            from lib.jury import cite_supports_claim
            entries = parse_thebibliography_text(primary_text)
            if entries:
                attribution_fails = []
                for e in entries[:JURY_PER_PACKET_CAP]:
                    claim_ctx = _extract_cite_context(primary_text, e.key)
                    if not claim_ctx:
                        continue
                    cite_text = f"{e.key}: {(e.raw or '').strip()}"
                    res = cite_supports_claim(
                        claim_ctx, cite_text,
                        cite_key=e.key, paper=packet["paper"],
                        log=lambda m: log(f"  jury: {m}"),
                    )
                    if (res.verdict or "").upper() == "NO":
                        attribution_fails.append(e.key)
                if attribution_fails:
                    db.set_status(pid, "conflict")
                    ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                            payload={"reason": "cite_attribution_failed",
                                     "bad_keys": attribution_fails[:20]},
                            hot=True)
                    log(f"  → conflict: jury attribution NO for {attribution_fails}")
                    _notify_director(
                        packet, "conflict",
                        [f"cite_attribution:{len(attribution_fails)}/{min(JURY_PER_PACKET_CAP, len(entries))}"],
                        primary_run["result_path"], log,
                    )
                    return False
        except Exception as e:
            log(f"  jury attribution skipped (error: {e})")

    # v3.7 (5 May): PAL numerical verifier auto-fire — sympy/numpy round-trip
    # on detected numerical claims. ~$0.01/call, daily-capped.
    if PAL_AUTO and _calls_today("pal_verify") < PAL_DAILY_CAP:
        claim = _detect_numerical_claim(primary_text)
        if claim:
            try:
                from lib.pal import verify as pal_verify
                pres = pal_verify(
                    claim, log=lambda m: log(f"  pal: {m}"),
                    target=f"{packet['paper']}:{pid}",
                )
                if (pres.verdict or "").upper() == "DISAGREE":
                    db.set_status(pid, "conflict")
                    ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                            payload={"reason": "pal_numerical_disagree",
                                     "claim": claim[:200],
                                     "computed": str(pres.computed_value)[:160],
                                     "rel_error": pres.relative_error},
                            hot=True)
                    log(f"  → conflict: PAL DISAGREE on '{claim[:80]}…'")
                    _notify_director(
                        packet, "conflict", ["pal:DISAGREE"],
                        primary_run["result_path"], log,
                    )
                    return False
            except Exception as e:
                log(f"  pal skipped (error: {e})")

    # v3.8 (5 May, Faz 2 Tier A): Dimensional-analysis pre-check. Local SI
    # symbol scan, sub-ms, $0. Conservative — only flags when both sides of
    # an equation resolve to non-equal dimensions; unknown symbols → SKIP.
    # SOFT-WARN, not hard conflict: emits an attack_notice to the paper
    # critic so a human-in-the-loop adjudicator (LLM critic) decides whether
    # the flag is real or a false positive (e.g. natural units, paper-spec
    # symbols). Symbol dictionary is conservative on purpose — common
    # context-dependent letters (a, h, d) are excluded.
    if DIMCHECK_AUTO and _calls_today("dim_check") < DIMCHECK_DAILY_CAP:
        try:
            from lib import dimcheck
            dr = dimcheck.check_text(primary_text, max_eq=40)
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('dim_check', ?, ?, 1, ?)",
                    (f"{packet['paper']}:{pid}",
                     f"total={dr.n_total} ok={dr.n_ok} mismatch={dr.n_mismatch} skip={dr.n_skip}",
                     db.now()),
                )
            if dr.n_mismatch >= DIMCHECK_MIN_MISMATCHES:
                first = dr.mismatches[0]
                paper = packet["paper"]
                target_brain = "master::root" if paper == "bsc" else f"director::{paper}"
                # SOFT-WARN: attack_notice (priority normal), packet stays
                # verified. Critic + director decide if real bug.
                body = (
                    f"DIM_CHECK soft-warn ({dr.n_mismatch} mismatches, packet {pid}):\n"
                    f"  eq: {first.eq[:200]}\n"
                    f"  note: {first.note}\n"
                    f"Possible causes: natural units, paper-specific dimensionless "
                    f"symbol (Taylor coeff, scale factor), or a real dimension bug. "
                    f"Critic should adjudicate — if it's a real bug, file a "
                    f"claim-retract attack."
                )
                mailbox.emit(
                    "worker::root", target_brain, "attack_notice",
                    f"dim soft-warn ({paper}): {first.eq[:80]}",
                    body, priority="normal",
                    thread_id=f"dim-{pid}",
                )
                ev.emit("dim_warn", paper=paper, packet_id=pid,
                        payload={"n_mismatch": dr.n_mismatch,
                                 "first_eq": first.eq[:200]},
                        hot=False)
                log(f"  ⚠ dim soft-warn: '{first.eq[:60]}…' ({first.note})")
                # do NOT return False — packet continues to verified.
        except Exception as e:
            log(f"  dimcheck skipped (error: {e})")

    # v3.8 (5 May, Faz 2 Tier A): Z3 SMT inequality verifier. 1-3ms per
    # claim, $0. Soft-warn on counterexample (not hard conflict) — free
    # symbols sometimes produce false positives (Δ-modifiers treated as
    # independent variables).
    if SMT_AUTO and _calls_today("smt_check") < SMT_DAILY_CAP:
        try:
            from lib import smt_check as _smt
            sr = _smt.check_text(primary_text, max_ineq=20,
                                 timeout_ms=SMT_TIMEOUT_MS)
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('smt_check', ?, ?, 1, ?)",
                    (f"{packet['paper']}:{pid}",
                     f"total={sr.n_total} holds={sr.n_holds} cex={sr.n_counterexample} skip={sr.n_skip}",
                     db.now()),
                )
            if sr.n_counterexample >= 1:
                first = sr.counterexamples[0]
                paper = packet["paper"]
                target_brain = "master::root" if paper == "bsc" else f"director::{paper}"
                cex_str = ", ".join(f"{k}={v}" for k, v in (first.counterexample or {}).items())
                body = (
                    f"SMT counterexample (packet {pid}, {sr.n_counterexample} of {sr.n_total}):\n"
                    f"  claim: {first.lhs[:80]} {first.op} {first.rhs[:80]}\n"
                    f"  counterexample: {cex_str or '(constant claim, evaluates false)'}\n"
                    f"Possible causes: claim only holds in restricted domain "
                    f"(e.g. positive reals, bounded interval), Δ-style symbols "
                    f"unbound, or a real bug. Critic should adjudicate."
                )
                mailbox.emit(
                    "worker::root", target_brain, "attack_notice",
                    f"smt soft-warn ({paper}): {first.lhs[:50]} {first.op} {first.rhs[:50]}",
                    body, priority="normal",
                    thread_id=f"smt-{pid}",
                )
                ev.emit("smt_warn", paper=paper, packet_id=pid,
                        payload={"n_cex": sr.n_counterexample,
                                 "first_claim": f"{first.lhs[:80]} {first.op} {first.rhs[:80]}",
                                 "cex": first.counterexample},
                        hot=False)
                log(f"  ⚠ smt soft-warn: {first.lhs[:50]} {first.op} {first.rhs[:50]}")
        except Exception as e:
            log(f"  smt skipped (error: {e})")

    # v3.7 (5 May): Lean skeleton type-check on detected theorem statements.
    # Local Lean 4 (0.5s standalone, no API cost). Hard type errors → conflict.
    # Sorry-only is allowed (incomplete proof != type-incorrect statement).
    if LEAN_AUTO and _calls_today("lean_skeleton") < LEAN_DAILY_CAP:
        thm = _detect_theorem_statement(primary_text)
        if thm:
            try:
                from lib.lean_check import make_skeleton, check_source
                # Lean wants a parseable theorem; LaTeX in body is fine in
                # comments only. We pass a stub with the NL claim as comment
                # and let make_skeleton emit the boilerplate.
                skeleton = make_skeleton(thm[:600])
                lr = check_source(skeleton, target=f"{packet['paper']}:{pid}",
                                  log=lambda m: log(f"  lean: {m}"))
                # Persist for audit
                with db.conn() as c:
                    c.execute(
                        "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                        "VALUES ('lean_skeleton', ?, ?, 1, ?)",
                        (f"{packet['paper']}:{pid}",
                         f"ok={lr.ok} type_errors={len(lr.errors or [])} sorries={len(lr.sorries or [])}",
                         db.now()),
                    )
                # Only hard-fail on REAL type errors (errors list non-empty
                # AND exit_code != 0). Sorry-only stays accepted — that's a
                # syntactically valid statement with an open proof.
                if not lr.ok and lr.errors:
                    db.set_status(pid, "conflict")
                    ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                            payload={"reason": "lean_type_error",
                                     "errors": (lr.errors or [])[:5],
                                     "thm": thm[:240]},
                            hot=True)
                    log(f"  → conflict: Lean type-check failed: {(lr.errors or [])[:2]}")
                    _notify_director(
                        packet, "conflict", ["lean:type_error"],
                        primary_run["result_path"], log,
                    )
                    return False
            except Exception as e:
                log(f"  lean skipped (error: {e})")

    # v3.7 (5 May): CoVe fresh-thread audit. OPT-IN (default OFF) — pahalı.
    # Set COVE_AUTO=1 + COVE_DAILY_CAP in .env to enable.
    if (COVE_AUTO and _is_high_stakes_packet(packet)
            and _calls_today("cove_audit") < COVE_DAILY_CAP):
        try:
            from lib.cove import run as cove_run
            cr = cove_run(primary_text[:6000], revise=False, record=True,
                          target=f"{packet['paper']}:{pid}",
                          log=lambda m: log(f"  cove: {m}"))
            if cr.n_disagree >= 2:  # ≥2 atomic-question disagreements → conflict
                db.set_status(pid, "conflict")
                ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                        payload={"reason": "cove_atomic_disagree",
                                 "n_disagree": cr.n_disagree,
                                 "n_unclear": cr.n_unclear,
                                 "n_questions": len(cr.questions or [])},
                        hot=True)
                log(f"  → conflict: CoVe {cr.n_disagree} disagreements")
                _notify_director(
                    packet, "conflict", [f"cove:{cr.n_disagree}_disagree"],
                    primary_run["result_path"], log,
                )
                return False
        except Exception as e:
            log(f"  cove skipped (error: {e})")

    # v3.7 (5 May): SelfCheckGPT NLI consistency. OPT-IN (default OFF) — pahalı.
    if (SELFCHECK_AUTO and _is_high_stakes_packet(packet)
            and _calls_today("selfcheck") < SELFCHECK_DAILY_CAP):
        try:
            from lib.selfcheck import run as selfcheck_run
            primary_system, primary_user = read_packet_prompt(packet["prompt_path"])
            sr = selfcheck_run(
                primary_system, primary_user, primary_text[:5000],
                n_samples=5, target=f"{packet['paper']}:{pid}",
                log=lambda m: log(f"  selfcheck: {m}"),
            )
            n_flagged = sum(1 for s in sr.sentences if s.consistency < 0.5 and s.n_no >= 1)
            if n_flagged >= 3:  # 3+ sentences inconsistent → conflict
                db.set_status(pid, "conflict")
                ev.emit("packet_conflict", paper=packet["paper"], packet_id=pid,
                        payload={"reason": "selfcheck_inconsistent",
                                 "n_flagged": n_flagged,
                                 "n_total": len(sr.sentences)},
                        hot=True)
                log(f"  → conflict: SelfCheck flagged {n_flagged}/{len(sr.sentences)} sentences")
                _notify_director(
                    packet, "conflict", [f"selfcheck:{n_flagged}_flagged"],
                    primary_run["result_path"], log,
                )
                return False
        except Exception as e:
            log(f"  selfcheck skipped (error: {e})")

    # v3.10 (6 May): half-derivation gate. After verifier(s) AGREE'd, we
    # still need to check that the PRIMARY actually produced a complete
    # derivation. LLM verifiers happily AGREE on partial outputs because
    # "the visible part is consistent". Deferred packets stay out of the
    # verified shelf so they don't pollute downstream synth / paper integration.
    try:
        is_partial, reason = _looks_partial(primary_text)
        if is_partial:
            db.set_status(pid, "deferred")
            ev.emit("packet_deferred", paper=packet["paper"], packet_id=pid,
                    payload={"reason": reason, "verdicts": verdicts})
            log(f"  → deferred: {reason}")
            _notify_director(
                packet, "deferred",
                verdicts + [f"deferred:{reason[:60]}"],
                primary_run["result_path"], log,
            )
            return False
    except Exception as e:
        log(f"  partial-gate skipped (error: {e})")

    db.set_status(pid, "verified")
    ev.emit("packet_verified", paper=packet["paper"], packet_id=pid,
            payload={"verdicts": verdicts})
    log(f"  → verified: verdicts={verdicts}")
    _notify_director(packet, "verified", verdicts, primary_run["result_path"], log)
    return True


def read_power_profile() -> str:
    f = ROOT / "state" / "power-profile"
    if not f.exists():
        return "night"
    val = f.read_text().strip()
    if val == "idle":
        return "night"
    return val if val in {"night", "shared", "paused"} else "night"


def available_memory_mb() -> int:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 99999


def drain(limit: int, phase: str, log) -> dict:
    """Run primary + verify rounds. Returns counts.

    Drain order (CFS + Airflow pool model): critical pool always picked first
    to prevent the convoy effect (urgent work behind a 25-min discussion).
    Within each pool, highest priority_score wins.
    """
    profile = read_power_profile()
    if profile == "paused":
        log("worker: power profile paused — skip")
        return {"primary": 0, "verify": 0, "skipped": "paused"}
    if profile == "shared":
        avail = available_memory_mb()
        if avail < SHARED_MEM_THRESHOLD_MB:
            log(f"worker: shared mode {avail}MB free < {SHARED_MEM_THRESHOLD_MB}MB — skip")
            return {"primary": 0, "verify": 0, "skipped": "low-mem"}
        log(f"worker: shared mode, {avail}MB free")

    # Pool capacities (default critical=1, normal=2, scavenger=1) live in
    # pool_slots table; respect them to avoid swamping a single tier.
    POOL_ORDER = ["critical", "normal", "scavenger"]
    caps = {p: 1 for p in POOL_ORDER}
    try:
        with db.conn() as c:
            for r in c.execute("SELECT pool, capacity FROM pool_slots").fetchall():
                caps[r["pool"]] = max(1, int(r["capacity"]))
    except Exception:
        pass

    n_primary = n_verify = 0
    if phase in ("primary", "both"):
        slots_left = limit
        for pool in POOL_ORDER:
            if slots_left <= 0:
                break
            take = min(caps[pool], slots_left)
            for p in db.claim_next(pool=pool, limit=take):
                if run_primary(p, log):
                    n_primary += 1
                    slots_left -= 1
                if slots_left <= 0:
                    break

    if phase in ("verify", "both"):
        slots_left = limit
        for pool in POOL_ORDER:
            if slots_left <= 0:
                break
            take = min(caps[pool], slots_left)
            for p in db.packets_needing_verify_priority(limit=take, pool=pool):
                if run_verifies(p, log):
                    n_verify += 1
                    slots_left -= 1
                if slots_left <= 0:
                    break

    return {"primary": n_primary, "verify": n_verify}
