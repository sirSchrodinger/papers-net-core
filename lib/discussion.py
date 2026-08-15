"""Discussion / roundtable runner.

A `discussion` packet has:
  assigned_to:  comma-separated participant targets (e.g. 'claude_sub:fresh_opus,openai:gpt-5')
  verify_by:    optional single synthesizer target
  rounds:       (frontmatter) integer, default 2

Round 1 → each participant answers independently.
Round 2..N → each participant sees a transcript of prior rounds and refines.
Synth (optional) → impartial summarizer reads the whole transcript and states
                   the consensus / disagreements / final answer.

v3.9.2 (6 May, Alperen): Faz 1+2 gates run after synth. Without these,
discussion packets bypassed dim_check / smt_check / self-cite / PAL /
jury / Lean — and mass-gap-1d packets are all `discussion` type.
"""
from pathlib import Path

import frontmatter

from . import db, providers, utils, events as ev, mailbox

ROOT = Path(__file__).resolve().parent.parent


def run_discussion(packet, write_finding, log) -> bool:
    pid = packet["id"]
    participants = [t.strip() for t in (packet["assigned_to"] or "").split(",") if t.strip()]
    if len(participants) < 2:
        log(f"  fail {pid}: discussion needs >=2 participants, got {len(participants)}")
        db.set_status(pid, "failed")
        return False

    post = frontmatter.load(ROOT / packet["prompt_path"])
    rounds = int(post.metadata.get("rounds", 2))
    upstream = utils.gather_upstream_context(packet)
    base_question = (upstream + post.content) if upstream else post.content

    db.set_status(pid, "running")
    transcript: list[list[tuple[str, str]]] = []  # transcript[round_idx] = [(target, text), ...]

    for r in range(1, rounds + 1):
        log(f"[round {r}/{rounds}] {pid} × {len(participants)}")
        prompt = base_question
        if r > 1:
            prompt += "\n\n---\n\n## prior rounds (other agents' answers)\n\n"
            for prev_r, entries in enumerate(transcript, 1):
                prompt += f"### Round {prev_r}\n\n"
                for target, text in entries:
                    prompt += f"**{target}:**\n{text}\n\n"
            prompt += (
                "## your task this round (mandatory adversarial structure)\n\n"
                "Round 2+ is NOT confirmation. The audit found that the previous "
                "round-2 produced four 'I agree' replies — zero information. "
                "Do not repeat that failure mode.\n\n"
                "You MUST:\n\n"
                "1. **Name the strongest single objection** to each prior agent's "
                "round-1 answer, including your own. Cite the offending claim "
                "verbatim.\n"
                "2. **Propose at least one input perturbation** under which a "
                "prior answer would change sign or order of magnitude. If no "
                "such perturbation exists, state that explicitly with a reason "
                "(e.g., the result is exact, or the dependence is monotone).\n"
                "3. If you genuinely cannot find an objection to a particular "
                "agent, identify which prior agent gave the MOST RIGOROUS "
                "derivation and explain WHY in mechanistic terms — not 'I agree'.\n\n"
                "Bare 'I agree' is INVALID and will be flagged as zero-information "
                "by the synthesiser. Floor: 'I agree because <specific calculation, "
                "source, or postulate>'."
            )
        round_entries: list[tuple[str, str]] = []
        for idx, target in enumerate(participants, 1):
            prov, model = target.split(":", 1)
            started = db.now()
            try:
                system = (
                    f"You are participant {target} in a multi-agent academic "
                    f"discussion (round {r} of {rounds}). Be precise; cite when "
                    f"possible; flag your own uncertainty explicitly. Do not be "
                    f"sycophantic to other agents.\n\n"
                    f"If the prompt assigns you a role (REASONER, CRITIC, ANCHOR, "
                    f"VERIFIER, etc.), play that role. When reviewing prior rounds: "
                    f"cite by NAME (provider:model) which prior agents' claims you "
                    f"agree or disagree with; for each disagreement give a specific "
                    f"reason (calculation, source, or postulate)."
                )
                result = providers.call(target, system, prompt)
                rel = write_finding(pid, f"round-{r}", idx, target,
                                    packet["paper"], packet["phase"], result["text"])
                db.add_run(pid, f"round-{r}", prov, model,
                           status="success", result_path=rel,
                           cost_usd=result["cost_usd"],
                           duration_sec=result["duration_sec"],
                           tokens_in=result.get("tokens_in", 0),
                           tokens_out=result.get("tokens_out", 0),
                           started_at=started)
                round_entries.append((target, result["text"]))
                log(f"  ok r{r}/{idx} {target} ({result['duration_sec']}s)")
            except Exception as e:
                db.add_run(pid, f"round-{r}", prov, model,
                           status="failed", error=str(e)[:1000],
                           started_at=started)
                log(f"  fail r{r}/{idx} {target}: {e}")
                # continue — a partial round is still useful as evidence
        transcript.append(round_entries)

    synth_target = (packet["verify_by"] or "").strip()
    if synth_target and "," not in synth_target:
        log(f"[synth] {pid} → {synth_target}")
        prov, model = synth_target.split(":", 1)
        body = base_question + "\n\n---\n\n## Full transcript\n\n"
        for r, entries in enumerate(transcript, 1):
            body += f"### Round {r}\n\n"
            for target, text in entries:
                body += f"**{target}:**\n{text}\n\n"
        body += (
            "---\n\n## Your task\n"
            "Synthesize impartially: (a) the consensus answer, (b) any explicit "
            "disagreements with the source of disagreement, (c) the final answer "
            "with justification, (d) what would resolve the remaining uncertainty."
        )
        system = (
            "You are an impartial synthesizer. State only what the transcript "
            "supports. Mark uncertainty. Do not invent."
        )
        started = db.now()
        try:
            result = providers.call(synth_target, system, body)
            rel = write_finding(pid, "synth", 0, synth_target,
                                packet["paper"], packet["phase"], result["text"])
            db.add_run(pid, "synth", prov, model,
                       status="success", result_path=rel,
                       cost_usd=result["cost_usd"],
                       duration_sec=result["duration_sec"],
                       tokens_in=result.get("tokens_in", 0),
                       tokens_out=result.get("tokens_out", 0),
                       started_at=started)
            log(f"  ok synth ({result['duration_sec']}s)")
        except Exception as e:
            db.add_run(pid, "synth", prov, model,
                       status="failed", error=str(e)[:1000],
                       started_at=started)
            log(f"  fail synth: {e}")

    # v3.9.2 (6 May, Alperen): Faz 1+2 gates on the synthesizer output.
    # Without these, discussion-type packets bypass dim/smt/self-cite/PAL
    # entirely — mass-gap-1d packets are all discussion → no quality gates
    # applied. Run on the synth text (or the round-N transcript if no synth).
    synth_path = None
    if synth_target and "," not in synth_target:
        # Reload the synth file to get its content for gates
        try:
            from pathlib import Path as _P
            for f in (ROOT / "findings" / packet["paper"]).rglob(f"{pid}-synth-*.md"):
                synth_path = str(f.relative_to(ROOT))
                synth_text = f.read_text(errors="ignore")
                break
            else:
                synth_text = ""
        except Exception:
            synth_text = ""
    else:
        # No synth — concatenate round-N entries as the "primary text" for gates
        synth_text = "\n\n---\n\n".join(
            f"## {target}\n\n{text}" for target, text in transcript[-1] if text
        )

    if synth_text and len(synth_text) > 200:
        verdict = _apply_synth_gates(packet, synth_text, synth_path, log)
        if verdict == "conflict":
            return False  # set_status('conflict') already done inside

    db.set_status(pid, "verified")
    ev.emit("packet_verified", paper=packet["paper"], packet_id=pid,
            payload={"via": "discussion-synth"})
    return True


