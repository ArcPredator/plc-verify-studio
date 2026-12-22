"""Static IEC 61131-3 ST semantic analyzer, type checker, safety linter, and optional external RuSTy hook."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from plc_verify_studio.core.types import DiagnosticMessage, PlcSpecification
from plc_verify_studio.runtime.invariants import compile_safety_invariant
from plc_verify_studio.st_compiler.lexer import LexerError
from plc_verify_studio.st_compiler.parser import (
    AssignStmt,
    BinaryExpr,
    CaseStmt,
    Expr,
    FbCallStmt,
    IfStmt,
    LiteralExpr,
    ParseError,
    ProgramUnit,
    Stmt,
    UnaryExpr,
    VarRefExpr,
    parse_st,
)

SCALAR_TYPES = frozenset({"BOOL", "INT", "DINT", "REAL", "LREAL", "TIME"})
STANDARD_FBS = frozenset({"TON", "TOF", "TP", "R_TRIG", "F_TRIG"})
NUMERIC_TYPES = frozenset({"INT", "DINT", "REAL", "LREAL"})

FB_MEMBERS: dict[str, dict[str, str]] = {
    "TON": {"IN": "BOOL", "PT": "TIME", "Q": "BOOL", "ET": "TIME"},
    "TOF": {"IN": "BOOL", "PT": "TIME", "Q": "BOOL", "ET": "TIME"},
    "TP": {"IN": "BOOL", "PT": "TIME", "Q": "BOOL", "ET": "TIME"},
    "R_TRIG": {"CLK": "BOOL", "Q": "BOOL"},
    "F_TRIG": {"CLK": "BOOL", "Q": "BOOL"},
}


FB_INPUT_PINS: dict[str, frozenset[str]] = {
    "TON": frozenset({"IN", "PT"}),
    "TOF": frozenset({"IN", "PT"}),
    "TP": frozenset({"IN", "PT"}),
    "R_TRIG": frozenset({"CLK"}),
    "F_TRIG": frozenset({"CLK"}),
}

FB_OUTPUT_PINS: dict[str, frozenset[str]] = {
    "TON": frozenset({"Q", "ET"}),
    "TOF": frozenset({"Q", "ET"}),
    "TP": frozenset({"Q", "ET"}),
    "R_TRIG": frozenset({"Q"}),
    "F_TRIG": frozenset({"Q"}),
}


def compile_and_analyze_st(
    source: str,
    run_external_compiler: bool = True,
) -> tuple[ProgramUnit | None, list[DiagnosticMessage], str]:
    """Parse, type-check (IEC 61131-3 case-insensitive identifiers), and safety-lint ST source."""
    diags: list[DiagnosticMessage] = []
    compiler_label = "Internal IEC 61131-3 AST Compiler"

    try:
        ast = parse_st(source)
    except (LexerError, ParseError) as exc:
        diags.append(DiagnosticMessage(rule_id="ST-SYNTAX", severity="ERROR", line=exc.line, message=str(exc)))
        return None, diags, compiler_label

    # 1. Build case-insensitive symbol table (IEC 61131-3 identifiers are case-insensitive!)
    sym_type: dict[str, str] = {}
    sym_section: dict[str, str] = {}
    canonical_name: dict[str, str] = {}
    referenced: set[str] = set()
    written_outputs: set[str] = set()

    for decl in ast.declarations:
        key = decl.name.upper()
        if key in sym_type:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-DUP-DECL",
                    severity="ERROR",
                    line=decl.line,
                    message=f"Duplicate variable declaration '{decl.name}' (conflicts with '{canonical_name[key]}').",
                )
            )
            continue
        if decl.data_type not in SCALAR_TYPES and decl.data_type not in STANDARD_FBS:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-UNKNOWN-TYPE",
                    severity="ERROR",
                    line=decl.line,
                    message=f"Unsupported IEC 61131-3 data type '{decl.data_type}' for '{decl.name}'.",
                )
            )
        sym_type[key] = decl.data_type
        sym_section[key] = decl.section
        canonical_name[key] = decl.name

    def _check_assignment_compat(tgt_key: str, val_t: str | None, line: int, label: str) -> None:
        if not val_t or tgt_key not in sym_type:
            return
        tgt_t = sym_type[tgt_key]
        if tgt_t in STANDARD_FBS:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-TYPE",
                    severity="ERROR",
                    line=line,
                    message=f"Cannot assign directly to Function Block instance '{label}' of type {tgt_t}.",
                )
            )
            return
        if val_t in STANDARD_FBS:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-TYPE",
                    severity="ERROR",
                    line=line,
                    message=f"Cannot assign Function Block type {val_t} as scalar value to '{label}' (access '.Q' or '.ET').",
                )
            )
            return
        if tgt_t == "BOOL" and val_t != "BOOL":
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-TYPE",
                    severity="ERROR",
                    line=line,
                    message=f"Cannot assign {val_t} to BOOL variable '{label}'.",
                )
            )
        elif tgt_t in NUMERIC_TYPES and val_t in ("BOOL", "TIME"):
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-TYPE",
                    severity="ERROR",
                    line=line,
                    message=f"Cannot assign {val_t} to numeric variable '{label}'.",
                )
            )
        elif tgt_t in ("INT", "DINT") and val_t in ("REAL", "LREAL"):
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-TYPE",
                    severity="ERROR",
                    line=line,
                    message=f"Implicit narrowing assignment from {val_t} to {tgt_t} variable '{label}' is disallowed in IEC 61131-3.",
                )
            )
        elif tgt_t == "TIME" and val_t != "TIME":
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-TYPE",
                    severity="ERROR",
                    line=line,
                    message=f"Cannot assign {val_t} to TIME variable '{label}'.",
                )
            )

    def infer_expr(expr: Expr) -> str | None:
        if isinstance(expr, LiteralExpr):
            return expr.literal_type
        if isinstance(expr, VarRefExpr):
            key = expr.name.upper()
            if key not in sym_type:
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-UNDECL",
                        severity="ERROR",
                        line=expr.line,
                        message=f"Undeclared variable '{expr.name}'.",
                    )
                )
                return None
            referenced.add(key)
            t = sym_type[key]
            if expr.member is not None:
                if t not in FB_MEMBERS or expr.member not in FB_MEMBERS[t]:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="ST-BAD-MEMBER",
                            severity="ERROR",
                            line=expr.line,
                            message=f"Type '{t}' has no member '.{expr.member}' on '{expr.name}'.",
                        )
                    )
                    return None
                return FB_MEMBERS[t][expr.member]
            return t
        if isinstance(expr, UnaryExpr):
            sub = infer_expr(expr.operand)
            if sub in STANDARD_FBS:
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-TYPE",
                        severity="ERROR",
                        line=expr.line,
                        message=f"Operator {expr.op} cannot be applied to Function Block type {sub}.",
                    )
                )
                return None
            if expr.op == "NOT" and sub and sub != "BOOL":
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-TYPE",
                        severity="ERROR",
                        line=expr.line,
                        message=f"Operator NOT requires BOOL operand, got {sub}.",
                    )
                )
            if expr.op == "-" and sub and sub not in (NUMERIC_TYPES | {"TIME"}):
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-TYPE",
                        severity="ERROR",
                        line=expr.line,
                        message=f"Unary '-' requires numeric/TIME operand, got {sub}.",
                    )
                )
            return sub
        if isinstance(expr, BinaryExpr):
            lt = infer_expr(expr.left)
            rt = infer_expr(expr.right)
            if lt in STANDARD_FBS or rt in STANDARD_FBS:
                bad_t = lt if lt in STANDARD_FBS else rt
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-TYPE",
                        severity="ERROR",
                        line=expr.line,
                        message=f"Operator '{expr.op}' cannot be applied to Function Block type {bad_t} (access '.Q' or '.ET').",
                    )
                )
                return None
            if expr.op in ("AND", "OR", "XOR"):
                if lt and lt != "BOOL":
                    diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=expr.line, message=f"Left operand of {expr.op} must be BOOL, got {lt}."))
                if rt and rt != "BOOL":
                    diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=expr.line, message=f"Right operand of {expr.op} must be BOOL, got {rt}."))
                return "BOOL"
            if expr.op in ("=", "<>", "<", "<=", ">", ">="):
                if lt and rt:
                    l_cat = "BOOL" if lt == "BOOL" else "TIME" if lt == "TIME" else "NUM"
                    r_cat = "BOOL" if rt == "BOOL" else "TIME" if rt == "TIME" else "NUM"
                    if l_cat != r_cat:
                        diags.append(
                            DiagnosticMessage(
                                rule_id="ST-TYPE",
                                severity="ERROR",
                                line=expr.line,
                                message=f"Incompatible operand types for '{expr.op}': {lt} and {rt}.",
                            )
                        )
                    elif expr.op in ("<", "<=", ">", ">=") and l_cat == "BOOL":
                        diags.append(
                            DiagnosticMessage(
                                rule_id="ST-TYPE",
                                severity="ERROR",
                                line=expr.line,
                                message=f"Ordering operator '{expr.op}' cannot be applied to BOOL operands.",
                            )
                        )
                return "BOOL"
            # Arithmetic operators: +, -, *, /, MOD
            if expr.op == "MOD":
                if lt and lt not in ("INT", "DINT"):
                    diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=expr.line, message=f"Left operand of MOD must be integer, got {lt}."))
                if rt and rt not in ("INT", "DINT"):
                    diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=expr.line, message=f"Right operand of MOD must be integer, got {rt}."))
                return "INT"
            if lt == "BOOL" or rt == "BOOL":
                diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=expr.line, message=f"Arithmetic operator '{expr.op}' cannot take BOOL operands."))
                return None
            if lt == "TIME" or rt == "TIME":
                if expr.op in ("+", "-") and lt == "TIME" and rt == "TIME":
                    return "TIME"
                if expr.op in ("*", "/") and lt == "TIME" and rt in NUMERIC_TYPES:
                    return "TIME"
                diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=expr.line, message=f"Invalid TIME arithmetic '{lt} {expr.op} {rt}'."))
                return None
            if lt in ("REAL", "LREAL") or rt in ("REAL", "LREAL"):
                return "REAL"
            return lt or rt
        return None

    def _has_var_ref(expr: Expr) -> bool:
        if isinstance(expr, VarRefExpr):
            return True
        if isinstance(expr, UnaryExpr):
            return _has_var_ref(expr.operand)
        if isinstance(expr, BinaryExpr):
            return _has_var_ref(expr.left) or _has_var_ref(expr.right)
        return False

    # Validate declaration initial value expressions (must be constant literals, never forward/self VarRef!)
    for decl in ast.declarations:
        if decl.initial_expr is not None:
            if _has_var_ref(decl.initial_expr):
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-CONST-INIT",
                        severity="ERROR",
                        line=decl.line,
                        message=f"Variable '{decl.name}' initializer must be a constant expression (variable references not allowed).",
                    )
                )
            else:
                init_t = infer_expr(decl.initial_expr)
                _check_assignment_compat(decl.name.upper(), init_t, decl.line, decl.name)

    def check_stmts(stmts: list[Stmt]) -> None:
        for st in stmts:
            if isinstance(st, AssignStmt):
                tgt_key = st.target.upper()
                if tgt_key not in sym_type:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="ST-UNDECL",
                            severity="ERROR",
                            line=st.line,
                            message=f"Assignment to undeclared variable '{st.target}'.",
                        )
                    )
                else:
                    if sym_section[tgt_key] == "VAR_INPUT":
                        diags.append(
                            DiagnosticMessage(
                                rule_id="ST-WRITE-INPUT",
                                severity="ERROR",
                                line=st.line,
                                message=f"Illegal write to VAR_INPUT '{st.target}' (read-only per IEC 61131-3).",
                            )
                        )
                    if sym_section[tgt_key] == "VAR_OUTPUT":
                        written_outputs.add(tgt_key)
                    val_t = infer_expr(st.expr)
                    _check_assignment_compat(tgt_key, val_t, st.line, st.target)
            elif isinstance(st, FbCallStmt):
                fb_key = st.instance_name.upper()
                if fb_key not in sym_type:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="ST-UNDECL",
                            severity="ERROR",
                            line=st.line,
                            message=f"Undeclared function block instance '{st.instance_name}'.",
                        )
                    )
                else:
                    referenced.add(fb_key)
                    fb_t = sym_type[fb_key]
                    if fb_t not in STANDARD_FBS:
                        diags.append(
                            DiagnosticMessage(
                                rule_id="ST-NOT-FB",
                                severity="ERROR",
                                line=st.line,
                                message=f"'{st.instance_name}' has type {fb_t}, not a callable Function Block.",
                            )
                        )
                    else:
                        valid_pins = FB_MEMBERS[fb_t]
                        in_pins = FB_INPUT_PINS[fb_t]
                        out_pins = FB_OUTPUT_PINS[fb_t]
                        for pin, pin_expr in st.inputs.items():
                            pin_t = infer_expr(pin_expr)
                            if pin not in in_pins:
                                diags.append(DiagnosticMessage(rule_id="ST-BAD-PIN", severity="ERROR", line=st.line, message=f"Unknown or non-input pin '{pin}' on {fb_t} '{st.instance_name}'."))
                            elif pin_t and pin_t != valid_pins[pin]:
                                diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=st.line, message=f"Pin '{pin}' on {fb_t} expects {valid_pins[pin]}, got {pin_t}."))
                        for out_pin, target_var in st.outputs.items():
                            if out_pin not in out_pins:
                                diags.append(DiagnosticMessage(rule_id="ST-BAD-PIN", severity="ERROR", line=st.line, message=f"Unknown or non-output pin '{out_pin}' on {fb_t} '{st.instance_name}'."))
                                continue
                            tgt_key = target_var.upper()
                            if tgt_key not in sym_type:
                                diags.append(
                                    DiagnosticMessage(
                                        rule_id="ST-UNDECL",
                                        severity="ERROR",
                                        line=st.line,
                                        message=f"FB output assignment '{out_pin} => {target_var}' targets undeclared variable.",
                                    )
                                )
                                continue
                            if sym_section[tgt_key] == "VAR_INPUT":
                                diags.append(
                                    DiagnosticMessage(
                                        rule_id="ST-WRITE-INPUT",
                                        severity="ERROR",
                                        line=st.line,
                                        message=f"Illegal FB output write '{out_pin} => {target_var}' to read-only VAR_INPUT.",
                                    )
                                )
                            if sym_section[tgt_key] == "VAR_OUTPUT":
                                written_outputs.add(tgt_key)
                            _check_assignment_compat(tgt_key, valid_pins[out_pin], st.line, target_var)
            elif isinstance(st, IfStmt):
                for br in st.branches:
                    ct = infer_expr(br.condition)
                    if ct and ct != "BOOL":
                        diags.append(DiagnosticMessage(rule_id="ST-TYPE", severity="ERROR", line=br.line, message=f"IF condition must be BOOL, got {ct}."))
                    check_stmts(br.body)
                check_stmts(st.else_body)
            elif isinstance(st, CaseStmt):
                sel_t = infer_expr(st.selector)
                if sel_t and sel_t not in ("INT", "DINT"):
                    diags.append(
                        DiagnosticMessage(
                            rule_id="ST-TYPE",
                            severity="ERROR",
                            line=st.line,
                            message=f"CASE selector must be an integer (INT/DINT), got {sel_t}.",
                        )
                    )
                seen_labels: set[int] = set()
                for br in st.branches:
                    for lbl in br.labels:
                        if lbl in seen_labels:
                            diags.append(DiagnosticMessage(rule_id="ST-DUP-CASE", severity="ERROR", line=br.line, message=f"Duplicate CASE label {lbl}."))
                        seen_labels.add(lbl)
                    check_stmts(br.body)
                if st.else_body is None:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="SAFE-CASE-ELSE",
                            severity="WARNING",
                            line=st.line,
                            message="CASE statement lacks ELSE fail-safe default branch (recommended by IEC 61508).",
                        )
                    )
                else:
                    check_stmts(st.else_body)

    check_stmts(ast.body)

    # Check every declared VAR_OUTPUT is driven at least once
    for decl in ast.declarations:
        if decl.section == "VAR_OUTPUT" and decl.name.upper() not in written_outputs:
            diags.append(
                DiagnosticMessage(
                    rule_id="SAFE-UNDRIVEN-OUT",
                    severity="WARNING",
                    line=decl.line,
                    message=f"Declared VAR_OUTPUT '{decl.name}' is never assigned in the program body.",
                )
            )

    # Optional external RuSTy (`plc`) compiler verification when installed on host
    if run_external_compiler:
        rusty_bin = shutil.which("plc")
        if rusty_bin:
            compiler_label = "Internal AST Compiler + External RuSTy (`plc --check`)"
            with tempfile.TemporaryDirectory() as td:
                st_file = Path(td) / f"{ast.name}.st"
                st_file.write_text(source, encoding="utf-8")
                proc = subprocess.run([rusty_bin, "--check", str(st_file)], capture_output=True, text=True, check=False)
                if proc.returncode != 0:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="RUSTY-COMPILE",
                            severity="ERROR",
                            line=1,
                            message=f"RuSTy compiler rejected ST file: {(proc.stderr or proc.stdout).strip()[:240]}",
                        )
                    )

    return ast, diags, compiler_label


def check_spec_interface_alignment(
    ast: ProgramUnit,
    spec: PlcSpecification,
) -> list[DiagnosticMessage]:
    """Verify case-insensitively that an ST POU declares all required spec I/O types & invariant signals."""
    diags: list[DiagnosticMessage] = []
    decl_sections = {d.name.upper(): d.section for d in ast.declarations}
    decl_types = {d.name.upper(): d.data_type.upper() for d in ast.declarations}

    if ast.name.upper() != spec.program_name.upper():
        diags.append(
            DiagnosticMessage(
                rule_id="ST-SPEC-NAME",
                severity="WARNING",
                line=1,
                message=f"ST POU name '{ast.name}' differs from specification program_name '{spec.program_name}'.",
            )
        )

    for inp in spec.inputs:
        key = inp.name.upper()
        exp_t = inp.data_type.upper()
        if key not in decl_sections:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-IO",
                    severity="ERROR",
                    line=1,
                    message=f"Required specification VAR_INPUT '{inp.name}' is not declared in ST program '{ast.name}'.",
                )
            )
        elif decl_sections[key] != "VAR_INPUT":
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-IO",
                    severity="ERROR",
                    line=1,
                    message=f"Specification input '{inp.name}' is declared in {decl_sections[key]} instead of VAR_INPUT.",
                )
            )
        elif decl_types[key] in STANDARD_FBS or decl_types[key] != exp_t:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-IO",
                    severity="ERROR",
                    line=1,
                    message=f"Specification input '{inp.name}' expects type {exp_t}, but ST declares {decl_types[key]}.",
                )
            )

    for out in spec.outputs:
        key = out.name.upper()
        exp_t = out.data_type.upper()
        if key not in decl_sections:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-IO",
                    severity="ERROR",
                    line=1,
                    message=f"Required specification VAR_OUTPUT '{out.name}' is not declared in ST program '{ast.name}'.",
                )
            )
        elif decl_sections[key] != "VAR_OUTPUT":
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-IO",
                    severity="ERROR",
                    line=1,
                    message=f"Specification output '{out.name}' is declared in {decl_sections[key]} instead of VAR_OUTPUT.",
                )
            )
        elif decl_types[key] in STANDARD_FBS or decl_types[key] != exp_t:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-IO",
                    severity="ERROR",
                    line=1,
                    message=f"Specification output '{out.name}' expects type {exp_t}, but ST declares {decl_types[key]}.",
                )
            )

    # Verify every (signal, member) referenced by safety invariants is valid & runtime-accessible!
    for inv in spec.safety_invariants:
        try:
            compiled = compile_safety_invariant(inv)
        except Exception as exc:
            diags.append(
                DiagnosticMessage(
                    rule_id="ST-SPEC-INV",
                    severity="ERROR",
                    line=1,
                    message=f"Safety invariant '{inv.invariant_id}' failed to parse: {exc}",
                )
            )
            continue
        for sig_name, member in sorted(compiled.referenced_signal_refs()):
            key = sig_name.upper()
            if key not in decl_types:
                diags.append(
                    DiagnosticMessage(
                        rule_id="ST-SPEC-IO",
                        severity="ERROR",
                        line=1,
                        message=f"Safety invariant '{inv.invariant_id}' references undeclared ST signal '{sig_name}'.",
                    )
                )
                continue
            sig_t = decl_types[key]
            if member is None:
                if sig_t in STANDARD_FBS:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="ST-SPEC-IO",
                            severity="ERROR",
                            line=1,
                            message=(
                                f"Safety invariant '{inv.invariant_id}' references bare Function Block "
                                f"'{sig_name}' ({sig_t}) without a member pin (e.g. '.Q')."
                            ),
                        )
                    )
            else:
                mem_u = member.upper()
                if sig_t not in FB_MEMBERS or mem_u not in FB_MEMBERS[sig_t]:
                    diags.append(
                        DiagnosticMessage(
                            rule_id="ST-SPEC-IO",
                            severity="ERROR",
                            line=1,
                            message=(
                                f"Safety invariant '{inv.invariant_id}' references invalid member "
                                f"'.{member}' on '{sig_name}' (type {sig_t})."
                            ),
                        )
                    )

    return diags
