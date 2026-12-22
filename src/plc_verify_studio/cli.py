"""Typer + Rich CLI (`plcver`) for IEC 61131-3 ST Generation, Verification & Before/After Safety Audits."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
import yaml
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from plc_verify_studio import __version__
from plc_verify_studio.core.types import AuditStatus, PlcSpecification, VerificationReport
from plc_verify_studio.pipeline import run_before_after_verification_demo, verify_st_against_spec
from plc_verify_studio.specs.catalog import (
    BUILTIN_SPECS,
    export_builtin_specs_yaml,
    generate_st_from_spec,
    load_spec_file,
)

app = typer.Typer(
    name="plcver",
    help="Specification -> IEC 61131-3 ST Compiler, Scan-Cycle Simulator & Safety Verification Gate.",
    no_args_is_help=True,
)
console = Console()


def _load_spec_or_builtin(spec_ref: str) -> PlcSpecification:
    if spec_ref in BUILTIN_SPECS:
        return BUILTIN_SPECS[spec_ref]
    p = Path(spec_ref)
    if p.is_file():
        return load_spec_file(p)
    raise typer.BadParameter(f"Unknown spec or missing file '{spec_ref}'. Built-ins: {', '.join(BUILTIN_SPECS)}")


def _style(status: AuditStatus) -> str:
    if status == AuditStatus.PASS:
        return "bold green"
    if status == AuditStatus.WARN:
        return "bold yellow"
    return "bold red"


def _print_report(report: VerificationReport, out_dir: Path) -> None:
    if report.invariant_results:
        itab = Table(title=f"Scan-Cycle Safety Invariants — {report.program_name}", header_style="bold cyan")
        itab.add_column("ID", justify="center")
        itab.add_column("Invariant")
        itab.add_column("Expression")
        itab.add_column("Cycles", justify="right")
        itab.add_column("Violations", justify="right")
        itab.add_column("Status", justify="center")
        for inv in report.invariant_results:
            if inv.violation_count > 0:
                st = "[bold red]FAIL[/bold red]"
            elif inv.total_cycles_checked == 0 or (inv.has_antecedent and inv.antecedent_hits == 0):
                st = "[bold yellow]WARN[/bold yellow]"
            else:
                st = "[bold green]PASS[/bold green]"
            itab.add_row(inv.invariant_id, inv.name, inv.expression, str(inv.total_cycles_checked), str(inv.violation_count), st)
        console.print(itab)

    atab = Table(title="Deterministic IEC 61131-3 Scan-Cycle & Safety Audit", header_style="bold cyan")
    atab.add_column("ID", justify="center")
    atab.add_column("Gate")
    atab.add_column("Observed")
    atab.add_column("Status", justify="center")
    atab.add_column("Assessment")
    for chk in report.audit_checks:
        st = _style(chk.status)
        atab.add_row(chk.check_id, chk.name, chk.observed, f"[{st}]{chk.status.value}[/{st}]", chk.notes)
    console.print(atab)

    st = _style(report.overall_status)
    console.print(
        Panel(
            f"[{st}]Overall Verdict: {report.overall_status.value}[/{st}]  "
            f"({report.passed_count} PASS / {report.warn_count} WARN / {report.fail_count} FAIL)\n"
            f"Program: [bold]{report.program_name}[/bold] ({report.st_line_count} lines)  |  "
            f"Scan Δt: [bold]{report.scan_time_ms} ms[/bold]  |  "
            f"Compiler: {report.external_compiler_used}\n"
            f"Output directory: {out_dir.resolve()}",
            title="plc-verify-studio Summary",
            border_style="blue",
        )
    )


@app.command("specs")
def cmd_specs() -> None:
    """List built-in industrial machine control specifications."""
    tab = Table(title="Built-In Industrial PLC Specifications", header_style="bold cyan")
    tab.add_column("Spec ID", style="bold")
    tab.add_column("Program POU")
    tab.add_column("Invariants", justify="right")
    tab.add_column("Scenarios", justify="right")
    tab.add_column("Title")
    for slug, sp in BUILTIN_SPECS.items():
        tab.add_row(slug, sp.program_name, str(len(sp.safety_invariants)), str(len(sp.scenarios)), sp.title)
    console.print(tab)


@app.command("init-specs")
def cmd_init_specs(
    out: Annotated[Path, typer.Option("--out", "-o", help="Target directory for YAML specs.")] = Path("specs"),
) -> None:
    """Export all 3 industrial reference specifications as editable YAML files."""
    paths = export_builtin_specs_yaml(out)
    for p in paths:
        console.print(f"[green]Exported[/green] {p.resolve()}")


@app.command("generate")
def cmd_generate(
    spec_id: Annotated[str, typer.Argument(help="Built-in spec ID (motor_star_delta, conveyor_sorter, batch_reactor) or path to a custom .yaml spec.")],
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Output directory.")] = None,
    no_report: Annotated[bool, typer.Option("--no-report", help="Skip Typst PDF compilation.")] = False,
    strict: Annotated[bool, typer.Option("--strict", help="Exit with code 2 if overall status is FAIL.")] = False,
) -> None:
    """Render parametric IEC 61131-3 ST + PLCopen XML from a spec and run full safety verification."""
    try:
        spec = _load_spec_or_builtin(spec_id)
        st_src = generate_st_from_spec(spec)
    except (OSError, yaml.YAMLError, KeyError, ValueError, ValidationError) as exc:
        raise typer.BadParameter(
            f"{exc} To verify a custom machine spec with your own .st file, use "
            "'plcver verify --spec <spec.yaml> --st <program.st>'."
        ) from exc
    out_dir = out or (Path("out") / spec.spec_id)
    report = verify_st_against_spec(spec, st_src, out_dir, generate_pdf=not no_report)
    _print_report(report, out_dir)
    if strict and report.overall_status == AuditStatus.FAIL:
        raise typer.Exit(code=2)


@app.command("verify")
def cmd_verify(
    spec_path: Annotated[Path, typer.Option("--spec", "-s", help="Path to YAML/JSON PLC specification.")],
    st_path: Annotated[Path, typer.Option("--st", help="Path to IEC 61131-3 .st source file.")],
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Output directory.")] = None,
    no_report: Annotated[bool, typer.Option("--no-report", help="Skip Typst PDF compilation.")] = False,
    strict: Annotated[bool, typer.Option("--strict", help="Exit with code 2 if overall status is FAIL.")] = False,
) -> None:
    """Verify an existing IEC 61131-3 .st file against a YAML/JSON specification."""
    try:
        spec = load_spec_file(spec_path)
        st_src = st_path.read_text(encoding="utf-8")
    except (OSError, yaml.YAMLError, ValueError, ValidationError) as exc:
        raise typer.BadParameter(f"Failed to load spec or ST file: {exc}") from exc
    out_dir = out or (Path("out") / f"verify_{st_path.stem}")
    report = verify_st_against_spec(spec, st_src, out_dir, generate_pdf=not no_report)
    _print_report(report, out_dir)
    if strict and report.overall_status == AuditStatus.FAIL:
        raise typer.Exit(code=2)


@app.command("repair-demo")
def cmd_repair_demo(
    spec_id: Annotated[str, typer.Option("--spec", help="Built-in spec ID (motor_star_delta, conveyor_sorter, batch_reactor) or YAML path.")] = "motor_star_delta",
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Output directory.")] = None,
    no_report: Annotated[bool, typer.Option("--no-report", help="Skip Typst PDF compilation.")] = False,
) -> None:
    """Before/After safety verification demo: catch unsafe draft ST (Pass 1) vs. interlocked reference ST (Pass 2)."""
    try:
        spec = _load_spec_or_builtin(spec_id)
        out_dir = out or (Path("out") / f"{spec.spec_id}_before_after")
        draft_rep, repaired_rep = run_before_after_verification_demo(spec, out_dir, generate_pdf=not no_report)
    except (OSError, yaml.YAMLError, KeyError, ValueError, ValidationError) as exc:
        raise typer.BadParameter(
            f"{exc} Built-in before/after demo supports: {', '.join(BUILTIN_SPECS)}."
        ) from exc

    console.print("\n[bold red]=== PASS 1 (BEFORE): Unsafe Draft ST Caught by Verification Gate ===[/bold red]")
    _print_report(draft_rep, out_dir / "pass1_unsafe_draft")

    console.print("\n[bold green]=== PASS 2 (AFTER): Interlocked Reference ST Verified ===[/bold green]")
    _print_report(repaired_rep, out_dir / "pass2_repaired_verified")


@app.command("version")
def cmd_version() -> None:
    """Print plc-verify-studio version."""
    console.print(f"plc-verify-studio {__version__}")


if __name__ == "__main__":
    app()
