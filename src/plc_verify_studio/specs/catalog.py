"""3 Industrial IEC 61131-3 Reference Machine Specifications, Parametric ST Generator & Unsafe Draft Fixtures."""

from __future__ import annotations

from pathlib import Path

import yaml

from plc_verify_studio.core.types import (
    PlcSpecification,
    PlcVarDecl,
    SafetyInvariant,
    ScenarioStep,
    VerificationScenario,
)


def build_star_delta_spec() -> PlcSpecification:
    """Classic industrial Y/Delta motor starter with mandatory 50 ms contactor dead-time & NC E-Stop."""
    return PlcSpecification(
        spec_id="motor_star_delta",
        title="Star-Delta (Y/Δ) Industrial Motor Starter with Interlock",
        machine_category="Motor Control & Interlocking (inspired by IEC 60947 / EU 2023/1230)",
        program_name="PRG_StarDeltaStarter",
        scan_time_ms=10,
        description=(
            "Three-contactor Star-Delta starter with wire-break-safe NC E-Stop, NC thermal overload relay, "
            "parametric Star ramp-up (default 300 ms for fast deterministic verification), mandatory 50 ms "
            "inter-cycle dead-time interlock preventing phase-to-phase short circuit, and explicit fault reset latching."
        ),
        parameters={
            "star_duration_ms": 300,
            "deadtime_ms": 50,
        },
        inputs=[
            PlcVarDecl(name="In_EStop_NC", data_type="BOOL", initial=True, description="Emergency Stop (NC, TRUE=OK)", safety_critical=True),
            PlcVarDecl(name="In_Overload_NC", data_type="BOOL", initial=True, description="Thermal Overload Relay (NC, TRUE=OK)", safety_critical=True),
            PlcVarDecl(name="In_Start", data_type="BOOL", initial=False, description="Start pushbutton (NO)"),
            PlcVarDecl(name="In_Stop", data_type="BOOL", initial=False, description="Normal stop pushbutton (NO)"),
            PlcVarDecl(name="In_Reset", data_type="BOOL", initial=False, description="Fault acknowledge pushbutton (NO)"),
        ],
        outputs=[
            PlcVarDecl(name="Out_Main", data_type="BOOL", initial=False, description="Main line contactor K1", safety_critical=True),
            PlcVarDecl(name="Out_Star", data_type="BOOL", initial=False, description="Star contactor K2 (Y)", safety_critical=True),
            PlcVarDecl(name="Out_Delta", data_type="BOOL", initial=False, description="Delta contactor K3 (Δ)", safety_critical=True),
            PlcVarDecl(name="Out_FaultLamp", data_type="BOOL", initial=False, description="Fault indicator lamp"),
        ],
        state_names={0: "IDLE", 10: "STAR", 20: "DEADTIME", 30: "DELTA", 90: "FAULT"},
        safety_invariants=[
            SafetyInvariant(
                invariant_id="INV-01",
                name="Star/Delta Short-Circuit Interlock",
                expression="NOT (Out_Star AND Out_Delta)",
                rationale="Simultaneous Star and Delta contactors cause a dead short across 400 V phases.",
            ),
            SafetyInvariant(
                invariant_id="INV-02",
                name="E-Stop Immediate De-Energization",
                expression="(NOT In_EStop_NC) -> (NOT Out_Main AND NOT Out_Star AND NOT Out_Delta)",
                rationale="Safety stop must drop all power contactors within 1 scan cycle.",
            ),
            SafetyInvariant(
                invariant_id="INV-03",
                name="Thermal Overload Protection",
                expression="(NOT In_Overload_NC) -> (NOT Out_Main AND NOT Out_Star AND NOT Out_Delta)",
                rationale="Overload relay trip must immediately disconnect motor power.",
            ),
            SafetyInvariant(
                invariant_id="INV-04",
                name="No Delta Without Main Contactor",
                expression="Out_Delta -> Out_Main",
                rationale="Delta contactor may only energize while main line contactor K1 is closed.",
            ),
            SafetyInvariant(
                invariant_id="INV-05",
                name="Star-to-Delta Contactor Dead-Time (>= 50 ms)",
                expression="DEADTIME(Out_Star -> Out_Delta) >= 50 ms",
                rationale="Mechanical K2 arc-quenching requires >= 50 ms with both Star and Delta open before K3 closes.",
                kind="transition_deadtime",
                from_signal="Out_Star",
                to_signal="Out_Delta",
                min_deadtime_ms=50,
            ),
        ],
        scenarios=[
            VerificationScenario(
                scenario_id="SC-01",
                name="Nominal Star -> 50 ms Deadtime -> Delta -> Stop",
                duration_ms=700,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_Start": True}, expect_outputs={"Out_Main": True, "Out_Star": True, "Out_Delta": False}, expect_state=10, note="Start -> STAR"),
                    ScenarioStep(at_ms=60, set_inputs={"In_Start": False}, expect_outputs={"Out_Main": True, "Out_Star": True, "Out_Delta": False}, expect_state=10),
                    ScenarioStep(at_ms=340, expect_outputs={"Out_Main": True, "Out_Star": False, "Out_Delta": False}, expect_state=20, note="Deadtime 50 ms"),
                    ScenarioStep(at_ms=420, expect_outputs={"Out_Main": True, "Out_Star": False, "Out_Delta": True}, expect_state=30, note="Switch -> DELTA"),
                    ScenarioStep(at_ms=580, set_inputs={"In_Stop": True}, expect_outputs={"Out_Main": False, "Out_Star": False, "Out_Delta": False}, expect_state=0, note="Normal Stop"),
                    ScenarioStep(at_ms=640, set_inputs={"In_Stop": False}, expect_state=0),
                ],
            ),
            VerificationScenario(
                scenario_id="SC-02",
                name="Emergency Stop Mid-Delta & Safe Reset Latching",
                duration_ms=800,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_Start": True}, expect_state=10, note="Start"),
                    ScenarioStep(at_ms=60, set_inputs={"In_Start": False}),
                    ScenarioStep(at_ms=420, expect_outputs={"Out_Delta": True}, expect_state=30, note="In DELTA"),
                    ScenarioStep(at_ms=500, set_inputs={"In_EStop_NC": False}, expect_outputs={"Out_Main": False, "Out_Star": False, "Out_Delta": False, "Out_FaultLamp": True}, expect_state=90, note="E-STOP TRIP"),
                    # Releasing E-Stop MUST NOT auto-restart the motor!
                    ScenarioStep(at_ms=580, set_inputs={"In_EStop_NC": True}, expect_outputs={"Out_Main": False, "Out_FaultLamp": True}, expect_state=90, note="E-Stop released (latched)"),
                    ScenarioStep(at_ms=650, set_inputs={"In_Reset": True}, expect_outputs={"Out_Main": False, "Out_FaultLamp": False}, expect_state=0, note="Fault Reset -> IDLE"),
                    ScenarioStep(at_ms=700, set_inputs={"In_Reset": False}, expect_state=0),
                ],
            ),
            VerificationScenario(
                scenario_id="SC-03",
                name="Thermal Overload Trip During Star Ramp",
                duration_ms=450,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_Start": True}, expect_state=10, note="Start"),
                    ScenarioStep(at_ms=50, set_inputs={"In_Start": False}),
                    ScenarioStep(at_ms=160, set_inputs={"In_Overload_NC": False}, expect_outputs={"Out_Main": False, "Out_Star": False, "Out_FaultLamp": True}, expect_state=90, note="Overload Trip"),
                    ScenarioStep(at_ms=280, set_inputs={"In_Overload_NC": True, "In_Reset": True}, expect_state=0, note="Cleared & Reset"),
                    ScenarioStep(at_ms=340, set_inputs={"In_Reset": False}, expect_state=0),
                ],
            ),
        ],
        plot_signals=["In_EStop_NC", "In_Start", "Out_Main", "Out_Star", "Out_Delta", "Out_FaultLamp", "State"],
    )


