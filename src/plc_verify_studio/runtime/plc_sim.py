"""Deterministic IEC 61131-3 PLC Scan-Cycle Simulator supporting TON, TOF, TP, R_TRIG, F_TRIG."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from plc_verify_studio.core.types import (
    InvariantCheckSummary,
    PlcSpecification,
    ScenarioTestSummary,
    VerificationScenario,
)
from plc_verify_studio.runtime.invariants import (
    CompiledDeadtimeInvariant,
    CompiledInvariant,
    compile_safety_invariant,
    eval_ast_expr,
)
from plc_verify_studio.st_compiler.parser import (
    AssignStmt,
    CaseStmt,
    FbCallStmt,
    IfStmt,
    ProgramUnit,
    Stmt,
)


@dataclass
class _TonState:
    """IEC 61131-3 On-Delay Timer (TON): 0 ms elapsed on rising edge of IN, Q=TRUE once full PT has elapsed."""

    Q: bool = False
    ET: int = 0  # ms
    _prev_in: bool = False
    _last_in: bool = False
    _last_pt: int = 0

    def step(self, IN: bool | None, PT: int | None, dt_ms: int) -> None:
        in_val = self._last_in if IN is None else IN
        pt_val = self._last_pt if PT is None else PT
        self._last_in = in_val
        self._last_pt = pt_val
        pt = max(0, pt_val)
        if not in_val:
            self.ET = 0
            self.Q = False
        elif not self._prev_in:
            # Rising edge of IN: elapsed time starts at 0 on the activation scan cycle
            self.ET = 0
            self.Q = pt == 0
        else:
            if self.ET < pt:
                self.ET = min(pt, self.ET + dt_ms)
            self.Q = self.ET >= pt
        self._prev_in = in_val


@dataclass
class _TofState:
    """IEC 61131-3 Off-Delay Timer (TOF): 0 ms elapsed on falling edge of IN, Q stays TRUE for full PT."""

    Q: bool = False
    ET: int = 0
    _prev_in: bool = False
    _running: bool = False
    _last_in: bool = False
    _last_pt: int = 0

    def step(self, IN: bool | None, PT: int | None, dt_ms: int) -> None:
        in_val = self._last_in if IN is None else IN
        pt_val = self._last_pt if PT is None else PT
        self._last_in = in_val
        self._last_pt = pt_val
        pt = max(0, pt_val)
        if in_val:
            self.Q = True
            self.ET = 0
            self._running = False
        elif self._prev_in:
            # Falling edge of IN: off-delay starts at ET = 0 on this scan cycle
            self.ET = 0
            if pt > 0:
                self.Q = True
                self._running = True
            else:
                self.Q = False
                self._running = False
        elif self._running:
            self.ET = min(pt, self.ET + dt_ms)
            if self.ET >= pt:
                self.Q = False
                self._running = False
            else:
                self.Q = True
        else:
            self.Q = False
        self._prev_in = in_val


@dataclass
class _TpState:
    """IEC 61131-3 Pulse Timer (TP): Q=TRUE for full PT starting on rising edge (incl. PT <= dt_ms); ET resets on IN=FALSE."""

    Q: bool = False
    ET: int = 0
    _active: bool = False
    _done_holding: bool = False
    _prev_in: bool = False
    _last_in: bool = False
    _last_pt: int = 0

    def step(self, IN: bool | None, PT: int | None, dt_ms: int) -> None:
        in_val = self._last_in if IN is None else IN
        pt_val = self._last_pt if PT is None else PT
        self._last_in = in_val
        self._last_pt = pt_val
        pt = max(0, pt_val)
        if self._active:
            self.ET = min(pt, self.ET + dt_ms)
            if self.ET >= pt:
                self.Q = False
                self._active = False
                if in_val:
                    # IEC 61131-3: while IN remains TRUE after pulse expires, ET holds PT and does not retrigger
                    self.ET = pt
                    self._done_holding = True
                else:
                    self.ET = 0
                    self._done_holding = False
            else:
                self.Q = True
        elif self._done_holding:
            if not in_val:
                self.ET = 0
                self.Q = False
                self._done_holding = False
            else:
                self.Q = False
        else:
            if in_val and not self._prev_in and pt > 0:
                # Rising edge starts pulse at ET = 0 with Q = TRUE on this scan cycle (even when PT <= dt_ms!)
                self._active = True
                self.ET = 0
                self.Q = True
            else:
                self.ET = 0
                self.Q = False
        self._prev_in = in_val


@dataclass
class _EdgeTrigState:
    rising: bool
    Q: bool = False
    _prev: bool = False
    _last_clk: bool = False

    def step(self, CLK: bool | None) -> None:
        clk_val = self._last_clk if CLK is None else CLK
        self._last_clk = clk_val
        if self.rising:
            self.Q = clk_val and not self._prev
        else:
            self.Q = (not clk_val) and self._prev
        self._prev = clk_val


@dataclass
class ScenarioTrace:
    """Full cycle-by-cycle signal trace recorded during deterministic PLC simulation."""

    scenario_id: str
    scenario_name: str
    time_ms: list[int] = field(default_factory=list)
    signals: dict[str, list[Any]] = field(default_factory=dict)
    violation_times_ms: list[int] = field(default_factory=list)
    event_markers: list[tuple[int, str]] = field(default_factory=list)


class PlcScanRuntime:
    """Executes a compiled IEC 61131-3 ST ProgramUnit cycle-by-cycle with exact case-insensitive timer semantics."""

    def __init__(self, ast: ProgramUnit, scan_time_ms: int = 10) -> None:
        self.ast = ast
        self.scan_time_ms = scan_time_ms
        self.vars: dict[str, Any] = {}
        self.fbs: dict[str, Any] = {}
        self._var_canon: dict[str, str] = {}
        self._var_type: dict[str, str] = {}
        self._fb_canon: dict[str, str] = {}
        self.reset()

    def _coerce_value(self, canon: str, val: Any) -> Any:
        """Coerce runtime values to their declared IEC 61131-3 scalar type (prevents INT division on REAL vars)."""
        dt = self._var_type.get(canon)
        if dt == "BOOL":
            return bool(val)
        if dt in ("REAL", "LREAL"):
            return float(val)
        if dt == "TIME":
            return int(round(val))
        if dt in ("INT", "DINT"):
            return int(val)
        return val

    def reset(self) -> None:
        self.vars.clear()
        self.fbs.clear()
        self._var_canon.clear()
        self._var_type.clear()
        self._fb_canon.clear()
        for decl in self.ast.declarations:
            dt = decl.data_type
            uk = decl.name.upper()
            if dt == "TON":
                self.fbs[decl.name] = _TonState()
                self._fb_canon[uk] = decl.name
            elif dt == "TOF":
                self.fbs[decl.name] = _TofState()
                self._fb_canon[uk] = decl.name
            elif dt == "TP":
                self.fbs[decl.name] = _TpState()
                self._fb_canon[uk] = decl.name
            elif dt == "R_TRIG":
                self.fbs[decl.name] = _EdgeTrigState(rising=True)
                self._fb_canon[uk] = decl.name
            elif dt == "F_TRIG":
                self.fbs[decl.name] = _EdgeTrigState(rising=False)
                self._fb_canon[uk] = decl.name
            else:
                self._var_canon[uk] = decl.name
                self._var_type[decl.name] = dt
                if decl.initial_expr is not None:
                    self.vars[decl.name] = self._coerce_value(
                        decl.name, eval_ast_expr(decl.initial_expr, self._build_env())
                    )
                elif dt == "BOOL":
                    self.vars[decl.name] = False
                elif dt in ("INT", "DINT", "TIME"):
                    self.vars[decl.name] = 0
                else:
                    self.vars[decl.name] = 0.0

    def _build_env(self) -> dict[str, Any]:
        env = dict(self.vars)
        for fb_name, fb in self.fbs.items():
            env[f"{fb_name}.Q"] = fb.Q
            if isinstance(fb, (_TonState, _TofState, _TpState)):
                env[f"{fb_name}.ET"] = fb.ET
                env[f"{fb_name}.IN"] = fb._last_in
                env[f"{fb_name}.PT"] = fb._last_pt
            elif isinstance(fb, _EdgeTrigState):
                env[f"{fb_name}.CLK"] = fb._last_clk
        return env

    def _resolve_var(self, name: str) -> str:
        return self._var_canon.get(name.upper(), name)

    def _resolve_fb(self, name: str) -> str:
        return self._fb_canon.get(name.upper(), name)

    def set_inputs(self, values: dict[str, Any]) -> None:
        for k, v in values.items():
            canon = self._var_canon.get(k.upper())
            if canon is not None:
                self.vars[canon] = self._coerce_value(canon, v)

    def _exec_stmts(self, stmts: list[Stmt]) -> None:
        for st in stmts:
            if isinstance(st, AssignStmt):
                val = eval_ast_expr(st.expr, self._build_env())
                canon_tgt = self._resolve_var(st.target)
                self.vars[canon_tgt] = self._coerce_value(canon_tgt, val)
            elif isinstance(st, FbCallStmt):
                fb = self.fbs[self._resolve_fb(st.instance_name)]
                env = self._build_env()
                evaluated = {pin: eval_ast_expr(ex, env) for pin, ex in st.inputs.items()}
                if isinstance(fb, (_TonState, _TofState, _TpState)):
                    fb.step(
                        IN=bool(evaluated["IN"]) if "IN" in evaluated else None,
                        PT=int(round(evaluated["PT"])) if "PT" in evaluated else None,
                        dt_ms=self.scan_time_ms,
                    )
                elif isinstance(fb, _EdgeTrigState):
                    fb.step(CLK=bool(evaluated["CLK"]) if "CLK" in evaluated else None)
                for out_pin, target_var in st.outputs.items():
                    canon_tgt = self._resolve_var(target_var)
                    if out_pin == "Q":
                        self.vars[canon_tgt] = self._coerce_value(canon_tgt, fb.Q)
                    elif out_pin == "ET" and hasattr(fb, "ET"):
                        self.vars[canon_tgt] = self._coerce_value(canon_tgt, fb.ET)
            elif isinstance(st, IfStmt):
                taken = False
                for br in st.branches:
                    if bool(eval_ast_expr(br.condition, self._build_env())):
                        self._exec_stmts(br.body)
                        taken = True
                        break
                if not taken and st.else_body:
                    self._exec_stmts(st.else_body)
            elif isinstance(st, CaseStmt):
                sel = int(eval_ast_expr(st.selector, self._build_env()))
                matched = False
                for br in st.branches:
                    if sel in br.labels:
                        self._exec_stmts(br.body)
                        matched = True
                        break
                if not matched and st.else_body:
                    self._exec_stmts(st.else_body)

    def step_cycle(self) -> dict[str, Any]:
        """Execute exactly one deterministic PLC scan cycle and return complete signal snapshot."""
        self._exec_stmts(self.ast.body)
        return self._build_env()


def run_verification_scenarios(
    ast: ProgramUnit,
    spec: PlcSpecification,
) -> tuple[list[ScenarioTestSummary], list[InvariantCheckSummary], list[ScenarioTrace]]:
    """Simulate every timed scenario cycle-by-cycle, checking assertions and EVERY safety invariant on EVERY cycle."""
    compiled_invs = [(inv, compile_safety_invariant(inv)) for inv in spec.safety_invariants]
    inv_totals: dict[str, int] = {inv.invariant_id: 0 for inv in spec.safety_invariants}
    inv_violations: dict[str, int] = {inv.invariant_id: 0 for inv in spec.safety_invariants}
    inv_hits: dict[str, int] = {inv.invariant_id: 0 for inv in spec.safety_invariants}
    inv_has_ant: dict[str, bool] = {inv.invariant_id: c_inv.has_antecedent for inv, c_inv in compiled_invs}
    inv_first_sc: dict[str, str | None] = {inv.invariant_id: None for inv in spec.safety_invariants}
    inv_first_ms: dict[str, int | None] = {inv.invariant_id: None for inv in spec.safety_invariants}

    scenario_summaries: list[ScenarioTestSummary] = []
    traces: list[ScenarioTrace] = []

    for sc in spec.scenarios:
        summary, trace = _run_single_scenario(
            ast=ast,
            spec=spec,
            scenario=sc,
            compiled_invs=compiled_invs,
            inv_totals=inv_totals,
            inv_violations=inv_violations,
            inv_hits=inv_hits,
            inv_first_sc=inv_first_sc,
            inv_first_ms=inv_first_ms,
        )
        scenario_summaries.append(summary)
        traces.append(trace)

    inv_summaries = [
        InvariantCheckSummary(
            invariant_id=inv.invariant_id,
            name=inv.name,
            expression=inv.expression,
            total_cycles_checked=inv_totals[inv.invariant_id],
            violation_count=inv_violations[inv.invariant_id],
            has_antecedent=inv_has_ant[inv.invariant_id],
            antecedent_hits=inv_hits[inv.invariant_id],
            first_violation_scenario=inv_first_sc[inv.invariant_id],
            first_violation_ms=inv_first_ms[inv.invariant_id],
            passed=(inv_totals[inv.invariant_id] > 0 and inv_violations[inv.invariant_id] == 0),
        )
        for inv in spec.safety_invariants
    ]
    return scenario_summaries, inv_summaries, traces


def _run_single_scenario(
    ast: ProgramUnit,
    spec: PlcSpecification,
    scenario: VerificationScenario,
    compiled_invs: list[tuple[Any, CompiledInvariant | CompiledDeadtimeInvariant]],
    inv_totals: dict[str, int],
    inv_violations: dict[str, int],
    inv_hits: dict[str, int],
    inv_first_sc: dict[str, str | None],
    inv_first_ms: dict[str, int | None],
) -> tuple[ScenarioTestSummary, ScenarioTrace]:
    dt = spec.scan_time_ms
    rt = PlcScanRuntime(ast, scan_time_ms=dt)
    # Reset stateful temporal invariants before each independent scenario!
    for _, c_inv in compiled_invs:
        c_inv.reset()

    # Apply specification default input values before cycle 0
    rt.set_inputs({inp.name: inp.initial for inp in spec.inputs})

    steps_by_cycle: dict[int, list[Any]] = {}
    for st in scenario.steps:
        cyc = int(round(st.at_ms / dt))
        steps_by_cycle.setdefault(cyc, []).append(st)

    total_cycles = max(int(scenario.duration_ms // dt) + 1, max(steps_by_cycle, default=0) + 1)
    tracked_sigs = list(dict.fromkeys([i.name for i in spec.inputs] + [o.name for o in spec.outputs] + ["State"]))
    trace = ScenarioTrace(
        scenario_id=scenario.scenario_id,
        scenario_name=scenario.name,
        signals={s: [] for s in tracked_sigs},
    )

    assertions_total = 0
    assertions_passed = 0
    sc_inv_violations = 0
    inv_failure_details: list[str] = []
    assert_failure_details: list[str] = []

    for cyc in range(total_cycles):
        t_ms = cyc * dt
        cycle_steps = steps_by_cycle.get(cyc, [])

        # Phase 1 of PLC cycle: latch inputs
        for st in cycle_steps:
            if st.set_inputs:
                rt.set_inputs(st.set_inputs)
            if st.note:
                trace.event_markers.append((t_ms, st.note))

        # Phase 2: execute ST scan cycle
        env = rt.step_cycle()
        env_upper = {k.upper(): v for k, v in env.items()}

        # Phase 3: record trace
        trace.time_ms.append(t_ms)
        for s in tracked_sigs:
            trace.signals[s].append(env_upper.get(s.upper(), 0))

        # Phase 4: verify ALL safety invariants (per-cycle boolean + inter-cycle dead-time) on this cycle!
        cycle_violated = False
        for inv, c_inv in compiled_invs:
            inv_totals[inv.invariant_id] += 1
            ok = c_inv.check_cycle(env, dt)
            if c_inv.last_cycle_triggered:
                inv_hits[inv.invariant_id] += 1
            if not ok:
                inv_violations[inv.invariant_id] += 1
                sc_inv_violations += 1
                cycle_violated = True
                if inv_first_sc[inv.invariant_id] is None:
                    inv_first_sc[inv.invariant_id] = scenario.scenario_id
                    inv_first_ms[inv.invariant_id] = t_ms
                    inv_failure_details.append(
                        f"t={t_ms}\u00a0ms: Safety invariant {inv.invariant_id} ({inv.name}) VIOLATED!"
                    )
        if cycle_violated:
            trace.violation_times_ms.append(t_ms)

        # Phase 5: verify timed expected output & state assertions
        for st in cycle_steps:
            for out_k, expected in st.expect_outputs.items():
                assertions_total += 1
                actual = env_upper.get(out_k.upper())
                if actual == expected:
                    assertions_passed += 1
                else:
                    assert_failure_details.append(
                        f"t={t_ms}\u00a0ms: Expected {out_k}={expected}, got {actual} ({st.note or 'assertion'})"
                    )
            if st.expect_state is not None:
                assertions_total += 1
                actual_st = env_upper.get("STATE")
                if actual_st == st.expect_state:
                    assertions_passed += 1
                else:
                    assert_failure_details.append(
                        f"t={t_ms}\u00a0ms: Expected State={st.expect_state}, got {actual_st} ({st.note or 'state check'})"
                    )

    passed = (assertions_passed == assertions_total) and (sc_inv_violations == 0)
    # Prioritize safety invariant violations BEFORE secondary assertion mismatches in truncated summary!
    failure_details = (inv_failure_details + assert_failure_details)[:12]
    summary = ScenarioTestSummary(
        scenario_id=scenario.scenario_id,
        name=scenario.name,
        duration_ms=scenario.duration_ms,
        total_cycles=total_cycles,
        assertions_passed=assertions_passed,
        assertions_total=assertions_total,
        invariant_violations=sc_inv_violations,
        failure_details=failure_details,
        passed=passed,
    )
    return summary, trace
