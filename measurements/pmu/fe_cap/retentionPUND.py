# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: retentionPUND; edit INST, CH1/CH2, params, SEGARB_OPTIONS and SAVE_DIR.
# Flow: run_test -> select single/split execution by delay -> read/checkpoint each execution -> analyze.
# preset_delay controls preparation-to-read time; delay_time controls internal spacing.
# PREVIEW_ONLY=True previews only; AUTO_RANGE_PRESET searches ranges before the formal run.
# params_override replaces matching defaults; _retention.py executes waits while this file defines waveforms.

"""Retention PUND with independent preset and internal delays."""

from pathlib import Path
import sys
import math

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

from keithley4200.output import measurement_name, reserve_output_stem, time_tag, saved_at
from keithley4200.output import set_workbook_author
from keithley4200.pmu.session import PMUSession
from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from measurements.pmu.fe_cap._retention import execute_plan, validate_plan, save_raw, preview_plan
from measurements.pmu.fe_cap._retention import SPLIT_DELAY_THRESHOLD_S, find_preset_ranges, check_formal_ranges
from keithley4200.parameter_defaults import remember_current_ranges
from keithley4200.analysis.fecap import (
    PUND_PAIRS, allocate_segment_slices, measured_segment_layout, pund_channel_data,
    pund_diff_from_slices,
)


INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
params = dict(
    rise_time=2.5e-4,  # Ramp time from offset to the peak, s
    preset_delay=10.0,  # Preset end to first P; >=0.5 s uses output-off host wait.
    delay_time=1e-3,  # Independent P/U/N/D spacing; zero omits the hold segment.
    offset_ramp_time=1e-4,  # Ramp time from 0 V to offset, s
    Vp=7,  # Peak voltage relative to offset, V
    offset=0,  # DC offset added to the whole waveform, V
    # area_cm2=1.2567e-5,
    area_cm2=(10*1e-4)**2*3.14,
    # area_cm2=(20*1e-4)**2,
    Irange1=1e-05,
    Irange2=1e-05,  # CH2 current measurement range, A (not compliance)
)
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e3,
    "ENABLE_LLEC": False,
}

SAVE_DIR = Path("data/fe_cap/retentionPUND")

PREVIEW_ONLY = False
AUTO_RANGE_PRESET = True  # Search on isolated presets before restarting the formal protocol.

PULSE_SEGMENTS = {
    "Preset": (2, 3),
    "P": (5, 6),
    "U": (8, 9),
    "N": (11, 12),
    "D": (14, 15),
}


# Reserve one shared file stem for data and plots, registering a run number to avoid overwrites.
def build_fname_base(*, parameters=None, save_dir=None):
    """Reserve one short output stem shared by the workbook and its plots."""
    parameters = params if parameters is None else parameters
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)

    name = measurement_name(
        "retentionPUND", parameters["Vp"], "tr" + time_tag(parameters["rise_time"]),
        "tp" + time_tag(preset_delay(parameters)), "td" + time_tag(parameters["delay_time"]),
    )
    return reserve_output_stem(save_dir, name)