def build_conveyor_sorter_spec() -> PlcSpecification:
    """Conveyor sorting line with sensor debounce (TON), pusher pulse (TP), jam watchdog, and NC E-Stop."""
    return PlcSpecification(
        spec_id="conveyor_sorter",
        title="Automated Conveyor Sorter with Debounce, Pusher Pulse & Jam Watchdog",
        machine_category="Material Handling Automation (inspired by IEC 61131-3 / EU 2023/1230)",
        program_name="PRG_ConveyorSorter",
        scan_time_ms=10,
        description=(
            "Sorting conveyor with NC E-Stop, parametric photoelectric reject sensor debounce (TON 60 ms), "
            "pneumatic ejector pulse (TP 120 ms), jam watchdog (TON 250 ms), and fault latching."
        ),
        parameters={
            "debounce_ms": 60,
            "eject_pulse_ms": 120,
            "jam_watchdog_ms": 250,
        },
        inputs=[
            PlcVarDecl(name="In_EStop_NC", data_type="BOOL", initial=True, description="Emergency Stop (NC)", safety_critical=True),
            PlcVarDecl(name="In_Start", data_type="BOOL", initial=False, description="Start conveyor"),
            PlcVarDecl(name="In_Stop", data_type="BOOL", initial=False, description="Stop conveyor"),
            PlcVarDecl(name="In_RejectSensor", data_type="BOOL", initial=False, description="Optical reject sensor"),
            PlcVarDecl(name="In_Reset", data_type="BOOL", initial=False, description="Reset fault"),
        ],
        outputs=[
            PlcVarDecl(name="Out_Conveyor", data_type="BOOL", initial=False, description="Conveyor drive motor", safety_critical=True),
            PlcVarDecl(name="Out_Ejector", data_type="BOOL", initial=False, description="Pneumatic reject pusher", safety_critical=True),
            PlcVarDecl(name="Out_FaultLamp", data_type="BOOL", initial=False, description="Jam / E-Stop fault lamp"),
        ],
        state_names={0: "IDLE", 10: "RUNNING", 90: "FAULT"},
        safety_invariants=[
            SafetyInvariant(
                invariant_id="INV-01",
                name="E-Stop Actuator Cutoff",
                expression="(NOT In_EStop_NC) -> (NOT Out_Conveyor AND NOT Out_Ejector)",
                rationale="E-Stop must halt conveyor drive and retract ejector immediately.",
            ),
            SafetyInvariant(
                invariant_id="INV-02",
                name="Fault State Safe-Off",
                expression="(State = 90) -> (NOT Out_Conveyor AND NOT Out_Ejector AND Out_FaultLamp)",
                rationale="All actuators must remain de-energized while FAULT is latched.",
            ),
        ],
        scenarios=[
            VerificationScenario(
                scenario_id="SC-01",
                name="Noise Rejection (<60 ms), Valid Eject Pulse & Normal Stop",
                duration_ms=650,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_Start": True}, expect_outputs={"Out_Conveyor": True, "Out_Ejector": False}, expect_state=10, note="Conveyor ON"),
                    ScenarioStep(at_ms=50, set_inputs={"In_Start": False}),
                    # Short 30 ms glitch MUST be ignored by 60 ms TON debounce!
                    ScenarioStep(at_ms=80, set_inputs={"In_RejectSensor": True}, note="30 ms Glitch"),
                    ScenarioStep(at_ms=110, set_inputs={"In_RejectSensor": False}, expect_outputs={"Out_Ejector": False}),
                    # Valid part present for 100 ms -> triggers 120 ms ejector pulse after 60 ms debounce!
                    ScenarioStep(at_ms=160, set_inputs={"In_RejectSensor": True}, note="Valid Reject Part"),
                    ScenarioStep(at_ms=240, expect_outputs={"Out_Ejector": True}, note="Ejector Pulse Active"),
                    ScenarioStep(at_ms=260, set_inputs={"In_RejectSensor": False}),
                    ScenarioStep(at_ms=420, expect_outputs={"Out_Ejector": False, "Out_Conveyor": True}, note="Pulse Ended"),
                    ScenarioStep(at_ms=550, set_inputs={"In_Stop": True}, expect_outputs={"Out_Conveyor": False}, expect_state=0, note="Stop"),
                ],
            ),
            VerificationScenario(
                scenario_id="SC-02",
                name="Sensor Jam Watchdog (>250 ms) -> FAULT & Reset",
                duration_ms=600,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_Start": True}, expect_state=10, note="Start"),
                    ScenarioStep(at_ms=50, set_inputs={"In_Start": False}),
                    ScenarioStep(at_ms=100, set_inputs={"In_RejectSensor": True}, note="Sensor Jammed"),
                    ScenarioStep(at_ms=390, expect_outputs={"Out_Conveyor": False, "Out_Ejector": False, "Out_FaultLamp": True}, expect_state=90, note="Watchdog FAULT"),
                    ScenarioStep(at_ms=460, set_inputs={"In_RejectSensor": False, "In_Reset": True}, expect_outputs={"Out_FaultLamp": False}, expect_state=0, note="Cleared & Reset"),
                ],
            ),
            VerificationScenario(
                scenario_id="SC-03",
                name="Emergency Stop Mid-Run & Latched Safe Reset",
                duration_ms=400,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_Start": True}, expect_outputs={"Out_Conveyor": True}, expect_state=10, note="Start"),
                    ScenarioStep(at_ms=50, set_inputs={"In_Start": False}),
                    ScenarioStep(at_ms=140, set_inputs={"In_EStop_NC": False}, expect_outputs={"Out_Conveyor": False, "Out_Ejector": False, "Out_FaultLamp": True}, expect_state=90, note="E-STOP TRIP"),
                    # Releasing E-Stop MUST keep FAULT latched (no automatic restart!)
                    ScenarioStep(at_ms=220, set_inputs={"In_EStop_NC": True}, expect_outputs={"Out_Conveyor": False, "Out_FaultLamp": True}, expect_state=90, note="E-Stop released (latched)"),
                    ScenarioStep(at_ms=300, set_inputs={"In_Reset": True}, expect_outputs={"Out_Conveyor": False, "Out_FaultLamp": False}, expect_state=0, note="Reset -> IDLE"),
                ],
            ),
        ],
        plot_signals=["In_EStop_NC", "In_RejectSensor", "Out_Conveyor", "Out_Ejector", "Out_FaultLamp", "State"],
    )


