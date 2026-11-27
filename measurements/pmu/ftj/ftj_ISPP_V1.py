# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: ftj_ISPP_V1; edit INST, CH1/CH2, params, CURRENT_RANGES and SAVE_DIR.
# Flow: run_test merges parameters -> build_waveform -> PMU execution/readout -> process and save results.
# PREVIEW_ONLY=True previews only; explicit run_test arguments override file defaults.
# Read build_waveform for waveform definitions; routine parameter changes do not require editing helpers below.

"""FTJ ISPP V1: one write sequence per voltage, followed by a common read."""

from pathlib import Path
import sys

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
from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from keithley4200.pmu.preview import preview_sequence_configs


INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
SAVE_DIR = Path("data/ftj/ftj_ISPP_V1")
FILE_STEM = "ISPP1"

CURRENT_RANGES = {CH1: 1e-5, CH2: 1e-5}
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": False,
    "LOAD_RESISTANCE": 1e6,
    # LLEC is not available for Segment Arb measurements.
    "ENABLE_LLEC": False,
}

params = {
    "area_cm2": 3.141592653589793 * (15e-4 / 2)**2,  # Circular electrode, DIAMETER 15 um; area in cm^2.
    # Voltage held during pre-delay and after every write/read pulse.
    "base_v": 0.0,
    "read_v": 0.1,  # Read voltage, V
    "positive_start_v": 0.5,  # Positive ISPP start voltage, V
    "positive_stop_v": 2.0,  # Positive ISPP stop voltage, V
    "positive_steps": 15,  # Positive ISPP steps
    "negative_start_v": -0.5,  # Negative ISPP start voltage, V
    "negative_stop_v": -2.0,  # Negative ISPP stop voltage, V
    "negative_steps": 15,  # Negative ISPP steps
    "write_dwell": 1e-6,  # Write plateau time, s
    "read_dwell": 1e-5,  # Read plateau time, s
    "pre_delay": 1e-3,  # 0 V wait before each pulse, s
    "rise_time": 2e-7,  # Rise time, s
    "fall_time": 2e-7,  # Fall time, s
    "idle_time": 0.1,  # 0 V wait after each pulse, s
}

READ_SEQ_ID = 1
WRITE_POSITIVE_SEQ_START_ID = 2
PREVIEW_ONLY = True


# Generate evenly spaced program voltages including endpoints; steps=1 uses only stop.
def voltage_steps(start, stop, steps):
    if int(steps) <= 0:
        raise ValueError("ISPP step count must be positive.")
    if int(steps) == 1:
        return [float(stop)]
    step = (float(stop) - float(start)) / (int(steps) - 1)
    return [float(start) + index * step for index in range(int(steps))]


