"""Integration & unit tests for IEC 61131-3 specs, exact timer semantics, dead-time invariants, and PLCopen TC6 XML."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import yaml

from plc_verify_studio.core.types import AuditStatus, PlcSpecification
from plc_verify_studio.pipeline import verify_st_against_spec
from plc_verify_studio.plcopen import PLCOPEN_NS, XHTML_NS, export_plcopen_xml
from plc_verify_studio.runtime.plc_sim import PlcScanRuntime
from plc_verify_studio.specs.catalog import BUILTIN_SPECS, generate_st_from_spec, load_spec_file
from plc_verify_studio.st_compiler.analyzer import compile_and_analyze_st


@pytest.mark.parametrize("spec_id", ["motor_star_delta", "conveyor_sorter", "batch_reactor"])
def test_all_builtin_industrial_specs_pass_verification_and_plcopen_xml(tmp_path: Path, spec_id: str) -> None:
    spec = BUILTIN_SPECS[spec_id]
    st_src = generate_st_from_spec(spec)
    out_dir = tmp_path / spec_id

    report = verify_st_against_spec(spec, st_src, out_dir, generate_pdf=False)
    assert report.overall_status == AuditStatus.PASS
    assert all(inv.passed for inv in report.invariant_results)
    assert all(sc.passed for sc in report.scenario_results)
    assert sum(inv.violation_count for inv in report.invariant_results) == 0

    # Verify TC6 0201 XSD structure: coordinateInfo, instances/configurations, <xhtml>, and <initialValue>!
    xml_path = out_dir / f"{spec.program_name}_plcopen.xml"
    assert xml_path.is_file()
    ns = {"p": PLCOPEN_NS, "x": XHTML_NS}
    root = ET.fromstring(xml_path.read_bytes())
    assert root.tag == f"{{{PLCOPEN_NS}}}project"
    assert root.find("p:contentHeader/p:coordinateInfo/p:fbd/p:scaling", ns) is not None
    assert root.find("p:instances/p:configurations", ns) is not None

    # ST body must use <xhtml xmlns="http://www.w3.org/1999/xhtml"> (NOT <xhtml:p>)
    st_xhtml = root.find("p:types/p:pous/p:pou/p:body/p:ST/x:xhtml", ns)
    assert st_xhtml is not None and st_xhtml.text and "CASE State OF" in st_xhtml.text
    assert root.find("p:types/p:pous/p:pou/p:body/p:ST/x:p", ns) is None

    # Critical safety initial values (e.g. In_EStop_NC := TRUE) MUST be preserved in XML!
    estop_init = root.find("p:types/p:pous/p:pou/p:interface/p:inputVars/p:variable[@name='In_EStop_NC']/p:initialValue/p:simpleValue", ns)
    assert estop_init is not None and estop_init.attrib["value"] == "TRUE"
    if spec_id == "motor_star_delta":
        ovl_init = root.find("p:types/p:pous/p:pou/p:interface/p:inputVars/p:variable[@name='In_Overload_NC']/p:initialValue/p:simpleValue", ns)
        assert ovl_init is not None and ovl_init.attrib["value"] == "TRUE"
    if spec_id == "batch_reactor":
        temp_init = root.find("p:types/p:pous/p:pou/p:interface/p:inputVars/p:variable[@name='In_Temp_C']/p:initialValue/p:simpleValue", ns)
        assert temp_init is not None and temp_init.attrib["value"] == "25.0"


def test_plcopen_body_extraction_handles_inline_comments_on_end_var(tmp_path: Path) -> None:
    st_with_comments = """
PROGRAM PRG_Commented
VAR_INPUT
    In_EStop_NC : BOOL := TRUE;
END_VAR // trailing inline comment on END_VAR
VAR_OUTPUT
    Out_Run : BOOL := FALSE;