# Build both PUND channel segment waveforms and acquisition windows; no commands are sent.
def make_pund_seq_configs(*, channels=None, parameters=None):
    """Build five triangular PUND pulses separated by unmeasured delays."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    rise_time = parameters["rise_time"]
    delay_time = parameters["delay_time"]
    offset_ramp_time = parameters["offset_ramp_time"]
    vp = parameters["Vp"]
    offset = parameters["offset"]

    start_voltages = [
        0,
        offset,
        offset,
        -vp + offset,
        offset,
        offset,
        vp + offset,
        offset,
        offset,
        vp + offset,
        offset,
        offset,
        -vp + offset,
        offset,
        offset,
        -vp + offset,
        offset,
    ]
    stop_voltages = [
        offset,
        offset,
        -vp + offset,
        offset,
        offset,
        vp + offset,
        offset,
        offset,
        vp + offset,
        offset,
        offset,
        -vp + offset,
        offset,
        offset,
        -vp + offset,
        offset,
        offset,
    ]
    time_values = [
        offset_ramp_time,
        delay_time,
        rise_time,
        rise_time,
        delay_time,
        rise_time,
        rise_time,
        delay_time,
        rise_time,
        rise_time,
        delay_time,
        rise_time,
        rise_time,
        delay_time,
        rise_time,
        rise_time,
        delay_time,
    ]
    time_values[4] = preset_delay(parameters)
    # Only the two slopes of each triangle contribute samples to PUND.
    measured_segments = {
        segment for pulse_segments in PULSE_SEGMENTS.values() for segment in pulse_segments
    }
    meas_types = [2 if index in measured_segments else 0 for index in range(len(time_values))]

    ch1_config = (1, start_voltages, stop_voltages, time_values, meas_types)
    ch2_config = (1, [0.0] * len(time_values), [0.0] * len(time_values), time_values, meas_types)
    return {ch1: [ch1_config], ch2: [ch2_config]}


# Use one hardware sequence for short delays, or separate Preset/P/U/N/D executions for long delays.
def make_preset_range_configs(*, channels=None, parameters=None):
    """Probe the first preset triangle only; omit retention waits.

    The two slopes are sampled. A 20 ns unmeasured zero tail meets the
    three-segment minimum; waveform design stays in this measurement file.
    """
    source = make_pund_seq_configs(channels=channels, parameters=parameters)
    return {ch: [(1, list(cfgs[0][1][2:4]) + [0.0],
                     list(cfgs[0][2][2:4]) + [0.0],
                     list(cfgs[0][3][2:4]) + [20e-9], [2, 2, 0])]
            for ch, cfgs in source.items()}


def preset_delay(parameters):
    """None/missing preserves the old equal-delay protocol for explicit callers."""
    value = parameters.get("preset_delay")
    value = float(parameters["delay_time"] if value is None else value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("preset_delay must be finite and nonnegative.")
    return value


def plan_with_preset(configs, preset_end, gap_index, parameters, label):
    """Keep readout continuous when only the preset wait requires a host gap."""
    delay = preset_delay(parameters)
    if delay < SPLIT_DELAY_THRESHOLD_S:
        clean = {ch: [(1, *([v for v, dt in zip(values, seq[0][3]) if dt != 0]
                            for values in seq[0][1:]))] for ch, seq in configs.items()}
        return [dict(label=label, configs=clean, delay_before_s=0.,
                     execution_mode="hardware_sequence", wait_state="forced_zero")]
    before, after = {}, {}
    for ch, seq in configs.items():
        cfg = seq[0]
        before[ch] = [(1, *[[v for v, dt in zip(values[:preset_end], cfg[3][:preset_end]) if dt != 0] + [tail]
                          for values, tail in zip(cfg[1:], (0., 0., 20e-9, 0))])]
        after[ch] = [(1, *[[v for v, dt in zip(values[gap_index+1:], cfg[3][gap_index+1:]) if dt != 0]
                          for values in cfg[1:]])]
    return [dict(label="Preset", configs=before, delay_before_s=0.),
            dict(label=label + "Readout", configs=after, delay_before_s=delay)]


def make_retention_plan(*, channels=None, parameters=None):
    parameters = params if parameters is None else parameters
    configs = make_pund_seq_configs(channels=channels, parameters=parameters)
    if float(parameters["delay_time"]) < SPLIT_DELAY_THRESHOLD_S:
        return plan_with_preset(configs, 4, 4, parameters, "PUND")
    # Explicitly long internal spacing retains the legacy per-pulse split.
    stages = []
    for label, (first, last) in PULSE_SEGMENTS.items():
        stage_configs = {ch: [(1, *[list(values[first:last+1]) + [tail]
                                   for values, tail in zip(seq[0][1:], (0., 0., 20e-9, 0))])]
                         for ch, seq in configs.items()}
        stages.append(dict(label=label, configs=stage_configs,
            delay_before_s=0. if label == "Preset" else
            preset_delay(parameters) if label == "P" else parameters["delay_time"]))
    return stages


# Preview execution boundaries, acquisition windows and output-off waits; optionally compress long waits.
def preview_waveform(
    output_path=None,
    *,
    show=True,
    compress_delay=True,
    title_prefix=None,
    channels=None,
    parameters=None,
):
    """Show execution boundaries, acquisition windows and output-off waits."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    plan = make_retention_plan(channels=channels, parameters=parameters)
    validate_plan(plan, (ch1, ch2), parameters)
    fig = preview_plan(plan, ch1, show=False, compress_delay=compress_delay,
                       title_prefix=title_prefix or "retentionPUND")
    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=150)
        plt.close(fig)
        return output_path
    if show:
        plt.show()
    return fig


