# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: one continuous execution of a FORC family; edit PARAMS, REVERSAL_*, INST, channels and SAVE_DIR.
# Flow: build_combined_forc_layout -> one execution/readout -> save raw workbook.
# The file entry point handles PREVIEW_ONLY; main and run_forc_test both acquire data.

"""Run the complete ferroelectric FORC family in one PMU execution.

Unlike ``FORC.py``, this entry initializes and enables the PMU only once. The
waveform ramps from zero to starting saturation, executes every
``Vbase -> Vr -> Vbase`` reversal pair continuously, then returns to zero.
"""

from pathlib import Path
import json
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

from measurements.pmu.programmed import FORC as separate_forc
from keithley4200.output import reserve_output_stem
from keithley4200.pmu.data_processing import read_both_channels
from keithley4200.pmu.pmu_tests import (
    KXCI_DEFAULT_SAMPLE_RATE,
    KXCI_MAX_DATA_POINTS,
    MAX_SEGMENTS_PER_SEQUENCE,
    execute_segARB_test,
    power_off_outputs,
)
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.forc_distribution import validate_density_parameters, forc_base_voltage


INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2

PARAMS = dict(
    film_thickness_nm = None,  # Set the actual film thickness for E-Er axes; None uses V-Vr.
    density_grid_point = 201,  # Grid points for the FORC density interpolation
    density_smoothing_radius = 2,  # Fit up to 5 neighboring reversal curves; 1 uses up to 3.
    Vbase = 6,  # Signed starting/return level relative to offset; not an excursion limit.
    offset = 0.0,  # DC offset added to the whole waveform, V
    # Time for a complete span of 2*abs(Vbase). Every reversal ramp uses the
    # corresponding fraction, keeping dV/dt constant.
    full_sweep_time = 2.5e-4,
    saturation_hold = 0,  # Zero omits the saturation hold before each reversal.
    offset_ramp_time = 1e-4,  # Ramp time from 0 V to offset, s
    Irange1 = 1e-5,  # CH1 current measurement range, A (not compliance)
    Irange2 = 1e-5,  # CH2 current measurement range, A (not compliance)
    area_cm2 = (20 * 1e-4) ** 2 * np.pi,  # Electrode area, cm², for current/polarization density
)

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

SAVE_DIR = Path("data/programmed/FORC_1excute")
PREVIEW_ONLY = False


# Calculate branch duration from reversal voltage to keep the same voltage ramp rate across curves.
def _branch_time(params, reversal_voltage):
    return separate_forc._branch_time(params, reversal_voltage)


