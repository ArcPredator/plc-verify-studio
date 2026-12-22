"""Reproducible 2-page Typst IEC 61131-3 PLC Scan-Cycle Safety Verification Report."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from plc_verify_studio import __version__
from plc_verify_studio.core.types import AuditStatus, VerificationReport


def _typst_escape(text: str) -> str:
    s = str(text)
    for ch in ("\\", "#", "$", "@", "[", "]", "<", ">", "*", "_", "`", "/"):
        s = s.replace(ch, f"\\{ch}")
    return s


def _typst_prose(text: str) -> str:
    """Escape prose for Typst and replace ASCII arrows/inequalities with unbreakable typographic glyphs."""
    s = str(text).replace("->", "→").replace(">=", "≥").replace("<=", "≤")
    return _typst_escape(s)


def _typst_raw(text: str) -> str:
    escaped = str(text).replace("\\", "\\\\").replace('"', '\\"')
    return f'#raw("{escaped}")'


def _badge(status: AuditStatus) -> str:
    if status == AuditStatus.PASS:
        bg, fg, lbl = "#DCFCE7", "#166534", "PASS"
    elif status == AuditStatus.WARN:
        bg, fg, lbl = "#FEF3C7", "#92400E", "WARN"
    else:
        bg, fg, lbl = "#FEE2E2", "#991B1B", "FAIL"
    return f'#box(fill: rgb("{bg}"), inset: (x: 4pt, y: 1.5pt), radius: 2pt)[#text(fill: rgb("{fg}"), weight: "bold", size: 7.2pt)[{lbl}]]'


def _banner(status: AuditStatus) -> tuple[str, str, str]:
    if status == AuditStatus.PASS:
        return ("#15803D", "#DCFCE7", "VERIFIED — SAFETY PASS")
    if status == AuditStatus.WARN:
        return ("#B45309", "#FEF3C7", "REVIEW — WARNING")
    return ("#B91C1C", "#FEE2E2", "REJECTED — SAFETY FAIL")


def render_typst_source(report: VerificationReport) -> str:
    """Render clean 2-page A4 Typst report for IEC 61131-3 ST verification."""
    b_fg, b_bg, b_label = _banner(report.overall_status)

    # 1. Safety Invariants Table
    inv_rows: list[str] = []
    for inv in report.invariant_results:
        if inv.violation_count > 0:
            inv_status = AuditStatus.FAIL
            res_txt = f"{inv.violation_count} FAIL (first @{inv.first_violation_ms}\u00a0ms)"
        elif inv.total_cycles_checked == 0:
            inv_status = AuditStatus.WARN
            res_txt = "0 cycles (not run)"
        elif inv.has_antecedent and inv.antecedent_hits == 0:
            inv_status = AuditStatus.WARN
            res_txt = f"0 / {inv.total_cycles_checked} cycles (vacuous)"
        else:
            inv_status = AuditStatus.PASS
            res_txt = f"0 / {inv.total_cycles_checked} cycles"
        pill = _badge(inv_status)
        inv_rows.append(
            f"    [{_typst_raw(inv.invariant_id)}], [{_typst_prose(inv.name)}], "
            f"[{_typst_raw(inv.expression)}], [{_typst_escape(res_txt)}], [{pill}],"
        )
    if not inv_rows:
        inv_rows.append("    [—], [No invariants configured], [—], [0 cycles], [" + _badge(AuditStatus.WARN) + "],")
    inv_table = f"""#table(
  columns: (0.65fr, 1.55fr, 2.35fr, 1.25fr, 0.58fr),
  inset: 3.8pt,
  align: (center, left, left, right, center),
  fill: (_, row) => if row == 0 {{ rgb("#1B365D") }} else if calc.odd(row) {{ rgb("#F8FAFC") }} else {{ white }},
  stroke: 0.4pt + rgb("#CBD5E1"),
  ..([ID], [Safety Invariant], [Checked Property], [Cycle Audit], [Status]).map(h => text(fill: white, weight: "bold", size: 7.4pt)[#h]),
{chr(10).join(inv_rows)}
)"""

    # 2. Optional Two-Pass Before/After Comparison Table
    sec_num = 2
    repair_block = ""
    if report.repair_history:
        rep_rows: list[str] = []
        for r in report.repair_history:
            rep_rows.append(
                f"    [Pass {r.iteration}], [{_typst_escape(r.source)}], [{r.compile_errors}], "
                f"[{r.invariant_violations}], [{r.scenario_failures}], [{_badge(r.overall_status)}], [{_typst_escape(r.summary)}],"
            )
        repair_block = f"""
== {sec_num}. Two-Pass Safety Verification Comparison (Before / After)
#table(
  columns: (0.58fr, 1.35fr, 0.62fr, 0.72fr, 0.68fr, 0.60fr, 2.05fr),
  inset: 3.8pt,
  align: (center, left, right, right, right, center, left),
  fill: (_, row) => if row == 0 {{ rgb("#1B365D") }} else if calc.odd(row) {{ rgb("#F8FAFC") }} else {{ white }},
  stroke: 0.4pt + rgb("#CBD5E1"),
  ..([Pass], [ST Candidate], [Errors], [Inv. Fail], [Scen. Fail], [Verdict], [Measured Verification Outcome]).map(h => text(fill: white, weight: "bold", size: 7.3pt)[#h]),
{chr(10).join(rep_rows)}
)
"""
        sec_num += 1

    # 3. Deterministic Audit Table
    aud_rows: list[str] = []
    for chk in report.audit_checks:
        obs_typ = _typst_escape(chk.observed).replace("Δt", "$Delta t$")
        aud_rows.append(
            f"    [{_typst_raw(chk.check_id)}], [{_typst_escape(chk.name)}], "
            f"[{obs_typ}], [{_badge(chk.status)}], [{_typst_escape(chk.notes)}],"
        )
    audit_table = f"""#table(
  columns: (0.65fr, 1.55fr, 1.65fr, 0.58fr, 2.47fr),
  inset: 3.8pt,
  align: (center, left, left, center, left),
  fill: (_, row) => if row == 0 {{ rgb("#1B365D") }} else if calc.odd(row) {{ rgb("#F8FAFC") }} else {{ white }},
  stroke: 0.4pt + rgb("#CBD5E1"),
  ..([ID], [Verification Gate], [Observed], [Status], [Engineering Assessment]).map(h => text(fill: white, weight: "bold", size: 7.4pt)[#h]),
{chr(10).join(aud_rows)}
)"""

    # Page 2: Scenario Results Table + Logic-Analyzer Plots
    sc_sec = sec_num + 1
    tr_sec = sec_num + 2
    sc_rows: list[str] = []
    for sc in report.scenario_results:
        pill = _badge(AuditStatus.PASS if sc.passed else AuditStatus.FAIL)
        note = "All assertions & safety invariants passed." if sc.passed else "; ".join(sc.failure_details[:2])
        sc_rows.append(
            f"    [{_typst_raw(sc.scenario_id)}], [{_typst_prose(sc.name)}], [{sc.duration_ms}\u00a0ms ({sc.total_cycles})], "
            f"[{sc.assertions_passed}/{sc.assertions_total}], [{sc.invariant_violations}], [{pill}], [{_typst_prose(note)}],"
        )
    if not sc_rows:
        sc_rows.append("    [—], [No scenarios executed], [—], [0/0], [0], [" + _badge(AuditStatus.WARN) + "], [No dynamic scenarios configured.],")
    sc_table = f"""#table(
  columns: (0.6fr, 1.85fr, 0.95fr, 0.72fr, 0.65fr, 0.58fr, 1.85fr),
  inset: 3.8pt,
  align: (center, left, right, right, right, center, left),
  fill: (_, row) => if row == 0 {{ rgb("#1B365D") }} else if calc.odd(row) {{ rgb("#F8FAFC") }} else {{ white }},
  stroke: 0.4pt + rgb("#CBD5E1"),
  ..([ID], [Timed Test Scenario], [Horizon], [Asserts], [Inv. Viol.], [Status], [Outcome]).map(h => text(fill: white, weight: "bold", size: 7.4pt)[#h]),
{chr(10).join(sc_rows)}
)"""

    plot_blocks: list[str] = []
    for art in report.artifacts:
        if art.kind == "plot":
            plot_blocks.append(
                f"""#figure(
  image("{art.path.name}", width: 78%),
  caption: text(size: 7.5pt, fill: rgb("#475569"))[{_typst_prose(art.title)}],
)"""
            )

    return f"""#set page(
  paper: "a4",
  margin: (top: 12mm, bottom: 12mm, left: 13mm, right: 13mm),
  footer: context [
    #set text(size: 7.2pt, fill: rgb("#64748B"))
    #line(length: 100%, stroke: 0.4pt + rgb("#CBD5E1"))
    #v(2pt)
    plc-verify-studio v{__version__} — IEC 61131-3 ST Verification & Safety Audit Report #h(1fr)
    Generated {report.created_at_utc} #h(1fr)
    Page #counter(page).display("1 / 1", both: true)
  ]
)
#set text(font: ("Segoe UI", "DejaVu Sans", "Liberation Sans"), size: 8.0pt, fill: rgb("#0F172A"))
#show heading.where(level: 2): it => {{
  v(4.5pt)
  text(size: 9.5pt, weight: "bold", fill: rgb("#1B365D"))[#it.body]
  v(2pt)
}}

// Header Banner
#block(
  width: 100%,
  fill: rgb("#1B365D"),
  inset: (x: 11pt, y: 8pt),
  radius: 4pt,
)[
  #grid(
    columns: (1fr, auto),
    align: (left + horizon, right + horizon),
    [
      #text(fill: rgb("#93C5FD"), size: 7.3pt, weight: "bold", tracking: 0.8pt)[IEC 61131-3 STRUCTURED TEXT VERIFICATION & SAFETY AUDIT]
      #linebreak()
      #text(fill: white, size: 12.0pt, weight: "bold")[{_typst_escape(report.spec_title)}]
    ],
    [
      #box(fill: rgb("{b_bg}"), inset: (x: 8pt, y: 4pt), radius: 3pt)[
        #text(fill: rgb("{b_fg}"), size: 8.0pt, weight: "bold")[{b_label}]
      ]
    ]
  )
]

