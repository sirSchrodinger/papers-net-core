"""Dimensional-analysis pre-critic for physics papers.

Reference: classical SI dimensional analysis. Physics papers are uniquely
vulnerable to dimensional bugs (E = mℏ instead of E = mℏω, missing factor
of c, etc.). None of the 21 wired techniques (jury / PAL / Lean / SelfCheck
etc.) catch this — PAL recomputes a numerical claim assuming the formula
is correct; jury checks attribution; Lean checks type-correctness of stub
theorems. Dimensional check is orthogonal and cheap (local Python, no API).

Pragmatic MVP (5 May 2026, Faz 2 Tier A — Alperen onayı):
  - SI base + common physics dim dictionary (mass M, length L, time T,
    charge Q, temperature Θ).
  - LaTeX equation scanner: greedy regex over `lhs = rhs` patterns inside
    $...$, $$...$$, \[...\], \begin{equation}...\end{equation},
    \begin{align}...\end{align}. Multi-equation alignments are split.
  - Symbol resolver: maps recognized physics tokens to a (M, L, T, Q, Θ)
    integer-exponent vector. Unknown symbols → return UNKNOWN (skip, not
    flag — minimise false positives in MVP).
  - Both sides dimension-compute via product/quotient/power; compare.
  - DIM_MISMATCH only when BOTH sides resolve to non-empty non-equal
    dimensions. Either side unknown → SKIP. This is conservative on
    purpose: never false-flag, occasionally miss real bugs.

Output (`DimCheckResult`):
  status ∈ {OK | MISMATCH | SKIP}
  details: per-equation breakdown
  cost: $0 (local sympy, no LLM)
  elapsed_sec
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Dimension vectors: (M, L, T, Q, Θ) integer exponents. Sympy-based not used —
# tuple algebra is faster + zero-dependency.

DIM_DIMENSIONLESS = (0, 0, 0, 0, 0)
DIM_MASS = (1, 0, 0, 0, 0)
DIM_LENGTH = (0, 1, 0, 0, 0)
DIM_TIME = (0, 0, 1, 0, 0)
DIM_CHARGE = (0, 0, 0, 1, 0)
DIM_TEMPERATURE = (0, 0, 0, 0, 1)

DIM_VELOCITY = (0, 1, -1, 0, 0)
DIM_ACCELERATION = (0, 1, -2, 0, 0)
DIM_FORCE = (1, 1, -2, 0, 0)
DIM_ENERGY = (1, 2, -2, 0, 0)
DIM_MOMENTUM = (1, 1, -1, 0, 0)
DIM_ANGULAR_MOMENTUM = (1, 2, -1, 0, 0)   # also action ℏ
DIM_FREQUENCY = (0, 0, -1, 0, 0)
DIM_PRESSURE = (1, -1, -2, 0, 0)
DIM_DENSITY = (1, -3, 0, 0, 0)
DIM_AREA = (0, 2, 0, 0, 0)
DIM_VOLUME = (0, 3, 0, 0, 0)


def dim_mul(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(x + y for x, y in zip(a, b))


def dim_div(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(x - y for x, y in zip(a, b))


def dim_pow(a: tuple[int, ...], n: int) -> tuple[int, ...]:
    return tuple(x * n for x in a)


# ---------------------------------------------------------------------------
# Symbol → dimension. Conservative: physics-paper standard tokens. Unknown
# tokens make the whole expression UNKNOWN (skip rather than misflag).
# Subscripts/numeric indices are stripped (E_n, x_0, m_e all map to base).

SYMBOL_DIM: dict[str, tuple[int, ...]] = {
    # masses, charges, temperatures
    "m": DIM_MASS, "M": DIM_MASS, "M_p": DIM_MASS, "m_e": DIM_MASS,
    "M_pl": DIM_MASS, "M_Pl": DIM_MASS, "M_*": DIM_MASS,
    "q": DIM_CHARGE, "e": DIM_CHARGE, "Q": DIM_CHARGE,
    "T": DIM_TEMPERATURE, "k_B": (1, 2, -2, 0, -1),  # Boltzmann J/K

    # space + time
    "x": DIM_LENGTH, "y": DIM_LENGTH, "z": DIM_LENGTH,
    "r": DIM_LENGTH, "R": DIM_LENGTH, "L": DIM_LENGTH, "d": DIM_LENGTH,
    "ell": DIM_LENGTH, "lambda": DIM_LENGTH, "\\lambda": DIM_LENGTH,
    # NOT including "a" — too context-dependent (Taylor coefficient,
    # dimensionless scale, scale factor in cosmology, lattice constant in
    # solid state, etc.). False positive on paper-b's universal-disparity
    # constant a²ℏ²/8 was the trigger to remove this.
    "t": DIM_TIME, "tau": DIM_TIME, "\\tau": DIM_TIME,

    # action, angular momentum, energy
    "hbar": DIM_ANGULAR_MOMENTUM, "\\hbar": DIM_ANGULAR_MOMENTUM,
    # NOT including "h" alone — too often used as height, generic constant,
    # or step size. Use \hbar for Planck.
    "S": DIM_ANGULAR_MOMENTUM,  # action
    "J": DIM_ANGULAR_MOMENTUM,  # angular momentum
    "E": DIM_ENERGY, "U": DIM_ENERGY, "V": DIM_ENERGY,
    "H": DIM_ENERGY,  # Hamiltonian (energy)
    "Delta E": DIM_ENERGY, "\\Delta E": DIM_ENERGY,
    "p": DIM_MOMENTUM, "k": (0, -1, 0, 0, 0),  # wavevector

    # frequencies / rates
    "omega": DIM_FREQUENCY, "\\omega": DIM_FREQUENCY,
    "nu": DIM_FREQUENCY, "\\nu": DIM_FREQUENCY,
    "f": DIM_FREQUENCY, "Gamma": DIM_FREQUENCY, "\\Gamma": DIM_FREQUENCY,
    "H_inf": DIM_FREQUENCY, "H_eq": DIM_FREQUENCY,  # Hubble (1/time)
    "H_0": DIM_FREQUENCY,

    # constants
    "c": DIM_VELOCITY,
    "G": (-1, 3, -2, 0, 0),  # gravitational
    "G_F": (-2, -2, 4, 0, 0),  # Fermi (very rough)

    # density, pressure
    "rho": DIM_DENSITY, "\\rho": DIM_DENSITY,
    "P": DIM_PRESSURE,

    # cosmology helpers
    "rho_crit": DIM_DENSITY,
    "Omega": DIM_DIMENSIONLESS, "\\Omega": DIM_DIMENSIONLESS,
    "phi": (1, 1, -1, 0, 0),  # scalar field with mass-dim 1 in natural; here SI ish
    "\\phi": (1, 1, -1, 0, 0),

    # math constants — dimensionless
    "pi": DIM_DIMENSIONLESS, "\\pi": DIM_DIMENSIONLESS,
    "i": DIM_DIMENSIONLESS, "n": DIM_DIMENSIONLESS, "N": DIM_DIMENSIONLESS,
    "alpha": DIM_DIMENSIONLESS, "\\alpha": DIM_DIMENSIONLESS,
    "beta": DIM_DIMENSIONLESS, "\\beta": DIM_DIMENSIONLESS,
    "gamma": DIM_DIMENSIONLESS, "\\gamma": DIM_DIMENSIONLESS,
    "epsilon": DIM_DIMENSIONLESS, "\\epsilon": DIM_DIMENSIONLESS,
    "delta": DIM_DIMENSIONLESS, "\\delta": DIM_DIMENSIONLESS,
    "Delta": DIM_DIMENSIONLESS, "\\Delta": DIM_DIMENSIONLESS,  # modifier — strict scaling
    "theta": DIM_DIMENSIONLESS, "\\theta": DIM_DIMENSIONLESS,
    "Theta": DIM_DIMENSIONLESS, "\\Theta": DIM_DIMENSIONLESS,
    "Phi": DIM_DIMENSIONLESS, "\\Phi": DIM_DIMENSIONLESS,
    "psi": DIM_DIMENSIONLESS, "\\psi": DIM_DIMENSIONLESS,
    "Psi": DIM_DIMENSIONLESS, "\\Psi": DIM_DIMENSIONLESS,
    # forces, accelerations
    "F": DIM_FORCE, "g": DIM_ACCELERATION,  # F = force, g = grav acc
    "A": DIM_AREA,  # often area, sometimes 4-vector — area is more common in physics MVP
}

DIMENSIONLESS_TOKEN_RE = re.compile(r"^[+\-]?(\d+\.?\d*|\.\d+)([eE][+\-]?\d+)?$")


def _strip_subscript(tok: str) -> str:
    """E_n → E, x_0 → x, M_p → M_p (preserves common compound subscripts).
    Only strip purely numeric/index subscripts."""
    # strip {...} subscript wrap
    tok = re.sub(r"_\{[^}]*\}", "", tok)
    # strip _<digits>
    tok = re.sub(r"_\d+$", "", tok)
    # strip trailing ^... power (we handle power separately at expr level)
    return tok


def lookup_symbol(tok: str) -> Optional[tuple[int, ...]]:
    """Return dimension vector for `tok`, or None if unknown."""
    if not tok:
        return None
    if DIMENSIONLESS_TOKEN_RE.match(tok):
        return DIM_DIMENSIONLESS
    base = _strip_subscript(tok.strip())
    if base in SYMBOL_DIM:
        return SYMBOL_DIM[base]
    # also try without leading backslash
    if base.startswith("\\") and base[1:] in SYMBOL_DIM:
        return SYMBOL_DIM[base[1:]]
    if "\\" + base in SYMBOL_DIM:
        return SYMBOL_DIM["\\" + base]
    return None


# ---------------------------------------------------------------------------
# Tiny LaTeX-math expression dimension parser. Handles:
#   - \frac{a}{b}  → dim(a) / dim(b)
#   - \sqrt{a}     → dim(a)^(1/2)  — but we only allow even-exponent rounding;
#                     rejects odd half-power as UNKNOWN to be safe.
#   - juxtaposition (a b)  → dim(a) * dim(b)
#   - explicit *, /
#   - tok^n        → dim(tok)^n  (n integer)
# Anything more exotic (\sum, \int, function calls, derivatives) → UNKNOWN.

_TOKEN_RE = re.compile(
    r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}"      # 1: frac numer  2: denom
    r"|\\sqrt\s*\{([^{}]*)\}"                     # 3: sqrt arg
    r"|(\\[a-zA-Z]+)"                              # 4: \word
    r"|([a-zA-Z](?:_\{[^{}]*\}|_\d+)?)"            # 5: letter + optional subscript
    r"|(\^\{[^{}]*\}|\^[+\-]?\d+)"                 # 6: ^{...} or ^N
    r"|([0-9]+(?:\.[0-9]+)?)"                      # 7: number
    r"|([\*/])"                                    # 8: * or /
)


def _eval_dim(expr: str) -> Optional[tuple[int, ...]]:
    """Walk a LaTeX math substring and accumulate dimension. None if unparseable."""
    if not expr or not expr.strip():
        return DIM_DIMENSIONLESS
    expr = expr.strip()
    # bail out on too-complex constructs
    forbidden = ("\\sum", "\\int", "\\prod", "\\partial", "\\nabla",
                 "\\sin", "\\cos", "\\tan", "\\log", "\\exp", "\\ln",
                 "\\det", "\\dot", "\\ddot", "\\langle", "\\rangle",
                 "\\left", "\\right", "{", "(")
    # We DO allow {...} via _TOKEN_RE for frac/sqrt; but standalone group
    # parens get bailed.
    if "(" in expr or "\\sum" in expr or "\\int" in expr or "\\partial" in expr:
        return None
    pos = 0
    accum = DIM_DIMENSIONLESS
    last_tok_dim: Optional[tuple[int, ...]] = None  # for ^N to multiply onto previous
    op = "*"
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            # try whitespace
            if expr[pos] in " \t\n":
                pos += 1
                continue
            return None
        pos = m.end()
        if m.group(1) is not None:  # \frac{a}{b}
            num = _eval_dim(m.group(1))
            den = _eval_dim(m.group(2))
            if num is None or den is None:
                return None
            this = dim_div(num, den)
            accum = dim_mul(accum, this) if op == "*" else dim_div(accum, this)
            last_tok_dim = this
            op = "*"
        elif m.group(3) is not None:  # \sqrt{a}
            inner = _eval_dim(m.group(3))
            if inner is None:
                return None
            # only allow if all exponents even → halved exactly
            if any(x % 2 != 0 for x in inner):
                return None  # odd half-power, skip (would be float dim)
            this = tuple(x // 2 for x in inner)
            accum = dim_mul(accum, this) if op == "*" else dim_div(accum, this)
            last_tok_dim = this
            op = "*"
        elif m.group(4) is not None or m.group(5) is not None:  # \word or letter
            tok = m.group(4) or m.group(5)
            d = lookup_symbol(tok)
            if d is None:
                return None
            accum = dim_mul(accum, d) if op == "*" else dim_div(accum, d)
            last_tok_dim = d
            op = "*"
        elif m.group(6) is not None:  # ^N
            raw = m.group(6).lstrip("^").strip("{}")
            try:
                n = int(raw)
            except ValueError:
                return None
            # apply exponent to LAST token. Undo previous mul/div, redo with pow.
            if last_tok_dim is None:
                return None
            # reverse last contribution
            accum = dim_div(accum, last_tok_dim) if op != "/" else dim_mul(accum, last_tok_dim)
            powered = dim_pow(last_tok_dim, n)
            accum = dim_mul(accum, powered) if op != "/" else dim_div(accum, powered)
            last_tok_dim = powered
        elif m.group(7) is not None:  # plain number
            # numbers are dimensionless — no-op on dim, but track for last_tok
            last_tok_dim = DIM_DIMENSIONLESS
        elif m.group(8) is not None:  # * or /
            op = m.group(8)
            last_tok_dim = None
    return accum


# ---------------------------------------------------------------------------
# Equation extraction.

_EQ_BLOCK_RE = re.compile(
    r"\$\$([^$]+?)\$\$"
    r"|\$([^$\n]+?)\$"
    r"|\\\[([^\]]+?)\\\]"
    r"|\\begin\{(?:equation|align|gather|equation\*|align\*)\}(.+?)"
    r"\\end\{(?:equation|align|gather|equation\*|align\*)\}",
    re.DOTALL,
)


def _split_eq_lines(block: str) -> list[str]:
    """align/gather may contain \\\\ separators. Split into per-line eqs."""
    return [ln.strip() for ln in re.split(r"\\\\", block) if ln.strip()]


def extract_equations(text: str) -> list[str]:
    """Find every `lhs = rhs` inside math blocks. Returns list of lines."""
    out: list[str] = []
    for m in _EQ_BLOCK_RE.finditer(text):
        block = next((g for g in m.groups() if g), "") or ""
        for line in _split_eq_lines(block):
            # strip \label{...}, \nonumber, &
            line = re.sub(r"\\label\{[^}]*\}", "", line)
            line = line.replace("\\nonumber", "").replace("&", "")
            if "=" in line and "\\le" not in line and "\\ge" not in line:
                out.append(line)
    return out


# ---------------------------------------------------------------------------
# Public check.

@dataclass
class EqCheckResult:
    eq: str
    status: str = "SKIP"   # OK | MISMATCH | SKIP
    lhs_dim: Optional[tuple[int, ...]] = None
    rhs_dim: Optional[tuple[int, ...]] = None
    note: str = ""


@dataclass
class DimCheckResult:
    n_total: int = 0
    n_ok: int = 0
    n_mismatch: int = 0
    n_skip: int = 0
    mismatches: list[EqCheckResult] = field(default_factory=list)
    elapsed_sec: float = 0.0
    cost_usd: float = 0.0  # always 0 — local


def check_text(text: str, *, max_eq: int = 40) -> DimCheckResult:
    """Scan `text` for equations and dimension-check each. Returns
    DimCheckResult with per-mismatch detail. Capped at `max_eq` to avoid
    pathological scans."""
    started = time.time()
    res = DimCheckResult()
    eqs = extract_equations(text)[:max_eq]
    for eq in eqs:
        # split on first = (avoid >=, ==)
        parts = re.split(r"(?<![=<>!])=(?!=)", eq, maxsplit=1)
        if len(parts) != 2:
            res.n_skip += 1
            continue
        lhs_expr, rhs_expr = parts
        lhs_dim = _eval_dim(lhs_expr.strip())
        rhs_dim = _eval_dim(rhs_expr.strip())
        res.n_total += 1
        check = EqCheckResult(eq=eq[:200], lhs_dim=lhs_dim, rhs_dim=rhs_dim)
        if lhs_dim is None or rhs_dim is None:
            check.status = "SKIP"
            check.note = "unparsed token / unknown symbol"
            res.n_skip += 1
        elif lhs_dim == rhs_dim:
            check.status = "OK"
            res.n_ok += 1
        else:
            check.status = "MISMATCH"
            check.note = f"LHS={lhs_dim} ≠ RHS={rhs_dim}"
            res.n_mismatch += 1
            res.mismatches.append(check)
    res.elapsed_sec = time.time() - started
    return res
