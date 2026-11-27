"""Negative preset, independent retention wait, then eight PUNDPUND triangles."""
from pathlib import Path
import sys
import math
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
for root in (REPO_ROOT, REPO_ROOT / "src"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
from measurements.pmu.fe_cap import PUNDPUND, retentionPUND
from measurements.pmu.fe_cap._retention import (
    execute_plan, validate_plan, save_raw, preview_plan, find_preset_ranges, check_formal_ranges,
    SPLIT_DELAY_THRESHOLD_S)
from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from keithley4200.output import measurement_name, reserve_output_stem, time_tag, set_workbook_author
from keithley4200.pmu.session import PMUSession
from keithley4200.parameter_defaults import remember_current_ranges
from keithley4200.analysis.fecap import allocate_segment_slices

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
params = dict(Vp=4.0, rise_time=250e-6,
              preset_delay=1.0,  # Preset end to pulse 1; >=0.5 s uses a host output-off wait.
              delay_time=1e-3,  # Fixed spacing inside the eight read pulses; zero is allowed.
              offset=0.0, offset_ramp_time=100e-6,
              area_cm2=3.1416*(20e-4)**2, Irange1=1e-5, Irange2=1e-5)
SEGARB_OPTIONS = dict(ENABLE_CONNECTION_COMP=False, ENABLE_LOAD_CONFIG=True,
                      LOAD_RESISTANCE=1e6, ENABLE_LLEC=False)
SAVE_DIR = REPO_ROOT / "output" / "retentionPUNDPUND"
PREVIEW_ONLY = True
AUTO_RANGE_PRESET = True  # Extra isolated presets precede a fresh formal preset; never retry readout.


def make_retention_plan(*, channels=None, parameters=None):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    # Keep all eight read pulses together; a long internal delay is a different experiment.
    if not math.isfinite(p["delay_time"]) or not 0 <= p["delay_time"] < SPLIT_DELAY_THRESHOLD_S:
        raise ValueError("delay_time must be >=0 and <0.5 s; use preset_delay for long retention waits.")
    read = PUNDPUND.make_sequence_configs(parameters={**p, "enable_prepost": False}, channels=channels)
    gap = retentionPUND.preset_delay(p)
    configs = {}
    skip = 2 if p["delay_time"] > 0 else 1
    for ch in channels:
        cfg = read[ch][0]
        amplitude = -p["Vp"] if ch == channels[0] else 0.
        configs[ch] = [(1,
            [0., 0., amplitude, 0.] + cfg[1][skip:],
            [0., amplitude, 0., 0.] + cfg[2][skip:],
            [p["offset_ramp_time"], p["rise_time"], p["rise_time"], gap] + cfg[3][skip:],
            [0, 2, 2, 0] + cfg[4][skip:])]
    return retentionPUND.plan_with_preset(configs, 3, 3, p, "PUNDPUND")


def make_preset_range_configs(*, channels=None, parameters=None):
    return retentionPUND.make_preset_range_configs(channels=channels, parameters=params if parameters is None else parameters)


def build_fname_base(*, parameters=None, save_dir=None):
    p = params if parameters is None else parameters
    return reserve_output_stem(SAVE_DIR if save_dir is None else save_dir,
        measurement_name("retentionPUNDPUND", p["Vp"], "tr"+time_tag(p["rise_time"]),
                         "tp"+time_tag(p["preset_delay"]), "td"+time_tag(p["delay_time"])))


def build_params_table(**kwargs):
    return retentionPUND.build_params_table(**kwargs)


def preview_waveform(*, channels=None, parameters=None, show=True):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    plan = make_retention_plan(channels=channels, parameters=p)
    validate_plan(plan, channels, p)
    return preview_plan(plan, channels[0], show=show, title_prefix="retentionPUNDPUND")


def analyze_pund_triangle_diff(df_ch1, df_ch2, *, channels=None, parameters=None):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    if len(df_ch1) != len(df_ch2) or not df_ch1.Stage.equals(df_ch2.Stage):
        raise ValueError("Unequal channel lengths or stage labels.")
    if (df_ch1.Stage == "PUNDPUND").all():
        slices, _counts = allocate_segment_slices(len(df_ch1), list(range(18)), [p["rise_time"]]*18)
        start = slices[2].start
        pair = (df_ch1.iloc[start:], df_ch2.iloc[start:])
    else:
        pair = tuple(df.loc[df.Stage == "PUNDPUNDReadout"] for df in (df_ch1, df_ch2))
    return PUNDPUND.analyze_pundpund(*(df.reset_index(drop=True) for df in pair),
                                   parameters={**p, "enable_prepost": False}, channels=channels)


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
    for column, ylabel, suffix in (("Polarization", "Polarization (uC/cm^2)", "loop_i2diff"),
                                  ("DiffCurrent", "Differential current I2 (A)", "diff_iv")):
        fig, axis = plt.subplots(figsize=(7, 5))
        for index, (name, window) in enumerate(data["analysis"].groupby("Window", sort=False)):
            for part, (_, branch) in enumerate(window.groupby("Pair", sort=False)):
                axis.plot(branch.Voltage, branch[column], color=f"C{index}",
                          linestyle=("-", "--", ":")[index], label=name if part == 0 else "_nolegend_")
        axis.set(xlabel="Voltage (V)", ylabel=ylabel, title="Retention PUNDPUND")
        axis.legend(); axis.grid(alpha=.3); fig.tight_layout()
        fig.savefig(f"{fname_base}_{suffix}.png", dpi=200); plt.close(fig)
    print(f"Saved retentionPUNDPUND: {raw_path}")
    data["output_path"] = Path(raw_path)
    result = data
    result.update(params=dict(parameters), accepted_current_ranges=dict(accepted_ranges))
    result["settings"] = {"inst": inst, "channels": channels, "segarb_options": segarb_options, "auto_range": auto_range}
    return result


if __name__ == "__main__":
    run_test()
