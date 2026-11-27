# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.
"""HalfPUND: 2 same-direction triangular pulse(s), with zero-referenced integration."""

from pathlib import Path
import sys

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

REPO_ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / "pyproject.toml").is_file()
)
SRC_ROOT = REPO_ROOT / "src"
for path in (SRC_ROOT, REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.pmu.preview import preview_sequence_configs
from keithley4200.output import measurement_name, reserve_output_stem, time_tag, saved_at
from keithley4200.output import set_workbook_author
from keithley4200.pmu.current_range import acquire_two_channels_with_auto_range
from keithley4200.pmu.pmu_tests import validate_segment_arb_configs
from keithley4200.analysis.fecap import analyze_triangle_edges
from keithley4200.pmu.session import PMUSession
from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from keithley4200.parameter_defaults import remember_current_ranges
from keithley4200.pmu.recorded_acquisition import acquire_recorded_waveform


INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
# Signed Vp is relative to offset. No preset pulse is added.
params = dict(
    rise_time=2.5e-4,  # Ramp time from offset to the peak, s
    delay_time=1e-3,  # Wait at offset between pulses, s
    offset_ramp_time=1e-4,  # Ramp time from 0 V to offset, s
    Vp=4.0,  # Peak voltage relative to offset, V
    offset=0.0,  # DC offset added to the whole waveform, V
    area_cm2=(20e-4)**2,  # Electrode area, cm², for current/polarization density
    Irange1=1e-5,  # CH1 current measurement range, A (not compliance)
    Irange2=1e-5,  # CH2 current measurement range, A (not compliance)
)
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}
SAVE_DIR = Path(__file__).resolve().parents[3] / "data" / "HalfPUND"
PREVIEW_ONLY = True


def make_sequence_configs(*, channels=None, parameters=None):
    """Local pulse design: offset ramp, baseline wait, triangle(s), baseline wait.

    Only triangle edges are sampled. Zero delay omits wait segments. Segment
    limits and measurement modes are documented/validated in pmu_tests.py.
    """
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    if len(channels) != 2 or channels[0] == channels[1]:
        raise ValueError("Select two distinct PMU channels.")
    for key in ("rise_time", "offset_ramp_time", "area_cm2"):
        if not np.isfinite(parameters[key]) or parameters[key] <= 0:
            raise ValueError(f"{key} must be finite and positive.")
    if not np.isfinite(parameters["delay_time"]) or parameters["delay_time"] < 0:
        raise ValueError("delay_time must be finite and nonnegative.")
    offset, peak = parameters["offset"], parameters["offset"] + parameters["Vp"]
    if not np.isfinite([offset, peak]).all():
        raise ValueError("offset and Vp must be finite.")
    start, stop = [0.0], [offset]
    times, modes = [parameters["offset_ramp_time"]], [0]
    if parameters["delay_time"]:
        start.append(offset)
        stop.append(offset)
        times.append(parameters["delay_time"])
        modes.append(0)
    for _ in range(2):
        start.extend([offset, peak])
        stop.extend([peak, offset])
        times.extend([parameters["rise_time"]] * 2)
        modes.extend([2, 2])
        if parameters["delay_time"]:
            start.append(offset)
            stop.append(offset)
            times.append(parameters["delay_time"])
            modes.append(0)
    configs = {channels[0]: [(1, start, stop, times, modes)],
               channels[1]: [(1, [0.0]*len(times), [0.0]*len(times), times, modes)]}
    validate_segment_arb_configs(configs)
    return configs


def build_fname_base(*, parameters=None, save_dir=None):
    """Reserve one short output stem shared by the workbook and its plots."""
    parameters = params if parameters is None else parameters
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)

    name = measurement_name(
        "HalfPUND", parameters["Vp"], "tr" + time_tag(parameters["rise_time"]),
        "td" + time_tag(parameters["delay_time"]),
    )
    return reserve_output_stem(save_dir, name)

def preview_waveform(output_path=None, *, show=True, title_prefix=None, channels=None, parameters=None):
    """Preview the local triangular waveform without connecting to the PMU."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    return preview_sequence_configs(
        make_sequence_configs(channels=channels, parameters=parameters)[ch1],
        output_path,
        title_prefix=(
            "HalfPUND CH1" if title_prefix is None else title_prefix
        ),
        show=show,
    )

def build_params_table(*, channels=None, inst=None, parameters=None, segarb_options=None):
    """Return the run parameters as a two-column table."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    inst = INST if inst is None else inst
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    rows = [{"name": name, "value": repr(value)} for name, value in parameters.items()]
    rows.extend(
        {"name": name, "value": repr(value)}
        for name, value in segarb_options.items()
    )
    rows.extend([
        {"name": "inst", "value": inst},
        {"name": "channels", "value": repr((ch1, ch2))},
    ])
    rows.extend([
        {"name": "integration_reference", "value": "zero-referenced delta polarization"},
        {"name": "preset", "value": False},
        {"name": "saved_at", "value": saved_at()},
    ])
    return pd.DataFrame(rows)