def build_batch_reactor_spec() -> PlcSpecification:
    """Process batch reactor with strict Inlet/Outlet valve interlock, over-temp cutoff, and NC E-Stop."""
    return PlcSpecification(
        spec_id="batch_reactor",
        title="Thermal Batch Reactor with Valve Interlock & Over-Temp Cutoff",
        machine_category="Process Automation (inspired by IEC 61511 / EU 2023/1230)",
        program_name="PRG_BatchReactor",
        scan_time_ms=10,
        description=(
            "Automated batch reactor: FILL -> HEAT -> DRAIN sequence with mutual valve exclusion "
            "(Inlet/Outlet never simultaneously open), parametric 95 °C hard over-temperature heater interlock, "
            "and NC Emergency Stop."
        ),
        parameters={
            "target_temp_C": 75.0,
            "overtemp_cutoff_C": 95.0,
            "reset_temp_C": 60.0,
        },
        inputs=[
            PlcVarDecl(name="In_EStop_NC", data_type="BOOL", initial=True, description="Emergency Stop (NC)", safety_critical=True),
            PlcVarDecl(name="In_StartBatch", data_type="BOOL", initial=False, description="Start batch cycle"),
            PlcVarDecl(name="In_LevelHigh", data_type="BOOL", initial=False, description="Tank full level switch"),
            PlcVarDecl(name="In_LevelLow", data_type="BOOL", initial=True, description="Tank empty level switch"),
            PlcVarDecl(name="In_Temp_C", data_type="REAL", initial=25.0, description="Reactor temperature (°C)", safety_critical=True),
            PlcVarDecl(name="In_Reset", data_type="BOOL", initial=False, description="Fault reset"),
        ],
        outputs=[
            PlcVarDecl(name="Out_ValveIn", data_type="BOOL", initial=False, description="Inlet feed valve V1", safety_critical=True),
            PlcVarDecl(name="Out_ValveOut", data_type="BOOL", initial=False, description="Drain outlet valve V2", safety_critical=True),
            PlcVarDecl(name="Out_Heater", data_type="BOOL", initial=False, description="Electric heater element", safety_critical=True),
            PlcVarDecl(name="Out_Agitator", data_type="BOOL", initial=False, description="Mixer agitator"),
            PlcVarDecl(name="Out_Alarm", data_type="BOOL", initial=False, description="Safety alarm output"),
        ],
        state_names={0: "IDLE", 10: "FILL", 20: "HEAT", 30: "DRAIN", 90: "FAULT"},
        safety_invariants=[
            SafetyInvariant(
                invariant_id="INV-01",
                name="Mutual Valve Interlock (V1/V2)",
                expression="NOT (Out_ValveIn AND Out_ValveOut)",
                rationale="Prevent simultaneous feed and drain bypass.",
            ),
            SafetyInvariant(
                invariant_id="INV-02",
                name="Over-Temperature Heater Cutoff",
                expression="(In_Temp_C >= 95.0) -> (NOT Out_Heater)",
                rationale="Prevent thermal runaway above 95 °C safety limit.",
            ),
            SafetyInvariant(
                invariant_id="INV-03",
                name="E-Stop All-Outputs Safe-Off",
                expression="(NOT In_EStop_NC) -> (NOT Out_ValveIn AND NOT Out_ValveOut AND NOT Out_Heater AND NOT Out_Agitator)",
                rationale="Immediate safe state on Emergency Stop.",
            ),
        ],
        scenarios=[
            VerificationScenario(
                scenario_id="SC-01",
                name="Full Batch Cycle: FILL -> HEAT (75 °C) -> DRAIN -> IDLE",
                duration_ms=500,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_StartBatch": True, "In_LevelLow": False}, expect_outputs={"Out_ValveIn": True, "Out_ValveOut": False, "Out_Heater": False}, expect_state=10, note="FILL"),
                    ScenarioStep(at_ms=60, set_inputs={"In_StartBatch": False}),
                    ScenarioStep(at_ms=120, set_inputs={"In_LevelHigh": True}, expect_outputs={"Out_ValveIn": False, "Out_Heater": True, "Out_Agitator": True}, expect_state=20, note="HEAT"),
                    ScenarioStep(at_ms=240, set_inputs={"In_Temp_C": 76.0, "In_LevelHigh": False}, expect_outputs={"Out_Heater": False, "Out_ValveOut": True}, expect_state=30, note="DRAIN"),
                    ScenarioStep(at_ms=360, set_inputs={"In_LevelLow": True, "In_Temp_C": 30.0}, expect_outputs={"Out_ValveOut": False}, expect_state=0, note="Cycle Done"),
                ],
            ),
            VerificationScenario(
                scenario_id="SC-02",
                name="Over-Temperature (>= 95 °C) Emergency Shutdown",
                duration_ms=400,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_StartBatch": True, "In_LevelLow": False}, expect_state=10, note="FILL"),
                    ScenarioStep(at_ms=80, set_inputs={"In_StartBatch": False, "In_LevelHigh": True}, expect_outputs={"Out_Heater": True}, expect_state=20, note="HEAT"),
                    ScenarioStep(at_ms=180, set_inputs={"In_Temp_C": 96.5}, expect_outputs={"Out_Heater": False, "Out_ValveIn": False, "Out_Alarm": True}, expect_state=90, note="OVER-TEMP TRIP"),
                    ScenarioStep(at_ms=280, set_inputs={"In_Temp_C": 40.0, "In_Reset": True}, expect_outputs={"Out_Alarm": False}, expect_state=0, note="Cooled & Reset"),
                ],
            ),
            VerificationScenario(
                scenario_id="SC-03",
                name="Emergency Stop During Heating & Latched Safe Reset",
                duration_ms=450,
                steps=[
                    ScenarioStep(at_ms=20, set_inputs={"In_StartBatch": True, "In_LevelLow": False}, expect_state=10, note="FILL"),
                    ScenarioStep(at_ms=80, set_inputs={"In_StartBatch": False, "In_LevelHigh": True}, expect_outputs={"Out_Heater": True, "Out_Agitator": True}, expect_state=20, note="HEAT"),
                    ScenarioStep(at_ms=160, set_inputs={"In_EStop_NC": False}, expect_outputs={"Out_ValveIn": False, "Out_ValveOut": False, "Out_Heater": False, "Out_Agitator": False, "Out_Alarm": True}, expect_state=90, note="E-STOP TRIP"),
                    # Releasing E-Stop MUST keep FAULT latched until explicit Reset
                    ScenarioStep(at_ms=250, set_inputs={"In_EStop_NC": True}, expect_outputs={"Out_Heater": False, "Out_Alarm": True}, expect_state=90, note="E-Stop released (latched)"),
                    ScenarioStep(at_ms=340, set_inputs={"In_Reset": True}, expect_outputs={"Out_Alarm": False}, expect_state=0, note="Reset -> IDLE"),
                ],
            ),
        ],
        plot_signals=["In_EStop_NC", "Out_ValveIn", "Out_Heater", "Out_ValveOut", "Out_Alarm", "State"],
    )


