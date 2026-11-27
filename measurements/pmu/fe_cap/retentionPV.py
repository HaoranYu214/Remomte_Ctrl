# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: retentionPV; edit INST, CH1/CH2, params, SEGARB_OPTIONS and SAVE_DIR.
# Flow: run_test -> select single/split execution by delay -> read/checkpoint each execution -> analyze.
# delay_time < 0.5 s: one hardware sequence; >= 0.5 s: separate preset and PV executions.
# PREVIEW_ONLY=True previews only; AUTO_RANGE_PRESET searches ranges before the formal run.
# params_override replaces matching defaults; _retention.py executes waits while this file defines waveforms.

"""Retention PV with automatic single/split execution at a 0.5 s delay."""

from pathlib import Path
import sys

import matplotlib.pyplot as plt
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
from keithley4200.analysis.fecap import analyze_pv2 as analyze_pv2_data

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
params = dict(
    rise_time=2.5e-5,  # Ramp time from offset to the peak, s
    delay_time=1e-3,  # Wait at offset between pulses, s
    Vp=4,  # Peak voltage relative to offset, V
    offset=0,  # DC offset added to the whole waveform, V
    area_cm2=(10*1e-4)**2*3.14,  # Electrode area, cm², for current/polarization density
    # area_cm2=4e-6,
    # area_cm2=(20*1e-4)**2,
    Irange1=1e-05,
    Irange2=1e-05,  # CH2 current measurement range, A (not compliance)
)
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": False,
    "LOAD_RESISTANCE": 1e3,
    "ENABLE_LLEC": False,
}
PREVIEW_ONLY = False
AUTO_RANGE_PRESET = True  # Search on isolated presets before restarting the formal protocol.
SAVE_DIR = Path("data/fe_cap/retentionPV")


# Reserve one shared file stem for data and plots, registering a run number to avoid overwrites.
def build_fname_base(*, parameters=None, save_dir=None):
    """Reserve one short output stem shared by the workbook and its plots."""
    parameters = params if parameters is None else parameters
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)

    name = measurement_name(
        "retentionPV", parameters["Vp"], "tr" + time_tag(parameters["rise_time"]),
        "td" + time_tag(parameters["delay_time"]),
    )
    return reserve_output_stem(save_dir, name)


# Build both PV2 channel segment waveforms and acquisition windows; no commands are sent.
def make_pv2_seq_configs(*, channels=None, parameters=None):
    """Build PV2 seq_configs directly in this script."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    rise_time = parameters["rise_time"]
    delay_time = parameters["delay_time"]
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
        -vp + offset,
        vp + offset,
        -vp + offset,
    ]
    stop_voltages = [
        offset,
        offset,
        -vp + offset,
        offset,
        offset,
        vp + offset,
        -vp + offset,
        vp + offset,
        -vp + offset,
        offset,
    ]
    time_values = [
        rise_time,
        rise_time,
        rise_time,
        rise_time,
        delay_time,
        rise_time,
        2 * rise_time,
        2 * rise_time,
        2 * rise_time,
        rise_time,
    ]
    # Segments 0-3 are the pre/post triangle and segment 4 is the offset hold.
    # Only the main PV2 sweep in segments 5-9 is measured and integrated.
    meas_types = [0, 0, 0, 0, 0, 2, 2, 2, 2, 2]

    ch1_config = (1, start_voltages, stop_voltages, time_values, meas_types)
    ch2_config = (1, [0.0] * len(time_values), [0.0] * len(time_values), time_values, meas_types)
    return {ch1: [ch1_config], ch2: [ch2_config]}


# Use one hardware sequence for short delays; split preset and PV for long delays.
def make_preset_range_configs(*, channels=None, parameters=None):
    """Probe the first preset triangle only; omit retention waits.

    The two slopes are sampled. A 20 ns unmeasured zero tail meets the
    three-segment minimum; waveform design stays in this measurement file.
    """
    source = make_pv2_seq_configs(channels=channels, parameters=parameters)
    return {ch: [(1, list(cfgs[0][1][2:4]) + [0.0],
                     list(cfgs[0][2][2:4]) + [0.0],
                     list(cfgs[0][3][2:4]) + [20e-9], [2, 2, 0])]
            for ch, cfgs in source.items()}


def make_retention_plan(*, channels=None, parameters=None):
    """Use one EXECUTE below 0.5 s; otherwise separate preset and PV readout."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    configs = make_pv2_seq_configs(channels=channels, parameters=parameters)
    if float(parameters["delay_time"]) < SPLIT_DELAY_THRESHOLD_S:
        configs = {
            ch: [(1, *([value for value, duration in zip(values, cfgs[0][3]) if duration != 0]
                       for values in cfgs[0][1:]))]
            for ch, cfgs in configs.items()
        }
        return [dict(label="PV", configs=configs, delay_before_s=0.0,
                     execution_mode="hardware_sequence", wait_state="forced_zero")]
    stages = []
    for label, first, last, delay in (("Preset", 0, 4, 0.0), ("PV", 5, 10, parameters["delay_time"])):
        sliced = {ch: [(1, *(list(values[first:last]) for values in cfgs[0][1:]))]
                  for ch, cfgs in configs.items()}
        stages.append(dict(label=label, configs=sliced, delay_before_s=delay))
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
                       title_prefix=title_prefix or "retentionPV")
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
    """Return the PV2 run parameters as a two-column table."""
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
    split = float(parameters["delay_time"]) >= SPLIT_DELAY_THRESHOLD_S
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


def analyze_pv2(df_ch1, df_ch2, *, channels=None, parameters=None):
    """Run the shared PV2 analysis with this file's default channels and parameters (supports reverse scans with Vp<0)."""
    return analyze_pv2_data(
        df_ch1, df_ch2,
        channels=tuple(channels) if channels is not None else (CH1, CH2),
        parameters=params if parameters is None else parameters,
    )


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
    data = analyze_pv2(df_ch1, df_ch2, channels=channels, parameters=parameters)
    with pd.ExcelWriter(raw_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
        set_workbook_author(writer.book)
        check_formal_ranges((df_ch1, df_ch2), channels, parameters).to_excel(
            writer, sheet_name="RangeCheck", index=False)
        for label, frame in data.items():
            if isinstance(frame, pd.DataFrame):
                frame.to_excel(writer, sheet_name=label[:31], index=False)
    fig, axis = plt.subplots(figsize=(6, 4))
    for suffix in ("delay", "no_delay"):
        frame = data["i2_" + suffix]
        axis.plot(frame["Voltage"], frame["Polarization"], label=suffix)
    axis.set_title("I2")
    axis.set_xlabel("Voltage (V)")
    axis.set_ylabel("Polarization (uC/cm^2)")
    axis.legend()
    axis.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(f"{fname_base}_loops.png", dpi=200)
    plt.close(fig)
    print(f"Saved retentionPV: {raw_path}")
    data["output_path"] = Path(raw_path)
    result = data
    result.update(params=dict(parameters), accepted_current_ranges=dict(accepted_ranges))
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options, "auto_range": auto_range}
    return result


if __name__ == "__main__":
    run_test()
