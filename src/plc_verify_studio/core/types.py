"""Pydantic domain models for IEC 61131-3 specifications, AST compilation, scan-cycle tests, and verification reports."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class AuditStatus(StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"


class PlcVarDecl(BaseModel):
    """Single PLC input or output signal definition in a machine specification."""

    name: str
    data_type: str = Field(default="BOOL", description="IEC 61131-3 type: BOOL, INT, REAL, TIME.")
    initial: bool | int | float = False
    description: str = ""
    safety_critical: bool = False


class SafetyInvariant(BaseModel):
    """Safety property evaluated on EVERY SINGLE PLC scan cycle (boolean or inter-cycle dead-time)."""

    invariant_id: str
    name: str
    expression: str = Field(
        ...,
        description="Boolean invariant (e.g. 'NOT (Out_Star AND Out_Delta)') or dead-time description.",
    )
    rationale: str = ""
    kind: Literal["boolean", "transition_deadtime"] = Field(
        default="boolean",
        description="Invariant kind: 'boolean' (per-cycle expression) or 'transition_deadtime' (inter-cycle min off-time).",
    )
    from_signal: str | None = Field(default=None, description="Source signal for transition_deadtime invariants.")
    to_signal: str | None = Field(default=None, description="Target signal for transition_deadtime invariants.")
    min_deadtime_ms: int | None = Field(default=None, ge=0, description="Minimum dead-time in ms between from_signal off and to_signal on.")

    @model_validator(mode="after")
    def _validate_deadtime_fields(self) -> SafetyInvariant:
        if self.kind == "transition_deadtime":
            if not self.from_signal or not self.to_signal or self.min_deadtime_ms is None:
                raise ValueError(
                    f"Invariant '{self.invariant_id}' has kind='transition_deadtime' and requires "
                    "from_signal, to_signal, and min_deadtime_ms."
                )
        return self


class ScenarioStep(BaseModel):
    """Timed input stimulus + expected output/state assertion during deterministic PLC scan-cycle simulation."""

    at_ms: int = Field(..., ge=0, description="Timestamp in milliseconds when stimulus or check applies.")
    set_inputs: dict[str, bool | int | float] = Field(default_factory=dict)
    expect_outputs: dict[str, bool | int | float] = Field(default_factory=dict)
    expect_state: int | None = None
    note: str = ""


class VerificationScenario(BaseModel):
    """Named multi-step dynamic test scenario (normal sequence, E-Stop mid-cycle, watchdog jam, interlock test)."""

    scenario_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]+$")
    name: str
    duration_ms: int = Field(..., gt=0)
    steps: list[ScenarioStep] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_step_horizon(self) -> VerificationScenario:
        for st in self.steps:
            if st.at_ms > self.duration_ms:
                raise ValueError(
                    f"Scenario '{self.scenario_id}': step at_ms={st.at_ms} exceeds duration_ms={self.duration_ms}."
                )
        return self


class PlcSpecification(BaseModel):
    """Complete structured machine control specification (YAML/JSON) driving ST generation and verification."""

    spec_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]+$")
    title: str
    machine_category: str = "Industrial Automation (inspired by IEC 61131-3 / EU 2023/1230)"
    program_name: str = Field(..., pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    scan_time_ms: int = Field(default=10, gt=0)
    description: str = ""
    parameters: dict[str, int | float | bool | str] = Field(
        default_factory=dict,
        description="Parametric timing/threshold values (e.g., star_duration_ms, deadtime_ms, overtemp_cutoff_C) rendered into ST.",
    )
    inputs: list[PlcVarDecl] = Field(default_factory=list)
    outputs: list[PlcVarDecl] = Field(default_factory=list)
    state_names: dict[int, str] = Field(default_factory=dict)
    safety_invariants: list[SafetyInvariant] = Field(default_factory=list)
    scenarios: list[VerificationScenario] = Field(default_factory=list)
    plot_signals: list[str] = Field(default_factory=list)


class DiagnosticMessage(BaseModel):
    """Compiler syntax, type, or static safety analysis diagnostic."""

    rule_id: str
    severity: str  # "ERROR" | "WARNING"
    line: int
    message: str


class InvariantCheckSummary(BaseModel):
    """Result of checking one formal safety invariant across all simulated scan cycles of all scenarios."""

    invariant_id: str
    name: str
    expression: str
    total_cycles_checked: int
    violation_count: int
    has_antecedent: bool = False
    antecedent_hits: int = 0
    first_violation_scenario: str | None = None
    first_violation_ms: int | None = None
    passed: bool


class ScenarioTestSummary(BaseModel):
    """Execution summary of one dynamic timed PLC scenario."""

    scenario_id: str
    name: str
    duration_ms: int
    total_cycles: int
    assertions_passed: int
    assertions_total: int
    invariant_violations: int
    failure_details: list[str] = Field(default_factory=list)
    passed: bool


class AuditCheck(BaseModel):
    """One deterministic engineering & safety verification audit check."""

    check_id: str
    name: str
    criterion: str
    observed: str
    status: AuditStatus
    notes: str


class RepairAttemptLog(BaseModel):
    """Record of one pass in the Compile -> Simulate -> Verify -> Repair loop."""

    iteration: int
    source: str
    compile_errors: int
    scenario_failures: int
    invariant_violations: int
    overall_status: AuditStatus
    summary: str


class ReportArtifact(BaseModel):
    """Generated ST code, PLCopen XML, timing plot, or Typst PDF artifact."""

    kind: str
    title: str
    path: Path


class VerificationReport(BaseModel):
    """Complete auditable IEC 61131-3 ST Verification & Safety Audit Report."""

    spec_id: str
    spec_title: str
    program_name: str
    machine_category: str
    created_at_utc: str = Field(default_factory=lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    spec_sha256: str
    st_sha256: str
    scan_time_ms: int
    st_line_count: int
    external_compiler_used: str = "internal IEC 61131-3 AST compiler"
    diagnostics: list[DiagnosticMessage] = Field(default_factory=list)
    invariant_results: list[InvariantCheckSummary] = Field(default_factory=list)
    scenario_results: list[ScenarioTestSummary] = Field(default_factory=list)
    repair_history: list[RepairAttemptLog] = Field(default_factory=list)
    audit_checks: list[AuditCheck] = Field(default_factory=list)
    overall_status: AuditStatus
    artifacts: list[ReportArtifact] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def passed_count(self) -> int:
        return sum(1 for c in self.audit_checks if c.status == AuditStatus.PASS)

    @property
    def warn_count(self) -> int:
        return sum(1 for c in self.audit_checks if c.status == AuditStatus.WARN)

    @property
    def fail_count(self) -> int:
        return sum(1 for c in self.audit_checks if c.status == AuditStatus.FAIL)
