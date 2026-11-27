# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: one NLS test; edit PARAMS, INST, CH1/CH2, SEGARB_OPTIONS and SAVE_DIR.
# Flow: PREVIEW_ONLY at the file entry point -> waveform construction -> PMU session -> run_nls_switch_test acquisition/save.
# run_nls_switch_test accepts an existing query connection and params; NLS_1C_switch_map.py handles batch runs.

"""NLS switch test helpers and standalone entrypoint."""

from pathlib import Path
import math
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

from keithley4200.pmu.preview import preview_sequence_configs
from keithley4200.output import measurement_name, reserve_output_stem, voltage_tag, time_tag, saved_at
from keithley4200.output import set_workbook_author
from keithley4200.pmu.data_processing import read_both_channels
from keithley4200.pmu.pmu_tests import execute_segARB_test, power_off_outputs, validate_segment_arb_configs
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.timing import nls_padding_time


SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e3,
    "ENABLE_LLEC": False,
}
INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
PARAMS = dict(

    Vsquare=-1,  # Signed disturb voltage relative to offset; opposite to Vp.
    Protocol="back_switch",  # "back_switch" or "remaining_read", see README



    offset=0,  # DC offset added to the whole waveform, V
    Vp=5,  # Peak voltage relative to offset, V
    Rt_p=2.5e-4,  # Ramp time of the triangular preset/read pulses (0 -> peak), s
    Delaytime=5e-4,  # Wait between pulses, s
    Rt_s=1e-7,  # Rise/fall time of the square disturb pulse, s
    TotalDelay=0.11,  # Preset fall end -> first read rise start; includes disturb (s).
    Dwell=1e-6,  # Plateau time of the square disturb pulse, s
    Irange1=1e-4,  # CH1 current measurement range, A (not compliance)
    Irange2=1e-4,  # CH2 current measurement range, A (not compliance)
    MeasureSquare=False,  # False: the square segment is not sampled (still applied)
    area_cm2=(20*1e-4)**2*3.14,  # Electrode area, cm², for current/polarization density

    
)
SAVE_DIR = Path("data/programmed/NLS_1C_switch")
PREVIEW_ONLY = True
SAVE_POINT_ANALYSIS = False  # Save an extra processed workbook and I-V/P-V PNGs per point.


