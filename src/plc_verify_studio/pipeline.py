"""End-to-end IEC 61131-3 ST Verification, PLCopen XML Export, and Two-Pass Before/After Comparison Pipeline."""

from __future__ import annotations

import hashlib
from pathlib import Path

from plc_verify_studio.audit import run_plc_verification_audit
from plc_verify_studio.core.types import (
    AuditStatus,
    PlcSpecification,
    RepairAttemptLog,
    ReportArtifact,
    VerificationReport,
)
from plc_verify_studio.plcopen import export_plcopen_xml
from plc_verify_studio.plotting import plot_logic_analyzer_trace
from plc_verify_studio.reporting import compile_typst_report
from plc_verify_studio.runtime.plc_sim import run_verification_scenarios
from plc_verify_studio.specs.catalog import generate_buggy_st_fixture, generate_st_from_spec
from plc_verify_studio.st_compiler.analyzer import check_spec_interface_alignment, compile_and_analyze_st


def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_out_file(out_dir: Path, filename: str) -> Path:
    """Resolve an output artifact strictly inside `out_dir` to prevent YAML path traversal."""
    root = out_dir.resolve()
    target = (root / filename).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Unsafe artifact filename '{filename}' resolves outside output directory '{root}'.")
    return target


def _summarize_pass(
    iteration: int,
    source_label: str,
    report: VerificationReport,
    pass_note: str | None = None,
) -> RepairAttemptLog:
    """Build a RepairAttemptLog strictly from REAL post-execution verification results (never hardcoded!)."""
    compile_errors = sum(1 for d in report.diagnostics if d.severity == "ERROR")
    scenario_failures = sum(1 for s in report.scenario_results if not s.passed)
    invariant_violations = sum(i.violation_count for i in report.invariant_results)
    if pass_note is not None:
        summary = pass_note
    elif report.overall_status == AuditStatus.PASS:
        total_checks = sum(i.total_cycles_checked for i in report.invariant_results)
        summary = f"Verified PASS: 0 errors, 0 invariant violations across {total_checks} cycle checks."
    else:
        failed_invs = [i.invariant_id for i in report.invariant_results if not i.passed]
        inv_txt = ", ".join(failed_invs) if failed_invs else "none"
        summary = (
            f"Caught {compile_errors} compile error(s), {invariant_violations} invariant violation(s) "
            f"[{inv_txt}], {scenario_failures} failed scenario(s)."
        )
    return RepairAttemptLog(
        iteration=iteration,
        source=source_label,
        compile_errors=compile_errors,
        scenario_failures=scenario_failures,
        invariant_violations=invariant_violations,
        overall_status=report.overall_status,
        summary=summary,
    )