# Build and validate one continuous sequence containing all reversal curves and track acquisition-segment ownership.
def build_combined_forc_layout(
    ch1=CH1,
    ch2=CH2,
    params=PARAMS,
    reversal_voltages=REVERSAL_VOLTAGES,
):
    """Build and validate one sequence containing the complete FORC family."""
    separate_forc._validate_params(params, allow_zero_saturation_hold=True)
    reversal_voltages = separate_forc._validated_reversal_voltages(
        params,
        reversal_voltages,
    )
    vbase = forc_base_voltage(params)
    offset = float(params["offset"])
    saturation_voltage = offset + vbase
    saturation_hold = float(params["saturation_hold"])
    offset_ramp_time = float(params["offset_ramp_time"])
    preset_time = 0.5 * float(params["full_sweep_time"])

    starts = []
    stops = []
    durations = []
    measure_types = []
    measured_segments = []

    # Append one continuous-FORC segment; record its acquisition position and duration when metadata is supplied.
    def add_segment(start, stop, duration, measure_type, metadata=None):
        starts.append(float(start))
        stops.append(float(stop))
        durations.append(float(duration))
        measure_types.append(int(measure_type))
        if metadata is not None:
            measured_segments.append(
                {
                    **metadata,
                    "segment_index": len(durations) - 1,
                    "duration": float(duration),
                    "start_time_s": float(sum(durations[:-1])),
                    "stop_time_s": float(sum(durations)),
                }
            )

    if not np.isclose(offset, 0.0, atol=1e-15):
        add_segment(0.0, offset, offset_ramp_time, 0)
    add_segment(offset, saturation_voltage, preset_time, 0)

    for curve_index, reversal_voltage in enumerate(reversal_voltages):
        reversal_level = offset + float(reversal_voltage)
        branch_time = _branch_time(params, reversal_voltage)

        # Returning to signed Vbase from the previous curve already sets the voltage;
        # this hold supplies the same saturation dwell before every reversal.
        if saturation_hold > 0:
            add_segment(saturation_voltage, saturation_voltage, saturation_hold, 0)
        add_segment(
            saturation_voltage,
            reversal_level,
            branch_time,
            2,
            {
                "curve_index": curve_index,
                "reversal_voltage": float(reversal_voltage),
                "branch": "Descending",
            },
        )
        add_segment(
            reversal_level,
            saturation_voltage,
            branch_time,
            2,
            {
                "curve_index": curve_index,
                "reversal_voltage": float(reversal_voltage),
                "branch": "Return",
            },
        )

    add_segment(saturation_voltage, offset, preset_time, 0)
    if not np.isclose(offset, 0.0, atol=1e-15):
        add_segment(offset, 0.0, offset_ramp_time, 0)

    segment_count = len(durations)
    if segment_count > MAX_SEGMENTS_PER_SEQUENCE:
        raise ValueError(
            f"Combined FORC requires {segment_count} segments, above the "
            f"4225-PMU limit of {MAX_SEGMENTS_PER_SEQUENCE}."
        )

    measurement_time = sum(item["duration"] for item in measured_segments)
    shortest_measurement = min(item["duration"] for item in measured_segments)
    minimum_usable_sample_rate = 1.0 / shortest_measurement
    automatic_sample_rate = min(
        KXCI_DEFAULT_SAMPLE_RATE,
        KXCI_MAX_DATA_POINTS / measurement_time,
    )
    if minimum_usable_sample_rate > automatic_sample_rate:
        raise ValueError(
            "The combined FORC timing cannot satisfy both the shortest measured "
            f"segment ({shortest_measurement:g} s) and the KXCI "
            f"{KXCI_MAX_DATA_POINTS}-point limit."
        )
    estimated_samples = min(
        KXCI_MAX_DATA_POINTS,
        int(np.ceil(measurement_time * automatic_sample_rate)),
    )

    ch1_config = (1, starts, stops, durations, measure_types)
    ch2_config = (
        1,
        [0.0] * segment_count,
        [0.0] * segment_count,
        list(durations),
        list(measure_types),
    )
    return {
        "seq_configs": {ch1: [ch1_config], ch2: [ch2_config]},
        "measured_segments": measured_segments,
        "segment_count": segment_count,
        "measurement_time": measurement_time,
        "shortest_measurement": shortest_measurement,
        "minimum_usable_sample_rate": minimum_usable_sample_rate,
        "automatic_sample_rate": automatic_sample_rate,
        "estimated_samples": estimated_samples,
    }


# Return one two-channel sequence containing all reversal curves, shared by preview and acquisition.
def make_forc_seq_configs(
    ch1=CH1,
    ch2=CH2,
    params=PARAMS,
    reversal_voltages=REVERSAL_VOLTAGES,
):
    """Return the one-sequence configuration used by preview and execution."""
    return build_combined_forc_layout(
        ch1=ch1,
        ch2=ch2,
        params=params,
        reversal_voltages=reversal_voltages,
    )["seq_configs"]