# Build both NLS program/read waveforms and acquisition windows without connecting to hardware.
def make_nls_seq_configs(ch1, ch2, params):
    """Build back-switch reads; missing Protocol preserves the legacy waveform.

    back_switch: preset and both reads use Vp; disturb uses signed Vsquare
    of the opposite polarity. TotalDelay fixes preset end to first read start,
    using the legacy padding rule. Delaytime sets the baseline waits and read gap.
    Saved runs without TotalDelay retain their fixed PresetDelay/ReadDelay timing.
    Holds may be exactly zero (omitted); nonzero segments obey PMU validation.
    Legacy remaining-read files use -Vp preset and TotalDelay compensation.
    """
    if ch1 == ch2:
        raise ValueError("Select two distinct PMU channels.")
    for name in ("Rt_p", "Rt_s", "Dwell", "area_cm2"):
        if not math.isfinite(params[name]) or params[name] <= 0:
            raise ValueError(f"{name} must be finite and positive.")
    if not all(math.isfinite(params[name]) for name in ("Vp", "Vsquare", "offset")):
        raise ValueError("NLS voltage settings must be finite.")
    measure_square = params.get("MeasureSquare", True)
    offset = params["offset"]
    vp = params["Vp"]
    rt_p = params["Rt_p"]
    delay_time = params["Delaytime"]
    vsquare = params["Vsquare"]
    rt_s = params["Rt_s"]
    dwell = params["Dwell"]
    protocol = params.get("Protocol", "remaining_read")
    if protocol not in ("back_switch", "remaining_read"):
        raise ValueError("Unknown NLS Protocol.")
    back_switch = protocol == "back_switch"
    if back_switch:
        if vp == 0 or vp * vsquare > 0:
            raise ValueError("Back-switch NLS requires nonzero Vp and opposite-polarity Vsquare (or zero control).")
        if "TotalDelay" in params and any(k in params for k in ("PresetDelay", "ReadDelay")):
            raise ValueError("Choose TotalDelay or PresetDelay/ReadDelay, not both.")
        for name in (("Delaytime",) if "TotalDelay" in params else ("PresetDelay", "ReadDelay", "Delaytime")):
            if not math.isfinite(params[name]) or params[name] < 0:
                raise ValueError(f"{name} must be finite and nonnegative.")
    preset = vp if back_switch else -vp

    start_voltages = [
        0,
        0,
        offset,
        preset + offset,
        offset,
        offset,
        vsquare + offset,
        vsquare + offset,
        offset,
        offset,
        vp + offset,
        offset,
        offset,
        vp + offset,
    ]
    stop_voltages = [
        0,
        offset,
        preset + offset,
        offset,
        offset,
        vsquare + offset,
        vsquare + offset,
        offset,
        offset,
        vp + offset,
        offset,
        offset,
        vp + offset,
        offset,
    ]
    time_values = [
        rt_p,
        rt_p,
        rt_p,
        rt_p,
        delay_time,
        rt_s,
        dwell,
        rt_s,
        delay_time,
        rt_p,
        rt_p,
        delay_time,
        rt_p,
        rt_p,
    ]
    measure_square_type = 2 if measure_square else 0
    meas_types = [
        0,
        0,
        0,
        0,
        0,
        measure_square_type,
        measure_square_type,
        measure_square_type,
        0,
        2,
        2,
        0,
        2,
        2,
    ]

    if back_switch and "TotalDelay" not in params:
        time_values[4] = params["PresetDelay"]
        time_values[8] = params["ReadDelay"]
    padding = nls_padding_time(params) if "TotalDelay" in params else 0
    if padding:
        start_voltages.insert(9, offset)
        stop_voltages.insert(9, offset)
        time_values.insert(9, padding)
        meas_types.insert(9, 0)

    # Zero baseline waits are omitted on both channels; edge durations stay positive.
    keep = [i for i, duration in enumerate(time_values) if duration != 0]
    start_voltages, stop_voltages, time_values, meas_types = (
        [values[i] for i in keep]
        for values in (start_voltages, stop_voltages, time_values, meas_types)
    )
    ch1_config = (1, start_voltages, stop_voltages, time_values, meas_types)
    ch2_config = (
        1,
        [0.0] * len(time_values),
        [0.0] * len(time_values),
        time_values,
        meas_types,
    )
    configs = {ch1: [ch1_config], ch2: [ch2_config]}
    validate_segment_arb_configs(configs)
    return configs


# Preview both NLS channels from params offline; save an image if output_path is supplied.
def preview_nls_waveform(params, output_path=None, *, ch1=1, ch2=2):
    """Preview both programmed NLS channels without connecting to the PMU."""
    seq_configs = make_nls_seq_configs(ch1, ch2, params)
    return preview_sequence_configs(
        seq_configs[ch1] + seq_configs[ch2],
        output_path,
        title_prefix="NLS switch",
        channel_labels=(f"CH{ch1}", f"CH{ch2}"),
    )


def nls_timing_metadata(params):
    """Describe the commanded waits; retain historical fixed-read-delay files."""
    if "TotalDelay" in params:
        padding = nls_padding_time(params)
        return dict(PaddingDelay=padding, PresetToReadTime=params["TotalDelay"],
                    ActualPresetDelay=params["Delaytime"],
                    ActualReadDelay=params["Delaytime"] + padding)
    elapsed = params["PresetDelay"] + 2*params["Rt_s"] + params["Dwell"] + params["ReadDelay"]
    return dict(PaddingDelay=0, PresetToReadTime=elapsed,
                ActualPresetDelay=params["PresetDelay"], ActualReadDelay=params["ReadDelay"])


