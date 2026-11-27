# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: ftj_Identical_V2; edit INST, CH1/CH2, params, CURRENT_RANGES and SAVE_DIR.
# Flow: run_test merges parameters -> build_waveform -> PMU execution/readout -> process and save results.
# PREVIEW_ONLY=True previews only; explicit run_test arguments override file defaults.
# Read build_waveform for waveform definitions; routine parameter changes do not require editing helpers below.

"""FTJ Identical V2: separate executions with real Python inter-pulse waits."""

from pathlib import Path
import sys
import time

import pandas as pd

REPO_ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / "pyproject.toml").is_file()
)
SRC_ROOT = REPO_ROOT / "src"
for path in (SRC_ROOT, REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.output import measurement_name, reserve_output_stem, time_tag, saved_at, voltage_tag
from keithley4200.output import set_workbook_author
from keithley4200.pmu.data_processing import read_both_channels
from keithley4200.pmu.pmu_tests import (
    execute_segARB_test,
    power_off_outputs,
    validate_segment_arb_configs,
)
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.ftj_density import validate_area, with_current_density
from keithley4200.pmu.ftj_readout import waveform_read_enabled, bipolar_read_configs
from keithley4200.pmu.ftj_split_read import run_waveform_plan
from keithley4200.pmu.identical_results import split_pulse_results, save_current_pulses
# These KXCI error commands apply to all cards, including PMU (manual 4-2/4-3).
from keithley4200.smu.common import clear_kxci_error, raise_for_kxci_error
from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from keithley4200.pmu.preview import preview_sequence_configs


INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
SAVE_DIR = Path("data/ftj/ftj_Identical_V2")
FILE_STEM = "Identical2"

CURRENT_RANGES = {CH1: 1e-5, CH2: 1e-5}
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}

# Parameters grouped by purpose; voltages in V, times in s unless stated otherwise.
# Choose read_mode first, then edit that mode's group; host waits are not part of the in-pulse idle.
params = {
    # -- 1. Device and baseline --
    "area_cm2": 3.14159 * (15e-4)**2,  # Area, cm²; circular electrode, radius 15 µm (diameter 30 µm).
    "base_v": 0.0,  # Baseline for write and spot pulses; the three-segment sweep always starts/ends at 0 V.

    # -- 2. Positive write pulse (V, s) --
    "write_positive_v": 2,  # Write level of the positive group.
    "write_positive_trf": 1e-6,  # Rise time and fall time (each).
    "write_positive_dwell": 1e-4,  # Time held at the write level.
    "write_positive_idle": 1e-3,  # Time at base_v inside the pulse.

    # -- 3. Negative write pulse (V, s) --
    "write_negative_v": -6,  # Write level of the negative group.
    "write_negative_trf": 1e-6,  # Rise time and fall time (each).
    "write_negative_dwell": 1e-4,  # Time held at the write level.
    "write_negative_idle": 1e-3,  # Time at base_v inside the pulse.

    # -- 4. Write/read counts --
    "positive_repeat_count": 50,  # Positive write/read pairs per round.
    "negative_repeat_count": 50,  # Negative write/read pairs per round.
    "plan_repeat_count": 5,  # Rounds; each round is the positive group, then the negative group.

    # -- 5. Read mode and amplitude (both modes) --
    "read_mode": "spot",  # spot: plateau read; bipolar_waveform: three-segment sweep read.
    "read_v": -2,  # Sign is kept; the sweep mode runs 0 -> -read_v -> read_v -> 0.

    # -- 6. Plateau read timing (read_mode="spot" only, s) --
    "read_trf": 1e-6,  # Time to reach read_v and time to return to base_v (each).
    "read_dwell": 1e-3,  # read_v plateau; averaged inside the plateau (type 1).
    "read_window_start_fraction": 0.6,  # Start of the sampling window as a fraction of read_dwell (excludes the rising edge).
    "read_window_stop_fraction": 0.8,  # End of the sampling window; 0 <= start < stop <= 1; spot reads only.
    "read_idle": 1e-3,  # Time at base_v inside the pulse.

    # -- 7. Three-segment sweep: waveform and acquisition (read_mode="bipolar_waveform" only) --
    "read_ramp_in_s": 1e-5,  # Segment 1: 0 -> -read_v, not sampled.
    "read_sweep_s": 1e-3,  # Segment 2: -read_v -> read_v, sampled point by point (type 2).
    "read_ramp_out_s": 1e-5,  # Segment 3: read_v -> 0, not sampled.
    "read_sample_rate": None,  # None: set by the instrument; a number requests that rate in samples/s.

    # -- 8. Three-segment sweep: data extraction (post-processing only, the applied waveform is unchanged) --
    "read_target_fraction": 0.8,  # Targets are ±fraction × read_v; 0.8 with read_v=-2 gives ±1.6 V.
    "read_extract_method": "mean",  # mean: local average; interpolate: linear interpolation; nearest: nearest point.
    "read_window_v": 0.05,  # Half-width of the voltage window, V; 0.05 means ±0.05 V around the target.

    # -- 9. Host waits between steps (both read modes, s) --
    "wait_after_positive_write_s": 1.0,  # Wait after a positive write has finished and outputs are off, before reading.
    "wait_after_negative_write_s": 1.0,  # Wait after a negative write has finished and outputs are off, before reading.
    "wait_after_read_s": 1.0,  # Wait after a read has finished and outputs are off, before the next step.
}

