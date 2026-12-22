"""Deterministic 6-point IEC 61131-3 Scan-Cycle & Static Safety Verification Audit."""

from __future__ import annotations

from plc_verify_studio.core.types import (
    AuditCheck,
    AuditStatus,
    DiagnosticMessage,
    InvariantCheckSummary,
    PlcSpecification,
    ScenarioTestSummary,
)


def run_plc_verification_audit(
    spec: PlcSpecification,
    diagnostics: list[DiagnosticMessage],
    invariant_results: list[InvariantCheckSummary],
    scenario_results: list[ScenarioTestSummary],
    plcopen_exported: bool,
) -> tuple[AuditStatus, list[AuditCheck]]:
    """Compute overall PASS / WARN / FAIL verdict across static compilation, safety invariants, and dynamic tests."""
    checks: list[AuditCheck] = []

    err_msgs = [d for d in diagnostics if d.severity == "ERROR"]
    warn_msgs = [d for d in diagnostics if d.severity == "WARNING"]
    err_count = len(err_msgs)
    warn_count = len(warn_msgs)

    # AUD-01: IEC 61131-3 Syntax & Static Type Compilation
    if err_count == 0:
        s1 = AuditStatus.PASS
        n1 = "Zero syntax, declaration, or IEC 61131-3 type errors."
    else:
        s1 = AuditStatus.FAIL
        n1 = f"Compiler reported {err_count} error(s): {err_msgs[0].message}"
    err_lbl = "error" if err_count == 1 else "errors"
    warn_lbl = "warning" if warn_count == 1 else "warnings"
    checks.append(
        AuditCheck(
            check_id="AUD-01",
            name="IEC 61131-3 Compilation & Type Check",
            criterion="0 compiler ERRORs",
            observed=f"{err_count} {err_lbl}, {warn_count} {warn_lbl}",
            status=s1,
            notes=n1,
        )
    )

    # AUD-02: Static Safety Linter Rules (CASE ELSE default, driven outputs, VAR_INPUT immutability)
    if err_count > 0:
        s2 = AuditStatus.FAIL
        n2 = "Static safety checks blocked due to compilation error."
    elif warn_count == 0:
        s2 = AuditStatus.PASS
        n2 = "All static safety rules passed (CASE ELSE fail-safe default & all outputs driven)."
    else:
        s2 = AuditStatus.WARN
        n2 = f"Static safety warning(s): {warn_msgs[0].message}"
    checks.append(
        AuditCheck(
            check_id="AUD-02",
            name="Static Safety Linting (IEC 61508-inspired)",
            criterion="0 safety lint warnings",
            observed=f"{warn_count} static warning(s)",
            status=s2,
            notes=n2,
        )
    )

    # AUD-03: Scan-Cycle Safety Invariants (Boolean + Temporal Dead-Time + Vacuous-Implication Check)
    total_inv_cycles = sum(r.total_cycles_checked for r in invariant_results)
    total_violations = sum(r.violation_count for r in invariant_results)
    vacuous_invs = [r.invariant_id for r in invariant_results if r.has_antecedent and r.antecedent_hits == 0]
    if err_count > 0:
        s3 = AuditStatus.FAIL
        obs3 = "Not executed (compile/interface error)"
        n3 = "Dynamic safety verification skipped due to compilation or spec interface error."
    elif not invariant_results:
        s3 = AuditStatus.WARN
        obs3 = "0 safety invariants configured"
        n3 = "Specification defines no safety invariants; add interlock/cutoff invariants for safety gating."
    elif total_inv_cycles == 0:
        s3 = AuditStatus.WARN
        obs3 = "0 simulated cycles"
        n3 = "Safety invariants were not executed because 0 scenarios ran."
    elif total_violations > 0:
        violated = [r for r in invariant_results if not r.passed]
        first = violated[0]
        s3 = AuditStatus.FAIL
        obs3 = f"{total_violations} violation(s) (first: {first.invariant_id} @ {first.first_violation_ms}\u00a0ms)"
        n3 = f"CRITICAL SAFETY VIOLATION: {first.name} failed in {first.first_violation_scenario}!"
    elif vacuous_invs:
        s3 = AuditStatus.WARN
        vac_txt = ", ".join(vacuous_invs)
        obs3 = f"0 violations, {len(vacuous_invs)} vacuous ({vac_txt})"
        n3 = f"Vacuous pass: trigger condition for {vac_txt} was never exercised by any scenario."
    else:
        s3 = AuditStatus.PASS
        obs3 = f"0 violations across {total_inv_cycles} checks"
        n3 = f"All {len(invariant_results)} simulated safety invariants held and were actively exercised."
    checks.append(
        AuditCheck(
            check_id="AUD-03",
            name="Scan-Cycle Safety Invariants",
            criterion="0 violations & all triggers exercised",
            observed=obs3,
            status=s3,
            notes=n3,
        )
    )

    # AUD-04: Dynamic Timed Scenario Assertions
    passed_sc = sum(1 for r in scenario_results if r.passed)
    total_sc = len(scenario_results)
    tot_asserts = sum(r.assertions_total for r in scenario_results)
    ok_asserts = sum(r.assertions_passed for r in scenario_results)
    if err_count > 0:
        s4 = AuditStatus.FAIL
        obs4 = "Not executed"
        n4 = "Scenario simulation skipped due to compilation failure."
    elif total_sc == 0:
        s4 = AuditStatus.WARN
        obs4 = "0 scenarios configured"
        n4 = "No dynamic test scenarios defined in specification."
    elif passed_sc == total_sc:
        s4 = AuditStatus.PASS
        obs4 = f"{passed_sc}/{total_sc} scenarios ({ok_asserts}/{tot_asserts} assertions)"
        n4 = "All timed state transitions, timers, and fault-reset sequences passed."
    else:
        s4 = AuditStatus.FAIL
        obs4 = f"{passed_sc}/{total_sc} scenarios ({ok_asserts}/{tot_asserts} assertions)"
        n4 = "One or more dynamic timing or state-machine assertions failed."
    checks.append(
        AuditCheck(
            check_id="AUD-04",
            name="Dynamic Timing & State-Machine Tests",
            criterion="100% scenarios & assertions PASS",
            observed=obs4,
            status=s4,
            notes=n4,
        )
    )

    # AUD-05: Deterministic Scan-Cycle Configuration
    if 1 <= spec.scan_time_ms <= 50:
        s5 = AuditStatus.PASS
        n5 = f"Deterministic real-time PLC cycle period ({spec.scan_time_ms} ms) within industrial bounds."
    else:
        s5 = AuditStatus.WARN
        n5 = f"Unusual scan cycle ({spec.scan_time_ms} ms); check real-time response latency."
    checks.append(
        AuditCheck(
            check_id="AUD-05",
            name="Real-Time Scan Cycle Budget",
            criterion="1 ms <= Δt <= 50 ms",
            observed=f"Δt = {spec.scan_time_ms}\u00a0ms ({1000.0 / spec.scan_time_ms:g}\u00a0Hz)",
            status=s5,
            notes=n5,
        )
    )

    # AUD-06: PLCopen TC6 XML Portability Export (Gated strictly AFTER Safety Verification!)
    has_hard_failure = (err_count > 0) or (total_violations > 0) or (passed_sc < total_sc)
    if plcopen_exported:
        s6 = AuditStatus.PASS
        obs6 = "Exported"
        n6 = "PLCopen TC6 0201 XML generated after passing compilation & safety verification."
    elif has_hard_failure:
        s6 = AuditStatus.FAIL
        obs6 = "Blocked (safety gate)"
        n6 = "PLCopen XML export blocked because ST failed compilation or safety verification."
    else:
        s6 = AuditStatus.WARN
        obs6 = "Blocked (unverified/vacuous)"
        n6 = "PLCopen XML export withheld because safety invariants or scenarios were empty or vacuous."
    checks.append(
        AuditCheck(
            check_id="AUD-06",
            name="PLCopen TC6 XML Export",
            criterion="Valid IEC 61131-3 XML POU (safety-gated)",
            observed=obs6,
            status=s6,
            notes=n6,
        )
    )

    if any(c.status == AuditStatus.FAIL for c in checks):
        overall = AuditStatus.FAIL
    elif any(c.status == AuditStatus.WARN for c in checks):
        overall = AuditStatus.WARN
    else:
        overall = AuditStatus.PASS

    return overall, checks
