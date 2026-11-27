# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline processing of raw workbooks acquired by FORC_1excute.py.

Set RAW_FILE and run this file to split, integrate and plot saved data.
Measurement parameters come from the workbook, not current acquisition defaults.
"""

from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd

REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents
                 if (parent / "pyproject.toml").is_file())
for path in (REPO_ROOT / "src", REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from measurements.pmu.programmed.FORC import _branch_time
from measurements.pmu.programmed.FORC_data import (
    _cumulative_trapezoid, save_forc_workbook, save_forc_plots,
)
from keithley4200.pmu.forc_distribution import save_forc_density


RAW_FILE = Path("data/programmed/FORC_1excute/FORCsingle_06.00V_r002.xlsx")  # Set to the raw .xlsx path saved by FORC_1excute.py.
OUTPUT_DIR = None  # None saves processed results beside RAW_FILE.


def _timestamp_segment_indices(first, second, metadata, *, params, ch1, ch2):
    """Assign each acquired timestamp to a programmed half-open segment window.

    Legacy raw files lack absolute windows; reconstruct them from their saved
    parameters and check segment identity/duration before using those windows.
    Never distribute a total point count proportionally or shift time origins.
    """
    if any("start_time_s" not in item or "stop_time_s" not in item for item in metadata):
        # Legacy single-execution files saved durations but no absolute windows.
        # Reconstruct only their timing; offline analysis does not build PMU commands.
        elapsed = 0.5 * float(params["full_sweep_time"])
        segment_index = 1
        if not np.isclose(float(params["offset"]), 0.0, atol=1e-15):
            elapsed += float(params["offset_ramp_time"])
            segment_index += 1
        reconstructed = []
        for saved_pair in metadata[::2]:
            hold = float(params["saturation_hold"])
            if hold > 0:
                elapsed += hold
                segment_index += 1
            duration = _branch_time(params, saved_pair["reversal_voltage"])
            for branch in ("Descending", "Return"):
                reconstructed.append(dict(segment_index=segment_index, branch=branch,
                                          duration=duration, start_time_s=elapsed,
                                          stop_time_s=elapsed + duration))
                elapsed += duration
                segment_index += 1
        if len(reconstructed) != len(metadata):
            raise ValueError("Saved FORC segment count does not match the reconstructed waveform.")
        for saved, rebuilt in zip(metadata, reconstructed):
            if (saved["segment_index"] != rebuilt["segment_index"] or
                    saved["branch"] != rebuilt["branch"] or
                    not np.isclose(saved["duration"], rebuilt["duration"], rtol=0, atol=1e-12)):
                raise ValueError("Saved FORC segments do not match the reconstructed waveform.")
        metadata = reconstructed
    t1 = first[f"Timestamp {ch1}"].to_numpy(dtype=float)
    t2 = second[f"Timestamp {ch2}"].to_numpy(dtype=float)
    if (not np.isfinite(t1).all() or not np.isfinite(t2).all() or
            np.any(np.diff(t1) <= 0) or np.any(np.diff(t2) <= 0)):
        raise ValueError("FORC timestamps must be finite and strictly increasing.")
    if not np.allclose(t1, t2, rtol=0, atol=1e-9):
        raise ValueError("FORC channel timestamps are not aligned.")
    starts = np.round([item["start_time_s"] for item in metadata], 12)
    stops = np.round([item["stop_time_s"] for item in metadata], 12)
    if np.any(stops <= starts) or np.any(starts[1:] < stops[:-1]):
        raise ValueError("Invalid/overlapping FORC acquisition windows.")
    timestamps = np.round(t1, 12)  # Suppress float arithmetic noise, not hardware-scale gaps.
    indices = np.searchsorted(starts, timestamps, side="right") - 1
    if np.any(indices < 0) or np.any(timestamps >= stops[np.maximum(indices, 0)]):
        raise ValueError("FORC timestamps fall outside the saved acquisition windows.")
    return indices


# Integrate one extracted descending/return branch for its reversal-voltage analysis.
def _analyze_curve_segments(
    descending_ch1,
    return_ch1,
    descending_ch2,
    return_ch2,
    metadata,
    *,
    params,
    ch1,
    ch2,
):
    """Integrate one exactly split descending/return pair."""
    frames = (descending_ch1, return_ch1, descending_ch2, return_ch2)
    if any(frame is None or frame.empty for frame in frames):
        raise ValueError("FORC branch returned empty data.")
    descending_count = min(len(descending_ch1), len(descending_ch2))
    return_count = min(len(return_ch1), len(return_ch2))

    voltage = np.concatenate(
        (
            descending_ch1[f"Voltage {ch1}"].to_numpy()[:descending_count]
            - descending_ch2[f"Voltage {ch2}"].to_numpy()[:descending_count],
            return_ch1[f"Voltage {ch1}"].to_numpy()[:return_count]
            - return_ch2[f"Voltage {ch2}"].to_numpy()[:return_count],
        )
    )
    current_i1 = np.concatenate(
        (
            descending_ch1[f"Current {ch1}"].to_numpy()[:descending_count],
            return_ch1[f"Current {ch1}"].to_numpy()[:return_count],
        )
    )
    current_i2 = -np.concatenate(
        (
            descending_ch2[f"Current {ch2}"].to_numpy()[:descending_count],
            return_ch2[f"Current {ch2}"].to_numpy()[:return_count],
        )
    )
    raw_time = np.concatenate(
        (
            descending_ch1[f"Timestamp {ch1}"].to_numpy()[:descending_count],
            return_ch1[f"Timestamp {ch1}"].to_numpy()[:return_count],
        )
    )
    # The two measured slopes are contiguous. Integrate the observed interval,
    # including the turnaround, without inventing samples at either endpoint.
    local_time = raw_time - raw_time[0]
    charge_i1 = _cumulative_trapezoid(current_i1, local_time)
    charge_i2 = _cumulative_trapezoid(current_i2, local_time)
    area_cm2 = float(params["area_cm2"])
    curve_index = int(metadata[0]["curve_index"])
    reversal_voltage = float(metadata[0]["reversal_voltage"])

    return pd.DataFrame(
        {
            "CurveIndex": curve_index,
            "ReversalVoltage": reversal_voltage,
            "Branch": ["Descending"] * descending_count
            + ["Return"] * return_count,
            "LocalTime": local_time,
            "RawTimestamp": raw_time,
            "Voltage": voltage,
            "CurrentI1": current_i1,
            "CurrentI2": current_i2,
            "ChargeI1": charge_i1,
            "ChargeI2": charge_i2,
            "PolarizationRelativeI1": charge_i1 / area_cm2 * 1e6,
            "PolarizationRelativeI2": charge_i2 / area_cm2 * 1e6,
        }
    )


# Split the continuous acquisition buffer into FORC curves using the waveform layout, then analyze them.
def split_combined_forc_data(
    df_ch1,
    df_ch2,
    measured_segments,
    *,
    params,
    ch1=1,
    ch2=2,
    report=None,
):
    """Split by timestamps; preserve sparse curves as raw data, exclude their analysis."""
    if df_ch1 is None or df_ch2 is None or df_ch1.empty or df_ch2.empty:
        raise ValueError("Combined FORC returned empty channel data.")
    if len(df_ch1) != len(df_ch2):
        raise ValueError(
            f"FORC channel lengths differ: CH{ch1}={len(df_ch1)}, "
            f"CH{ch2}={len(df_ch2)}."
        )

    indices = _timestamp_segment_indices(df_ch1, df_ch2, measured_segments,
                                         params=params, ch1=ch1, ch2=ch2)
    ch1_segments = []
    ch2_segments = []
    for segment_number, metadata in enumerate(measured_segments):
        segment_ch1 = df_ch1.loc[indices == segment_number].copy()
        segment_ch2 = df_ch2.loc[indices == segment_number].copy()
        for frame in (segment_ch1, segment_ch2):
            frame.insert(0, "Branch", metadata["branch"])
            frame.insert(0, "ReversalVoltage", metadata["reversal_voltage"])
            frame.insert(0, "CurveIndex", metadata["curve_index"])
        ch1_segments.append(segment_ch1)
        ch2_segments.append(segment_ch2)

    raw_ch1_frames = []
    raw_ch2_frames = []
    forc_frames = []
    for curve_index in range(len(measured_segments) // 2):
        first = 2 * curve_index
        metadata = measured_segments[first : first + 2]
        raw_ch1_frames.append(
            pd.concat(ch1_segments[first : first + 2], ignore_index=True)
        )
        raw_ch2_frames.append(
            pd.concat(ch2_segments[first : first + 2], ignore_index=True)
        )
        descending_count = len(ch1_segments[first])
        return_count = len(ch1_segments[first + 1])
        usable = min(descending_count, return_count) >= 3
        if report is not None:
            report.append(dict(CurveIndex=metadata[0]["curve_index"],
                               ReversalVoltage=metadata[0]["reversal_voltage"],
                               DescendingPoints=descending_count, ReturnPoints=return_count,
                               Status="analyzed" if usable else "insufficient_points",
                               Reason="" if usable else "At least 3 points per branch required; raw data retained."))
        if not usable:
            continue
        forc_frames.append(
            _analyze_curve_segments(
                ch1_segments[first],
                ch1_segments[first + 1],
                ch2_segments[first],
                ch2_segments[first + 1],
                metadata,
                params=params,
                ch1=ch1,
                ch2=ch2,
            )
        )
    return raw_ch1_frames, raw_ch2_frames, forc_frames


def process_saved_forc(raw_path, *, output_dir=None):
    """Analyze a saved acquisition without opening VISA or changing the raw file.

    Use saved parameters and segment metadata, never today's editable defaults.
    A separate processed workbook prevents analysis failures from destroying raw data.
    """
    raw_path = Path(raw_path)
    with pd.ExcelFile(raw_path) as book:
        configuration = json.loads(pd.read_excel(book, "RunConfig").configuration_json.iloc[0])
        first = pd.read_excel(book, "Raw_CH1")
        second = pd.read_excel(book, "Raw_CH2")
        segments = pd.read_excel(book, "MeasuredSegments").to_dict("records")
    parameters = configuration["params"]
    ch1, ch2 = configuration["channels"]
    report = []
    raw_ch1_frames, raw_ch2_frames, forc_frames = split_combined_forc_data(
        first, second, segments, params=parameters, ch1=ch1, ch2=ch2, report=report)
    if not forc_frames:
        raise ValueError("No FORC curve has at least 3 points on both branches; raw workbook unchanged.")
    forc_data = pd.concat(forc_frames, ignore_index=True)
    destination = raw_path.parent if output_dir is None else Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    output_stem = destination / (raw_path.stem + "_processed")
    workbook_path = Path(f"{output_stem}.xlsx")
    save_forc_workbook(
        workbook_path, raw_ch1_frames, raw_ch2_frames, forc_frames,
        params=parameters, reversal_voltages=configuration["reversal_voltages"],
        segarb_options=configuration["segarb_options"])
    with pd.ExcelWriter(workbook_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
        pd.DataFrame(report).to_excel(writer, sheet_name="ProcessingSummary", index=False)
        pd.DataFrame({"name": ["segmentation", "integration"],
                      "value": ["absolute timestamps within programmed acquisition windows",
                                "trapezoidal integral over observed timestamps; no endpoint extrapolation"]}).to_excel(
            writer, sheet_name="ProcessingMethod", index=False)
    skipped = sum(row["Status"] != "analyzed" for row in report)
    print(f"FORC analysis: {len(forc_frames)} curves analyzed; {skipped} sparse curves retained as raw only.")
    polarization_path, current_path = save_forc_plots(forc_data, output_stem)
    density_path = save_forc_density(forc_data, output_stem, workbook_path, parameters)
    print(f"Saved processed FORC workbook: {workbook_path.resolve()}")
    return {"data": forc_data, "raw_workbook_path": raw_path, "workbook_path": workbook_path,
            "density_path": density_path, "polarization_path": polarization_path,
            "current_path": current_path, "completed_curves": len(forc_frames),
            "processing_summary": pd.DataFrame(report), "skipped_curves": skipped,
            **configuration["layout"]}


def main():
    if RAW_FILE is None:
        raise ValueError("Set RAW_FILE to a FORC_1excute raw workbook before processing.")
    return process_saved_forc(RAW_FILE, output_dir=OUTPUT_DIR)


if __name__ == "__main__":
    main()
