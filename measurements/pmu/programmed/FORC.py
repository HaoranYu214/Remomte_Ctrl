# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: separately executed FORC curves; edit PARAMS, REVERSAL_*, INST, channels and SAVE_DIR.
# Flow: validate/build curves -> acquire each curve -> checkpoint raw data.
# Run FORC_data.py separately for integration and plotting.
# The file entry point handles PREVIEW_ONLY; main and run_forc_test both acquire data.

"""Ferroelectric first-order reversal-curve (FORC) measurement.

Each curve starts from the signed saturation voltage, moves to one
reversal voltage, and returns to starting saturation. Both moving branches are
measured. Polarization is reported relative to the common saturation
starting point; an absolute saturation-polarization offset is not assumed.
"""

from pathlib import Path
import sys
import json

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

from keithley4200.output import measurement_name, reserve_output_stem, saved_at, voltage_tag
from keithley4200.output import set_workbook_author
from keithley4200.pmu.data_processing import read_both_channels
from keithley4200.pmu.pmu_tests import execute_segARB_test, power_off_outputs
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.forc_distribution import validate_density_parameters, forc_base_voltage


INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2

PARAMS = dict(
    film_thickness_nm=None,  # Set the actual film thickness for E-Er axes; None uses V-Vr.
    density_grid_points=201,  # Grid points for the FORC density interpolation
    density_smoothing_radius=2,  # Fit up to 5 neighboring reversal curves; 1 uses up to 3.
    # Vbase is the signed starting/return level relative to offset, not the largest excursion.
    Vbase= 6,
    offset=0.0,  # DC offset added to the whole waveform, V
    # Reference time for a span of 2*abs(Vbase), not a bound on Vr.
    # Longer/asymmetric excursions take proportionally longer at the same dV/dt.
    full_sweep_time=5e-4,
    saturation_hold=5e-4,  # Hold time at the saturation voltage, s
    offset_ramp_time=1e-4,  # Ramp time from 0 V to offset, s
    Irange1=1e-5,  # CH1 current measurement range, A (not compliance)
    Irange2=1e-5,  # CH2 current measurement range, A (not compliance)
    area_cm2=(20 * 1e-4) ** 2 * np.pi,  # Electrode area, cm², for current/polarization density
)

# Do not include the signed Vbase itself: that curve would have zero outward/return
# span and therefore carries no FORC information.
# Vr values relative to offset; START/STOP are included, COUNT is the number of curves.
REVERSAL_START = 5.8
REVERSAL_STOP = -6
REVERSAL_COUNT = 60
REVERSAL_VOLTAGES = np.linspace(REVERSAL_START, REVERSAL_STOP, REVERSAL_COUNT)

SEGARB_OPTIONS = dict(
    ENABLE_CONNECTION_COMP=False,
    ENABLE_LOAD_CONFIG=True,
    LOAD_RESISTANCE=1e6,
    ENABLE_LLEC=False,
)

SAVE_DIR = Path("data/programmed/FORC")
PREVIEW_ONLY = False
# PREVIEW_ONLY = True


# Check finite reversal voltages within allowed bounds and return the FORC voltage list.
def _validated_reversal_voltages(params, reversal_voltages):
    """Return finite reversal levels on the outward side of signed starting saturation."""
    vbase = forc_base_voltage(params)

    values = np.asarray(list(reversal_voltages), dtype=float)
    if values.ndim != 1 or len(values) == 0:
        raise ValueError("reversal_voltages must contain at least one value.")
    if not np.all(np.isfinite(values)):
        raise ValueError("reversal_voltages must contain only finite values.")
    oriented = np.sign(vbase) * values
    if np.any(oriented >= abs(vbase)):
        raise ValueError("For Vbase > 0 require Vr < Vbase; for Vbase < 0 require Vr > Vbase.")
    if len(np.unique(values)) != len(values):
        raise ValueError("reversal_voltages must not contain duplicates.")
    return values