BUILTIN_SPECS: dict[str, PlcSpecification] = {
    "motor_star_delta": build_star_delta_spec(),
    "conveyor_sorter": build_conveyor_sorter_spec(),
    "batch_reactor": build_batch_reactor_spec(),
}


def _format_st_literal(decl: PlcVarDecl) -> str:
    dt = decl.data_type.upper()
    if dt == "BOOL":
        return "TRUE" if bool(decl.initial) else "FALSE"
    if dt in ("REAL", "LREAL"):
        return f"{float(decl.initial):.1f}" if float(decl.initial).is_integer() else str(float(decl.initial))
    if dt == "TIME":
        return f"T#{int(decl.initial)}ms"
    return str(int(decl.initial))


def _render_var_block(section: str, decls: list[PlcVarDecl]) -> str:
    if not decls:
        return ""
    width = max(len(d.name) for d in decls)
    lines = [section]
    for d in decls:
        lines.append(f"    {d.name.ljust(width)} : {d.data_type.upper()} := {_format_st_literal(d)};")
    lines.append("END_VAR")
    return "\n".join(lines)


def _resolve_spec(spec_or_id: PlcSpecification | str) -> PlcSpecification:
    if isinstance(spec_or_id, PlcSpecification):
        return spec_or_id
    if spec_or_id in BUILTIN_SPECS:
        return BUILTIN_SPECS[spec_or_id]
    raise KeyError(f"Unknown built-in spec '{spec_or_id}'. Available: {', '.join(BUILTIN_SPECS)}")


