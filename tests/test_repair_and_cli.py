"""Tests for the Before/After two-pass safety verification demo, anti-fake Pass-2 metrics, and CLI + Typst PDF CI."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from plc_verify_studio.cli import app
from plc_verify_studio.core.types import AuditStatus
from plc_verify_studio.pipeline import run_before_after_verification_demo, run_two_pass_verification
from plc_verify_studio.specs.catalog import (
    BUILTIN_SPECS,
    export_builtin_specs_yaml,
    generate_buggy_st_fixture,
)

runner = CliRunner()


@pytest.mark.parametrize("spec_id", ["motor_star_delta", "conveyor_sorter", "batch_reactor"])
def test_before_after_verification_demo_all_builtin_specs(tmp_path: Path, spec_id: str) -> None:
    spec = BUILTIN_SPECS[spec_id]
    draft_rep, verified_rep = run_before_after_verification_demo(spec, tmp_path / spec_id, generate_pdf=False)

    # Pass 1 (unsafe draft): MUST FAIL with real invariant violations AND block PLCopen XML export!
    assert draft_rep.overall_status == AuditStatus.FAIL
    aud6_draft = next(c for c in draft_rep.audit_checks if c.check_id == "AUD-06")
    assert aud6_draft.status == AuditStatus.FAIL
    assert not (tmp_path / spec_id / "pass1_unsafe_draft" / f"{spec.program_name}_plcopen.xml").exists()
    if spec_id == "motor_star_delta":
        inv1 = next(i for i in draft_rep.invariant_results if i.invariant_id == "INV-01")
        inv2 = next(i for i in draft_rep.invariant_results if i.invariant_id == "INV-02")
        inv5 = next(i for i in draft_rep.invariant_results if i.invariant_id == "INV-05")
        assert not inv1.passed and not inv2.passed and not inv5.passed
    if spec_id == "conveyor_sorter":
        inv1_c = next(i for i in draft_rep.invariant_results if i.invariant_id == "INV-01")
        assert not inv1_c.passed  # E-Stop SC-03 MUST catch missing E-Stop cutoff!
    if spec_id == "batch_reactor":
        inv3_b = next(i for i in draft_rep.invariant_results if i.invariant_id == "INV-03")
        assert not inv3_b.passed  # E-Stop SC-03 MUST catch missing E-Stop cutoff!

    # Pass 2 (interlocked reference): MUST PASS with 0 violations, exported PLCopen XML & strictly measured 2-pass log!
    assert verified_rep.overall_status == AuditStatus.PASS
    aud6_pass = next(c for c in verified_rep.audit_checks if c.check_id == "AUD-06")
    assert aud6_pass.status == AuditStatus.PASS
    assert (tmp_path / spec_id / "pass2_repaired_verified" / f"{spec.program_name}_plcopen.xml").is_file()
    assert len(verified_rep.repair_history) == 2
    assert verified_rep.repair_history[0].overall_status == AuditStatus.FAIL
    assert verified_rep.repair_history[1].overall_status == AuditStatus.PASS
    assert verified_rep.repair_history[1].invariant_violations == 0
    assert all(i.passed for i in verified_rep.invariant_results)


def test_two_pass_log2_reflects_real_pass2_failure_not_hardcoded_pass(tmp_path: Path) -> None:
    """Anti-fake regression test: feeding a STILL-unsafe ST into Pass 2 MUST record FAIL in repair_history[1]!"""
    spec = BUILTIN_SPECS["motor_star_delta"]
    still_buggy = generate_buggy_st_fixture(spec)
    _, rep2 = run_two_pass_verification(spec, still_buggy, still_buggy, tmp_path / "anti_fake", generate_pdf=False)

    assert rep2.overall_status == AuditStatus.FAIL
    assert len(rep2.repair_history) == 2
    log2 = rep2.repair_history[1]
    assert log2.overall_status == AuditStatus.FAIL
    assert log2.invariant_violations > 0
    assert log2.scenario_failures > 0


def test_cli_verify_strict_generate_yaml_repair_demo_and_live_typst_pdf(tmp_path: Path) -> None:
    spec_paths = export_builtin_specs_yaml(tmp_path / "specs")
    sd_yaml = next(p for p in spec_paths if p.stem == "motor_star_delta")
    bad_st_file = tmp_path / "unsafe_star_delta.st"
    bad_st_file.write_text(generate_buggy_st_fixture("motor_star_delta"), encoding="utf-8")

    # 1. Strict verify on unsafe ST returns exit code 2
    res_fail = runner.invoke(
        app,
        [
            "verify",
            "--spec",
            str(sd_yaml),
            "--st",
            str(bad_st_file),
            "--out",
            str(tmp_path / "cli_fail"),
            "--no-report",
            "--strict",
        ],
    )
    assert res_fail.exit_code == 2

    # 2. Generate from exported YAML path WITH LIVE Typst PDF compilation (exercises reporting.py in CI!)
    pdf_out = tmp_path / "cli_pdf"
    res_ok = runner.invoke(app, ["generate", str(sd_yaml), "--out", str(pdf_out), "--strict"])
    assert res_ok.exit_code == 0
    assert (pdf_out / "report.typ").is_file()
    if os.environ.get("CI") or shutil.which("typst") is not None:
        pdf_path = pdf_out / "report.pdf"
        assert pdf_path.is_file()
        assert pdf_path.stat().st_size > 10_000

    # 3. repair-demo works cleanly on conveyor_sorter WITH live Typst PDF (tests FAIL + Two-Pass PDF templates!)
    demo_out = tmp_path / "cli_demo"
    res_demo = runner.invoke(
        app,
        ["repair-demo", "--spec", "conveyor_sorter", "--out", str(demo_out)],
    )
    assert res_demo.exit_code == 0
    if os.environ.get("CI") or shutil.which("typst") is not None:
        assert (demo_out / "pass1_unsafe_draft" / "report.pdf").is_file()
        assert (demo_out / "pass2_repaired_verified" / "report.pdf").is_file()

    # 4. Custom unknown spec_id passed to `plcver generate` emits clean CLI BadParameter (exit 2, no KeyError!)
    custom_yaml = tmp_path / "custom_machine.yaml"
    custom_yaml.write_text(
        "spec_id: custom_press\ntitle: Custom // Hydraulic /* Press */\nprogram_name: PRG_CustomPress\n",
        encoding="utf-8",
    )
    res_custom = runner.invoke(app, ["generate", str(custom_yaml), "--no-report"])
    assert res_custom.exit_code == 2
    assert "plcver verify" in res_custom.output

    # 5. Negative timing parameter in YAML passed to `plcver generate` emits clean CLI BadParameter (exit 2, no traceback!)
    neg_yaml = tmp_path / "neg_sd.yaml"
    neg_yaml.write_text(
        "spec_id: motor_star_delta\ntitle: Neg Test\nprogram_name: PRG_StarDeltaStarter\nparameters:\n  deadtime_ms: -50\n",
        encoding="utf-8",
    )
    res_neg = runner.invoke(app, ["generate", str(neg_yaml), "--no-report"])
    assert res_neg.exit_code == 2
    assert ">= 0 ms" in res_neg.output

    # 6. `plcver verify` with malformed YAML or missing ST file emits clean BadParameter (exit 2, no traceback!)
    broken_yaml = tmp_path / "broken.yaml"
    broken_yaml.write_text("spec_id: [unclosed", encoding="utf-8")
    res_bad_yaml = runner.invoke(
        app, ["verify", "--spec", str(broken_yaml), "--st", str(bad_st_file), "--no-report"]
    )
    assert res_bad_yaml.exit_code == 2
    assert "Failed to load" in res_bad_yaml.output

    res_missing_st = runner.invoke(
        app, ["verify", "--spec", str(sd_yaml), "--st", str(tmp_path / "missing.st"), "--no-report"]
    )
    assert res_missing_st.exit_code == 2
    assert "Failed to load" in res_missing_st.output