END_VAR (* trailing block comment on END_VAR *)
Out_Run := In_EStop_NC;
END_PROGRAM // trailing comment on END_PROGRAM
"""
    ast, diags, _ = compile_and_analyze_st(st_with_comments, run_external_compiler=False)
    assert ast is not None and not diags
    xml_path = export_plcopen_xml(ast, st_with_comments, tmp_path / "commented.xml")
    root = ET.fromstring(xml_path.read_bytes())
    body = root.find(f"{{{PLCOPEN_NS}}}types/{{{PLCOPEN_NS}}}pous/{{{PLCOPEN_NS}}}pou/{{{PLCOPEN_NS}}}body/{{{PLCOPEN_NS}}}ST/{{{XHTML_NS}}}xhtml")
    assert body is not None and body.text is not None
    assert "Out_Run := In_EStop_NC;" in body.text
    assert "VAR_INPUT" not in body.text
    assert "END_PROGRAM" not in body.text


def test_parametric_yaml_spec_actually_drives_generated_st_code(tmp_path: Path) -> None:
    # Editing YAML parameters MUST change generated ST timers, thresholds, and program name!
    base_sd = BUILTIN_SPECS["motor_star_delta"].model_copy(deep=True)
    base_sd.program_name = "PRG_CustomStarDelta"
    base_sd.parameters["star_duration_ms"] = 250
    base_sd.parameters["deadtime_ms"] = 80
    yaml_path = tmp_path / "custom_sd.yaml"
    yaml_path.write_text(yaml.safe_dump(base_sd.model_dump(mode="json"), sort_keys=False), encoding="utf-8")

    loaded = load_spec_file(yaml_path)
    st_sd = generate_st_from_spec(loaded)
    assert "PROGRAM PRG_CustomStarDelta" in st_sd
    assert "PT := T#250ms" in st_sd
    assert "PT := T#80ms" in st_sd

    base_br = BUILTIN_SPECS["batch_reactor"].model_copy(deep=True)
    base_br.parameters["overtemp_cutoff_C"] = 88.5
    base_br.parameters["target_temp_C"] = 70.0
    st_br = generate_st_from_spec(base_br)
    assert "In_Temp_C >= 88.5" in st_br
    assert "In_Temp_C >= 70.0" in st_br


def test_exact_iec_61131_3_timer_and_edge_trigger_semantics() -> None:
    timer_st = """
PROGRAM PRG_Timers
VAR_INPUT
    In_Ton  : BOOL := FALSE;
    In_Tof  : BOOL := FALSE;
    In_Tp   : BOOL := FALSE;
    In_Tp10 : BOOL := FALSE;
    In_Clk  : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Ton  : BOOL := FALSE;
    Out_Tof  : BOOL := FALSE;
    Out_Tp   : BOOL := FALSE;
    Out_Tp10 : BOOL := FALSE;
    Out_Rise : BOOL := FALSE;
    Out_Fall : BOOL := FALSE;
END_VAR
VAR
    T_On   : TON;
    T_Off  : TOF;
    T_P    : TP;
    T_P10  : TP;
    RT_Clk : R_TRIG;
    FT_Clk : F_TRIG;
