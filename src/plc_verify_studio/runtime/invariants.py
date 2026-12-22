"""Boolean, relational, and temporal inter-cycle safety invariant evaluators executed on every PLC scan cycle."""

from __future__ import annotations

import re
from typing import Any

from plc_verify_studio.core.types import SafetyInvariant
from plc_verify_studio.st_compiler.lexer import tokenize_st
from plc_verify_studio.st_compiler.parser import (
    BinaryExpr,
    Expr,
    LiteralExpr,
    ParseError,
    UnaryExpr,
    VarRefExpr,
    _StParser,
)


def _split_implication(expr_str: str) -> tuple[str, str] | None:
    """Split a top-level implication `A -> B` or `A => B` outside parentheses."""
    depth = 0
    i = 0
    n = len(expr_str)
    while i < n:
        ch = expr_str[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and expr_str[i : i + 2] in ("->", "=>"):
            return expr_str[:i].strip(), expr_str[i + 2 :].strip()
        i += 1
    return None


def _parse_expr_only(expr_str: str) -> Expr:
    tokens = tokenize_st(expr_str)
    parser = _StParser(tokens)
    node = parser.parse_expr()
    if parser.cur.kind != "EOF":
        tok = parser.cur
        raise ParseError(
            f"Unexpected trailing token '{tok.value}' in safety invariant expression '{expr_str}'",
            tok.line,
        )
    return node


def extract_referenced_signal_refs(expr: Expr) -> set[tuple[str, str | None]]:
    """Collect `(base_name, member)` signal references from an AST expression."""
    if isinstance(expr, VarRefExpr):
        return {(expr.name, expr.member)}
    if isinstance(expr, UnaryExpr):
        return extract_referenced_signal_refs(expr.operand)
    if isinstance(expr, BinaryExpr):
        return extract_referenced_signal_refs(expr.left) | extract_referenced_signal_refs(expr.right)
    return set()


def extract_referenced_signals(expr: Expr) -> set[str]:
    """Collect base signal identifiers referenced by an AST expression."""
    return {name for name, _ in extract_referenced_signal_refs(expr)}


def _lookup_case_insensitive(env: dict[str, Any], key: str) -> tuple[bool, Any]:
    """Resolve an IEC 61131-3 signal or FB member name case-insensitively."""
    if key in env:
        return True, env[key]
    uk = key.upper()
    if uk in env:
        return True, env[uk]
    for k, v in env.items():
        if k.upper() == uk:
            return True, v
    return False, None


def eval_ast_expr(expr: Expr, env: dict[str, Any]) -> Any:
    """Evaluate a parsed ST expression against a signal environment (case-insensitive per IEC 61131-3)."""
    if isinstance(expr, LiteralExpr):
        return expr.value
    if isinstance(expr, VarRefExpr):
        key = f"{expr.name}.{expr.member}" if expr.member else expr.name
        found, val = _lookup_case_insensitive(env, key)
        if found:
            return val
        if expr.member is None:
            found2, val2 = _lookup_case_insensitive(env, expr.name)
            if found2:
                return val2
        raise KeyError(f"Unknown signal '{key}' during expression evaluation")
    if isinstance(expr, UnaryExpr):
        val = eval_ast_expr(expr.operand, env)
        if expr.op == "NOT":
            return not bool(val)
        if expr.op == "-":
            return -val
        raise ValueError(f"Unsupported unary op: {expr.op}")
    if isinstance(expr, BinaryExpr):
        op = expr.op
        if op == "AND":
            return bool(eval_ast_expr(expr.left, env)) and bool(eval_ast_expr(expr.right, env))
        if op == "OR":
            return bool(eval_ast_expr(expr.left, env)) or bool(eval_ast_expr(expr.right, env))
        if op == "XOR":
            return bool(eval_ast_expr(expr.left, env)) ^ bool(eval_ast_expr(expr.right, env))
        lv = eval_ast_expr(expr.left, env)
        rv = eval_ast_expr(expr.right, env)
        if op == "=":
            return lv == rv
        if op == "<>":
            return lv != rv
        if op == "<":
            return lv < rv
        if op == "<=":
            return lv <= rv
        if op == ">":
            return lv > rv
        if op == ">=":
            return lv >= rv
        if op == "+":
            return lv + rv
        if op == "-":
            return lv - rv
        if op == "*":
            return lv * rv
        if op == "/":
            if rv == 0:
                return 0 if (isinstance(lv, int) and not isinstance(lv, bool) and isinstance(rv, int) and not isinstance(rv, bool)) else 0.0
            if isinstance(lv, int) and not isinstance(lv, bool) and isinstance(rv, int) and not isinstance(rv, bool):
                # IEC 61131-3 integer division truncates toward zero (e.g. 5 / 2 = 2, -5 / 2 = -2)
                return int(lv / rv)
            return lv / rv
        if op == "MOD":
            if rv == 0:
                return 0
            # IEC 61131-3 truncated remainder (matches C/CODESYS/TwinCAT/RuSTy: -5 MOD 3 = -2)
            return lv - int(lv / rv) * rv
    raise ValueError(f"Unsupported AST expression node: {type(expr).__name__}")


class CompiledInvariant:
    """Pre-parsed per-cycle boolean safety invariant supporting logical implication `A -> B`."""

    def __init__(self, expression: str) -> None:
        self.expression = re.sub(r"\s+", " ", expression.strip())
        imp = _split_implication(self.expression)
        if imp is not None:
            self._antecedent: Expr | None = _parse_expr_only(imp[0])
            self._consequent: Expr = _parse_expr_only(imp[1])
        else:
            self._antecedent = None
            self._consequent = _parse_expr_only(self.expression)
        self.has_antecedent: bool = self._antecedent is not None
        self.last_cycle_triggered: bool = False

    def referenced_signal_refs(self) -> set[tuple[str, str | None]]:
        refs = extract_referenced_signal_refs(self._consequent)
        if self._antecedent is not None:
            refs |= extract_referenced_signal_refs(self._antecedent)
        return refs

    def referenced_signals(self) -> set[str]:
        return {name for name, _ in self.referenced_signal_refs()}

    def reset(self) -> None:
        self.last_cycle_triggered = False

    def check_cycle(self, env: dict[str, Any], dt_ms: int) -> bool:
        return self.holds(env)

    def holds(self, env: dict[str, Any]) -> bool:
        if self._antecedent is not None:
            if not bool(eval_ast_expr(self._antecedent, env)):
                self.last_cycle_triggered = False
                return True
            self.last_cycle_triggered = True
        else:
            self.last_cycle_triggered = True
        return bool(eval_ast_expr(self._consequent, env))


class CompiledDeadtimeInvariant:
    """Stateful multi-cycle safety invariant enforcing >= `min_deadtime_ms` with BOTH signals OFF between transitions."""

    def __init__(self, from_signal: str, to_signal: str, min_deadtime_ms: int) -> None:
        self.from_signal = from_signal
        self.to_signal = to_signal
        self.min_deadtime_ms = min_deadtime_ms
        self.has_antecedent: bool = True
        self.last_cycle_triggered: bool = False
        self._armed = False
        self._off_elapsed_ms = 0

    def referenced_signal_refs(self) -> set[tuple[str, str | None]]:
        def _split_sig(s: str) -> tuple[str, str | None]:
            if "." in s:
                base, mem = s.split(".", 1)
                return base, mem
            return s, None

        return {_split_sig(self.from_signal), _split_sig(self.to_signal)}

    def referenced_signals(self) -> set[str]:
        return {self.from_signal, self.to_signal}

    def reset(self) -> None:
        self._armed = False
        self._off_elapsed_ms = 0
        self.last_cycle_triggered = False

    def check_cycle(self, env: dict[str, Any], dt_ms: int) -> bool:
        ok_f, fv = _lookup_case_insensitive(env, self.from_signal)
        ok_t, tv = _lookup_case_insensitive(env, self.to_signal)
        if not ok_f:
            raise KeyError(f"Unknown signal '{self.from_signal}' in dead-time invariant")
        if not ok_t:
            raise KeyError(f"Unknown signal '{self.to_signal}' in dead-time invariant")
        from_on = bool(fv)
        to_on = bool(tv)
        self.last_cycle_triggered = False

        if from_on and to_on:
            # Simultaneous energization violates dead-time immediately (0 ms separation)
            self._armed = True
            self._off_elapsed_ms = 0
            self.last_cycle_triggered = True
            return False
        if from_on:
            self._armed = True
            self._off_elapsed_ms = 0
            return True
        if to_on:
            if self._armed:
                self.last_cycle_triggered = True
                if self._off_elapsed_ms < self.min_deadtime_ms:
                    self._armed = False
                    self._off_elapsed_ms = 0
                    return False
            self._armed = False
            self._off_elapsed_ms = 0
            return True
        # Both OFF: accumulate confirmed dead-time scan cycles after `from_signal` opened
        if self._armed:
            self._off_elapsed_ms += dt_ms
        return True


def compile_safety_invariant(inv: SafetyInvariant) -> CompiledInvariant | CompiledDeadtimeInvariant:
    """Compile a declarative SafetyInvariant (boolean per-cycle or inter-cycle dead-time) into an evaluator."""
    if inv.kind == "transition_deadtime":
        if not inv.from_signal or not inv.to_signal or inv.min_deadtime_ms is None:
            raise ValueError(
                f"Invariant '{inv.invariant_id}' has kind='transition_deadtime' "
                "but is missing from_signal, to_signal, or min_deadtime_ms."
            )
        return CompiledDeadtimeInvariant(inv.from_signal, inv.to_signal, inv.min_deadtime_ms)
    return CompiledInvariant(inv.expression)
