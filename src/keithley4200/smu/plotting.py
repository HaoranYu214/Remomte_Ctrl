# Copyright (c) 2026 ssme / Haoran Yu.
"""Repository-level plot helpers for saved SMU sweep data."""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd


def format_log_tick(value, _position=None):
    """Format a positive power of ten as its physical value."""
    if not math.isfinite(value) or value <= 0:
        return ""
    exponent = round(math.log10(value))
    if not math.isclose(value, 10.0**exponent, rel_tol=1e-9):
        return ""
    return f"1e{exponent}"



def _sweep_segment_ranges(commanded, turning_points):
    """Locate segment boundaries in acquisition order, including shared turns."""
    values = [float(value) for value in commanded]
    turns = [float(value) for value in turning_points]
    if not values or len(turns) < 2:
        raise ValueError("Sweep numbering requires a voltage path and two turning points.")
    matches = lambda a, b: math.isclose(a, b, rel_tol=1e-11, abs_tol=1e-12)
    if not matches(values[0], turns[0]):
        raise ValueError("The commanded path must start at the first turning point.")
    start = 0
    segments = []
    for number, (left, right) in enumerate(zip(turns, turns[1:]), 1):
        if left == right:
            continue
        end = next((i for i in range(start + 1, len(values))
                    if matches(values[i], right)), None)
        if end is None:
            raise ValueError("Turning points do not match the commanded voltage path.")
        segments.append((number, start, end))
        start = end
    if start != len(values) - 1:
        raise ValueError("The commanded path extends beyond the last turning point.")
    return segments



def _segment_colors(segments):
    """Use the same segment colors for both scales, labels and arrows."""
    import matplotlib
    count = len(segments)
    palette = matplotlib.colormaps["tab20"]
    order = list(range(0, 20, 2)) + list(range(1, 20, 2))
    return {number: (palette(order[index]) if count <= 20
                     else matplotlib.colormaps["turbo"](index / max(count - 1, 1)))
            for index, (number, _, _) in enumerate(segments)}


def _plot_sweep_segments(axis, frame, y_column, segments, colors):
    """Draw each branch separately, sharing its turning point with the next."""
    if not segments:
        axis.plot(frame["voltage"], frame[y_column], marker="o",
                  markersize=2.5, linewidth=1)
        return
    for number, start, end in segments:
        segment = frame[(frame["_point"] >= start) & (frame["_point"] <= end)]
        axis.plot(segment["voltage"], segment[y_column], color=colors[number],
                  marker="o", markersize=2.5, linewidth=1, label=str(number))


def _annotate_sweep_order(axis, frame, y_column, segments, colors):
    """Spread labels along each voltage side without moving measured data."""
    import numpy as np
    from matplotlib.transforms import Bbox

    groups = {-1: [], 0: [], 1: []}
    for number, start, end in segments:
        segment = frame[(frame["_point"] >= start) & (frame["_point"] <= end)]
        if segment.empty:
            continue
        low, high = segment["voltage"].min(), segment["voltage"].max()
        # Small readback errors near zero must not change a branch's side.
        midpoint = (low + high) / 2
        side = 1 if midpoint > 0 else -1 if midpoint < 0 else 0
        groups[side].append((number, segment))

    axis.figure.canvas.draw()
    pixels_per_point = axis.figure.dpi / 72
    occupied = []
    placements = []
    for group in groups.values():
        for rank, (number, segment) in enumerate(group):
            # Space anchors by voltage, not acquisition direction: returning
            # branches otherwise land at the same X as outgoing branches.
            fraction = 0.22 + 0.60 * rank / max(len(group) - 1, 1)
            low, high = segment["voltage"].min(), segment["voltage"].max()
            target = low + fraction * (high - low)
            index = int((segment["voltage"] - target).abs().to_numpy().argmin())
            point = segment.iloc[index]
            xy = (point["voltage"], point[y_column])
            anchor = axis.transData.transform(xy)
            direction = 1 if rank % 2 == 0 else -1
            # Try nearby offsets first; extend only when labels would overlap.
            offsets = [(dx, direction * dy)
                       for dy in (18, 34, 50, 66, 82)
                       for dx in (0, 20, -20, 40, -40)]
            offsets += [(dx, -direction * dy)
                        for dy in (18, 34, 50, 66, 82)
                        for dx in (0, 20, -20, 40, -40)]
            diameter = (18 + 5 * (len(str(number)) - 1)) * pixels_per_point
            candidates = []
            for dx, dy in offsets:
                cx, cy = anchor + [dx * pixels_per_point, dy * pixels_per_point]
                box = Bbox.from_bounds(cx - diameter / 2, cy - diameter / 2,
                                       diameter, diameter)
                overlaps = sum(box.overlaps(previous) for previous in occupied)
                inside = axis.bbox.contains(box.x0, box.y0) and axis.bbox.contains(box.x1, box.y1)
                candidates.append((overlaps + (0 if inside else 1000), dx, dy, box))
                if overlaps == 0 and inside:
                    break
            _, dx, dy, box = min(candidates, key=lambda candidate: candidate[0])
            occupied.append(box)
            placements.append((number, segment, index, xy, (dx, dy)))

    for number, segment, index, xy, offset in sorted(placements, key=lambda item: item[0]):
        color = colors[number]
        axis.annotate(str(number), xy=xy, xytext=offset,
                      textcoords="offset points", fontsize=9, fontweight="bold",
                      ha="center", va="center", color=color,
                      bbox=dict(boxstyle="circle,pad=0.2", fc="white", ec=color, alpha=0.95),
                      arrowprops=dict(arrowstyle="-", color=color, lw=0.8),
                      zorder=5)
        if len(segment) > 1:
            # Center a 26-point direction arrow exactly at the label's anchor.
            # Display coordinates keep its length consistent on log/linear axes.
            radius = max(1, round(len(segment) * 0.025))
            tail = segment.iloc[max(0, index - radius)]
            head = segment.iloc[min(len(segment) - 1, index + radius)]
            screen = axis.transData.transform([
                (tail["voltage"], tail[y_column]),
                (head["voltage"], head[y_column]),
            ])
            delta = screen[1] - screen[0]
            norm = float(np.linalg.norm(delta))
            if not math.isfinite(norm) or norm == 0:
                continue
            center = axis.transData.transform(xy)
            half = delta / norm * (13 * pixels_per_point)
            arrow_tail, arrow_head = axis.transData.inverted().transform(
                [center - half, center + half])
            axis.annotate("", xy=arrow_head, xytext=arrow_tail,
                          arrowprops=dict(arrowstyle="-|>", color=color, lw=1.6,
                                          mutation_scale=13, shrinkA=0, shrinkB=0),
                          zorder=4)