def forc_output_name(test, params, reversal_voltages):
    """Name the signed base and farthest reversal, independent of list order."""
    base = forc_base_voltage(params)
    values = _validated_reversal_voltages(params, reversal_voltages)
    endpoint = float(values[np.argmax(np.abs(values - base))])
    return measurement_name(test, base, "to", voltage_tag(endpoint))


# Validate FORC timing, current ranges, offsets and device area without hardware access.
def _validate_params(params, *, allow_zero_saturation_hold=False):
    """Validate timing, current-range, offset, and device-area parameters."""
    validate_density_parameters(params)
    _validated_reversal_voltages(params, (0.0,))
    positive_keys = (
        "full_sweep_time",
        "saturation_hold",
        "offset_ramp_time",
        "Irange1",
        "Irange2",
        "area_cm2",
    )
    for key in positive_keys:
        value = float(params[key])
        # The combined entry can omit this optional segment entirely.
        if key == "saturation_hold" and allow_zero_saturation_hold and value == 0:
            continue
        if not np.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be finite and positive.")
    if not np.isfinite(float(params["offset"])):
        raise ValueError("offset must be finite.")


# Calculate branch duration from reversal voltage to keep the same voltage ramp rate across curves.
def _branch_time(params, reversal_voltage):
    """Keep dV/dt constant for all reversal excursions."""
    vbase = forc_base_voltage(params)
    return (
        float(params["full_sweep_time"])
        * abs(vbase - float(reversal_voltage))
        / (2.0 * abs(vbase))
    )


# Build two-channel FORC configurations for each reversal voltage; curves execute separately.
def make_forc_seq_configs(
    ch1=CH1,
    ch2=CH2,
    params=PARAMS,
    reversal_voltages=REVERSAL_VOLTAGES,
):
    """Build one aligned Segment Arb sequence for every reversal voltage."""
    _validate_params(params)
    reversal_voltages = _validated_reversal_voltages(params, reversal_voltages)

    vbase = forc_base_voltage(params)
    offset = float(params["offset"])
    saturation_voltage = offset + vbase
    saturation_hold = float(params["saturation_hold"])
    offset_ramp_time = float(params["offset_ramp_time"])
    preset_time = 0.5 * float(params["full_sweep_time"])

    ch1_configs = []
    ch2_configs = []
    for sequence_id, reversal_voltage in enumerate(reversal_voltages, start=1):
        reversal_level = offset + float(reversal_voltage)
        branch_time = _branch_time(params, reversal_voltage)

        start_voltages = [
            offset,
            saturation_voltage,
            saturation_voltage,
            reversal_level,
            saturation_voltage,
        ]
        stop_voltages = [
            saturation_voltage,
            saturation_voltage,
            reversal_level,
            saturation_voltage,
            offset,
        ]
        time_values = [
            preset_time,
            saturation_hold,
            branch_time,
            branch_time,
            preset_time,
        ]
        # Measure the descending and return ramps. Measuring the descending
        # branch gives every curve the same Q=0 starting-saturation reference.
        meas_types = [0, 0, 2, 2, 0]

        # Only add real offset transitions. With offset=0 this avoids the
        # misleading 0 V platforms that the previous preview displayed.
        if not np.isclose(offset, 0.0, atol=1e-15):
            start_voltages = [0.0, *start_voltages, offset]
            stop_voltages = [offset, *stop_voltages, 0.0]
            time_values = [offset_ramp_time, *time_values, offset_ramp_time]
            meas_types = [0, *meas_types, 0]

        ch1_configs.append(
            (
                sequence_id,
                start_voltages,
                stop_voltages,
                time_values,
                meas_types,
            )
        )
        ch2_configs.append(
            (
                sequence_id,
                [0.0] * len(time_values),
                [0.0] * len(time_values),
                time_values,
                meas_types,
            )
        )
    return {ch1: ch1_configs, ch2: ch2_configs}


