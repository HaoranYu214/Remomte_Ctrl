"""Pulse-index tables and commanded-voltage overlays for FTJ identical tests."""
from pathlib import Path

import numpy as np
import pandas as pd
from .ftj_density import validate_area, with_current_density


def pulse_plan(parameters):
    repeats = parameters.get("sequence_cycle_count", parameters.get("plan_repeat_count", 1))
    levels = ([parameters["write_positive_v"]] * int(parameters["positive_repeat_count"])
              + [parameters["write_negative_v"]] * int(parameters["negative_repeat_count"])) * int(repeats)
    return pd.DataFrame({"PulseNumber": range(1, len(levels) + 1),
                         "WriteVoltage_V": levels, "ReadVoltage_V": parameters["read_v"]})


def pulse_results(parameters, frames, channels):
    """V1: exactly one spot reading per channel per write, never silently truncate."""
    table = pulse_plan(parameters)
    for channel, frame in zip(channels, frames):
        if frame is None or len(frame) != len(table):
            raise ValueError(f"CH{channel}: expected {len(table)} read points, got {0 if frame is None else len(frame)}")
        table[f"Current {channel}"] = frame[f"Current {channel}"].to_numpy()
    return with_current_density(table, parameters)


def split_pulse_results(parameters, combined, channels):
    """V2: use execution indices, retaining gaps in incomplete acquisitions."""
    table = pulse_plan(parameters)
    if combined.empty:
        return table.iloc[:0]
    reads = combined.loc[combined["test_name"] == "read"].copy()
    if reads["test_index"].duplicated().any():
        raise ValueError("Expected one spot reading per read step; duplicate test_index")
    reads["PulseNumber"] = reads["test_index"].astype(int) // 2
    if not reads["PulseNumber"].isin(table["PulseNumber"]).all():
        raise ValueError("Read step is outside the configured pulse plan")
    columns = [f"Current {ch}" for ch in channels if f"Current {ch}" in reads]
    return with_current_density(table.merge(reads[["PulseNumber", *columns]], on="PulseNumber", how="inner", validate="one_to_one"), parameters)


def save_current_pulses(table, path, parameters, *, channel=2, show=False):
    """Plot signed read current and a schematic write/read pair per pulse index."""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    area = validate_area(parameters)
    table = with_current_density(table, parameters)
    column = f"CurrentDensity {channel} (A/cm^2)"
    if table.empty or column not in table or not np.isfinite(table[column]).any():
        return None
    fig, current = plt.subplots(figsize=(12, 5))
    voltage = current.twinx()
    x, y = [], []
    base = float(parameters["base_v"])
    for row in table.itertuples(index=False):
        n, write, read = row.PulseNumber, row.WriteVoltage_V, row.ReadVoltage_V
        # Read plateau is centered on integer n; preceding write belongs to n.
        x.extend([n-.8, n-.72, n-.64, n-.42, n-.34, n-.2, n-.12, n+.12, n+.2, np.nan])
        y.extend([base, base, write, write, base, base, read, read, base, np.nan])
    voltage.plot(x, y, color="#d18b36", alpha=.6, lw=1, label="Programmed write/read voltage")
    current.set_zorder(voltage.get_zorder() + 1)
    current.patch.set_visible(False)
    current.plot(table["PulseNumber"], table[column], "o-", color="#2364aa", ms=4,
                 lw=1.3, label=f"Read current density CH{channel}")
    current.set(xlabel="Program pulse number", ylabel="Read current density (A/cm²)",
                title="FTJ identical pulses: read current density and programmed voltage")
    voltage.set_ylabel("Programmed voltage (V)")
    current.xaxis.set_major_locator(MaxNLocator(integer=True))
    current.grid(alpha=.2)
    handles, labels = current.get_legend_handles_labels()
    vh, vl = voltage.get_legend_handles_labels()
    fig.legend(handles + vh, labels + vl, loc="upper center", bbox_to_anchor=(.5, .93), ncol=2)
    fig.text(.5, .025, "Schematic pulse widths; x is pulse count, not elapsed time. "
             f"Area = {area:.6g} cm²; read = {parameters['read_v']:g} V; write dwell (+/-) = "
             f"{parameters['write_positive_dwell']:g}/{parameters['write_negative_dwell']:g} s", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .06, 1, .88))
    path = Path(path)
    fig.savefig(path, dpi=180)
    if show:
        plt.show()
    plt.close(fig)
    return path
