"""SMT-based inequality / arithmetic claim verification.

Reference: Z3 (de Moura & Bjorner, MSR). Decides linear arithmetic, bitvector,
and a useful slice of nonlinear-real claims (with timeout).

Why papers-net needs this: PAL recomputes one numerical instance; Lean
type-checks theorem skeletons. Neither verifies "for all x in [a,b], f(x) ≤
g(x)" or "the constant 1/8 is the tight bound" universally. Z3 closes that
gap in ms — without proof obligations, without API cost.

Pragmatic MVP (5 May 2026, Faz 2 Tier A — Alperen onayı):
  - LaTeX inequality scanner: regex over `lhs ≤ rhs` / `lhs < rhs` /
    `lhs \\le rhs` / `lhs \\geq rhs` patterns inside math blocks.
  - Symbol parser: simple polynomial-friendly token grammar (variables,
    integer/rational coefficients, +, -, *, /, ^N where N is integer).
    Forbidden: trig, log, exp, derivatives, integrals, fractions of
    expressions (unless trivially representable).
  - Z3 driver: free variables declared as Real, the negation of the claim
    is asserted, solver searches for a counterexample. UNSAT → claim holds
    universally; SAT → counterexample produced; UNKNOWN → skip.
  - Conservative: anything with non-polynomial constructs → SKIP.

API:
  check_text(text, timeout_ms=2000) -> SMTCheckResult
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Inequality scanner.

# Match `lhs <op> rhs` inside math blocks. Operators we care about:
# \le, \leq, \ge, \geq, <, >. Equality (=) is handled by dimcheck.
_OPS_PATTERNS = (
    (r"\\leq?", "<="),
    (r"\\geq?", ">="),
    (r"<", "<"),
    (r">", ">"),
)

_MATH_BLOCK_RE = re.compile(
    r"\$\$([^$]+?)\$\$"
    r"|\$([^$\n]+?)\$"
    r"|\\\[([^\]]+?)\\\]"
    r"|\\begin\{(?:equation|align|gather|equation\*|align\*)\}(.+?)"
    r"\\end\{(?:equation|align|gather|equation\*|align\*)\}",
    re.DOTALL,
)


def _split_lines(block: str) -> list[str]:
    return [ln.strip() for ln in re.split(r"\\\\", block) if ln.strip()]


def _find_op(line: str) -> Optional[tuple[int, int, str]]:
    """Return (start, end, normalized_op) for the FIRST inequality op found.
    Order matters: longer LaTeX patterns first so `\\leq` doesn't get
    cut as `<` + leftovers."""
    for pat, norm in _OPS_PATTERNS:
        m = re.search(pat, line)
        if m:
            return m.start(), m.end(), norm
    return None


def extract_inequalities(text: str) -> list[tuple[str, str, str]]:
    """Return list of (lhs_str, op, rhs_str) tuples scanned from math blocks."""
    out: list[tuple[str, str, str]] = []
    for m in _MATH_BLOCK_RE.finditer(text):
        block = next((g for g in m.groups() if g), "") or ""
        for line in _split_lines(block):
            line = re.sub(r"\\label\{[^}]*\}", "", line)
            line = line.replace("\\nonumber", "").replace("&", "")
            tup = _find_op(line)
            if not tup:
                continue
            s, e, op = tup
            lhs = line[:s].strip()
            rhs = line[e:].strip()
            if not lhs or not rhs:
                continue
            out.append((lhs, op, rhs))
    return out


# ---------------------------------------------------------------------------
# Polynomial expression → Z3.
#
# Forbidden tokens make the whole expression UNKNOWN (skip).

_FORBIDDEN_TOKENS = (
    "\\sin", "\\cos", "\\tan", "\\arcsin", "\\arccos", "\\arctan",
    "\\sinh", "\\cosh", "\\tanh",
    "\\log", "\\ln", "\\exp", "\\sqrt",
    "\\sum", "\\int", "\\prod", "\\partial", "\\nabla",
    "\\langle", "\\rangle", "\\det", "\\dot", "\\ddot",
    "\\left", "\\right", "(", ")",
)

# Greedy token regex for polynomial bodies.
_EXPR_TOK_RE = re.compile(
    r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}"
    r"|(\\[a-zA-Z]+)"
    r"|([a-zA-Z](?:_\{[^{}]*\}|_\d+)?)"
    r"|(\^\{[^{}]*\}|\^[+\-]?\d+)"
    r"|([0-9]+(?:\.[0-9]+)?)"
    r"|([\+\-\*/])"
)


def _looks_polynomial(s: str) -> bool:
    if not s.strip():
        return False
    for f in _FORBIDDEN_TOKENS:
        if f in s:
            return False
    return True


def _strip_subscript(tok: str) -> str:
    tok = re.sub(r"_\{[^}]*\}", "", tok)
    tok = re.sub(r"_\d+$", "", tok)
    return tok


def _expr_to_z3(expr: str, env: dict, z3_mod):
    """Walk a polynomial-ish LaTeX expression and build a Z3 term.

    `env` maps symbol-name → Z3 Real. New symbols are created on demand.
    Returns the Z3 expression, or None if unparseable."""
    if not expr or not expr.strip():
        return z3_mod.RealVal(0)
    if not _looks_polynomial(expr):
        return None

    # Leading unary +/- handling: parser starts with cur=1 + op="+" so a
    # leading "-" would make `accum = 1 - rest`. Pre-pend "0" so it
    # parses as `0 - rest = -rest`.
    s = expr.strip()
    if s.startswith("-") or s.startswith("+"):
        expr = "0 " + s

    # We build using a simple operator-precedence parser variant.
    # Internally: track running term, current sign, and explicit *,/ ops.
    # ^N attaches to the previous symbol (RHS of *).
    pos = 0
    accum = None              # full expression accumulator
    cur = z3_mod.RealVal(1)   # current product term being built
    prev_node = None          # used by ^N
    op = "+"                  # accumulator operator
    factor_op = "*"           # within current product

    def _flush():
        nonlocal accum, cur, op
        if accum is None:
            accum = cur if op == "+" else -cur
        else:
            accum = accum + cur if op == "+" else accum - cur
        cur = z3_mod.RealVal(1)

    while pos < len(expr):
        if expr[pos] in " \t\n":
            pos += 1
            continue
        m = _EXPR_TOK_RE.match(expr, pos)
        if not m:
            return None
        pos = m.end()
        if m.group(1) is not None:  # \frac{a}{b}
            num = _expr_to_z3(m.group(1), env, z3_mod)
            den = _expr_to_z3(m.group(2), env, z3_mod)
            if num is None or den is None:
                return None
            node = num / den
            cur = cur * node if factor_op == "*" else cur / node
            prev_node = node
            factor_op = "*"
        elif m.group(3) is not None or m.group(4) is not None:  # symbol
            tok = (m.group(3) or m.group(4)).strip()
            base = _strip_subscript(tok)
            if base not in env:
                env[base] = z3_mod.Real(base)
            node = env[base]
            cur = cur * node if factor_op == "*" else cur / node
            prev_node = node
            factor_op = "*"
        elif m.group(5) is not None:  # ^N
            raw = m.group(5).lstrip("^").strip("{}")
            try:
                n = int(raw)
            except ValueError:
                return None
            if prev_node is None:
                return None
            # cur currently has prev_node multiplied in; replace with prev_node ** n
            # Approach: divide cur by prev_node, multiply by prev_node ** n.
            powered = prev_node ** n
            if factor_op != "/":
                cur = cur / prev_node * powered
            else:
                cur = cur * prev_node / powered
            prev_node = powered
        elif m.group(6) is not None:  # number
            v = float(m.group(6))
            node = z3_mod.RealVal(v)
            cur = cur * node if factor_op == "*" else cur / node
            prev_node = node
            factor_op = "*"
        elif m.group(7) is not None:  # +, -, *, /
            sym = m.group(7)
            if sym in ("+", "-"):
                _flush()
                op = sym
                cur = z3_mod.RealVal(1)
                prev_node = None
                factor_op = "*"
            else:
                factor_op = sym
                prev_node = None
    # final flush
    _flush()
    return accum


# ---------------------------------------------------------------------------
# Public check.

@dataclass
class IneqResult:
    lhs: str
    op: str
    rhs: str
    status: str = "SKIP"   # HOLDS | COUNTEREXAMPLE | SKIP
    counterexample: dict | None = None
    note: str = ""


@dataclass
class SMTCheckResult:
    n_total: int = 0
    n_holds: int = 0
    n_counterexample: int = 0
    n_skip: int = 0
    counterexamples: list[IneqResult] = field(default_factory=list)
    elapsed_sec: float = 0.0
    cost_usd: float = 0.0


def _z3_check_one(lhs: str, op: str, rhs: str, *, timeout_ms: int) -> IneqResult:
    res = IneqResult(lhs=lhs[:120], op=op, rhs=rhs[:120])
    try:
        import z3
    except ImportError:
        res.status = "SKIP"
        res.note = "z3 not installed"
        return res

    env: dict = {}
    lhs_e = _expr_to_z3(lhs, env, z3)
    rhs_e = _expr_to_z3(rhs, env, z3)
    if lhs_e is None or rhs_e is None:
        res.note = "non-polynomial / unparseable"
        return res

    if not env:
        # constant inequality — evaluate directly
        s = z3.Solver()
        s.set("timeout", timeout_ms)
        if op == "<=":  claim = lhs_e <= rhs_e
        elif op == ">=": claim = lhs_e >= rhs_e
        elif op == "<":  claim = lhs_e <  rhs_e
        elif op == ">":  claim = lhs_e >  rhs_e
        else:
            res.note = f"unknown op {op}"
            return res
        s.add(z3.Not(claim))
        verdict = s.check()
        if verdict == z3.unsat:
            res.status = "HOLDS"
        elif verdict == z3.sat:
            res.status = "COUNTEREXAMPLE"
            res.counterexample = {}
        else:
            res.note = "z3 unknown"
        return res

    # Universal claim: assert NEGATION; if UNSAT, claim holds for all reals.
    s = z3.Solver()
    s.set("timeout", timeout_ms)
    if op == "<=":  claim = lhs_e <= rhs_e
    elif op == ">=": claim = lhs_e >= rhs_e
    elif op == "<":  claim = lhs_e <  rhs_e
    elif op == ">":  claim = lhs_e >  rhs_e
    else:
        res.note = f"unknown op {op}"
        return res
    s.add(z3.Not(claim))
    verdict = s.check()
    if verdict == z3.unsat:
        res.status = "HOLDS"
    elif verdict == z3.sat:
        m = s.model()
        cex = {}
        for v in env:
            try:
                val = m.eval(env[v], model_completion=True)
                cex[v] = str(val)
            except Exception:
                pass
        res.status = "COUNTEREXAMPLE"
        res.counterexample = cex
    else:
        res.note = "z3 unknown / timeout"
    return res


def check_text(text: str, *, max_ineq: int = 25, timeout_ms: int = 2000) -> SMTCheckResult:
    """Scan `text` for inequalities and Z3-check each. Sub-second per claim
    on linear/quadratic; nonlinear may time out and be SKIP'd."""
    started = time.time()
    res = SMTCheckResult()
    ineqs = extract_inequalities(text)[:max_ineq]
    for lhs, op, rhs in ineqs:
        ir = _z3_check_one(lhs, op, rhs, timeout_ms=timeout_ms)
        res.n_total += 1
        if ir.status == "HOLDS":
            res.n_holds += 1
        elif ir.status == "COUNTEREXAMPLE":
            res.n_counterexample += 1
            res.counterexamples.append(ir)
        else:
            res.n_skip += 1
    res.elapsed_sec = time.time() - started
    return res
