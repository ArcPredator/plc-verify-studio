"""Unit tests for the IEC 61131-3 ST Lexer, AST Parser, Case-Insensitive Type Checker, FB Outputs & RuSTy Hook."""

from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import pytest

from plc_verify_studio.runtime.plc_sim import PlcScanRuntime
from plc_verify_studio.st_compiler.analyzer import compile_and_analyze_st
from plc_verify_studio.st_compiler.lexer import parse_iec_time_ms


def test_iec_time_literal_parsing() -> None:
    assert parse_iec_time_ms("T#50ms") == 50
    assert parse_iec_time_ms("T#2s") == 2000
    assert parse_iec_time_ms("TIME#1m30s") == 90000
    assert parse_iec_time_ms("T#1.5s") == 1500


def test_static_analyzer_catches_illegal_input_write_and_type_mismatch() -> None:
    bad_st = """
PROGRAM PRG_Bad
VAR_INPUT
    In_Btn : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Lamp : BOOL := FALSE;
END_VAR
VAR
    Count : INT := 0;
END_VAR
In_Btn := TRUE;
Out_Lamp := 42;
Count := UnknownVar + 1;
END_PROGRAM
"""
    ast, diags, _ = compile_and_analyze_st(bad_st, run_external_compiler=False)
    assert ast is not None
    rules = {d.rule_id for d in diags}
    assert "ST-WRITE-INPUT" in rules
    assert "ST-TYPE" in rules
    assert "ST-UNDECL" in rules


def test_static_safety_linter_flags_missing_case_else() -> None:
    no_else_st = """
PROGRAM PRG_NoElse
VAR_OUTPUT
    Out_Run : BOOL := FALSE;
END_VAR
VAR
    State : INT := 0;
END_VAR
CASE State OF
    0: Out_Run := FALSE;
    10: Out_Run := TRUE;
END_CASE;
END_PROGRAM
"""
    _, diags, _ = compile_and_analyze_st(no_else_st, run_external_compiler=False)
    assert any(d.rule_id == "SAFE-CASE-ELSE" and d.severity == "WARNING" for d in diags)


def test_case_insensitive_identifiers_and_function_block_execution() -> None:
    # Per IEC 61131-3, identifiers (`State` vs `state`, `In_Run` vs `in_run`, `T_Del` vs `t_del`) are case-insensitive!
    fb_st = """
FUNCTION_BLOCK FB_MixedCaseDelay
VAR_INPUT
    In_Run : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Ready : BOOL := FALSE;
END_VAR
VAR
    State : INT := 0;
    T_Del : TON;
END_VAR

t_del(IN := in_run, PT := T#20ms);
IF t_del.q THEN
    state := 10;
ELSE
    STATE := 0;
END_IF;
out_ready := (STATE = 10);
END_FUNCTION_BLOCK
"""
    ast, diags, _ = compile_and_analyze_st(fb_st, run_external_compiler=False)
    assert ast is not None
    assert ast.unit_kind == "FUNCTION_BLOCK"
    assert not diags

    rt = PlcScanRuntime(ast, scan_time_ms=10)
    rt.set_inputs({"in_run": True})
    env0 = rt.step_cycle()  # Rising edge: ET = 0 ms
    assert env0["Out_Ready"] is False
    env1 = rt.step_cycle()  # 10 ms elapsed
    assert env1["Out_Ready"] is False
    env2 = rt.step_cycle()  # 20 ms elapsed -> TON.Q = TRUE -> State = 10
    assert env2["State"] == 10
    assert env2["Out_Ready"] is True


def test_fb_output_pin_validation_and_runtime_binding() -> None:
    good_st = """
PROGRAM PRG_FbOutputs
VAR_INPUT
    In_Cmd : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Done : BOOL := FALSE;
END_VAR
VAR
    T1      : TON;
    Elapsed : TIME := T#0ms;
END_VAR
T1(IN := In_Cmd, PT := T#10ms, Q => Out_Done, ET => Elapsed);
END_PROGRAM
"""
    ast, diags, _ = compile_and_analyze_st(good_st, run_external_compiler=False)
    assert ast is not None
    assert not diags  # Out_Done is driven via Q => Out_Done -> no SAFE-UNDRIVEN-OUT warning!

    rt = PlcScanRuntime(ast, scan_time_ms=10)
    rt.set_inputs({"In_Cmd": True})
    assert rt.step_cycle()["Out_Done"] is False
    env1 = rt.step_cycle()
    assert env1["Out_Done"] is True
    assert env1["Elapsed"] == 10

    bad_fb_out = """
PROGRAM PRG_BadFbOutputs
VAR_INPUT
    In_Cmd : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Flag : BOOL := FALSE;
END_VAR
VAR
    T1 : TON;
END_VAR
T1(IN := In_Cmd, PT := T#10ms, Q => In_Cmd, ET => Out_Flag);
T1(IN := In_Cmd, PT := T#10ms, IN => Out_Flag, Q => MissingTarget);
END_PROGRAM
"""
    _, bad_diags, _ = compile_and_analyze_st(bad_fb_out, run_external_compiler=False)
    rules = {d.rule_id for d in bad_diags}
    assert "ST-WRITE-INPUT" in rules  # Q => In_Cmd
    assert "ST-TYPE" in rules  # ET (TIME) => Out_Flag (BOOL)
    assert "ST-BAD-PIN" in rules  # IN is not an output pin
    assert "ST-UNDECL" in rules  # MissingTarget


