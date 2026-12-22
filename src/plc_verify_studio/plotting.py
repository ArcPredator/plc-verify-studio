"""240-DPI PLC Logic-Analyzer / Timing Trace plots (TwinCAT Scope / TIA Trace style)."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from plc_verify_studio.core.types import PlcSpecification, ReportArtifact
from plc_verify_studio.runtime.plc_sim import ScenarioTrace

NAVY = "#1B365D"
BLUE = "#2563EB"
GREEN = "#059669"
RED = "#DC2626"
AMBER = "#D97706"
SLATE = "#475569"


def _apply_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8.2,
            "axes.edgecolor": "#CBD5E1",
            "axes.grid": True,
            "grid.alpha": 0.35,
            "grid.linestyle": "--",
            "figure.facecolor": "white",
            "axes.facecolor": "white",
        }
    )


def _group_violation_intervals(times_ms: list[int], dt_ms: int) -> list[tuple[int, int]]:
    """Group consecutive violated cycle timestamps into distinct `[start, end + dt]` bands."""
    if not times_ms:
        return []
    ordered = sorted(set(times_ms))
    bands: list[tuple[int, int]] = []
    start = ordered[0]
    prev = ordered[0]
    for t in ordered[1:]:
        if t - prev <= dt_ms:
            prev = t
        else:
            bands.append((start, prev + dt_ms))
            start = t
            prev = t
    bands.append((start, prev + dt_ms))
    return bands


def plot_logic_analyzer_trace(
    trace: ScenarioTrace,
    spec: PlcSpecification,
    out_path: Path,
) -> ReportArtifact:
    """Render stacked digital/state PLC timing waveforms with clear safety-violation highlighting."""
    _apply_style()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Case-insensitive lookup for spec.plot_signals with safe non-empty fallback
    sig_lookup = {k.upper(): k for k in trace.signals}
    requested = spec.plot_signals or list(trace.signals)
    sigs = [sig_lookup[s.upper()] for s in requested if s.upper() in sig_lookup]
    if not sigs:
        sigs = list(trace.signals)
    if not sigs:
        raise ValueError(f"Scenario trace '{trace.scenario_id}' has no signals to plot.")

    n_sig = len(sigs)
    t_ms = np.asarray(trace.time_ms, dtype=float)
    violation_bands = _group_violation_intervals(trace.violation_times_ms, spec.scan_time_ms)

    fig_h = max(3.15, 0.48 * n_sig + 0.72)
    fig, axes = plt.subplots(n_sig, 1, figsize=(7.6, fig_h), sharex=True, squeeze=False)

    for idx, sig in enumerate(sigs):
        ax = axes[idx, 0]
        vals = trace.signals[sig]
        arr = np.asarray([float(v) for v in vals], dtype=float)

        # Highlight ONLY actual violated cycle intervals in red (never paint healthy gaps between bursts!)
        for v_start, v_end in violation_bands:
            ax.axvspan(v_start, v_end, color="#FEE2E2", alpha=0.85, zorder=1)

        if sig.upper() == "STATE":
            ax.step(t_ms, arr, where="post", color=NAVY, linewidth=1.5, zorder=3)
            y_max_val = max(max(arr, default=30.0), 30.0)
            # Annotate state transitions cleanly without horizontal collisions or dropping below y=0
            prev = None
            last_label_x = -1e9
            t_span = max(float(t_ms[-1] - t_ms[0]), 1.0)
            for k, st_val in enumerate(vals):
                iv = int(st_val)
                if iv != prev:
                    lbl = spec.state_names.get(iv, str(iv))
                    if lbl == "DEADTIME":
                        lbl = "DT"
                    x_pos = float(t_ms[k]) + spec.scan_time_ms * 0.4
                    # Skip crowded t=0 IDLE label if another state begins almost immediately
                    if k == 0 and len(vals) > 5 and int(vals[min(4, len(vals) - 1)]) != iv:
                        prev = iv
                        continue
                    y_off = y_max_val * 0.12
                    va_align = "bottom"
                    if (x_pos - last_label_x) < t_span * 0.105:
                        # Place crowded label safely inside upper band or clamped above y = 0
                        if iv >= y_max_val * 0.55:
                            y_pos = max(iv - y_max_val * 0.14, y_max_val * 0.08)
                            va_align = "top"
                        else:
                            y_pos = iv + y_max_val * 0.24
                            va_align = "bottom"
                    else:
                        y_pos = max(iv + y_off, y_max_val * 0.06)
                    ax.text(
                        x_pos,
                        y_pos,
                        lbl,
                        fontsize=6.4,
                        fontweight="bold",
                        color=RED if iv == 90 else NAVY,
                        va=va_align,
                    )
                    last_label_x = x_pos
                    prev = iv
            ax.set_ylim(-y_max_val * 0.12, y_max_val * 1.44)
            ax.set_ylabel("FSM State", fontsize=7.4, rotation=0, ha="right", va="center", labelpad=8)
        else:
            is_bool = all(isinstance(v, bool) or v in (0, 1) for v in vals)
            color = RED if ("Fault" in sig or "Alarm" in sig) else GREEN if sig.startswith("In_") else BLUE
            ax.step(t_ms, arr, where="post", color=color, linewidth=1.45, zorder=3)
            if is_bool:
                ax.fill_between(t_ms, 0.0, arr, step="post", color=color, alpha=0.18, zorder=2)
                ax.set_ylim(-0.15, 1.25)
                ax.set_yticks([0, 1])
                ax.set_yticklabels(["0", "1"], fontsize=6.8)
            short = sig.replace("In_", "").replace("Out_", "").replace("_", " ")
            ax.set_ylabel(short, fontsize=7.4, rotation=0, ha="right", va="center", labelpad=8)

        # Subtle vertical event lines
        for ev_t, _ in trace.event_markers:
            ax.axvline(ev_t, color="#94A3B8", linestyle=":", linewidth=0.75, zorder=2)

    # Top title cleanly above subplots (zero curve overlap)
    viol_tag = f"  [SAFETY VIOLATION: {len(trace.violation_times_ms)} cycles!]" if trace.violation_times_ms else "  [0 Safety Violations]"
    clean_name = trace.scenario_name.replace("->", "→").replace(">=", "≥").replace("<=", "≤")
    fig.suptitle(
        f"{trace.scenario_id}: {clean_name}{viol_tag}",
        fontsize=9.1,
        fontweight="bold",
        color=RED if trace.violation_times_ms else NAVY,
        y=0.992,
    )
    axes[-1, 0].set_xlabel("PLC Scan Time (ms)")
    fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.945), h_pad=0.25)
    fig.savefig(out_path, dpi=240, bbox_inches="tight")
    plt.close(fig)

    return ReportArtifact(
        kind="plot",
        title=f"PLC Logic-Analyzer Timing Trace — {trace.scenario_id} ({trace.scenario_name})",
        path=out_path,
    )