def save_current_density_plots(
    data,
    output_base,
    *,
    voltage_column,
    current_density_column,
    turning_points=None,
    commanded_voltage_column="CommandedVoltage",
):
    """Save J-V plots, optionally numbering programmed segments in scan order."""
    output_base = Path(output_base)
    voltage = pd.to_numeric(data[voltage_column], errors="coerce")
    current_density = pd.to_numeric(
        data[current_density_column], errors="coerce"
    )
    plot_data = pd.DataFrame(
        {"voltage": voltage.to_numpy(), "current_density": current_density.to_numpy(),
         "_point": range(len(data))}
    ).dropna()
    plot_data = plot_data[plot_data["voltage"].map(math.isfinite)
                          & plot_data["current_density"].map(math.isfinite)]
    segments = (_sweep_segment_ranges(data[commanded_voltage_column], turning_points)
                if turning_points is not None else [])
    colors = _segment_colors(segments)
    density_label = current_density_column.replace("_A_per_cm2", "")

    if plot_data.empty:
        raise ValueError(
            f"No finite {voltage_column}/{current_density_column} data available "
            "to plot."
        )

    import matplotlib.pyplot as plt

    jv_path = output_base.with_name(f"{output_base.stem}_jv.png")
    log_path = output_base.with_name(f"{output_base.stem}_log_abs_j.png")

    fig, ax = plt.subplots()
    _plot_sweep_segments(ax, plot_data, "current_density", segments, colors)
    ax.set_xlabel(f"{voltage_column} (V)")
    ax.set_ylabel(f"{density_label} (A/cm²)")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    _annotate_sweep_order(ax, plot_data, "current_density", segments, colors)
    fig.savefig(jv_path, dpi=300)
    plt.close(fig)

    log_data = plot_data[plot_data["current_density"] != 0].copy()
    if log_data.empty:
        raise ValueError(
            f"All {current_density_column} values are zero; cannot plot "
            "log(abs(J))."
        )
    log_data["abs_current_density"] = log_data["current_density"].abs()

    fig, ax = plt.subplots()
    _plot_sweep_segments(ax, log_data, "abs_current_density", segments, colors)
    from matplotlib.ticker import FuncFormatter, LogLocator

    ax.set_yscale("log")
    ax.yaxis.set_major_locator(LogLocator(base=10.0))
    ax.yaxis.set_major_formatter(FuncFormatter(format_log_tick))
    ax.set_xlabel(f"{voltage_column} (V)")
    ax.set_ylabel(f"abs({density_label}) (A/cm²)")
    ax.grid(True, which="both", alpha=0.3)
    fig.tight_layout()
    _annotate_sweep_order(ax, log_data, "abs_current_density", segments, colors)
    fig.savefig(log_path, dpi=300)
    plt.close(fig)

    return jv_path, log_path


# Save linear Id, log(abs(Id)) and Ig plots for completed curves, preserving acquisition order.
def save_fet_plot(data, path, *, sweep_terminal, show=False):
    import matplotlib.pyplot as plt
    x = "VGS" if sweep_terminal == "gate" else "VDS"
    bias = "CommandedVDS_V" if sweep_terminal == "gate" else "CommandedVGS_V"
    bias_label = "VDS" if sweep_terminal == "gate" else "VGS"
    fig, axes = plt.subplots(1, 3, figsize=(14, 4.5))
    for _, curve in data.groupby("CurveIndex", sort=False):
        label = f"{bias_label}={curve[bias].iloc[0]:g} V"
        axes[0].plot(curve[x], curve["ID"], label=label)
        axes[1].plot(curve[x], curve["ID"].abs().where(curve["ID"] != 0), label=label)
        axes[2].plot(curve[x], curve["IG"], label=label)
    if (data["ID"].abs() > 0).any():
        axes[1].set_yscale("log")
    else:
        axes[1].text(0.5, 0.5, "All ID values are zero", transform=axes[1].transAxes, ha="center")
    for ax, label in zip(axes, ("ID (A)", "abs(ID) (A)", "IG (A)")):
        ax.set(xlabel=x + " (V)", ylabel=label)
        ax.grid(True, which="both", alpha=0.3)
        ax.legend()
    fig.tight_layout()
    try:
        fig.savefig(path, dpi=200)
        if show:
            plt.show()
    finally:
        plt.close(fig)
    return Path(path)