#v(4.5pt)

// Provenance Box
#block(
  width: 100%,
  fill: rgb("#F8FAFC"),
  stroke: 0.5pt + rgb("#CBD5E1"),
  inset: 6pt,
  radius: 3pt,
)[
  #grid(
    columns: (auto, 1fr, auto, 1fr),
    column-gutter: 8pt,
    row-gutter: 3.0pt,
    [*POU / Program:*], [{_typst_raw(report.program_name)} ({report.st_line_count} lines ST)],
    [*Scan Cycle* $Delta t$*:*], [{report.scan_time_ms}\u00a0ms ({1000.0 / report.scan_time_ms:g}\u00a0Hz)],
    [*Spec SHA-256:*], [{_typst_raw(report.spec_sha256[:22] + "...")}],
    [*Compiler Gate:*], [{_typst_escape(report.external_compiler_used)}],
    [*ST SHA-256:*], [{_typst_raw(report.st_sha256[:22] + "...")}],
    [*Domain / Context:*], [{_typst_escape(report.machine_category)}],
  )
]

== 1. Scan-Cycle Safety Invariants (Evaluated on Every Simulated Cycle)
{inv_table}
{repair_block}
== {sec_num}. Deterministic Static & Scan-Cycle Verification Audit
{audit_table}

#pagebreak()

== {sc_sec}. Dynamic Timed Scenario Test Results
{sc_table}

== {tr_sec}. PLC Logic-Analyzer Timing Traces (Scan-Cycle Verification)
#v(2pt)
{chr(10).join(plot_blocks[:2])}
"""


def compile_typst_report(report: VerificationReport, out_dir: Path) -> Path | None:
    """Write `report.typ` and compile `report.pdf` via `typst` CLI."""
    out_dir.mkdir(parents=True, exist_ok=True)
    typ_path = out_dir / "report.typ"
    pdf_path = out_dir / "report.pdf"
    typ_path.write_text(render_typst_source(report), encoding="utf-8")

    typst_bin = shutil.which("typst")
    if typst_bin is None:
        return None

    proc = subprocess.run(
        [typst_bin, "compile", typ_path.name, pdf_path.name],
        cwd=str(out_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Typst compilation failed (exit {proc.returncode}):\n{proc.stderr}")
    return pdf_path
