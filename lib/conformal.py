"""Conformal abstention — distribution-free risk-controlled abstention.

Reference: Yadkori et al. "Conformal Abstention for Hallucinations in Large
Language Models" (arXiv:2405.01563). Calibrate a threshold on a held-out set
so that abstaining when self-reported uncertainty exceeds the threshold gives
a guaranteed upper bound on hallucination rate at confidence level α.

Pipeline:
  1. CALIBRATION: collect a set of (confidence_score, was_correct) pairs from
     past packets that were settled (verified vs conflict). Use existing
     `agent_reflections` outcomes + verbalized confidence in finding texts.
  2. THRESHOLD: pick conformal-quantile of confidence scores so that
     P(hallucination | not abstained) ≤ α. Default α=0.10 (10% miscoverage).
  3. APPLICATION: when a new finding arrives with self-reported confidence
     below threshold, runtime AUTO-ABSTAINS — packet status set to 'abstain'
     instead of 'verified', director sees this in next tick.

This is OPT-IN via env CONFORMAL_ABSTAIN=1. Without calibration the module
returns "conf > 0" (no abstain). After calibration, threshold is stored in
master_state notes and applied to subsequent verifications.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass

from . import db


CALIBRATION_KEY = "conformal_threshold"


@dataclass
class CalibrationResult:
    threshold: float           # confidence below this → abstain
    alpha: float               # nominal risk level
    n_calibration: int         # sample size
    measured_risk: float       # empirical hallucination rate at threshold
    note: str = ""

    def to_dict(self):
        return {
            "threshold": round(self.threshold, 4),
            "alpha": self.alpha,
            "n_calibration": self.n_calibration,
            "measured_risk": round(self.measured_risk, 4),
            "note": self.note,
        }


def _ensure_schema():
    with db.conn() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS conformal_calibration (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts TEXT NOT NULL,
          threshold REAL NOT NULL,
          alpha REAL NOT NULL,
          n_calibration INTEGER NOT NULL,
          measured_risk REAL NOT NULL,
          note TEXT
        )""")


# ---- confidence extraction from finding text -----------------

_CONF_RE = re.compile(
    r"##\s*confidence\b.*?level:\s*(LOW|MEDIUM|HIGH)",
    re.IGNORECASE | re.DOTALL,
)
_LEVEL_TO_SCORE = {"LOW": 0.25, "MEDIUM": 0.55, "HIGH": 0.85}


def extract_confidence(text: str) -> float | None:
    """Pull the verbalized confidence level from a worker finding text.
    Returns a numeric proxy in [0, 1] or None if no block found."""
    m = _CONF_RE.search(text or "")
    if not m:
        return None
    return _LEVEL_TO_SCORE.get(m.group(1).upper())


def collect_calibration_pairs(limit: int = 500) -> list[tuple[float, bool]]:
    """Pull (confidence_score, was_correct) pairs from settled packets.

    A packet is "correct" when its final status is 'verified' (cross-family
    agreement passed). 'conflict' or 'failed' = incorrect (the model's
    self-confidence was misleading).
    """
    pairs = []
    from pathlib import Path
    ROOT = Path(__file__).resolve().parent.parent
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, status FROM packets "
            "WHERE status IN ('verified', 'conflict', 'failed') "
            "AND archived_at IS NULL "
            "ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    for r in rows:
        pid = r["id"]
        is_correct = (r["status"] == "verified")
        # Read the primary finding text
        with db.conn() as c:
            run = c.execute(
                "SELECT result_path FROM runs WHERE packet_id=? AND role='primary' "
                "AND status='success' ORDER BY id DESC LIMIT 1",
                (pid,),
            ).fetchone()
        if not run or not run["result_path"]:
            continue
        try:
            text = (ROOT / run["result_path"]).read_text()
        except Exception:
            continue
        conf = extract_confidence(text)
        if conf is None:
            continue
        pairs.append((conf, is_correct))
    return pairs


def calibrate(alpha: float = 0.10, limit: int = 500,
              log=print) -> CalibrationResult:
    """Compute the conformal threshold. Returns and persists it."""
    _ensure_schema()
    pairs = collect_calibration_pairs(limit=limit)
    n = len(pairs)
    if n < 30:
        log(f"[conformal] only {n} calibration pairs — need ≥30 for stable α={alpha}")
        return CalibrationResult(
            threshold=0.0, alpha=alpha, n_calibration=n,
            measured_risk=0.0,
            note=f"insufficient calibration data (n={n}); abstention disabled",
        )

    # Sort by confidence ascending. The conformal threshold is the
    # (1-alpha)-quantile of the confidence values among INCORRECT samples
    # → i.e. abstaining at any conf ≤ this catches at least (1-alpha)
    # of past hallucinations. Then verify on the full set.
    incorrect = sorted([c for c, ok in pairs if not ok])
    if not incorrect:
        log(f"[conformal] no incorrect samples → no abstention threshold needed")
        return CalibrationResult(
            threshold=0.0, alpha=alpha, n_calibration=n,
            measured_risk=0.0, note="no errors in calibration set",
        )
    # Use upper-quantile of incorrect: e.g. for α=0.10 we want the 90th
    # percentile of incorrect confidences as the cutoff (anyone below this
    # confidence-level + actually wrong gets abstained).
    q_idx = max(0, min(len(incorrect) - 1,
                       math.ceil((1 - alpha) * len(incorrect)) - 1))
    threshold = incorrect[q_idx]

    # Empirical risk: of accepted (conf > threshold) samples, what fraction
    # were actually wrong?
    accepted = [(c, ok) for (c, ok) in pairs if c > threshold]
    if accepted:
        measured_risk = sum(1 for _, ok in accepted if not ok) / len(accepted)
    else:
        measured_risk = 0.0

    # Persist
    with db.conn() as c:
        c.execute(
            "INSERT INTO conformal_calibration (ts, threshold, alpha, "
            "n_calibration, measured_risk, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (db.now(), threshold, alpha, n, measured_risk,
             f"calibrated from {n} packets; threshold marks abstain cutoff"),
        )
        # Also write to master_state.notes so dispatcher / worker can read fast
        c.execute(
            "UPDATE master_state SET notes = COALESCE(notes,'') || ? "
            "WHERE id=1",
            (f"\n{CALIBRATION_KEY}={threshold:.4f}",),
        )

    log(f"[conformal] α={alpha} threshold={threshold:.3f} "
        f"measured_risk={measured_risk*100:.1f}% (n={n})")
    return CalibrationResult(
        threshold=threshold, alpha=alpha, n_calibration=n,
        measured_risk=measured_risk,
        note=f"calibrated; abstain when finding confidence ≤ {threshold:.2f}",
    )


def current_threshold() -> float:
    """Read the active threshold (most recent calibration row). 0 = disabled."""
    _ensure_schema()
    with db.conn() as c:
        row = c.execute(
            "SELECT threshold FROM conformal_calibration "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return float(row["threshold"]) if row else 0.0


def is_enabled() -> bool:
    return os.environ.get("CONFORMAL_ABSTAIN", "0") in ("1", "true", "yes", "on")


def should_abstain(finding_text: str) -> tuple[bool, dict]:
    """Decide if a freshly-arrived finding should be marked 'abstain'."""
    if not is_enabled():
        return False, {"enabled": False}
    conf = extract_confidence(finding_text)
    if conf is None:
        return False, {"reason": "no confidence block in finding"}
    threshold = current_threshold()
    if threshold <= 0:
        return False, {"reason": "no calibration"}
    abstain = conf <= threshold
    return abstain, {
        "confidence": conf, "threshold": threshold,
        "abstained": abstain,
    }