# Preview separate FORC waveforms offline; their placement does not imply one continuous hardware execution.
def preview_forc_waveforms(
    output_path=None,
    *,
    params=PARAMS,
    reversal_voltages=REVERSAL_VOLTAGES,
    ch1=CH1,
    ch2=CH2,
):
    """Preview every configured independent FORC run on one time axis."""
    reversal_voltages = _validated_reversal_voltages(params, reversal_voltages)
    configs = make_forc_seq_configs(
        ch1=ch1,
        ch2=ch2,
        params=params,
        reversal_voltages=reversal_voltages,
    )[ch1]
    figure, axis = plt.subplots(figsize=(16, 6))
    gap = max(float(params["offset_ramp_time"]) * 0.15, 1e-7)
    elapsed = 0.0
    annotation_stride = max(1, int(np.ceil(len(configs) / 10)))

    for index, (config, reversal_voltage) in enumerate(
        zip(configs, reversal_voltages)
    ):
        _sequence_id, starts, stops, durations, meas_types = config[:5]
        run_start = elapsed
        for start, stop, duration, measure_type in zip(
            starts,
            stops,
            durations,
            meas_types,
        ):
            next_time = elapsed + float(duration)
            axis.plot(
                [elapsed * 1e3, next_time * 1e3],
                [start, stop],
                color="tab:blue",
                linewidth=0.8,
            )
            if measure_type != 0:
                axis.plot(
                    [elapsed * 1e3, next_time * 1e3],
                    [start, stop],
                    color="tab:orange",
                    linewidth=2.2,
                )
            elapsed = next_time

        run_end = elapsed
        axis.axvline(run_start * 1e3, color="0.82", linewidth=0.45)
        if index % annotation_stride == 0 or index == len(configs) - 1:
            axis.text(
                0.5 * (run_start + run_end) * 1e3,
                float(params["offset"]) + forc_base_voltage(params) + 0.15,
                f"Vr={reversal_voltage:g}",
                rotation=90,
                ha="center",
                va="bottom",
                fontsize=7,
            )
        elapsed += gap

    axis.axvline((elapsed - gap) * 1e3, color="0.82", linewidth=0.45)
    axis.plot([], [], color="tab:blue", linewidth=1, label="Programmed voltage")
    axis.plot([], [], color="tab:orange", linewidth=2.2, label="Measured ramps")
    axis.set_xlabel("Concatenated time across separate runs (ms)")
    axis.set_ylabel("Voltage (V)")
    axis.set_title(
        f"FORC waveform preview — {len(configs)} separate runs",
        pad=55,
    )
    axis.grid(alpha=0.2)
    axis.legend(loc="lower left")
    figure.tight_layout()

    if output_path is None:
        plt.show()
        return None
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=200)
    plt.close(figure)
    print(f"Saved FORC waveform preview to {output_path}")
    return output_path


# Cumulatively integrate current over time with the trapezoidal rule, returning charge starting at zero.
# Build a parameter table from this run's settings and instrument options without acquiring data.
def build_params_table(params, reversal_voltages, segarb_options):
    rows = [{"name": name, "value": repr(value)} for name, value in params.items()]
    rows.append({"name": "REVERSAL_VOLTAGES", "value": repr(list(reversal_voltages))})
    rows.extend(
        {"name": name, "value": repr(value)}
        for name, value in segarb_options.items()
    )
    rows.append(
        {
            "name": "POLARIZATION_REFERENCE",
            "value": repr("Q=0 at the start of each starting-saturation descent"),
        }
    )
    rows.append({"name": "saved_at", "value": saved_at()})
    return pd.DataFrame(rows)


def measured_curve_segments(config, curve_index, reversal_voltage):
    """Record measured windows relative to this execution's own time origin."""
    elapsed, segments = 0.0, []
    for index, (duration, measure_type) in enumerate(zip(config[3], config[4])):
        stop = elapsed + float(duration)
        if measure_type == 2:
            segments.append(dict(curve_index=curve_index, reversal_voltage=float(reversal_voltage),
                                 branch="Descending" if not segments else "Return",
                                 segment_index=index, duration=float(duration),
                                 start_time_s=elapsed, stop_time_s=stop))
        elapsed = stop
    return segments


