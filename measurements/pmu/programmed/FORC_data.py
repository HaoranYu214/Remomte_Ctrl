# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline processing of separately executed FORC curves; set RAW_FILE and run."""
from pathlib import Path
import json
import sys
import time
from openpyxl import Workbook
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents
                 if (parent / "pyproject.toml").is_file())
for path in (REPO_ROOT / "src", REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from measurements.pmu.programmed.FORC import build_params_table
from keithley4200.output import set_workbook_author
from keithley4200.pmu.forc_distribution import prepare_forc_density, plot_forc_density

RAW_FILE = "data/programmed/FORC/FORC_06.00V_to_-06.00V_r001.xlsx"  # Path to a raw workbook saved by FORC.py.
OUTPUT_DIR = None  # None writes processed results beside the raw workbook.


def _cumulative_trapezoid(current, time_values):
    current = np.asarray(current, dtype=float)
    time_values = np.asarray(time_values, dtype=float)
    if len(current) != len(time_values):
        raise ValueError("Current and time arrays must have the same length.")
    charge = np.zeros(len(current), dtype=float)
    if len(current) > 1:
        charge[1:] = np.cumsum(
            0.5 * (current[:-1] + current[1:]) * np.diff(time_values)
        )
    return charge


# Checkpoint completed FORC curves, raw data and parameters in a workbook.
def save_forc_workbook(
    output_path,
    raw_ch1_frames,
    raw_ch2_frames,
    forc_frames,
    *,
    params,
    reversal_voltages,
    segarb_options,
    extra_sheets=None,
):
    """Write raw tables and offline analysis into a separate processed workbook."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheets = {
        "Raw_CH1": pd.concat(raw_ch1_frames, ignore_index=True),
        "Raw_CH2": pd.concat(raw_ch2_frames, ignore_index=True),
        "FORC_Data": pd.concat(forc_frames, ignore_index=True),
        "Parameters": build_params_table(params, reversal_voltages, segarb_options),
        **(extra_sheets or {}),
    }
    temporary = output_path.with_name(output_path.stem + ".writing.xlsx")
    book = Workbook(write_only=True)
    set_workbook_author(book)
    for name, frame in sheets.items():
        print(f"Writing {name}: {len(frame):,} rows", flush=True)
        sheet = book.create_sheet(name)
        sheet.append(list(frame.columns))
        for row in frame.itertuples(index=False, name=None):
            sheet.append([None if pd.isna(value) else value for value in row])
    print("Compressing Excel workbook...", flush=True)
    book.save(temporary)
    temporary.replace(output_path)
    return output_path


# Save polarization and current families for FORC return branches.
def save_forc_plots(forc_data, output_stem):
    """Save return-branch polarization and current families."""
    output_stem = Path(output_stem)
    return_data = forc_data[forc_data["Branch"] == "Return"]
    curve_groups = list(return_data.groupby("CurveIndex", sort=True))
    colors = plt.cm.viridis(np.linspace(0.0, 1.0, len(curve_groups)))

    figure_p, axis_p = plt.subplots(figsize=(7, 5))
    figure_i, axis_i = plt.subplots(figsize=(7, 5))
    for color, (_curve_index, curve) in zip(colors, curve_groups):
        reversal_voltage = curve["ReversalVoltage"].iloc[0]
        label = f"Vr={reversal_voltage:g} V"
        axis_p.plot(
            curve["Voltage"],
            curve["PolarizationRelativeI2"],
            color=color,
            linewidth=1,
            label=label,
        )
        axis_i.plot(
            curve["Voltage"],
            curve["CurrentI2"],
            color=color,
            linewidth=1,
            label=label,
        )

    for axis in (axis_p, axis_i):
        axis.set_xlabel("Voltage (V)")
        axis.grid(alpha=0.3)
    axis_p.set_ylabel("Relative polarization (uC/cm^2)")
    axis_p.set_title("FORC Return Branches")
    axis_i.set_ylabel("Current I2 (A)")
    axis_i.set_title("FORC Return-Branch Current")
    if len(curve_groups) <= 12:
        axis_p.legend(fontsize=7)
        axis_i.legend(fontsize=7)

    figure_p.tight_layout()
    figure_i.tight_layout()
    polarization_path = Path(f"{output_stem}_polarization.png")
    current_path = Path(f"{output_stem}_current.png")
    figure_p.savefig(polarization_path, dpi=300)
    figure_i.savefig(current_path, dpi=300)
    plt.close(figure_p)
    plt.close(figure_i)
    return polarization_path, current_path


def process_saved_forc(raw_path, *, output_dir=None):
    """Process each execution on its own timestamp axis, allowing different rates."""
    from measurements.pmu.programmed.FORC_1excute_data import split_combined_forc_data

    started = time.perf_counter()
    raw_path = Path(raw_path)
    print(f"Reading raw workbook: {raw_path}", flush=True)
    with pd.ExcelFile(raw_path) as book:
        configuration = json.loads(pd.read_excel(book, "RunConfig").configuration_json.iloc[0])
        print("Reading Raw_CH1...", flush=True)
        first = pd.read_excel(book, "Raw_CH1")
        print(f"Reading Raw_CH2... (CH1: {len(first):,} points)", flush=True)
        second = pd.read_excel(book, "Raw_CH2")
        segments = pd.read_excel(book, "MeasuredSegments")
    if configuration.get("acquisition_mode") != "separate_executions":
        raise ValueError("Use FORC_1excute_data.py for single-execution raw workbooks.")
    params = configuration["params"]
    ch1, ch2 = configuration["channels"]
    print(f"Read complete in {time.perf_counter()-started:.1f} s. Splitting/integrating curves...", flush=True)
    report, curves = [], []
    for curve_index, metadata in segments.groupby("curve_index", sort=False):
        print(f"Processing curve {curve_index + 1}...", flush=True)
        pair = [frame.loc[frame.CurveIndex == curve_index].drop(
            columns=["CurveIndex", "ReversalVoltage"]).reset_index(drop=True)
            for frame in (first, second)]
        try:
            _, _, analyzed = split_combined_forc_data(
                *pair, metadata.to_dict("records"), params=params, ch1=ch1, ch2=ch2, report=report)
            curves.extend(analyzed)
        except ValueError as exc:
            report.append(dict(CurveIndex=curve_index, ReversalVoltage=metadata.reversal_voltage.iloc[0],
                               Status="invalid_data", Reason=str(exc)))
    destination = raw_path.parent if output_dir is None else Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    stem = destination / (raw_path.stem + "_processed")
    workbook = Path(f"{stem}.xlsx")
    data = pd.concat(curves, ignore_index=True) if curves else pd.DataFrame()
    print("Calculating FORC density...", flush=True)
    table, settings = prepare_forc_density(data, params) if curves else (
        pd.DataFrame(), {"status": "no usable curves"})
    extras = {
        "ProcessingSummary": pd.DataFrame(report),
        "ProcessingMethod": pd.DataFrame(dict(name=["segmentation", "integration"], value=[
            "saved segment windows on each execution's timestamp axis",
            "trapezoidal integral over measured timestamps; no endpoint extrapolation"])),
        "FORC_Density": table,
        "Density_Settings": pd.DataFrame([dict(name=k, value=str(v)) for k, v in settings.items()]),
    }
    # Write all sheets once, streaming rows instead of retaining millions of cells.
    save_forc_workbook(workbook, [first], [second], [data], params=params,
                       reversal_voltages=configuration["reversal_voltages"],
                       segarb_options=configuration["segarb_options"], extra_sheets=extras)
    polarization = current = density = None
    if curves:
        print("Drawing polarization/current/density plots...", flush=True)
        polarization, current = save_forc_plots(data, stem)
        density = plot_forc_density(table, settings, stem, params)
    print(f"Processing finished in {time.perf_counter()-started:.1f} s.", flush=True)
    skipped = len(report) - len(curves)
    print(f"FORC analysis: {len(curves)} curves analyzed; {skipped} skipped. Saved: {workbook.resolve()}")
    return dict(data=data, raw_workbook_path=raw_path, workbook_path=workbook,
                polarization_path=polarization, current_path=current, density_path=density,
                completed_curves=len(curves), skipped_curves=skipped, processing_summary=pd.DataFrame(report))


def main():
    if RAW_FILE is None:
        raise ValueError("Set RAW_FILE to a raw workbook saved by FORC.py.")
    return process_saved_forc(RAW_FILE, output_dir=OUTPUT_DIR)


if __name__ == "__main__":
    main()