# Build a parameter table from this run's settings and instrument options without acquiring data.
def build_params_table(*, channels=None, inst=None, parameters=None, segarb_options=None, auto_range=None):
    """Return the PUND run parameters as a two-column table."""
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
    split = max(float(parameters["delay_time"]), preset_delay(parameters)) >= SPLIT_DELAY_THRESHOLD_S
    rows.extend({"name": k, "value": repr(v)} for k, v in {
        "wait_state": "output_off" if split else "forced_zero",
        "execution_mode": "software_split" if split else "hardware_sequence",
        "split_delay_threshold_s": SPLIT_DELAY_THRESHOLD_S,
        "readout_before_output_off": True,
        "timing_basis": "host_estimate" if split else "programmed_segments", "auto_range": AUTO_RANGE_PRESET if auto_range is None else auto_range,
        "range_check_basis": "preset_only" if (AUTO_RANGE_PRESET if auto_range is None else auto_range) else "disabled",
    }.items())
    rows.extend([
        {"name": "inst", "value": inst},
        {"name": "channels", "value": repr((ch1, ch2))},
    ])
    rows.append({"name": "saved_at", "value": saved_at()})
    return pd.DataFrame(rows)


# Subtract matching P/U and N/D branches and integrate them into analysis tables; no hardware access.
def analyze_pund_triangle_diff(df_ch1, df_ch2, *, channels=None, parameters=None):
    """Triangular PUND analysis. Segment sample ranges are split by acquisition stage (Stage column); subtraction and integration use the shared functions."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1 = channels[0]

    if df_ch1 is None or df_ch2 is None or df_ch1.empty or df_ch2.empty:
        raise ValueError("PUND returned empty channel data.")

    ch1_config = make_pund_seq_configs(channels=channels, parameters=parameters)[ch1][0]
    time_values = ch1_config[3]
    v_total, i1_total, i_total, df_total = pund_channel_data(df_ch1, df_ch2, channels)
    measured_segments, measured_durations = measured_segment_layout(ch1_config)
    if not df_ch1["Stage"].equals(df_ch2["Stage"]):
        raise ValueError("PUND channel stage labels differ.")
    if (df_ch1["Stage"] == "PUND").all():
        # One acquisition contains all ten measured slopes; waiting segments
        # return no data and must never be included in the charge integral.
        segment_slices, segment_counts = allocate_segment_slices(
            len(df_ch1), measured_segments, measured_durations,
        )
    elif (df_ch1["Stage"] == "PUNDReadout").any():
        segment_slices, count_by_segment = {}, {}
        for stage, selected in (("Preset", measured_segments[:2]), ("PUNDReadout", measured_segments[2:])):
            indices = np.flatnonzero(df_ch1["Stage"].to_numpy() == stage)
            if len(indices) < 2*len(selected) or not np.all(np.diff(indices) == 1):
                raise ValueError(f"Missing or insufficient contiguous data for {stage}.")
            allocated, counts = allocate_segment_slices(len(indices), selected, [time_values[i] for i in selected])
            for seg, count in zip(selected, counts):
                sl = allocated[seg]
                segment_slices[seg] = slice(int(indices[0])+sl.start, int(indices[0])+sl.stop)
                count_by_segment[seg] = count
        segment_counts = [count_by_segment[i] for i in measured_segments]
    else:
        segment_slices, count_by_segment = {}, {}
        for label, segments in PULSE_SEGMENTS.items():
            indices = np.flatnonzero(df_ch1["Stage"].to_numpy() == label)
            if len(indices) < 4 or not np.all(np.diff(indices) == 1):
                raise ValueError(f"Missing or insufficient contiguous data for {label}.")
            split = len(indices) // 2
            for segment, lo, hi in ((segments[0], 0, split), (segments[1], split, len(indices))):
                segment_slices[segment] = slice(int(indices[0])+lo, int(indices[0])+hi)
                count_by_segment[segment] = hi-lo
        segment_counts = [count_by_segment[i] for i in measured_segments]

    pund_diff, measured_pulses = pund_diff_from_slices(
        v_total, i1_total, i_total, segment_slices, measured_segments, measured_durations,
        PULSE_SEGMENTS, parameters.get("area_cm2", 1.0),
    )
    return {
        "df_total": df_total,
        "pund_diff": pund_diff,
        "meta": {
            "measured_segments": measured_segments,
            "segment_point_counts": {
                segment: segment_counts[idx] for idx, segment in enumerate(measured_segments)
            },
            "measured_pulses": measured_pulses,
            "pairs": list(PUND_PAIRS),
        },
    }


# Merge params_override and run the retention test at fixed ranges, disabling outputs between stages.
# preview_only=True previews only; acquisition saves raw data/timing before analysis and returns a result dictionary.
# Range retries use isolated presets; the formal protocol restarts once at accepted ranges.
def run_test(
    params_override=None,
    *,
    channels=None,
    inst=None,
    preview_only=None,
    save_dir=None,
    segarb_options=None,
    auto_range=None,
):
    """Find ranges on preset probes, then restart the complete formal protocol."""
    parameters = merge_parameters(params, params_override)
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    inst = INST if inst is None else inst
    preview_only = PREVIEW_ONLY if preview_only is None else preview_only
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    auto_range = AUTO_RANGE_PRESET if auto_range is None else bool(auto_range)

    if preview_only:
        return {"preview": preview_waveform(channels=channels, parameters=parameters), "output_path": None, "params": dict(parameters), "accepted_current_ranges": {}}

    plan = make_retention_plan(channels=channels, parameters=parameters)
    validate_plan(plan, (ch1, ch2), parameters)
    probe = make_preset_range_configs(channels=channels, parameters=parameters)
    if auto_range:
        validate_plan([dict(label="PresetRangeCheck", configs=probe, delay_before_s=0.0)], channels, parameters)
    accepted_ranges = {}
    fname_base = build_fname_base(parameters=parameters, save_dir=save_dir)
    raw_path = f"{fname_base}.xlsx"
    frames, timing = {ch1: [], ch2: []}, []
    parameter_table = build_params_table(channels=channels, inst=inst, parameters=parameters,
                                        segarb_options=segarb_options, auto_range=auto_range)
    try:
        with PMUSession(inst, channels=(ch1, ch2)) as session:
            if auto_range:
                accepted_ranges, _ = find_preset_ranges(
                    session.query, probe, channels, parameters, segarb_options, fname_base)
                parameters.update(accepted_ranges)
                remember_current_ranges(params, accepted_ranges, __file__)
                parameter_table = build_params_table(
                    channels=channels, inst=inst, parameters=parameters,
                    segarb_options=segarb_options, auto_range=auto_range)
            # A fresh execute_plan starts timing at the formal preset, not at a probe.
            df_ch1, df_ch2 = execute_plan(session.query, plan, (ch1, ch2), parameters,
                                          segarb_options, frames, timing,
                                          checkpoint=lambda: save_raw(raw_path, frames, timing, parameter_table))
    finally:
        save_raw(raw_path, frames, timing, parameter_table)
    data = analyze_pund_triangle_diff(df_ch1, df_ch2, channels=channels, parameters=parameters)
    with pd.ExcelWriter(raw_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
        set_workbook_author(writer.book)
        check_formal_ranges((df_ch1, df_ch2), channels, parameters).to_excel(
            writer, sheet_name="RangeCheck", index=False)
        for label, frame in data.items():
            if isinstance(frame, pd.DataFrame):
                frame.to_excel(writer, sheet_name=label[:31], index=False)
    fig, axis = plt.subplots(figsize=(6, 4))
    for label in ("P-U", "N-D"):
        frame = data["pund_diff"].query("Segment == @label")
        axis.plot(frame["Voltage"], frame["Polarization"], label=label)
    axis.set_title("PUND from I2")
    axis.set_xlabel("Voltage (V)")
    axis.set_ylabel("Polarization (uC/cm^2)")
    axis.legend()
    axis.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(f"{fname_base}_loops.png", dpi=200)
    plt.close(fig)
    print(f"Saved retentionPUND: {raw_path}")
    data["output_path"] = Path(raw_path)
    result = data
    result.update(params=dict(parameters), accepted_current_ranges=dict(accepted_ranges))
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options, "auto_range": auto_range}
    return result


if __name__ == "__main__":
    run_test()