@pytest.mark.parametrize("loop_stmt", ["FOR i := 1 TO 5 DO Out_Flag := TRUE; END_FOR;", "WHILE In_Cmd DO Out_Flag := TRUE; END_WHILE;"])
def test_unsupported_loops_emit_explicit_diagnostic(loop_stmt: str) -> None:
    st = f"""
PROGRAM PRG_Loop
VAR_INPUT
    In_Cmd : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Flag : BOOL := FALSE;
END_VAR
VAR
    i : INT := 0;
END_VAR
{loop_stmt}
END_PROGRAM
"""
    ast, diags, _ = compile_and_analyze_st(st, run_external_compiler=False)
    assert ast is None
    assert any(d.rule_id == "ST-SYNTAX" and "not supported" in d.message for d in diags)


def test_external_rusty_compiler_hook_pass_and_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    simple_st = """
PROGRAM PRG_Simple
VAR_OUTPUT
    Out_Ok : BOOL := FALSE;
END_VAR
Out_Ok := TRUE;
END_PROGRAM
"""
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/plc" if name == "plc" else None)

    # 1. RuSTy passes (returncode 0)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""))
    ast_ok, diags_ok, label_ok = compile_and_analyze_st(simple_st, run_external_compiler=True)
    assert ast_ok is not None
    assert "RuSTy" in label_ok
    assert not any(d.rule_id == "RUSTY-COMPILE" for d in diags_ok)

    # 2. RuSTy rejects (returncode 1) -> surfaces RUSTY-COMPILE ERROR diagnostic
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="syntax error in RuSTy"))
    _, diags_fail, _ = compile_and_analyze_st(simple_st, run_external_compiler=True)
    assert any(d.rule_id == "RUSTY-COMPILE" and d.severity == "ERROR" for d in diags_fail)


def test_empty_time_literal_and_fb_scalar_assignment_emit_clean_compiler_errors() -> None:
    """Round-2 P0/P1 regression: empty T# raises ST-SYNTAX (not ValueError), and FB-as-scalar raises ST-TYPE."""
    bad_time_st = """
PROGRAM PRG_EmptyTime
VAR
    T1 : TON;
END_VAR
T1(IN := TRUE, PT := T#);
END_PROGRAM
"""
    ast_t, diags_t, _ = compile_and_analyze_st(bad_time_st, run_external_compiler=False)
    assert ast_t is None
    assert any(d.rule_id == "ST-SYNTAX" and "TIME" in d.message for d in diags_t)

    bad_fb_assign_st = """
PROGRAM PRG_BadFbAssign
VAR_OUTPUT
    Out_Flag : BOOL := FALSE;
END_VAR
VAR
    State : INT := 0;
    T1    : TON;
END_VAR
T1 := 1;
State := T1;
Out_Flag := TRUE;
END_PROGRAM
"""
    _, diags_fb, _ = compile_and_analyze_st(bad_fb_assign_st, run_external_compiler=False)
    type_errs = [d for d in diags_fb if d.rule_id == "ST-TYPE"]
    assert len(type_errs) >= 2