def _require_non_neg_int(params: dict[str, int | float | bool | str], key: str, default: int) -> int:
    raw = params.get(key, default)
    if isinstance(raw, bool):
        raise ValueError(f"Spec time parameter '{key}' must be a non-negative integer (ms), got bool {raw!r}.")
    val = int(raw)
    if val < 0:
        raise ValueError(f"Spec time parameter '{key}' must be >= 0 ms, got {val}.")
    return val


def generate_st_from_spec(spec: PlcSpecification) -> str:
    """Parametric IEC 61131-3 ST code generator rendering program name, I/O declarations, and spec parameters."""
    in_block = _render_var_block("VAR_INPUT", spec.inputs)
    out_block = _render_var_block("VAR_OUTPUT", spec.outputs)
    params = spec.parameters

    if spec.spec_id == "motor_star_delta":
        star_ms = _require_non_neg_int(params, "star_duration_ms", 300)
        dead_ms = _require_non_neg_int(params, "deadtime_ms", 50)
        return f"""(* ========================================================================= *)
(* {spec.program_name} — Parametric IEC 61131-3 Star-Delta Starter          *)
(* Parameters: T_Star = {star_ms} ms, T_Deadtime = {dead_ms} ms                          *)
(* ========================================================================= *)
PROGRAM {spec.program_name}
{in_block}
{out_block}
VAR
    State      : INT := 0;
    T_Star     : TON;
    T_Deadtime : TON;
END_VAR

// 1. Highest-priority hardware safety trips (fail-safe latch)
IF (NOT In_EStop_NC) OR (NOT In_Overload_NC) THEN
    State := 90;
END_IF;

// 2. Deterministic state machine with explicit ELSE fail-safe default
CASE State OF
    0: // IDLE
        IF In_Start AND (NOT In_Stop) AND In_EStop_NC AND In_Overload_NC THEN
            State := 10;
        END_IF;

    10: // STAR (Y) ramp-up
        IF In_Stop THEN
            State := 0;
        ELSIF T_Star.Q THEN
            State := 20;
        END_IF;

    20: // MANDATORY {dead_ms} ms DEADTIME (both K2 & K3 open to prevent short circuit!)
        IF In_Stop THEN
            State := 0;
        ELSIF T_Deadtime.Q THEN
            State := 30;
        END_IF;

    30: // DELTA (D) continuous run
        IF In_Stop THEN
            State := 0;
        END_IF;

    90: // FAULT (latched until safety OK + explicit Reset)
        IF In_EStop_NC AND In_Overload_NC AND In_Reset AND (NOT In_Start) THEN
            State := 0;
        END_IF;

    ELSE
        State := 90;
END_CASE;

// 3. Parametric IEC Timers updated every scan cycle
T_Star(IN := (State = 10), PT := T#{star_ms}ms);
T_Deadtime(IN := (State = 20), PT := T#{dead_ms}ms);

// 4. Fail-safe output coil assignment with hardware-style safety gating
Out_Main      := In_EStop_NC AND In_Overload_NC AND ((State = 10) OR (State = 20) OR (State = 30));
Out_Star      := Out_Main AND (State = 10) AND (NOT Out_Delta);
Out_Delta     := Out_Main AND (State = 30) AND (NOT Out_Star);
Out_FaultLamp := (State = 90);
END_PROGRAM
"""

    if spec.spec_id == "conveyor_sorter":
        debounce_ms = _require_non_neg_int(params, "debounce_ms", 60)
        eject_ms = _require_non_neg_int(params, "eject_pulse_ms", 120)
        jam_ms = _require_non_neg_int(params, "jam_watchdog_ms", 250)
        return f"""(* ========================================================================= *)
(* {spec.program_name} — Parametric IEC 61131-3 Sorter with Debounce/Watchdog *)
(* Parameters: Debounce = {debounce_ms} ms, Pulse = {eject_ms} ms, Watchdog = {jam_ms} ms       *)
(* ========================================================================= *)
PROGRAM {spec.program_name}
{in_block}
{out_block}
VAR
    State      : INT := 0;
    T_Debounce : TON;
    T_Jam      : TON;
    TP_Eject   : TP;
END_VAR

// 1. Update parametric timers before state transitions
T_Debounce(IN := (State = 10) AND In_RejectSensor, PT := T#{debounce_ms}ms);
T_Jam(IN := (State = 10) AND In_RejectSensor, PT := T#{jam_ms}ms);

// 2. Safety & watchdog fault latching
IF (NOT In_EStop_NC) OR T_Jam.Q THEN
    State := 90;
END_IF;

CASE State OF
    0: // IDLE
        IF In_Start AND (NOT In_Stop) AND In_EStop_NC THEN
            State := 10;
        END_IF;

    10: // RUNNING
        IF In_Stop THEN
            State := 0;
        END_IF;

    90: // FAULT
        IF In_EStop_NC AND (NOT In_RejectSensor) AND In_Reset THEN
            State := 0;
        END_IF;

    ELSE
        State := 90;
END_CASE;

// 3. Ejector pneumatic pulse gated strictly by RUNNING state & E-Stop
TP_Eject(IN := (State = 10) AND T_Debounce.Q, PT := T#{eject_ms}ms);

Out_Conveyor  := In_EStop_NC AND (State = 10);
Out_Ejector   := In_EStop_NC AND (State = 10) AND TP_Eject.Q;
Out_FaultLamp := (State = 90);
END_PROGRAM
"""

    if spec.spec_id == "batch_reactor":
        target_c = float(params.get("target_temp_C", 75.0))
        overtemp_c = float(params.get("overtemp_cutoff_C", 95.0))
        reset_c = float(params.get("reset_temp_C", 60.0))
        return f"""(* ========================================================================= *)
(* {spec.program_name} — Parametric IEC 61131-3 Batch Reactor                *)
(* Parameters: Target = {target_c:.1f} C, Cutoff = {overtemp_c:.1f} C, Reset < {reset_c:.1f} C     *)
(* ========================================================================= *)
PROGRAM {spec.program_name}
{in_block}
{out_block}
VAR
    State : INT := 0;
END_VAR

// 1. Hard safety cutoffs (E-Stop & {overtemp_c:.1f} C over-temperature protection)
IF (NOT In_EStop_NC) OR (In_Temp_C >= {overtemp_c:.1f}) THEN
    State := 90;
END_IF;

CASE State OF
    0: // IDLE
        IF In_StartBatch AND In_EStop_NC AND (In_Temp_C < {overtemp_c:.1f}) THEN
            State := 10;
        END_IF;

    10: // FILL
        IF In_LevelHigh THEN
            State := 20;
        END_IF;

    20: // HEAT
        IF In_Temp_C >= {target_c:.1f} THEN
            State := 30;
        END_IF;

    30: // DRAIN
        IF In_LevelLow THEN
            State := 0;
        END_IF;

    90: // FAULT
        IF In_EStop_NC AND (In_Temp_C < {reset_c:.1f}) AND In_Reset THEN
            State := 0;
        END_IF;

    ELSE
        State := 90;
END_CASE;

// 2. Interlocked fail-safe outputs
Out_ValveIn  := In_EStop_NC AND (State = 10) AND (NOT Out_ValveOut);
Out_ValveOut := In_EStop_NC AND (State = 30) AND (NOT Out_ValveIn);
Out_Heater   := In_EStop_NC AND (State = 20) AND (In_Temp_C < {overtemp_c:.1f});
Out_Agitator := In_EStop_NC AND ((State = 20) OR (State = 30));
Out_Alarm    := (State = 90);
END_PROGRAM
"""
    raise KeyError(f"No built-in parametric ST template for spec_id '{spec.spec_id}'.")


