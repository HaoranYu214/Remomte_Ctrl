# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: PV2; edit INST, CH1/CH2, params, SEGARB_OPTIONS and SAVE_DIR.
# Flow: run_test merges settings -> waveform generation -> acquisition/range checks -> polarization analysis -> workbook/plots.
# PREVIEW_ONLY=True previews only; params_override replaces matching defaults in run_test.
# make_pv2_seq_configs defines waveforms; analysis functions process acquired data without hardware access.
# Accepted Irange1/Irange2 values are persisted; voltage, timing and other overrides are not written back.

"""PV2 segARB test with direct sequence definitions."""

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
from keithley4200.analysis.fecap import analyze_pv2 as analyze_pv2_data
from keithley4200.pmu.session import PMUSession
from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from keithley4200.parameter_defaults import remember_current_ranges

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
params = dict(
    # False: zero pre/post amplitude around offset; keep timing and sampling.
    enable_prepost=False,
    rise_time=2.5e-4,  # Ramp time from offset to the peak, s
    delay_time=1e-3,  # Wait at offset between pulses, s
    Vp=5,  # Peak voltage relative to offset, V
    offset=0,  # DC offset added to the whole waveform, V
    area_cm2=(20*1e-4)**2*3.14,  # Electrode area, cm², for current/polarization density
    # area_cm2=4e-6,
    # area_cm2=(20*1e-4)**2,
    Irange1=0.0001,
    Irange2=1e-05,  # CH2 current measurement range, A (not compliance)
)
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}
PREVIEW_ONLY = False
SAVE_DIR = Path("data/fe_cap/PV2")