def verify_st_against_spec(
    spec: PlcSpecification,
    st_source: str,
    out_dir: Path,
    repair_history: list[RepairAttemptLog] | None = None,
    generate_pdf: bool = True,
) -> VerificationReport:
    """Compile ST source, check spec I/O interface, simulate scenarios, gate PLCopen XML on safety PASS, and build PDF."""
    out_dir.mkdir(parents=True, exist_ok=True)
    st_path = _safe_out_file(out_dir, f"{spec.program_name}.st")
    st_path.write_text(st_source, encoding="utf-8")

    ast, diagnostics, compiler_used = compile_and_analyze_st(st_source, run_external_compiler=True)
    if ast is not None:
        diagnostics.extend(check_spec_interface_alignment(ast, spec))
    has_compile_errors = any(d.severity == "ERROR" for d in diagnostics)

    artifacts: list[ReportArtifact] = [
        ReportArtifact(kind="st_source", title="IEC 61131-3 Structured Text POU", path=st_path),
    ]

    plcopen_exported = False
    scenario_results = []
    invariant_results = []
    traces = []

    xml_target = _safe_out_file(out_dir, f"{spec.program_name}_plcopen.xml")
    if ast is not None and not has_compile_errors:
        scenario_results, invariant_results, traces = run_verification_scenarios(ast, spec)

        # Gate PLCopen TC6 XML export strictly AFTER real scenarios & exercised invariants pass (no fail-open!)
        has_vacuous = any(inv.has_antecedent and inv.antecedent_hits == 0 for inv in invariant_results)
        safety_gate_passed = (
            bool(scenario_results)
            and bool(invariant_results)
            and (not has_vacuous)
            and all(inv.passed for inv in invariant_results)
            and all(sc.passed for sc in scenario_results)
        )
        if safety_gate_passed:
            xml_path = export_plcopen_xml(ast, st_source, xml_target)
            plcopen_exported = True
            artifacts.append(ReportArtifact(kind="plcopen_xml", title="PLCopen TC6 0201 XML Export", path=xml_path))
        else:
            # Remove any stale PLCopen XML left from a previous PASS run in the same output directory
            xml_target.unlink(missing_ok=True)

        # Plot up to 2 most informative traces (prioritize scenarios with invariant violations)
        ordered_traces = sorted(traces, key=lambda tr: (0 if tr.violation_times_ms else 1))
        for tr in ordered_traces[:2]:
            p_art = plot_logic_analyzer_trace(
                tr, spec, _safe_out_file(out_dir, f"trace_{tr.scenario_id.lower()}.png")
            )
            artifacts.append(p_art)
    else:
        xml_target.unlink(missing_ok=True)

    overall, audit_checks = run_plc_verification_audit(
        spec=spec,
        diagnostics=diagnostics,
        invariant_results=invariant_results,
        scenario_results=scenario_results,
        plcopen_exported=plcopen_exported,
    )

    report = VerificationReport(
        spec_id=spec.spec_id,
        spec_title=spec.title,
        program_name=spec.program_name,
        machine_category=spec.machine_category,
        spec_sha256=_sha256_str(spec.model_dump_json()),
        st_sha256=_sha256_str(st_source),
        scan_time_ms=spec.scan_time_ms,
        st_line_count=len(st_source.splitlines()),
        external_compiler_used=compiler_used,
        diagnostics=diagnostics,
        invariant_results=invariant_results,
        scenario_results=scenario_results,
        repair_history=repair_history or [],
        audit_checks=audit_checks,
        overall_status=overall,
        artifacts=artifacts,
    )

    audit_json = out_dir / "verification_report.json"
    audit_json.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    if generate_pdf:
        pdf_path = compile_typst_report(report, out_dir)
        if pdf_path is not None:
            report.artifacts.append(ReportArtifact(kind="pdf_report", title="Typst Safety Verification PDF", path=pdf_path))
            audit_json.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    return report


def run_two_pass_verification(
    spec: PlcSpecification,
    draft_st: str,
    revised_st: str,
    out_dir: Path,
    draft_label: str = "Pass 1: Initial Draft ST",
    revised_label: str = "Pass 2: Revised Interlocked ST",
    generate_pdf: bool = True,
) -> tuple[VerificationReport, VerificationReport]:
    """Execute Pass 1 and Pass 2 independently and record strictly measured (post-simulation) audit logs."""
    draft_dir = out_dir / "pass1_unsafe_draft"
    draft_rep = verify_st_against_spec(spec, draft_st, draft_dir, generate_pdf=generate_pdf)
    log1 = _summarize_pass(1, draft_label, draft_rep)

    # Run Pass 2 simulation FIRST, then build log2 strictly from its real measured results!
    pass2_dir = out_dir / "pass2_repaired_verified"
    repaired_rep = verify_st_against_spec(spec, revised_st, pass2_dir, generate_pdf=False)
    log2 = _summarize_pass(2, revised_label, repaired_rep)
    repaired_rep.repair_history = [log1, log2]

    audit_json = pass2_dir / "verification_report.json"
    audit_json.write_text(repaired_rep.model_dump_json(indent=2), encoding="utf-8")

    if generate_pdf:
        pdf_path = compile_typst_report(repaired_rep, pass2_dir)
        if pdf_path is not None:
            repaired_rep.artifacts.append(
                ReportArtifact(kind="pdf_report", title="Typst Safety Verification PDF", path=pdf_path)
            )
            audit_json.write_text(repaired_rep.model_dump_json(indent=2), encoding="utf-8")

    return draft_rep, repaired_rep


def run_before_after_verification_demo(
    spec: PlcSpecification,
    out_dir: Path,
    generate_pdf: bool = True,
) -> tuple[VerificationReport, VerificationReport]:
    """Before/After safety verification demo: verify unsafe ST fixture (Pass 1) vs. parametric interlocked ST (Pass 2)."""
    buggy_st = generate_buggy_st_fixture(spec)
    interlocked_st = generate_st_from_spec(spec)
    return run_two_pass_verification(
        spec=spec,
        draft_st=buggy_st,
        revised_st=interlocked_st,
        out_dir=out_dir,
        draft_label="Before: Unsafe Draft ST",
        revised_label="After: Interlocked Reference ST",
        generate_pdf=generate_pdf,
    )


# Backward-compatible alias (delegates to strictly measured Before/After verification demo)
run_self_healing_repair_demo = run_before_after_verification_demo