def test_fb_input_member_reads_and_strict_iec_type_and_const_init_checks() -> None:
    """Round-3 regressions: .IN/.PT/.CLK reads work at runtime; FB in expr/CASE, non-const VAR init, INT:=REAL, REAL MOD fail cleanly."""
    fb_member_read_st = """
PROGRAM PRG_FbRead
VAR_INPUT
    In_Run : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_InMirror  : BOOL := FALSE;
    Out_PtMirror  : TIME := T#0ms;
    Out_ClkMirror : BOOL := FALSE;
END_VAR
VAR
    T1 : TON;
    RT : R_TRIG;
END_VAR
T1(IN := In_Run, PT := T#40ms);
RT(CLK := In_Run);
Out_InMirror := T1.IN;
Out_PtMirror := T1.PT;
Out_ClkMirror := RT.CLK;
END_PROGRAM
"""
    ast_ok, diags_ok, _ = compile_and_analyze_st(fb_member_read_st, run_external_compiler=False)
    assert ast_ok is not None and not diags_ok
    rt = PlcScanRuntime(ast_ok, scan_time_ms=10)
    rt.set_inputs({"In_Run": True})
    env = rt.step_cycle()
    assert env["Out_InMirror"] is True
    assert env["Out_PtMirror"] == 40
    assert env["Out_ClkMirror"] is True

    # Strictly rejected IEC 61131-3 static errors
    bad_iec_st = """
PROGRAM PRG_BadIec
VAR_OUTPUT
    Out_I : INT := 0;
    Out_B : BOOL := FALSE;
END_VAR
VAR
    A     : INT := 5;
    B     : INT := A;
    R     : REAL := 1.5;
    T1    : TON;
END_VAR
IF T1 = 0 THEN
    Out_B := TRUE;
END_IF;
CASE T1 OF
    0: Out_B := FALSE;
    ELSE Out_B := TRUE;
END_CASE;
CASE R OF
    1: Out_B := TRUE;
    ELSE Out_B := FALSE;
END_CASE;
Out_I := R;
Out_I := R MOD 2;
Out_B := Out_B < A;
END_PROGRAM
"""
    _, bad_diags, _ = compile_and_analyze_st(bad_iec_st, run_external_compiler=False)
    rules = {d.rule_id for d in bad_diags}
    assert "ST-CONST-INIT" in rules
    assert "ST-TYPE" in rules
    assert len([d for d in bad_diags if d.rule_id == "ST-TYPE"]) >= 5


def test_iec_61131_3_truncated_integer_division_and_mod_semantics() -> None:
    """Round-3 P1 regression: IEC 61131-3 integer '/' and 'MOD' truncate toward zero (e.g., 5/2=2, -5/2=-2, -5 MOD 3=-2)."""
    math_st = """
PROGRAM PRG_IntMath
VAR_OUTPUT
    Out_PosDiv  : INT := 0;
    Out_NegDiv  : INT := 0;
    Out_NegMod  : INT := 0;
    Out_RealDiv : REAL := 0.0;
END_VAR
Out_PosDiv  := 5 / 2;
Out_NegDiv  := (-5) / 2;
Out_NegMod  := (-5) MOD 3;
Out_RealDiv := 5.0 / 2.0;
END_PROGRAM
"""
    ast_m, diags_m, _ = compile_and_analyze_st(math_st, run_external_compiler=False)
    assert ast_m is not None and not diags_m
    rt_m = PlcScanRuntime(ast_m, scan_time_ms=10)
    env_m = rt_m.step_cycle()
    assert env_m["Out_PosDiv"] == 2
    assert isinstance(env_m["Out_PosDiv"], int)
    assert env_m["Out_NegDiv"] == -2
    assert env_m["Out_NegMod"] == -2
    assert env_m["Out_RealDiv"] == pytest.approx(2.5)


def test_runtime_coerces_declared_iec_types_for_real_division_and_time_arithmetic() -> None:
    """Round-4 P1 regression: REAL widened from INT or YAML int stays float so REAL/INT never integer-truncates."""
    coercion_st = """
PROGRAM PRG_Coerce
VAR_INPUT
    In_Temp_C : REAL := 25.0;
END_VAR
VAR_OUTPUT
    Out_HalfInit  : REAL := 0.0;
    Out_HalfInput : REAL := 0.0;
    Out_TimeMs    : TIME := T#0ms;
END_VAR
VAR
    X : REAL := 5;
    T_Wait : TIME := T#5ms * 1.5;
END_VAR
Out_HalfInit  := X / 2;
Out_HalfInput := In_Temp_C / 2;
Out_TimeMs    := T_Wait;
END_PROGRAM
"""
    ast_c, diags_c, _ = compile_and_analyze_st(coercion_st, run_external_compiler=False)
    assert ast_c is not None and not diags_c
    rt_c = PlcScanRuntime(ast_c, scan_time_ms=10)
    # Feed Python int 95 (as YAML `set_inputs: {In_Temp_C: 95}` does) into a REAL input
    rt_c.set_inputs({"In_Temp_C": 95})
    env_c = rt_c.step_cycle()
    assert isinstance(env_c["Out_HalfInit"], float) and env_c["Out_HalfInit"] == pytest.approx(2.5)
    assert isinstance(env_c["Out_HalfInput"], float) and env_c["Out_HalfInput"] == pytest.approx(47.5)
    assert isinstance(env_c["Out_TimeMs"], int) and env_c["Out_TimeMs"] == 8