# Reserve one shared file stem for data and plots, registering a run number to avoid overwrites.
def build_fname_base(*, parameters=None, save_dir=None):
    """Reserve one short output stem shared by the workbook and its plots."""
    parameters = params if parameters is None else parameters
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)

    name = measurement_name(
        "PV2", parameters["Vp"], "tr" + time_tag(parameters["rise_time"]),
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
    if not np.isfinite(delay_time) or delay_time < 0:
        raise ValueError("delay_time must be finite and nonnegative.")
    vp = parameters["Vp"]
    offset = parameters["offset"]

    enable_prepost = parameters.get("enable_prepost", True)
    if not isinstance(enable_prepost, bool):
        raise ValueError("enable_prepost must be True or False.")
    prepost_vp = vp if enable_prepost else 0.0

    start_voltages = [
        0,
        offset,
        offset,
        -prepost_vp + offset,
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
        -prepost_vp + offset,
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

    # Omit only optional zero-duration waits; preserve every measured slope.
    if delay_time == 0:
        delay_segments = (4,)
        keep = [index for index in range(len(time_values)) if index not in delay_segments]
        start_voltages = [start_voltages[index] for index in keep]
        stop_voltages = [stop_voltages[index] for index in keep]
        time_values = [time_values[index] for index in keep]
        meas_types = [meas_types[index] for index in keep]

    ch1_config = (1, start_voltages, stop_voltages, time_values, meas_types)
    ch2_config = (1, [0.0] * len(time_values), [0.0] * len(time_values), time_values, meas_types)
    return {ch1: [ch1_config], ch2: [ch2_config]}


# Build the waveform plot without hardware access; save it when output_path is supplied.
def preview_waveform(output_path=None, *, show=True, title_prefix=None, channels=None, parameters=None):
    """Preview the PV2 waveform without connecting to the PMU."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels

    return preview_sequence_configs(
        make_pv2_seq_configs(channels=channels, parameters=parameters)[ch1],
        output_path,
        title_prefix="PV2 CH1" if title_prefix is None else title_prefix,
        show=show,
    )


# Build a parameter table from this run's settings and instrument options without acquiring data.
def build_params_table(*, channels=None, inst=None, parameters=None, segarb_options=None):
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
    rows.extend([
        {"name": "inst", "value": inst},
        {"name": "channels", "value": repr((ch1, ch2))},
    ])
    rows.append({"name": "saved_at", "value": saved_at()})
    return pd.DataFrame(rows)


def acquire_with_auto_range(query, *, channels=None, parameters=None, segarb_options=None):
    """Acquire PV2 with auto-ranging; accepted ranges are written back to params in this file."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)
    frames, final_ranges = acquire_two_channels_with_auto_range(
        query, make_pv2_seq_configs(channels=channels, parameters=parameters),
        channels=channels, ranges=parameters, segarb_options=segarb_options, test_name="PV2",
    )
    remember_current_ranges(params, final_ranges, __file__)
    parameters.update(final_ranges)
    return frames


def analyze_pv2(df_ch1, df_ch2, *, channels=None, parameters=None):
    """Run the shared PV2 analysis (keithley4200.analysis.fecap) with this file's default channels and parameters."""
    return analyze_pv2_data(
        df_ch1, df_ch2,
        channels=tuple(channels) if channels is not None else (CH1, CH2),
        parameters=params if parameters is None else parameters,
    )


# Save both raw channels, PV2 analysis and parameters in one Excel workbook.
def save_pv2_workbook(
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
    """Save raw channels, processed PV2 data, and parameters in one workbook."""
    parameters = params if parameters is None else parameters
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    inst = INST if inst is None else inst
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        df_ch1.to_excel(writer, sheet_name="Channel_1", index=False)
        df_ch2.to_excel(writer, sheet_name="Channel_2", index=False)
        data["df_total"].to_excel(writer, sheet_name="Total", index=False)
        data["i1_loops"].to_excel(writer, sheet_name="I1_Loops", index=False)
        data["i2_loops"].to_excel(writer, sheet_name="I2_Loops", index=False)
        build_params_table(channels=channels, inst=inst, parameters=parameters, segarb_options=segarb_options).to_excel(writer, sheet_name="Parameters", index=False)
    return output_path


# Merge params_override with local params, then acquire, analyze and save this PV2 run.
# preview_only=True previews only; acquisition returns parameters, accepted ranges and output paths; data is in the workbook.
def run_test(
    params_override=None,
    *,
    channels=None,
    inst=None,
    preview_only=None,
    save_dir=None,
    segarb_options=None,
):
    """Run PV2 and save a workbook, polarization loops, and an I2-V figure."""
    parameters = merge_parameters(params, params_override)
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    ch1, ch2 = channels
    inst = INST if inst is None else inst
    preview_only = PREVIEW_ONLY if preview_only is None else preview_only
    save_dir = SAVE_DIR if save_dir is None else Path(save_dir)
    segarb_options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)

    if preview_only:
        return {"preview": preview_waveform(channels=channels, parameters=parameters), "output_path": None, "params": dict(parameters), "accepted_current_ranges": {}}

    fname_base = build_fname_base(parameters=parameters, save_dir=save_dir)
    with PMUSession(inst, channels=(ch1, ch2)) as session:
        Q = session.query
        print("Running PV2...")
        df_ch1, df_ch2 = acquire_with_auto_range(Q, channels=channels, parameters=parameters, segarb_options=segarb_options)
        data = analyze_pv2(df_ch1, df_ch2, channels=channels, parameters=parameters)
        workbook_path = save_pv2_workbook(
            f"{fname_base}.xlsx",
            df_ch1,
            df_ch2,
            data,
            channels=channels,
            inst=inst,
            parameters=parameters,
            segarb_options=segarb_options,
        )

        fig_i2, ax_i2 = plt.subplots(figsize=(6, 5))
        ax_i2.plot(
            data["i2_delay"]["Voltage"],
            data["i2_delay"]["Polarization"],
            "b-",
            label=f"Delay {parameters['delay_time'] * 1e3:g} ms",
        )
        ax_i2.plot(
            data["i2_no_delay"]["Voltage"],
            data["i2_no_delay"]["Polarization"],
            "c-",
            label="No delay",
        )
        ax_i2.set_xlabel("Voltage (V)")
        ax_i2.set_ylabel("Polarization (uC/cm^2)")
        ax_i2.set_title("PV2 Loop from I2")
        ax_i2.legend()
        ax_i2.grid(alpha=0.3)
        fig_i2.tight_layout()
        i2_plot_path = Path(f"{fname_base}_i2.png")
        fig_i2.savefig(i2_plot_path, dpi=300)
        plt.close(fig_i2)


        # Reuse measured device voltage and the I2 polarity used for polarization.
        # Keep acquisition order so the forward/return branches remain connected.
        fig_iv, ax_iv = plt.subplots(figsize=(6, 5))
        try:
            for key, color, label in (
                ("i2_delay", "tab:blue", f"Delay {parameters['delay_time'] * 1e3:g} ms"),
                ("i2_no_delay", "tab:orange", "No delay"),
            ):
                loop = data[key]
                ax_iv.plot(loop["Voltage"], loop["Current"], color=color,
                           linewidth=1.2, label=label)
            ax_iv.set_xlabel(f"V{ch1} - V{ch2} (V)")
            ax_iv.set_ylabel(f"-I{ch2} (A)")
            ax_iv.set_title("PV2 I2-V (sign-corrected)")
            ax_iv.ticklabel_format(axis="y", style="sci", scilimits=(0, 0))
            ax_iv.legend()
            ax_iv.grid(alpha=0.3)
            fig_iv.tight_layout()
            i2_iv_plot_path = Path(f"{fname_base}_i2_v.png")
            fig_iv.savefig(i2_iv_plot_path, dpi=300)
        finally:
            plt.close(fig_iv)

        print(f"Saved PV2 workbook: {workbook_path.resolve()}")
        print(f"Saved PV2 I2 loop: {i2_plot_path.resolve()}")
        print(f"Saved PV2 I2-V: {i2_iv_plot_path.resolve()}")
        print("PV2 complete.")
    result = {"output_path": workbook_path, "i2_iv_plot_path": i2_iv_plot_path}
    result.update(params=dict(parameters), accepted_current_ranges={key: parameters[key] for key in ("Irange1", "Irange2")})
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options}
    return result


if __name__ == "__main__":
    run_test()