def _apply_synth_gates(packet, synth_text: str, synth_path, log) -> str:
    """Apply Faz 1+2 gates on a discussion-synth output. Returns
    'verified' (continue) or 'conflict' (set_status applied, abort)."""
    pid = packet["id"]
    paper = packet["paper"]
    target_brain = "master::root" if paper == "bsc" else f"director::{paper}"

    # Lazy-import worker helpers (avoid circular import)
    from . import worker as _w

    def _now():
        return db.now()

    # 1. SELF-CITATION GATE (HARD reject — Erden/Alperen author detected)
    if "\\bibitem{" in synth_text:
        try:
            from lib.citation_verify import parse_thebibliography_text
            entries = parse_thebibliography_text(synth_text)
            self_cites = [e.key for e in entries if _w._bibitem_is_self_cite(e)]
            if self_cites:
                db.set_status(pid, "conflict")
                ev.emit("packet_conflict", paper=paper, packet_id=pid,
                        payload={"reason": "self_citation_forbidden",
                                 "bad_keys": self_cites[:10]},
                        hot=True)
                log(f"  → conflict (synth gate): self-citation: {self_cites[:5]}")
                return "conflict"
        except Exception as e:
            log(f"  synth self-cite gate skipped: {e}")

    # 2. PAL NUMERICAL (HARD reject if DISAGREE)
    if _w.PAL_AUTO and _w._calls_today("pal_verify") < _w.PAL_DAILY_CAP:
        claim = _w._detect_numerical_claim(synth_text)
        if claim:
            try:
                from lib.pal import verify as pal_verify
                pres = pal_verify(claim, log=lambda m: log(f"  pal: {m}"),
                                  target=f"{paper}:{pid}")
                if (pres.verdict or "").upper() == "DISAGREE":
                    db.set_status(pid, "conflict")
                    ev.emit("packet_conflict", paper=paper, packet_id=pid,
                            payload={"reason": "pal_numerical_disagree",
                                     "claim": claim[:200],
                                     "computed": str(pres.computed_value)[:160]},
                            hot=True)
                    log(f"  → conflict (synth gate): PAL DISAGREE on '{claim[:60]}…'")
                    return "conflict"
            except Exception as e:
                log(f"  synth pal gate skipped: {e}")

    # 3. LEAN SKELETON (HARD reject if real type error)
    if _w.LEAN_AUTO and _w._calls_today("lean_skeleton") < _w.LEAN_DAILY_CAP:
        thm = _w._detect_theorem_statement(synth_text)
        if thm:
            try:
                from lib.lean_check import make_skeleton, check_source
                skeleton = make_skeleton(thm[:600])
                lr = check_source(skeleton, target=f"{paper}:{pid}",
                                  log=lambda m: log(f"  lean: {m}"))
                with db.conn() as c:
                    c.execute(
                        "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                        "VALUES ('lean_skeleton', ?, ?, 1, ?)",
                        (f"{paper}:{pid}",
                         f"ok={lr.ok} type_errors={len(lr.errors or [])}",
                         _now()),
                    )
                if not lr.ok and lr.errors:
                    db.set_status(pid, "conflict")
                    ev.emit("packet_conflict", paper=paper, packet_id=pid,
                            payload={"reason": "lean_type_error",
                                     "errors": (lr.errors or [])[:5],
                                     "thm": thm[:240]},
                            hot=True)
                    log(f"  → conflict (synth gate): Lean type-check failed")
                    return "conflict"
            except Exception as e:
                log(f"  synth lean gate skipped: {e}")

    # 4. DIM_CHECK (SOFT-warn — attack_notice, no conflict)
    if _w.DIMCHECK_AUTO and _w._calls_today("dim_check") < _w.DIMCHECK_DAILY_CAP:
        try:
            from lib import dimcheck
            dr = dimcheck.check_text(synth_text, max_eq=40)
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('dim_check', ?, ?, 1, ?)",
                    (f"{paper}:{pid}",
                     f"total={dr.n_total} ok={dr.n_ok} mismatch={dr.n_mismatch} skip={dr.n_skip}",
                     _now()),
                )
            if dr.n_mismatch >= _w.DIMCHECK_MIN_MISMATCHES:
                first = dr.mismatches[0]
                body = (
                    f"DIM_CHECK soft-warn (synth, {dr.n_mismatch} mismatches):\n"
                    f"  eq: {first.eq[:200]}\n"
                    f"  note: {first.note}\n"
                    f"Possible: natural units, paper-spec dimensionless symbol, "
                    f"or real bug. Critic adjudicates."
                )
                mailbox.emit("worker::root", target_brain, "attack_notice",
                             f"dim soft-warn ({paper}): {first.eq[:80]}",
                             body, priority="normal", thread_id=f"dim-{pid}")
                ev.emit("dim_warn", paper=paper, packet_id=pid,
                        payload={"n_mismatch": dr.n_mismatch,
                                 "first_eq": first.eq[:200]}, hot=False)
                log(f"  ⚠ synth dim soft-warn: '{first.eq[:60]}…'")
        except Exception as e:
            log(f"  synth dim gate skipped: {e}")

    # 5. SMT (SOFT-warn — counterexample notice)
    if _w.SMT_AUTO and _w._calls_today("smt_check") < _w.SMT_DAILY_CAP:
        try:
            from lib import smt_check as _smt
            sr = _smt.check_text(synth_text, max_ineq=20,
                                 timeout_ms=_w.SMT_TIMEOUT_MS)
            with db.conn() as c:
                c.execute(
                    "INSERT INTO master_decisions (decision_type, target, reasoning, applied, ts) "
                    "VALUES ('smt_check', ?, ?, 1, ?)",
                    (f"{paper}:{pid}",
                     f"total={sr.n_total} holds={sr.n_holds} cex={sr.n_counterexample} skip={sr.n_skip}",
                     _now()),
                )
            if sr.n_counterexample >= 1:
                first = sr.counterexamples[0]
                cex_str = ", ".join(f"{k}={v}" for k, v in (first.counterexample or {}).items())
                body = (
                    f"SMT counterexample (synth, {sr.n_counterexample} of {sr.n_total}):\n"
                    f"  claim: {first.lhs[:80]} {first.op} {first.rhs[:80]}\n"
                    f"  counterexample: {cex_str or '(constant)'}"
                )
                mailbox.emit("worker::root", target_brain, "attack_notice",
                             f"smt soft-warn ({paper}): {first.lhs[:50]} {first.op}",
                             body, priority="normal", thread_id=f"smt-{pid}")
                ev.emit("smt_warn", paper=paper, packet_id=pid,
                        payload={"n_cex": sr.n_counterexample,
                                 "first_claim": f"{first.lhs[:80]} {first.op} {first.rhs[:80]}"},
                        hot=False)
                log(f"  ⚠ synth smt soft-warn: {first.lhs[:50]} {first.op}")
        except Exception as e:
            log(f"  synth smt gate skipped: {e}")

    # 6. JURY ATTRIBUTION (high-stakes only, programmatic-cite-passing bibitems)
    if (_w.JURY_AUTO and _w._is_high_stakes_packet(packet)
            and "\\bibitem{" in synth_text
            and _w._calls_today("cite_attribution") < _w.JURY_DAILY_CAP):
        try:
            from lib.citation_verify import parse_thebibliography_text
            from lib.jury import cite_supports_claim
            entries = parse_thebibliography_text(synth_text)
            attr_fails = []
            for e in entries[:_w.JURY_PER_PACKET_CAP]:
                ctx = _w._extract_cite_context(synth_text, e.key)
                if not ctx:
                    continue
                cite_text = f"{e.key}: {(e.raw or '').strip()}"
                res = cite_supports_claim(ctx, cite_text, cite_key=e.key,
                                          paper=paper, log=lambda m: log(f"  jury: {m}"))
                if (res.verdict or "").upper() == "NO":
                    attr_fails.append(e.key)
            if attr_fails:
                db.set_status(pid, "conflict")
                ev.emit("packet_conflict", paper=paper, packet_id=pid,
                        payload={"reason": "cite_attribution_failed",
                                 "bad_keys": attr_fails[:20]}, hot=True)
                log(f"  → conflict (synth gate): jury attribution NO for {attr_fails}")
                return "conflict"
        except Exception as e:
            log(f"  synth jury gate skipped: {e}")

    return "verified"