PREVIEW_ONLY = False
WRITE_POSITIVE_SEQ_ID = 1
READ_SEQ_ID = 2
WRITE_NEGATIVE_SEQ_ID = 3


# Build this run's waveform configurations, execution order and metadata from parameters and channels.
# Return a dictionary shared by acquisition and preview; waveform construction does not connect to hardware.
def build_waveform(*, parameters=None, channels=None):
    """Build pulse arrays and execution metadata from this run's parameters."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    base_v = float(parameters["base_v"])
    write_positive_v = float(parameters["write_positive_v"])
    write_negative_v = float(parameters["write_negative_v"])
    read_v = float(parameters["read_v"])
    write_positive_dwell = float(parameters["write_positive_dwell"])
    write_negative_dwell = float(parameters["write_negative_dwell"])
    read_dwell = float(parameters["read_dwell"])
    read_window_start = float(parameters.get("read_window_start_fraction", 0.5))
    read_window_stop = float(parameters.get("read_window_stop_fraction", 0.9))
    if not waveform_read_enabled(parameters) and not 0 <= read_window_start < read_window_stop <= 1:
        raise ValueError("Read window fractions must satisfy 0 <= start < stop <= 1")
    write_positive_trf = float(parameters["write_positive_trf"])
    write_negative_trf = float(parameters["write_negative_trf"])
    read_trf = float(parameters["read_trf"])
    write_positive_idle = float(parameters["write_positive_idle"])
    write_negative_idle = float(parameters["write_negative_idle"])
    read_idle = float(parameters["read_idle"])
    wait_after_write_positive_s = float(parameters["wait_after_positive_write_s"])
    wait_after_read_s = float(parameters["wait_after_read_s"])
    wait_after_write_negative_s = float(parameters["wait_after_negative_write_s"])
    positive_repeat_count = int(parameters["positive_repeat_count"])
    negative_repeat_count = int(parameters["negative_repeat_count"])
    plan_repeat_count = int(parameters["plan_repeat_count"])
    if min(positive_repeat_count, negative_repeat_count, plan_repeat_count) < 0:
        raise ValueError("Identical V2 repeat counts cannot be negative.")
    time_values_write_positive = [
        write_positive_trf, write_positive_dwell,
        write_positive_trf, write_positive_idle,
    ]
    time_values_write_negative = [
        write_negative_trf, write_negative_dwell,
        write_negative_trf, write_negative_idle,
    ]
    time_values_read = [read_trf, read_dwell, read_trf, read_idle]
    no_measure = [0, 0, 0, 0]
    zero_windows = [0.0] * 4
    read_types = [0, 1, 0, 0]
    read_start = [0.0, read_dwell * read_window_start, 0.0, 0.0]
    read_stop = [0.0, read_dwell * read_window_stop, 0.0, 0.0]
    ch1_write_positive_config, ch2_write_positive_config = _pulse_config(
        WRITE_POSITIVE_SEQ_ID, write_positive_v, time_values_write_positive,
        no_measure, zero_windows, zero_windows,
        base_v=base_v,
    )
    ch1_read_config, ch2_read_config = _pulse_config(
        READ_SEQ_ID, read_v, time_values_read, read_types, read_start, read_stop,
        base_v=base_v,
    )
    if waveform_read_enabled(parameters):
        read_configs = bipolar_read_configs(parameters, channels, READ_SEQ_ID)
        ch1_read_config, ch2_read_config = read_configs[ch1][0], read_configs[ch2][0]
    ch1_write_negative_config, ch2_write_negative_config = _pulse_config(
        WRITE_NEGATIVE_SEQ_ID, write_negative_v, time_values_write_negative,
        no_measure, zero_windows, zero_windows,
        base_v=base_v,
    )
    write_positive_entry = {
        "name": "write_positive",
        "seq_configs": {
            ch1: [ch1_write_positive_config], ch2: [ch2_write_positive_config]
        },
        "wait_after_s": wait_after_write_positive_s,
    }
    read_entry = {
        "name": "read",
        "seq_configs": {ch1: [ch1_read_config], ch2: [ch2_read_config]},
        "wait_after_s": wait_after_read_s,
    }
    write_negative_entry = {
        "name": "write_negative",
        "seq_configs": {
            ch1: [ch1_write_negative_config], ch2: [ch2_write_negative_config]
        },
        "wait_after_s": wait_after_write_negative_s,
    }
    one_plan = (
        [write_positive_entry, read_entry] * positive_repeat_count
        + [write_negative_entry, read_entry] * negative_repeat_count
    )
    test_plan = one_plan * plan_repeat_count
    seq_configs = {
        ch1: [ch1_write_positive_config, ch1_read_config, ch1_write_negative_config],
        ch2: [ch2_write_positive_config, ch2_read_config, ch2_write_negative_config],
    }
    validate_segment_arb_configs(seq_configs)
    return {
        'test_plan': test_plan,
        'ch1_read_config': ch1_read_config,
        'ch1_write_negative_config': ch1_write_negative_config,
        'ch1_write_positive_config': ch1_write_positive_config,
        'seq_configs': seq_configs,
    }


# Return one pulse configuration per channel: the first applies the pulse, the second remains at zero volts.
def _pulse_config(seq_id, voltage, time_values, meas_types, meas_start, meas_stop, *, base_v):
    ch1_start = [base_v, voltage, voltage, base_v]
    ch1_stop = [voltage, voltage, base_v, base_v]
    zeros = [0.0] * 4
    ch1_config = (
        seq_id, ch1_start, ch1_stop, time_values,
        meas_types, meas_start, meas_stop,
    )
    ch2_config = (
        seq_id, zeros.copy(), zeros.copy(), time_values,
        meas_types, meas_start, meas_stop,
    )
    return ch1_config, ch2_config


# Preview positive program, read and negative program pulses; this does not expand all loops or host waits.
def preview_waveform(
    output_path=None,
    *,
    show=True,
    title_prefix='FTJ Identical V2 CH1',
    channels=None,
    parameters=None,
    waveform=None,
):
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    waveform = build_waveform(parameters=parameters, channels=channels) if waveform is None else waveform

    return preview_sequence_configs(
        [waveform['ch1_write_positive_config'], waveform['ch1_read_config'], waveform['ch1_write_negative_config']],
        output_path,
        title_prefix=title_prefix,
        show=show,
    )


# Execute one program or read step through the existing query connection; return both channels.
# Check instrument errors and disable outputs on completion or failure.
def run_single_test(query, test, *, channels=None, current_ranges=None, segarb_options=None, on_acquired=None):
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    current_ranges = dict(current_ranges) if current_ranges is not None else dict(zip(channels, (CURRENT_RANGES[CH1], CURRENT_RANGES[CH2])))
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    clear_kxci_error(query)

    # Send a command and return its response; check configuration errors before EXECUTE.
    def checked_query(command):
        # Idle status is also returned when EXECUTE never started (7-32).
        # Check configuration before starting, then catch final verification errors.
        if command == ":PMU:EXECUTE":
            raise_for_kxci_error(query, context=f"{test['name']} configuration")
        response = query(command)
        # Observe the existing reads only: do not query/reset the buffer again.
        if command.startswith(":PMU:DATA:COUNT?"):
            print(f"[{test['name']}] {command} -> {str(response).strip()!r}")
        elif command.startswith(":PMU:DATA:GET"):
            print(f"[{test['name']}] {command} -> {len(response) if response else 0} response characters")
        # EXECUTE is asynchronous. Only poll TEST:STATUS until idle;
        # ERROR:LAST:GET while running produces -980 on the instrument.
        return response

    try:
        execute_segARB_test(
            checked_query,
            channels=[ch1, ch2],
            # INIT resets sequence definitions. Each isolated execution starts at 1,
            # matching the existing split-delay FET runner (-961 otherwise).
            seq_configs={channel: [(i, *config[1:]) for i, config in enumerate(configs, 1)]
                         for channel, configs in test["seq_configs"].items()},
            seq_list={channel: [(i, 1) for i in range(1, len(configs) + 1)]
                      for channel, configs in test["seq_configs"].items()},
            current_ranges=current_ranges,
            options=segarb_options,
        )
        raise_for_kxci_error(query, context=f"{test['name']} completion")
        df_ch1, df_ch2 = read_both_channels(checked_query, ch1, ch2)
        # Transfer to the run-owned checkpoint before shutdown can raise or
        # the next INIT/EXECUTE can replace instrument buffers.
        if on_acquired is not None:
            on_acquired(df_ch1, df_ch2)
        raise_for_kxci_error(query, context=f"{test['name']} data readout")
        return df_ch1, df_ch2
    finally:
        power_off_outputs(query, (ch1, ch2))



# Write progress to a temporary workbook, then replace the target, retaining completed steps.
def save_checkpoint(path, rows, frames, params_df, pulse_df=None):
    """Replace one workbook only after its updated checkpoint is fully written."""
    import os
    import tempfile

    handle, temporary = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".xlsx", dir=path.parent)
    os.close(handle)
    try:
        combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        with pd.ExcelWriter(temporary, engine="openpyxl") as writer:
            set_workbook_author(writer.book)
            pd.DataFrame(rows).to_excel(writer, sheet_name="Summary", index=False)
            combined.to_excel(writer, sheet_name="RawCombined", index=False)
            params_df.to_excel(writer, sheet_name="Parameters", index=False)
            if pulse_df is not None:
                pulse_df.to_excel(writer, sheet_name="PulseResults", index=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


# Merge params_override, execute program/read steps individually and use Python waits between steps.
# preview_only=True previews only; save_results=True checkpoints each step, including progress on interruption.
# Return the summary, concatenated data, output path and run parameters.
def run_test(
    params_override=None,
    *,
    save_results=True,
    save_dir=None,
    file_stem=None,
    channels=None,
    current_ranges=None,
    inst=None,
    preview_only=None,
    segarb_options=None,
    plot_channel=None,
    show_plot=False,
):
    parameters = merge_parameters(params, params_override)
    validate_area(parameters)
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    current_ranges = dict(current_ranges) if current_ranges is not None else dict(zip(channels, (CURRENT_RANGES[CH1], CURRENT_RANGES[CH2])))
    file_stem = FILE_STEM if file_stem is None else str(file_stem)
    inst = INST if inst is None else inst
    preview_only = PREVIEW_ONLY if preview_only is None else preview_only
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)
    waveform = build_waveform(parameters=parameters, channels=channels)

    if preview_only:
        return {"preview": preview_waveform(channels=channels, parameters=parameters, waveform=waveform), "output_path": None, "params": dict(parameters), "accepted_current_ranges": {}}

    if waveform_read_enabled(parameters):
        return run_waveform_plan(
            parameters=parameters, waveform=waveform, channels=channels, current_ranges=current_ranges,
            inst=inst, segarb_options=segarb_options, session_factory=PMUSession, step_executor=run_single_test,
            save_results=save_results, save_dir=save_dir, file_stem=file_stem, kind='identical',
            plot_channel=plot_channel, show_plot=show_plot)

    summary_rows = []
    combined_frames = []

    output_path = None
    if save_results:
        save_dir.mkdir(parents=True, exist_ok=True)
        output_stem = reserve_output_stem(
            save_dir, measurement_name(file_stem, None,
                "Vp" + voltage_tag(parameters["write_positive_v"]),
                "Vn" + voltage_tag(parameters["write_negative_v"]),
                "tw" + time_tag(parameters["write_positive_dwell"])),
        )
        output_path = Path(f"{output_stem}.xlsx")
        saved_params = {
            "saved_at": saved_at(),
            **parameters,
            "inst": inst,
            "channels": (ch1, ch2),
            "current_ranges": current_ranges,
            "segarb_options": segarb_options,
        }
        params_df = pd.DataFrame(
            {"name": saved_params.keys(), "value": map(repr, saved_params.values())}
        )

    index = 0
    test = {"name": "session"}
    try:
        with PMUSession(inst, channels=(ch1, ch2)) as session:
            query = session.query
            for index, test in enumerate(waveform['test_plan'], start=1):
                print(f"Running {test['name']} ({index}/{len(waveform['test_plan'])}) ...")
                captured = False
                def capture_step(df_ch1, df_ch2):
                    nonlocal captured
                    captured = True
                    df_ch1 = with_current_density(df_ch1, parameters)
                    df_ch2 = with_current_density(df_ch2, parameters)
                    merged_df = pd.concat(
                        [frame.reset_index(drop=True) for frame in (df_ch1, df_ch2)
                         if frame is not None], axis=1) if any(
                             frame is not None for frame in (df_ch1, df_ch2)) else pd.DataFrame()
                    if merged_df is not None and not merged_df.empty:
                        merged_df.insert(0, "test_name", test["name"])
                        merged_df.insert(1, "test_index", index)
                        merged_df.insert(2, "wait_after_s", test["wait_after_s"])
                        combined_frames.append(merged_df)
                    summary_rows.append(
                        {
                            "test_index": index,
                            "test_name": test["name"],
                            f"points_ch{ch1}": 0 if df_ch1 is None else len(df_ch1),
                            f"points_ch{ch2}": 0 if df_ch2 is None else len(df_ch2),
                            "wait_after_s": test["wait_after_s"],
                            "status": "ok",
                            "error": "",
                        }
                    )
                    if save_results:
                        save_checkpoint(output_path, summary_rows, combined_frames, params_df)

                df_ch1, df_ch2 = run_single_test(
                    query, test, channels=channels, current_ranges=current_ranges,
                    segarb_options=segarb_options, on_acquired=capture_step)
                if not captured:
                    capture_step(df_ch1, df_ch2)
                if test["name"] == "read" and any(
                        frame is None or frame.empty for frame in (df_ch1, df_ch2)):
                    raise RuntimeError(
                        f"Read step {index} returned no data on one or both channels. "
                        "Stopping before further write pulses; inspect the instrument errors and command log.")
                if test["name"] == "read" and any(len(frame) != 1 for frame in (df_ch1, df_ch2)):
                    raise RuntimeError(f"Read step {index} expected exactly one point per channel")
                if test["wait_after_s"] > 0:
                    time.sleep(test["wait_after_s"])

    except BaseException as exc:
        if summary_rows and summary_rows[-1]["test_index"] == index:
            summary_rows[-1].update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed", error=str(exc))
        else:
            summary_rows.append(dict(test_index=index,
                                     test_name=test["name"],
                                     status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                                     error=str(exc)))
        raise
    finally:
        if save_results:
            save_checkpoint(output_path, summary_rows, combined_frames, params_df)
            print(f"Saved Identical V2 checkpoint: {output_path}")

    summary_df = pd.DataFrame(summary_rows)
    combined_df = (
        pd.concat(combined_frames, ignore_index=True)
        if combined_frames else pd.DataFrame()
    )
    pulse_df = split_pulse_results(parameters, combined_df, channels)
    plot_path = None
    if save_results:
        save_checkpoint(output_path, summary_rows, combined_frames, params_df, pulse_df)
        plot_path = save_current_pulses(
            pulse_df, f"{output_stem}_current_density_pulses.png", parameters,
            channel=ch2 if plot_channel is None else plot_channel, show=show_plot)

    result = {
        "summary_df": summary_df,
        "combined_df": combined_df,
        "pulse_df": pulse_df,
        "plot_path": plot_path,
        "output_path": output_path,
    }
    result.update(params=dict(parameters), accepted_current_ranges={})
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options}
    return result


if __name__ == "__main__":
    run_test()