def generate_verified_st(spec_or_id: PlcSpecification | str) -> str:
    """Generate parametric safety-interlocked IEC 61131-3 ST code from a PlcSpecification (or built-in slug)."""
    return generate_st_from_spec(_resolve_spec(spec_or_id))


def generate_buggy_st_fixture(spec_or_id: PlcSpecification | str) -> str:
    """Return a realistic UNSAFE ST draft for any built-in spec to test safety verification gates."""
    spec = _resolve_spec(spec_or_id)
    in_block = _render_var_block("VAR_INPUT", spec.inputs)
    out_block = _render_var_block("VAR_OUTPUT", spec.outputs)
    params = spec.parameters

    if spec.spec_id == "motor_star_delta":
        star_ms = _require_non_neg_int(params, "star_duration_ms", 300)
        return f"""(* UNSAFE DRAFT: Classic CASE coil-latching short-circuit, 0 ms deadtime & missing E-Stop! *)
PROGRAM {spec.program_name}
{in_block}
{out_block}
VAR
    State  : INT := 0;
    T_Star : TON;
END_VAR

T_Star(IN := (State = 10), PT := T#{star_ms}ms);

CASE State OF
    0:
        Out_Main := FALSE;
        Out_Star := FALSE;
        Out_Delta := FALSE;
        IF In_Start THEN
            State := 10;
        END_IF;
    10:
        Out_Main := TRUE;
        Out_Star := TRUE;
        IF In_Stop THEN
            State := 0;
        ELSIF T_Star.Q THEN
            State := 30;
        END_IF;
    30:
        // BUG: Out_Star never reset & no dead-time state -> Star & Delta energized simultaneously!
        Out_Main := TRUE;
        Out_Delta := TRUE;
        IF In_Stop THEN
            State := 0;
        END_IF;
END_CASE;

Out_FaultLamp := FALSE;
END_PROGRAM
"""

    if spec.spec_id == "conveyor_sorter":
        debounce_ms = _require_non_neg_int(params, "debounce_ms", 60)
        eject_ms = _require_non_neg_int(params, "eject_pulse_ms", 120)
        return f"""(* UNSAFE DRAFT: Missing E-Stop cutoff, missing jam watchdog, missing CASE ELSE! *)
PROGRAM {spec.program_name}
{in_block}
{out_block}
VAR
    State      : INT := 0;
    T_Debounce : TON;
    TP_Eject   : TP;
END_VAR

T_Debounce(IN := (State = 10) AND In_RejectSensor, PT := T#{debounce_ms}ms);
TP_Eject(IN := (State = 10) AND T_Debounce.Q, PT := T#{eject_ms}ms);

CASE State OF
    0:
        IF In_Start THEN
            State := 10;
        END_IF;
    10:
        IF In_Stop THEN
            State := 0;
        END_IF;
END_CASE;

// BUG: Ignores In_EStop_NC and never detects sensor jam!
Out_Conveyor  := (State = 10);
Out_Ejector   := TP_Eject.Q;
Out_FaultLamp := FALSE;
END_PROGRAM
"""

    if spec.spec_id == "batch_reactor":
        target_c = float(params.get("target_temp_C", 75.0))
        return f"""(* UNSAFE DRAFT: Missing over-temp heater cutoff, missing valve interlock & missing E-Stop! *)
PROGRAM {spec.program_name}
{in_block}
{out_block}
VAR
    State : INT := 0;
END_VAR

CASE State OF
    0:
        Out_ValveIn := FALSE;
        Out_ValveOut := FALSE;
        Out_Heater := FALSE;
        Out_Agitator := FALSE;
        IF In_StartBatch THEN
            State := 10;
        END_IF;
    10:
        Out_ValveIn := TRUE;
        IF In_LevelHigh THEN
            State := 20;
        END_IF;
    20:
        // BUG: Out_ValveIn left TRUE and heater ignores 95 C over-temp cutoff & E-Stop!
        Out_Heater := TRUE;
        Out_Agitator := TRUE;
        IF In_Temp_C >= {target_c:.1f} THEN
            State := 30;
        END_IF;
    30:
        Out_ValveOut := TRUE;
        IF In_LevelLow THEN
            State := 0;
        END_IF;
END_CASE;

Out_Alarm := FALSE;
END_PROGRAM
"""
    raise KeyError(f"No unsafe draft fixture defined for spec_id '{spec.spec_id}'.")


def export_builtin_specs_yaml(out_dir: Path) -> list[Path]:
    """Write all 3 reference specifications as clean human-readable YAML files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for slug, spec in BUILTIN_SPECS.items():
        path = out_dir / f"{slug}.yaml"
        path.write_text(yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True), encoding="utf-8")
        written.append(path)
    return written


def load_spec_file(path: Path) -> PlcSpecification:
    """Load and validate a YAML or JSON PLC machine specification."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return PlcSpecification.model_validate(raw)