# Preview the continuous, single-execution FORC waveform without hardware access.
def preview_forc_waveforms(
    output_path=None,
    *,
    params=PARAMS,
    reversal_voltages=REVERSAL_VOLTAGES,
    ch1=CH1,
    ch2=CH2,
):
    """Preview the exact continuous waveform without connecting to the PMU."""
    reversal_voltages = separate_forc._validated_reversal_voltages(
        params,
        reversal_voltages,
    )
    layout = build_combined_forc_layout(
        ch1=ch1,
        ch2=ch2,
        params=params,
        reversal_voltages=reversal_voltages,
    )
    config = layout["seq_configs"][ch1][0]
    _sequence_id, starts, stops, durations, measure_types = config[:5]
    annotation_stride = max(1, int(np.ceil(len(reversal_voltages) / 10)))
    markers = {
        item["segment_index"]: item
        for item in layout["measured_segments"]
        if item["branch"] == "Descending"
        and (
            item["curve_index"] % annotation_stride == 0
            or item["curve_index"] == len(reversal_voltages) - 1
        )
    }

    figure, axis = plt.subplots(figsize=(16, 6))
    elapsed = 0.0
    for segment_index, (start, stop, duration, measure_type) in enumerate(
        zip(starts, stops, durations, measure_types)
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
        marker = markers.get(segment_index)
        if marker is not None:
            axis.text(
                next_time * 1e3,
                float(params["offset"]) + forc_base_voltage(params) + 0.15,
                f"Vr={marker['reversal_voltage']:g}",
                rotation=90,
                ha="center",
                va="bottom",
                fontsize=7,
            )
        elapsed = next_time

    axis.plot([], [], color="tab:blue", linewidth=1, label="Programmed voltage")
    axis.plot([], [], color="tab:orange", linewidth=2.2, label="Measured ramps")
    axis.set_xlabel("Time within one PMU execution (ms)")
    axis.set_ylabel("Voltage (V)")
    axis.set_title(
        f"FORC waveform preview - one execution, "
        f"{len(reversal_voltages)} curves, {layout['segment_count']} segments",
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
    print(f"Saved single-execution FORC preview to {output_path}")
    return output_path


# Execute the FORC family once and save unmodified channel data with run settings.
def run_forc_test(
    query,
    *,
    ch1=CH1,
    ch2=CH2,
    params=PARAMS,
    reversal_voltages=REVERSAL_VOLTAGES,
    save_dir=SAVE_DIR,
    segarb_options=SEGARB_OPTIONS,
):
    """Acquire and save raw data; run FORC_1excute_data.py separately for analysis."""
    reversal_voltages = separate_forc._validated_reversal_voltages(
        params,
        reversal_voltages,
    )
    layout = build_combined_forc_layout(
        ch1=ch1,
        ch2=ch2,
        params=params,
        reversal_voltages=reversal_voltages,
    )
    print(
        f"Running {len(reversal_voltages)} FORCs in one execution: "
        f"{layout['segment_count']} segments, "
        f"{layout['measurement_time'] * 1e3:.3f} ms measured, "
        f"KXCI automatic rate up to "
        f"{layout['automatic_sample_rate'] / 1e6:.4g} MSa/s "
        f"({layout['estimated_samples']} points/channel maximum)."
    )

    current_ranges = {
        ch1: float(params["Irange1"]),
        ch2: float(params["Irange2"]),
    }
    try:
        execute_segARB_test(
            query,
            [ch1, ch2],
            layout["seq_configs"],
            current_ranges=current_ranges,
            options=segarb_options,
        )
        df_ch1, df_ch2 = read_both_channels(query, ch1, ch2)
    finally:
        power_off_outputs(query, (ch1, ch2))

    output_stem = reserve_output_stem(Path(save_dir), separate_forc.forc_output_name("FORCsingle", params, reversal_voltages))
    raw_path = Path(f"{output_stem}.xlsx")
    save_raw_acquisition(raw_path, df_ch1, df_ch2, params=params,
                         reversal_voltages=reversal_voltages, segarb_options=segarb_options,
                         channels=(ch1, ch2), layout=layout)
    print(f"Raw FORC data saved: {raw_path.resolve()}")
    return {"raw_workbook_path": raw_path, "workbook_path": raw_path, "status": "raw_saved"}


def save_raw_acquisition(path, first, second, *, params, reversal_voltages,
                         segarb_options, channels, layout):
    """Save unmodified channel buffers and all inputs needed for offline analysis."""
    configuration = dict(params=dict(params), reversal_voltages=list(map(float, reversal_voltages)),
                         segarb_options=dict(segarb_options), channels=list(channels),
                         layout={key: layout[key] for key in (
                             "segment_count", "automatic_sample_rate", "estimated_samples")})
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        separate_forc.set_workbook_author(writer.book)
        for name, frame in (("Raw_CH1", first), ("Raw_CH2", second)):
            (frame if frame is not None else pd.DataFrame()).to_excel(writer, sheet_name=name, index=False)
        separate_forc.build_params_table(params, reversal_voltages, segarb_options).to_excel(
            writer, sheet_name="Parameters", index=False)
        pd.DataFrame(layout["measured_segments"]).to_excel(writer, sheet_name="MeasuredSegments", index=False)
        pd.DataFrame({"configuration_json": [json.dumps(configuration)]}).to_excel(
            writer, sheet_name="RunConfig", index=False)
    return Path(path)


# Create a PMU session and acquire via run_forc_test; the file entry point selects preview or measurement.
def main():
    with PMUSession(INST, channels=(CH1, CH2)) as session:
        run_forc_test(session.query)


if __name__ == "__main__":
    if PREVIEW_ONLY:
        preview_forc_waveforms()
    else:
        main()