def save_workbook(
    output_path,
    df_ch1,
    df_ch2,
    data,
    *,
    channels=None,
    inst=None,
    parameters=None,
    segarb_options=None,
):
    """Save raw data, analysis data, and parameters into one Excel workbook."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    inst = INST if inst is None else inst
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        df_ch1.to_excel(writer, sheet_name="Channel_1", index=False)
        df_ch2.to_excel(writer, sheet_name="Channel_2", index=False)
        data["df_total"].to_excel(writer, sheet_name="Total", index=False)
        data["analysis"].to_excel(writer, sheet_name="Analysis", index=False)
        build_params_table(channels=channels, inst=inst, parameters=parameters, segarb_options=segarb_options).to_excel(writer, sheet_name="Parameters", index=False)
    return Path(output_path)

def acquire_with_auto_range(query, *, channels=None, parameters=None, segarb_options=None):
    """Acquire HalfPUND with auto-ranging; accepted ranges are written back to params in this file."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)
    frames, final_ranges = acquire_two_channels_with_auto_range(
        query, make_sequence_configs(channels=channels, parameters=parameters),
        channels=channels, ranges=parameters, segarb_options=segarb_options, test_name="HalfPUND",
    )
    remember_current_ranges(params, final_ranges, __file__)
    parameters.update(final_ranges)
    return frames

def analyze_triangle(df_ch1, df_ch2, *, channels=None, parameters=None, edge_slices=None):
    """Run the shared triangular-pulse analysis (keithley4200.analysis.fecap) with this file's waveform and parameters."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    config = make_sequence_configs(channels=channels, parameters=parameters)[channels[0]][0]
    return analyze_triangle_edges(
        df_ch1, df_ch2, config, channels=channels, area_cm2=parameters["area_cm2"],
        subtract_second_pulse=True, edge_slices=edge_slices, label="HalfPUND",
    )


def run_test(
    params_override=None,
    *,
    channels=None,
    inst=None,
    preview_only=None,
    save_dir=None,
    segarb_options=None,
    auto_range=True,
    persist_ranges=True,
    record_attempts=False,
):
    """Run the triangular measurement and save raw/analysis files."""
    parameters = merge_parameters(params, params_override)
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    inst = INST if inst is None else inst
    preview_only = PREVIEW_ONLY if preview_only is None else preview_only
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    make_sequence_configs(channels=channels, parameters=parameters)
    if preview_only:
        return {"preview": preview_waveform(channels=channels, parameters=parameters), "output_path": None, "params": dict(parameters), "accepted_current_ranges": {}}

    with PMUSession(inst, channels=(ch1, ch2)) as session:
        Q = session.query
        print("Running HalfPUND...")
        fname_base = build_fname_base(parameters=parameters, save_dir=save_dir)
        if record_attempts or not auto_range or not persist_ranges:
            frames, ranges, records, assessments = acquire_recorded_waveform(
                Q, make_sequence_configs(channels=channels, parameters=parameters),
                parameters, channels, segarb_options, fname_base,
                auto_range=auto_range, pulses_per_execution=2)
            df_ch1, df_ch2 = frames
            parameters.update(ranges)
            parameters.update(execution_count=len(records), range_assessments=assessments)
            if auto_range and persist_ranges:
                remember_current_ranges(params, ranges, __file__)
        else:
            df_ch1, df_ch2 = acquire_with_auto_range(Q, channels=channels, parameters=parameters, segarb_options=segarb_options)

        data = analyze_triangle(df_ch1, df_ch2, channels=channels, parameters=parameters)
        workbook_path = save_workbook(f"{fname_base}.xlsx", df_ch1, df_ch2, data, channels=channels, inst=inst, parameters=parameters, segarb_options=segarb_options)

        fig_i2, ax_i2 = plt.subplots(figsize=(7, 5))
        for seg in ["First-Second"]:
            sub = data["analysis"][data["analysis"]["Segment"] == seg]
            ax_i2.plot(sub["Voltage"], sub["Polarization"], ".", label=seg, markersize=4)
        ax_i2.set_xlabel("Voltage (V)")
        ax_i2.set_ylabel("Delta polarization (uC/cm^2)")
        ax_i2.set_title("HalfPUND: delta polarization from I2")
        ax_i2.legend()
        ax_i2.grid(alpha=0.3)
        fig_i2.tight_layout()
        fig_i2.savefig(f"{fname_base}_loop_i2diff.png", dpi=300)
        plt.close(fig_i2)


        fig_iv, ax_iv = plt.subplots(figsize=(7, 5))
        for seg in ["First-Second"]:
            sub = data["analysis"][data["analysis"]["Segment"] == seg]
            ax_iv.plot(sub["Voltage"], sub["DiffCurrent"], ".", label=f"{seg} I2", markersize=4)
            ax_iv.plot(sub["Voltage"], sub["DiffCurrentI1"], ".", label=f"{seg} I1", markersize=3, alpha=0.7)
        ax_iv.set_xlabel("Voltage (V)")
        ax_iv.set_ylabel("Differential Current (A)")
        ax_iv.set_title("HalfPUND: current vs voltage")
        ax_iv.legend()
        ax_iv.grid(alpha=0.3)
        fig_iv.tight_layout()
        fig_iv.savefig(f"{fname_base}_diff_iv.png", dpi=300)
        plt.close(fig_iv)
        print("HalfPUND complete.")
    result = {"output_path": workbook_path}
    result.update(params=dict(parameters), accepted_current_ranges={key: parameters[key] for key in ("Irange1", "Irange2")})
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options}
    return result


if __name__ == "__main__":
    run_test()