# Build a parameter table from this run's settings and instrument options without acquiring data.
def build_params_table(params, segarb_options):
    """Return NLS parameters and common PMU options as a two-column table."""
    rows = [{"name": name, "value": repr(value)} for name, value in params.items()]
    rows.extend(
        {"name": name, "value": repr(value)}
        for name, value in segarb_options.items()
    )
    rows.extend({"name": name, "value": repr(value)} for name, value in nls_timing_metadata(params).items())
    rows.append({"name": "saved_at", "value": saved_at()})
    return pd.DataFrame(rows)


# Execute one NLS test through the caller's query connection; save raw/analysis data and return results.
def run_nls_switch_test(
    Q,
    ch1,
    ch2,
    params,
    save_dir,
    fname_prefix=None,
    *,
    segarb_options=None,
    save_point_analysis=False,
):
    """Run one NLS switch measurement and save raw and processed outputs."""
    seq_configs = make_nls_seq_configs(ch1, ch2, params)
    if segarb_options is None:
        segarb_options = SEGARB_OPTIONS
    save_dir = Path(save_dir)
    save_dir.mkdir(parents=True, exist_ok=True)

    if fname_prefix is None:
        fname_prefix = measurement_name(
            "NLS", params["Vsquare"], "tw" + time_tag(params["Dwell"]),
            "Vr" + voltage_tag(params["Vp"]), "tr" + time_tag(params["Rt_p"]),
            ("rd" + time_tag(params["ReadDelay"]) if "TotalDelay" not in params
             else "td" + time_tag(params["TotalDelay"])),
        )
    fname_base = reserve_output_stem(save_dir, fname_prefix)

    print(
        "Running NLS switch "
        f"(Vp={params['Vp']}V, Vsquare={params['Vsquare']:.2f}V, Dwell={params['Dwell']:.1e}s)..."
    )
    current_ranges = {ch1: params["Irange1"], ch2: params["Irange2"]}
    execute_segARB_test(
        Q,
        [ch1, ch2],
        seq_configs,
        current_ranges=current_ranges,
        options=segarb_options,
    )
    df_ch1, df_ch2 = read_both_channels(Q, ch1, ch2)
    power_off_outputs(Q, (ch1, ch2))
    if df_ch1 is None or df_ch2 is None or df_ch1.empty or df_ch2.empty:
        raise ValueError("NLS switch returned empty channel data.")

    # Checkpoint raw samples before analysis, so processing failures cannot lose a run.
    from measurements.pmu.programmed.NLS_1C_switch_data import process_saved_nls, segment_windows
    excel_path = Path(f"{fname_base}.xlsx")
    with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        df_ch1.to_excel(writer, sheet_name="Raw_CH1", index=False)
        df_ch2.to_excel(writer, sheet_name="Raw_CH2", index=False)
        table = build_params_table(params, segarb_options)
        table.loc[len(table)] = ["channels", repr((ch1, ch2))]
        table.to_excel(writer, sheet_name="Parameters", index=False)
        segment_windows(seq_configs[ch1][0]).to_excel(writer, sheet_name="MeasuredSegments", index=False)
    result = process_saved_nls(excel_path, save_outputs=save_point_analysis)
    result.update(df_ch1=df_ch1, df_ch2=df_ch2, success=True, raw_path=excel_path)
    return result


if __name__ == "__main__":
    if PREVIEW_ONLY:
        preview_nls_waveform(PARAMS, ch1=CH1, ch2=CH2)
    else:
        make_nls_seq_configs(CH1, CH2, PARAMS)
        with PMUSession(INST, channels=(CH1, CH2)) as session:
            run_nls_switch_test(
                session.query,
                CH1,
                CH2,
                PARAMS,
                SAVE_DIR,
                segarb_options=SEGARB_OPTIONS,
                save_point_analysis=SAVE_POINT_ANALYSIS,
            )