# Build this run's waveform configurations, execution order and metadata from parameters and channels.
# Return a dictionary shared by acquisition and preview; waveform construction does not connect to hardware.
def build_waveform(*, parameters=None, channels=None):
    """Build pulse arrays and execution metadata from this run's parameters."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    base_v = float(parameters["base_v"])
    read_v = float(parameters["read_v"])
    pos_v_start = float(parameters["positive_start_v"])
    pos_v_stop = float(parameters["positive_stop_v"])
    pos_steps = int(parameters["positive_steps"])
    neg_v_start = float(parameters["negative_start_v"])
    neg_v_stop = float(parameters["negative_stop_v"])
    neg_steps = int(parameters["negative_steps"])
    write_dwell = float(parameters["write_dwell"])
    read_dwell = float(parameters["read_dwell"])
    pre_delay = float(parameters["pre_delay"])
    rise_time = float(parameters["rise_time"])
    fall_time = float(parameters["fall_time"])
    idle_time = float(parameters["idle_time"])
    write_negative_seq_start_id = WRITE_POSITIVE_SEQ_START_ID + pos_steps
    time_values_write = [pre_delay, rise_time, write_dwell, fall_time, idle_time]
    time_values_read = [pre_delay, rise_time, read_dwell, fall_time, idle_time]
    meas_types_write = [0, 0, 0, 0, 0]
    meas_start_write = [0.0] * 5
    meas_stop_write = [0.0] * 5
    meas_types_read = [0, 0, 1, 0, 0]
    meas_start_read = [0.0, 0.0, read_dwell * 0.5, 0.0, 0.0]
    meas_stop_read = [0.0, 0.0, read_dwell * 0.9, 0.0, 0.0]
    pos_voltages = voltage_steps(pos_v_start, pos_v_stop, pos_steps)
    neg_voltages = voltage_steps(neg_v_start, neg_v_stop, neg_steps)
    ch1_read_config, ch2_read_config = make_read_configs(base_v=base_v, meas_start_read=meas_start_read, meas_stop_read=meas_stop_read, meas_types_read=meas_types_read, read_v=read_v, time_values_read=time_values_read)
    ch1_pos_configs, ch2_pos_configs = make_write_configs(
        WRITE_POSITIVE_SEQ_START_ID, pos_voltages,
        base_v=base_v,
        meas_start_write=meas_start_write,
        meas_stop_write=meas_stop_write,
        meas_types_write=meas_types_write,
        time_values_write=time_values_write,
    )
    ch1_neg_configs, ch2_neg_configs = make_write_configs(
        write_negative_seq_start_id, neg_voltages,
        base_v=base_v,
        meas_start_write=meas_start_write,
        meas_stop_write=meas_stop_write,
        meas_types_write=meas_types_write,
        time_values_write=time_values_write,
    )
    seq_configs = {
        ch1: [ch1_read_config] + ch1_pos_configs + ch1_neg_configs,
        ch2: [ch2_read_config] + ch2_pos_configs + ch2_neg_configs,
    }
    seq_plan = (
        make_ispp_plan(WRITE_POSITIVE_SEQ_START_ID, pos_steps)
        + make_ispp_plan(write_negative_seq_start_id, neg_steps)
    )
    seq_list = {ch1: list(seq_plan), ch2: list(seq_plan)}
    validate_segment_arb_configs(seq_configs)
    return {
        'seq_list': seq_list,
        'ch1_neg_configs': ch1_neg_configs,
        'ch1_pos_configs': ch1_pos_configs,
        'ch1_read_config': ch1_read_config,
        'seq_configs': seq_configs,
    }


# Build a shared two-channel read sequence for reuse after each incremental program step.
def make_read_configs(*, base_v, meas_start_read, meas_stop_read, meas_types_read, read_v, time_values_read):
    ch1_start_v = [base_v, base_v, read_v, read_v, base_v]
    ch1_stop_v = [base_v, read_v, read_v, base_v, base_v]
    zeros = [0.0] * 5
    ch1_config = (
        READ_SEQ_ID, ch1_start_v, ch1_stop_v, time_values_read,
        meas_types_read, meas_start_read, meas_stop_read,
    )
    ch2_config = (
        READ_SEQ_ID, zeros.copy(), zeros.copy(), time_values_read,
        meas_types_read, meas_start_read, meas_stop_read,
    )
    return ch1_config, ch2_config


# Assign a sequence ID to each program voltage and return sequence configurations for both channels.
def make_write_configs(
    seq_start_id,
    voltages,
    *,
    base_v,
    meas_start_write,
    meas_stop_write,
    meas_types_write,
    time_values_write,
):
    ch1_configs = []
    ch2_configs = []
    for index, voltage in enumerate(voltages):
        seq_id = seq_start_id + index
        ch1_start_v = [base_v, base_v, voltage, voltage, base_v]
        ch1_stop_v = [base_v, voltage, voltage, base_v, base_v]
        zeros = [0.0] * 5
        ch1_configs.append(
            (
                seq_id, ch1_start_v, ch1_stop_v, time_values_write,
                meas_types_write, meas_start_write, meas_stop_write,
            )
        )
        ch2_configs.append(
            (
                seq_id, zeros.copy(), zeros.copy(), time_values_write,
                meas_types_write, meas_start_write, meas_stop_write,
            )
        )
    return ch1_configs, ch2_configs


# Build execution order: each incremental program sequence is followed by the shared read sequence.
def make_ispp_plan(seq_start_id, steps):
    return [
        item
        for index in range(int(steps))
        for item in ((seq_start_id + index, 1), (READ_SEQ_ID, 1))
    ]


# Build the waveform plot without hardware access; save it when output_path is supplied.
def preview_waveform(
    output_path=None,
    *,
    show=True,
    title_prefix='FTJ ISPP V1 CH1',
    channels=None,
    parameters=None,
    waveform=None,
):
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    waveform = build_waveform(parameters=parameters, channels=channels) if waveform is None else waveform

    return preview_sequence_configs(
        [waveform['ch1_read_config']] + waveform['ch1_pos_configs'] + waveform['ch1_neg_configs'],
        output_path,
        title_prefix=title_prefix,
        show=show,
    )


# Merge params_override and execute incremental programming with alternating individual program and shared read sequences.
# preview_only=True previews only; acquisition returns data and paths; save_results controls file output.
# Unspecified settings use local defaults; current ranges and channels have separate keyword overrides.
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

    with PMUSession(inst, channels=(ch1, ch2)) as session:
        query = session.query
        execute_segARB_test(
            query,
            channels=[ch1, ch2],
            seq_configs=waveform['seq_configs'],
            seq_list=waveform['seq_list'],
            current_ranges=current_ranges,
            options=segarb_options,
        )
        df_ch1, df_ch2 = read_both_channels(query, ch1, ch2)
        power_off_outputs(query, (ch1, ch2))

    df_ch1 = with_current_density(df_ch1, parameters)
    df_ch2 = with_current_density(df_ch2, parameters)

    if df_ch1 is None and df_ch2 is None:
        raise ValueError("No data returned from the FTJ ISPP V1 run.")

    output_path = None
    if save_results:
        save_dir.mkdir(parents=True, exist_ok=True)
        output_stem = reserve_output_stem(
            save_dir, measurement_name(file_stem, None,
                "Vp" + voltage_tag(parameters["positive_stop_v"]),
                "Vn" + voltage_tag(parameters["negative_stop_v"]),
                "tw" + time_tag(parameters["write_dwell"])),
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
        with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
            set_workbook_author(writer.book)
            if df_ch1 is not None and not df_ch1.empty:
                df_ch1.to_excel(writer, sheet_name="Channel_1", index=False)
            if df_ch2 is not None and not df_ch2.empty:
                df_ch2.to_excel(writer, sheet_name="Channel_2", index=False)
            params_df.to_excel(writer, sheet_name="Parameters", index=False)

    result = {"df_ch1": df_ch1, "df_ch2": df_ch2, "output_path": output_path}
    result.update(params=dict(parameters), accepted_current_ranges={})
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options}
    return result


if __name__ == "__main__":
    run_test()