END_VAR
T_On(IN := In_Ton, PT := T#30ms, Q => Out_Ton);
T_Off(IN := In_Tof, PT := T#30ms, Q => Out_Tof);
T_P(IN := In_Tp, PT := T#30ms, Q => Out_Tp);
T_P10(IN := In_Tp10, PT := T#10ms, Q => Out_Tp10);
RT_Clk(CLK := In_Clk, Q => Out_Rise);
FT_Clk(CLK := In_Clk, Q => Out_Fall);
END_PROGRAM
"""
    ast, diags, _ = compile_and_analyze_st(timer_st, run_external_compiler=False)
    assert ast is not None and not diags

    rt = PlcScanRuntime(ast, scan_time_ms=10)

    # 1. TON (PT = 30 ms, dt = 10 ms): rising edge = 0 ms elapsed -> fires strictly after 30 ms (3 steps later)
    rt.set_inputs({"In_Ton": True})
    assert [(rt.step_cycle()["Out_Ton"], rt.fbs["T_On"].ET) for _ in range(4)] == [
        (False, 0),
        (False, 10),
        (False, 20),
        (True, 30),
    ]
    rt.set_inputs({"In_Ton": False})
    env = rt.step_cycle()
    assert env["Out_Ton"] is False and rt.fbs["T_On"].ET == 0

    # 2. TOF (PT = 30 ms, dt = 10 ms): holds Q=TRUE for 3 full scan cycles after falling edge
    rt.set_inputs({"In_Tof": True})
    assert rt.step_cycle()["Out_Tof"] is True
    rt.set_inputs({"In_Tof": False})
    assert [(rt.step_cycle()["Out_Tof"], rt.fbs["T_Off"].ET) for _ in range(4)] == [
        (True, 0),
        (True, 10),
        (True, 20),
        (False, 30),
    ]

    # 3. TP with PT == scan_time_ms (10 ms): MUST output Q=TRUE on trigger cycle, then Q=FALSE, and reset ET=0 when IN drops!
    rt.set_inputs({"In_Tp10": True})
    e0 = rt.step_cycle()
    assert e0["Out_Tp10"] is True and rt.fbs["T_P10"].ET == 0
    e1 = rt.step_cycle()  # IN still TRUE -> pulse expired, ET holds PT=10, no retrigger
    assert e1["Out_Tp10"] is False and rt.fbs["T_P10"].ET == 10
    rt.set_inputs({"In_Tp10": False})
    e2 = rt.step_cycle()  # IN dropped -> ET MUST reset to 0!
    assert e2["Out_Tp10"] is False and rt.fbs["T_P10"].ET == 0

    # 4. TP (PT = 30 ms) with 1-cycle trigger pulse -> Q=TRUE for 3 cycles (30 ms), then ET resets to 0
    rt.set_inputs({"In_Tp": True})
    seq_tp = [(rt.step_cycle()["Out_Tp"], rt.fbs["T_P"].ET)]
    rt.set_inputs({"In_Tp": False})
    seq_tp.extend((rt.step_cycle()["Out_Tp"], rt.fbs["T_P"].ET) for _ in range(3))
    assert seq_tp == [(True, 0), (True, 10), (True, 20), (False, 0)]

    # 5. R_TRIG & F_TRIG exact 1-cycle edge pulses
    rt.set_inputs({"In_Clk": True})
    r1 = rt.step_cycle()
    assert r1["Out_Rise"] is True and r1["Out_Fall"] is False
    r2 = rt.step_cycle()
    assert r2["Out_Rise"] is False and r2["Out_Fall"] is False
    rt.set_inputs({"In_Clk": False})
    r3 = rt.step_cycle()
    assert r3["Out_Rise"] is False and r3["Out_Fall"] is True


def test_inter_cycle_deadtime_invariant_catches_zero_ms_star_to_delta_switch(tmp_path: Path) -> None:
    """An ST draft that opens Out_Star and closes Out_Delta on adjacent cycles passes INV-01 but MUST FAIL INV-05!"""
    spec = BUILTIN_SPECS["motor_star_delta"]
    zero_deadtime_st = """
PROGRAM PRG_StarDeltaStarter
VAR_INPUT
    In_EStop_NC    : BOOL := TRUE;
    In_Overload_NC : BOOL := TRUE;
    In_Start       : BOOL := FALSE;
    In_Stop        : BOOL := FALSE;
    In_Reset       : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Main      : BOOL := FALSE;
    Out_Star      : BOOL := FALSE;
    Out_Delta     : BOOL := FALSE;
    Out_FaultLamp : BOOL := FALSE;
END_VAR
VAR
    State  : INT := 0;
    T_Star : TON;
END_VAR
IF (NOT In_EStop_NC) OR (NOT In_Overload_NC) THEN
    State := 90;
END_IF;
CASE State OF
    0: IF In_Start AND (NOT In_Stop) AND In_EStop_NC AND In_Overload_NC THEN State := 10; END_IF;
    10: IF In_Stop THEN State := 0; ELSIF T_Star.Q THEN State := 30; END_IF;
    30: IF In_Stop THEN State := 0; END_IF;
    90: IF In_EStop_NC AND In_Overload_NC AND In_Reset AND (NOT In_Start) THEN State := 0; END_IF;
    ELSE State := 90;
END_CASE;
T_Star(IN := (State = 10), PT := T#300ms);
Out_Main      := In_EStop_NC AND In_Overload_NC AND ((State = 10) OR (State = 30));
Out_Star      := Out_Main AND (State = 10);
Out_Delta     := Out_Main AND (State = 30);
Out_FaultLamp := (State = 90);
END_PROGRAM
"""
    report = verify_st_against_spec(spec, zero_deadtime_st, tmp_path / "zero_dt", generate_pdf=False)
    inv1 = next(i for i in report.invariant_results if i.invariant_id == "INV-01")
    inv5 = next(i for i in report.invariant_results if i.invariant_id == "INV-05")
    assert inv1.passed is True  # Never simultaneously TRUE on the same cycle
    assert inv5.passed is False  # CAUGHT: 0 ms < 50 ms contactor dead-time violation!
    assert report.overall_status == AuditStatus.FAIL


def test_zero_invariants_spec_does_not_crash_audit(tmp_path: Path) -> None:
    minimal_spec = PlcSpecification(
        spec_id="minimal_no_inv",
        title="Minimal Spec Without Invariants",
        program_name="PRG_Minimal",
        scan_time_ms=10,
        safety_invariants=[],
        scenarios=[],
    )
    st = """
PROGRAM PRG_Minimal
VAR_OUTPUT
    Out_Ok : BOOL := FALSE;
END_VAR
Out_Ok := TRUE;
END_PROGRAM
"""
    report = verify_st_against_spec(minimal_spec, st, tmp_path / "no_inv", generate_pdf=False)
    assert report.overall_status == AuditStatus.WARN
    aud3 = next(c for c in report.audit_checks if c.check_id == "AUD-03")
    assert aud3.status == AuditStatus.WARN


def test_invariant_eof_guard_vacuous_warn_estop_coverage_and_fb_pin_persistence(tmp_path: Path) -> None:
    """Round-2 P0/P1 regressions: trailing invariant tokens fail, E-Stop exercised in all 3 specs, vacuous warns, FB pins persist."""
    from pydantic import ValidationError

    from plc_verify_studio.core.types import SafetyInvariant, ScenarioStep, VerificationScenario
    from plc_verify_studio.runtime.invariants import CompiledInvariant
    from plc_verify_studio.st_compiler.parser import ParseError

    # 1. Trailing tokens in safety invariant MUST raise ParseError (never silently drop `< 95`!)
    with pytest.raises(ParseError, match="Unexpected trailing token"):
        CompiledInvariant("0 < In_Temp_C < 95")

    # 2. All 3 checked-in specs/*.yaml load cleanly, pass, and actively exercise EVERY implication invariant (0 vacuous!)
    specs_dir = Path(__file__).resolve().parent.parent / "specs"
    for slug in ("motor_star_delta", "conveyor_sorter", "batch_reactor"):
        sp = load_spec_file(specs_dir / f"{slug}.yaml")
        rep = verify_st_against_spec(sp, generate_st_from_spec(sp), tmp_path / f"yaml_{slug}", generate_pdf=False)
        assert rep.overall_status == AuditStatus.PASS
        for inv_res in rep.invariant_results:
            assert inv_res.passed
            if inv_res.has_antecedent:
                assert inv_res.antecedent_hits > 0, f"{slug}:{inv_res.invariant_id} was vacuous!"

    # 3. Vacuous implication invariant (trigger condition never becomes TRUE) emits AUD-03 WARN
    vac_spec = BUILTIN_SPECS["conveyor_sorter"].model_copy(deep=True)
    vac_spec.scenarios = [sc for sc in vac_spec.scenarios if sc.scenario_id != "SC-03"]
    rep_vac = verify_st_against_spec(vac_spec, generate_st_from_spec(vac_spec), tmp_path / "vacuous", generate_pdf=False)
    aud3_vac = next(c for c in rep_vac.audit_checks if c.check_id == "AUD-03")
    assert aud3_vac.status == AuditStatus.WARN
    assert "vacuous" in aud3_vac.observed.lower()

    # 4. Path-traversal & schema validators reject unsafe program_name, spec_id, scenario_id, at_ms > duration, bad kind, negative YAML time
    with pytest.raises(ValidationError):
        PlcSpecification(spec_id="../evil", title="Bad", program_name="PRG_Ok")
    with pytest.raises(ValidationError):
        PlcSpecification(spec_id="ok_id", title="Bad", program_name="../PRG_Evil")
    with pytest.raises(ValidationError):
        VerificationScenario(scenario_id="../sc", name="Bad", duration_ms=100)
    with pytest.raises(ValidationError):
        VerificationScenario(scenario_id="SC-1", name="Bad", duration_ms=100, steps=[ScenarioStep(at_ms=200)])
    with pytest.raises(ValidationError):
        SafetyInvariant(invariant_id="INV-X", name="Bad", expression="TRUE", kind="typo_kind")  # type: ignore[arg-type]

    bad_time_spec = BUILTIN_SPECS["motor_star_delta"].model_copy(deep=True)
    bad_time_spec.parameters["deadtime_ms"] = -50
    with pytest.raises(ValueError, match=">= 0 ms"):
        generate_st_from_spec(bad_time_spec)

    # 5. Missing ST I/O signal emits clean ST-SPEC-IO ERROR (never unhandled KeyError!)
    incomplete_st = """
PROGRAM PRG_StarDeltaStarter
VAR_OUTPUT
    Out_Main : BOOL := FALSE;
END_VAR
Out_Main := FALSE;
END_PROGRAM
"""
    rep_io = verify_st_against_spec(BUILTIN_SPECS["motor_star_delta"], incomplete_st, tmp_path / "missing_io", generate_pdf=False)
    assert rep_io.overall_status == AuditStatus.FAIL
    assert any(d.rule_id == "ST-SPEC-IO" and d.severity == "ERROR" for d in rep_io.diagnostics)

    # 6. FB input pin persistence: omitting PT on later calls retains previously latched PT!
    persist_st = """
PROGRAM PRG_FbPersist
VAR_INPUT
    In_Go : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Done : BOOL := FALSE;
END_VAR
VAR
    InitDone : BOOL := FALSE;
    T1       : TON;
END_VAR
IF NOT InitDone THEN
    T1(IN := FALSE, PT := T#20ms);
    InitDone := TRUE;
ELSE
    T1(IN := In_Go);
END_IF;
Out_Done := T1.Q;
END_PROGRAM
"""
    ast_p, diags_p, _ = compile_and_analyze_st(persist_st, run_external_compiler=False)
    assert ast_p is not None and not diags_p
    rt_p = PlcScanRuntime(ast_p, scan_time_ms=10)
    rt_p.step_cycle()  # latches PT := 20ms
    rt_p.set_inputs({"In_Go": True})
    assert rt_p.step_cycle()["Out_Done"] is False  # rising edge ET=0
    assert rt_p.step_cycle()["Out_Done"] is False  # ET=10
    assert rt_p.step_cycle()["Out_Done"] is True  # ET=20 -> Q=TRUE (retained PT!)


def test_round3_spec_io_type_member_zero_scenario_stale_xml_and_nondivisible_duration(tmp_path: Path) -> None:
    """Round-3 P0/P1/P2 regressions:
    1. Spec I/O data_type mismatch & bad FB member in invariant emit ST-SPEC-IO ERROR.
    2. 0-scenario spec with invariants blocks PLCopen XML (AUD-06 WARN) & avoids '@None ms' / green PASS in Typst.
    3. Subsequent FAIL run cleans up stale *_plcopen.xml in reused output directory.
    4. Scenario step at duration_ms when duration_ms % scan_time_ms != 0 is never silently dropped.
    """
    from plc_verify_studio.core.types import SafetyInvariant, ScenarioStep, VerificationScenario

    spec = BUILTIN_SPECS["motor_star_delta"]

    # 1a. Spec I/O type mismatch (Out_Main declared INT instead of BOOL)
    wrong_type_st = generate_st_from_spec(spec).replace("Out_Main      : BOOL := FALSE;", "Out_Main      : INT := 0;")
    rep_wt = verify_st_against_spec(spec, wrong_type_st, tmp_path / "wrong_type", generate_pdf=False)
    assert rep_wt.overall_status == AuditStatus.FAIL
    assert any(d.rule_id == "ST-SPEC-IO" and "type" in d.message.lower() for d in rep_wt.diagnostics)

    # 1b. Invalid FB member in invariant (T_Star.BAD) emits ST-SPEC-IO ERROR instead of crashing runtime
    bad_inv_spec = spec.model_copy(deep=True)
    bad_inv_spec.safety_invariants.append(
        SafetyInvariant(invariant_id="INV-BAD", name="Bad member", expression="NOT T_Star.BAD")
    )
    rep_bi = verify_st_against_spec(bad_inv_spec, generate_st_from_spec(spec), tmp_path / "bad_member", generate_pdf=False)
    assert rep_bi.overall_status == AuditStatus.FAIL
    assert any(
        d.rule_id == "ST-SPEC-IO" and "'.BAD'" in d.message and "'T_Star'" in d.message
        for d in rep_bi.diagnostics
    )

    # 2. 0-scenario spec with invariants -> XML MUST be blocked (AUD-06 WARN) & Typst report MUST NOT render '@None ms'
    no_sc_spec = spec.model_copy(deep=True)
    no_sc_spec.scenarios = []
    no_sc_dir = tmp_path / "no_scenarios"
    rep_ns = verify_st_against_spec(no_sc_spec, generate_st_from_spec(spec), no_sc_dir, generate_pdf=True)
    assert rep_ns.overall_status == AuditStatus.WARN
    aud6_ns = next(c for c in rep_ns.audit_checks if c.check_id == "AUD-06")
    assert aud6_ns.status == AuditStatus.WARN
    assert not (no_sc_dir / f"{spec.program_name}_plcopen.xml").exists()
    typ_ns = (no_sc_dir / "report.typ").read_text(encoding="utf-8")
    assert "@None" not in typ_ns
    assert "0 cycles (not run)" in typ_ns

    # 3. Stale PLCopen XML from an earlier PASS run MUST be removed when a subsequent FAIL runs in the same dir
    reuse_dir = tmp_path / "reuse_out"
    rep_pass = verify_st_against_spec(spec, generate_st_from_spec(spec), reuse_dir, generate_pdf=False)
    assert rep_pass.overall_status == AuditStatus.PASS
    xml_file = reuse_dir / f"{spec.program_name}_plcopen.xml"
    assert xml_file.is_file()
    rep_fail = verify_st_against_spec(spec, wrong_type_st, reuse_dir, generate_pdf=False)
    assert rep_fail.overall_status == AuditStatus.FAIL
    assert not xml_file.exists()

    # 4. Non-divisible duration_ms (119 ms at dt=10 ms): step at at_ms=119 MUST execute and catch a late violation!
    late_spec = PlcSpecification(
        spec_id="late_step_test",
        title="Non-divisible duration test",
        program_name="PRG_Late",
        scan_time_ms=10,
        inputs=[{"name": "In_Trip", "data_type": "BOOL", "initial": "FALSE"}],
        outputs=[{"name": "Out_Alarm", "data_type": "BOOL", "initial": "FALSE"}],
        safety_invariants=[
            SafetyInvariant(invariant_id="INV-LATE", name="No alarm", expression="NOT Out_Alarm")
        ],
        scenarios=[
            VerificationScenario(
                scenario_id="SC-LATE",
                name="Late trip at 119 ms",
                duration_ms=119,
                steps=[ScenarioStep(at_ms=119, set_inputs={"In_Trip": True})],
            )
        ],
    )
    late_st = """
PROGRAM PRG_Late
VAR_INPUT
    In_Trip : BOOL := FALSE;
END_VAR
VAR_OUTPUT
    Out_Alarm : BOOL := FALSE;
END_VAR
Out_Alarm := In_Trip;
END_PROGRAM
"""
    rep_late = verify_st_against_spec(late_spec, late_st, tmp_path / "late_step", generate_pdf=False)
    assert rep_late.overall_status == AuditStatus.FAIL
    assert rep_late.invariant_results[0].violation_count >= 1


def test_plcopen_constant_expr_initial_values_and_deadtime_rearm_hygiene(tmp_path: Path) -> None:
    """Round-4 P1/P2 regressions:
    1. PLCopen XML exports <initialValue> for constant expressions (`NOT FALSE`, `10 * 5`, `T#1s + T#500ms`, `-T#50ms`).
    2. Dead-time invariant disarms after reporting an illegal transition so unrelated later activations do not false-fail.
    """
    from plc_verify_studio.runtime.invariants import CompiledDeadtimeInvariant

    expr_init_st = """
PROGRAM PRG_ConstExprInit
VAR_INPUT
    In_EStop_NC : BOOL := NOT FALSE;
END_VAR
VAR_OUTPUT
    Out_Ok : BOOL := FALSE;
END_VAR
VAR
    Limit  : INT  := 10 * 5;
    Delay  : TIME := T#1s + T#500ms;
    Offset : TIME := -T#50ms;
END_VAR
Out_Ok := In_EStop_NC AND (Limit = 50) AND (Delay = T#1500ms) AND (Offset < T#0ms);
END_PROGRAM
"""
    ast_e, diags_e, _ = compile_and_analyze_st(expr_init_st, run_external_compiler=False)
    assert ast_e is not None and not diags_e
    xml_p = export_plcopen_xml(ast_e, expr_init_st, tmp_path / "const_init.xml")
    ns = {"p": PLCOPEN_NS}
    root = ET.fromstring(xml_p.read_bytes())

    def _init_val(section: str, var_name: str) -> str | None:
        node = root.find(
            f"p:types/p:pous/p:pou/p:interface/p:{section}/p:variable[@name='{var_name}']/p:initialValue/p:simpleValue",
            ns,
        )
        return None if node is None else node.attrib.get("value")

    assert _init_val("inputVars", "In_EStop_NC") == "TRUE"
    assert _init_val("localVars", "Limit") == "50"
    assert _init_val("localVars", "Delay") == "T#1500ms"
    assert _init_val("localVars", "Offset") == "-T#50ms"

    # Deadtime disarm hygiene: after catching 0 ms illegal Star -> Delta transition, later Delta-only cycle must PASS
    dt_inv = CompiledDeadtimeInvariant("Out_Star", "Out_Delta", min_deadtime_ms=50)
    assert dt_inv.check_cycle({"Out_Star": True, "Out_Delta": False}, 10) is True
    assert dt_inv.check_cycle({"Out_Star": False, "Out_Delta": True}, 10) is False  # caught illegal 0 ms switch!
    assert dt_inv.check_cycle({"Out_Star": False, "Out_Delta": False}, 10) is True
    assert dt_inv.check_cycle({"Out_Star": False, "Out_Delta": True}, 10) is True  # no stale _armed false fail!