def save_raw_checkpoint(path, first_frames, second_frames, segments, configuration):
    """Replace the cumulative raw workbook only after the new checkpoint is complete."""
    path = Path(path)
    temporary = path.with_name(path.stem + ".checkpoint.xlsx")
    with pd.ExcelWriter(temporary, engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        pd.concat(first_frames, ignore_index=True).to_excel(writer, sheet_name="Raw_CH1", index=False)
        pd.concat(second_frames, ignore_index=True).to_excel(writer, sheet_name="Raw_CH2", index=False)
        pd.DataFrame(segments).to_excel(writer, sheet_name="MeasuredSegments", index=False)
        pd.DataFrame({"configuration_json": [json.dumps(configuration)]}).to_excel(
            writer, sheet_name="RunConfig", index=False)
        build_params_table(configuration["params"], configuration["reversal_voltages"],
                           configuration["segarb_options"]).to_excel(writer, sheet_name="Parameters", index=False)
    temporary.replace(path)
    return path


def run_forc_test(query, *, ch1=CH1, ch2=CH2, params=PARAMS,
                  reversal_voltages=REVERSAL_VOLTAGES, save_dir=SAVE_DIR,
                  segarb_options=SEGARB_OPTIONS):
    """Acquire each reversal separately; checkpoint raw data without analysis."""
    params, segarb_options = dict(params), dict(segarb_options)
    _validate_params(params)
    reversal_voltages = _validated_reversal_voltages(params, reversal_voltages)
    all_configs = make_forc_seq_configs(ch1=ch1, ch2=ch2, params=params,
                                        reversal_voltages=reversal_voltages)
    output_stem = reserve_output_stem(Path(save_dir), forc_output_name("FORC", params, reversal_voltages))
    workbook_path = Path(f"{output_stem}.xlsx")
    configuration = dict(acquisition_mode="separate_executions", params=params,
                         reversal_voltages=list(map(float, reversal_voltages)),
                         segarb_options=segarb_options, channels=[ch1, ch2], completed_curves=0)
    raw_ch1_frames, raw_ch2_frames, segments = [], [], []
    interrupted = False
    try:
        for curve_index, reversal_voltage in enumerate(reversal_voltages):
            print(f"FORC {curve_index + 1}/{len(reversal_voltages)}: Vr={reversal_voltage:g} V")
            ch1_config = (1, *all_configs[ch1][curve_index][1:])
            ch2_config = (1, *all_configs[ch2][curve_index][1:])
            try:
                execute_segARB_test(query, [ch1, ch2], {ch1: [ch1_config], ch2: [ch2_config]},
                                    current_ranges={ch1: float(params["Irange1"]), ch2: float(params["Irange2"])},
                                    options=segarb_options)
                first, second = read_both_channels(query, ch1, ch2)
            finally:
                power_off_outputs(query, (ch1, ch2))
            # Keep every returned sample, even when it cannot be analyzed later.
            for frame, frames in ((first, raw_ch1_frames), (second, raw_ch2_frames)):
                tagged = frame.copy() if frame is not None else pd.DataFrame()
                tagged.insert(0, "ReversalVoltage", float(reversal_voltage))
                tagged.insert(0, "CurveIndex", curve_index)
                frames.append(tagged)
            segments.extend(measured_curve_segments(ch1_config, curve_index, reversal_voltage))
            configuration["completed_curves"] = curve_index + 1
            save_raw_checkpoint(workbook_path, raw_ch1_frames, raw_ch2_frames, segments, configuration)
            print(f"Raw checkpoint saved: {workbook_path.resolve()}")
    except KeyboardInterrupt:
        interrupted = True
        print("FORC interrupted; previously saved raw curves remain available.")
    if not workbook_path.exists():
        raise RuntimeError("FORC ended before any raw curve was saved.")
    return dict(raw_workbook_path=workbook_path, workbook_path=workbook_path,
                completed_curves=configuration["completed_curves"], interrupted=interrupted,
                status="interrupted" if interrupted else "raw_saved")


# Create a PMU session and acquire via run_forc_test; the file entry point selects preview or measurement.
def main():
    with PMUSession(INST, channels=(CH1, CH2)) as session:
        run_forc_test(session.query)


if __name__ == "__main__":
    if PREVIEW_ONLY:
        preview_forc_waveforms()
    else:
        main()
