# plc-verify-studio (`plcver`)

[![CI](https://github.com/ArcPredator/plc-verify-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/ArcPredator/plc-verify-studio/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![IEC 61131-3 ST](https://img.shields.io/badge/IEC%2061131--3-Structured%20Text-orange)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**IEC 61131-3 Structured Text (ST) Static Safety Linter, Deterministic Scan-Cycle Simulator & PLCopen TC6 XML Verification Gate**

Generating raw PLC snippets from an LLM is trivial — **catching contactor short-circuits, missing dead-time interlocks, timer off-by-one bugs, and broken E-Stop logic before code reaches a controller** is what industrial teams actually need. `plc-verify-studio` takes declarative YAML/JSON machine specifications, renders parametric IEC 61131-3 ST reference POUs or verifies arbitrary external `.st` files through a case-insensitive recursive-descent AST & static safety linter (with optional external **RuSTy `plc --check`** hook), runs deterministic discrete scan-cycle simulations (`TON`/`TOF`/`TP`/`R_TRIG`/`F_TRIG`), checks both per-cycle boolean invariants and inter-cycle transition dead-time invariants, exports **PLCopen TC6 0201 XML** (preserving `<coordinateInfo>`, `<instances>`, and all `<initialValue>` tags such as `In_EStop_NC := TRUE`), and compiles a 2-page **Typst Verification PDF** with TwinCAT-style logic-analyzer timing traces.

> **Engineering Scope & Honesty:** `plc-verify-studio` performs **simulation-based scan-cycle verification and static AST safety linting** on a loop-free IEC 61131-3 ST subset (`PROGRAM`/`FUNCTION_BLOCK`, `IF`/`ELSIF`/`ELSE`, `CASE ... OF ... ELSE`, `TON`/`TOF`/`TP`/`R_TRIG`/`F_TRIG`, scalar `BOOL`/`INT`/`DINT`/`REAL`/`LREAL`/`TIME`; `FOR`/`WHILE` loops are intentionally rejected). Its audit trail is inspired by IEC 61508 / EU 2023/1230 engineering traceability patterns and is **not** a formal SMT model checker or certified SIL qualification tool.

## Before / After Safety Verification Demo (Unsafe Draft Caught → Interlocked Reference Verified)

<table>
  <tr>
    <td align="center"><b>Pass 1 (REJECTED): Catches 400 V Star/Delta Short-Circuit, 0 ms Dead-Time & Missing E-Stop</b><br/><img src="docs/images/star_delta_fail_p2.png" width="420" alt="Star-Delta Unsafe Draft Caught"/></td>
    <td align="center"><b>Pass 2 (VERIFIED): 50 ms Inter-Cycle Dead-Time Interlock & 1-Cycle E-Stop Cutoff</b><br/><img src="docs/images/star_delta_pass_p2.png" width="420" alt="Star-Delta Repaired Verified"/></td>
  </tr>
</table>

<details>
<summary>Full Two-Pass Verification Audit Trail (Page 1 — strictly measured post-simulation metrics)</summary>
<p align="center">
  <img src="docs/images/star_delta_pass_p1.png" width="520" alt="Star-Delta Audit Report Page 1"/>
</p>
</details>

---

## Architecture

```mermaid
flowchart LR
    SPEC["Machine Spec\n(YAML / JSON +\nParameters & Invariants)"] --> GEN["External .st Draft\nor Parametric ST Generator"]
    GEN --> COMP["Case-Insensitive AST Compiler\n& Static Safety Linter\n(+ optional RuSTy plc --check)"]
    COMP --> SIM["Deterministic PLC\nScan-Cycle Runtime\n(TON / TOF / TP / R_TRIG / F_TRIG)"]
    SIM --> INV["Per-Cycle & Inter-Cycle\nDead-Time Invariant Checker\n(INV-01 .. INV-05)"]
    INV -- "FAIL (Exit 2 in CI\n+ Diagnostics JSON)" --> FIX["Engineer / External Agent\nRevises ST Draft"]
    INV -- "0 Violations (PASS)" --> XML["PLCopen TC6 0201 XML\n(incl. initialValues & coordinateInfo)"]
    INV --> PLOT["240-DPI Logic-Analyzer\nTiming Traces"]
    INV --> PDF["2-Page Typst\nSafety Audit PDF"]
```

## Built-In Industrial Reference Machines

| Spec ID | Program POU | Parametric YAML Controls & Key Invariants Checked Every Scan Cycle |
| :--- | :--- | :--- |
| `motor_star_delta` | `PRG_StarDeltaStarter` | `star_duration_ms`, `deadtime_ms` · `NOT (Out_Star AND Out_Delta)`, **inter-cycle `DEADTIME(Out_Star -> Out_Delta) >= 50 ms` (`INV-05`)**, NC E-Stop & NC Overload 1-cycle cutoff, `Out_Delta -> Out_Main` |
| `conveyor_sorter` | `PRG_ConveyorSorter` | `debounce_ms`, `eject_pulse_ms`, `jam_watchdog_ms` · `TON` noise-glitch rejection, `TP` ejector pulse, `TON` jam watchdog, E-Stop & `FAULT` state safe-off |
| `batch_reactor` | `PRG_BatchReactor` | `target_temp_C`, `overtemp_cutoff_C`, `reset_temp_C` · Mutual valve exclusion `NOT (Out_ValveIn AND Out_ValveOut)`, `In_Temp_C >= 95.0 -> NOT Out_Heater`, NC E-Stop cutoff |

---

## Quickstart

```bash
# 1. Install editable (Python 3.11+)
python -m venv .venv
.venv/bin/pip install -e ".[dev]"        # Windows: .venv\Scripts\pip install -e ".[dev]"

# 2. List specs and export editable parametric YAML specifications
plcver specs
plcver init-specs

# 3. Render parametric ST from a built-in spec or custom edited YAML + PLCopen XML + Typst PDF
plcver generate motor_star_delta --strict
plcver generate specs/motor_star_delta.yaml --strict
plcver generate conveyor_sorter --strict
plcver generate batch_reactor --strict

# 4. Two-Pass Before/After Safety Verification Demo (works for all 3 built-in specs)
plcver repair-demo --spec motor_star_delta
plcver repair-demo --spec conveyor_sorter
plcver repair-demo --spec batch_reactor

# 5. Verify any external .st file against a YAML spec in CI/CD (--strict returns exit code 2 on FAIL)
plcver verify --spec specs/motor_star_delta.yaml --st my_draft.st --strict
```

## Development & Verification

```bash
ruff check src tests
pytest -v
```
