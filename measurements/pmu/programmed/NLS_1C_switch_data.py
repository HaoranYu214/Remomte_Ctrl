# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline NLS maps: infer each protocol from saved parameters, not live settings."""
from pathlib import Path
import ast
import re
import sys

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from keithley4200.analysis.fecap import analyze_triangle_edges
from keithley4200.output import reserve_output_stem, set_workbook_author

DATA_DIR = "data/programmed/NLS_1C_switch_map"  # Directory of raw NLS workbooks: one run produces the map and summary.
RAW_FILE = "data/programmed/NLS_1C_switch_map/raw"  # Saved NLS workbook containing Raw_CH1, Raw_CH2 and Parameters.
OUTPUT_DIR = None  # None saves beside the raw workbook; original files are retained.

# No need to switch Protocol here: each raw file is analysed with the Protocol saved in its Parameters sheet.
# back_switch: preset and read in the same direction, disturb opposite; also gives "reading - 0 V reference of the same Dwell".
# remaining_read: preset opposite to read, disturb in the read direction; gives "0 V reference - reading".
# Files without Protocol are treated as remaining_read; unknown names raise an error instead of guessing.
# Different protocols or test conditions in one folder are plotted separately; the raw differential integral is always kept, never made absolute or halved.
# Without a 0 V reference at the same Dwell the raw reading is still plotted and the corrected column is left empty.
PROTOCOL_DESCRIPTIONS = {
    "back_switch": "Preset/read same polarity; disturb opposite to read",
    "remaining_read": "Preset opposite to read; disturb same polarity as read",
}


def resolve_nls_protocol(value=None):
    """Only missing legacy metadata defaults to remaining_read; reject typos."""
    if value is None or (np.isscalar(value) and pd.isna(value)):
        return "remaining_read"
    if not isinstance(value, str) or value not in PROTOCOL_DESCRIPTIONS:
        raise ValueError(f"Unknown saved NLS Protocol: {value!r}.")
    return value


def parse_saved_value(value):
    """Decode literal settings and legacy numpy scalar repr without eval."""
    text = str(value)
    wrapper = re.fullmatch(r"np\.(?:float32|float64|int32|int64)\((.*)\)", text)
    if wrapper:
        text = wrapper.group(1)
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return value


def segment_windows(config):
    """Record absolute execution-time windows; last four measured edges are reads."""
    rows, elapsed = [], 0.0
    for index, (duration, mode) in enumerate(zip(config[3], config[4])):
        if mode:
            rows.append(dict(segment=index, start=elapsed, stop=elapsed + duration))
        elapsed += duration
    return pd.DataFrame(rows)


def analyze_nls(first, second, params, windows, channels=(1, 2)):
    """Use measured timestamps for segmentation and HalfPUND for aligned subtraction.

    Windows are half-open on the execution timestamp axis. Sparse or incompatible
    records fail explicitly, rather than silently guessing equal segment counts.
    Disturb measurements, when enabled, remain raw but are excluded from reads.
    """
    ch1, ch2 = channels
    if len(first) != len(second) or first.empty:
        raise ValueError("NLS channels must have equal, nonzero sample counts.")
    t = first[f"Timestamp {ch1}"].to_numpy(dtype=float)
    if not np.isfinite(t).all() or np.any(np.diff(t) < 0):
        raise ValueError("NLS timestamps must be finite and nondecreasing.")
    if len(windows) < 4:
        raise ValueError("NLS requires four measured read edges.")
    starts, stops = (np.round(windows[key].to_numpy(dtype=float), 12) for key in ("start", "stop"))
    if np.any(stops <= starts) or np.any(starts[1:] < stops[:-1]):
        raise ValueError("Invalid NLS segment windows.")
    diagnostics = dict(timestamp_method="original timestamps", raw_points=len(first), boundary_bins_omitted=0)
    if np.any(np.diff(t) == 0):
        # KXCI can print microsecond timestamps for sub-microsecond samples.
        # Average each time bin instead of inventing a higher-resolution clock.
        t2 = second[f"Timestamp {ch2}"].to_numpy(dtype=float)
        if not np.allclose(t, t2, rtol=0, atol=1e-9):
            raise ValueError("NLS channel timestamps are not aligned.")
        if not np.isfinite(first.to_numpy(dtype=float)).all() or not np.isfinite(second.to_numpy(dtype=float)).all():
            raise ValueError("Non-finite NLS samples.")
        unique = np.unique(np.round(t, 12))
        if len(unique) < 2:
            raise ValueError("Insufficient timestamp resolution for NLS reads.")
        quantum = float(np.min(np.diff(unique)))
        ticks = np.diff(unique) / quantum
        if not np.allclose(ticks, np.round(ticks), rtol=0, atol=1e-5):
            raise ValueError("Repeated timestamps do not form a consistent quantized timebase.")
        # Edge bins may combine samples on opposite slopes after rounding.
        boundary = np.concatenate([starts, stops])
        near = np.min(abs(unique[:, None] - boundary), axis=1) <= quantum/2 + 1e-12
        for channel, frame in ((ch1, first), (ch2, second)):
            frame = frame.copy()
            frame[f"Timestamp {channel}"] = np.round(frame[f"Timestamp {channel}"], 12)
            averaged = frame.groupby(f"Timestamp {channel}", as_index=False, sort=True).mean()
            averaged = averaged.loc[~near].reset_index(drop=True)
            if channel == ch1:
                first = averaged
            else:
                second = averaged
        t = first[f"Timestamp {ch1}"].to_numpy(dtype=float)
        diagnostics.update(timestamp_method="mean within quantized timestamp bins; boundary bins omitted",
                           timestamp_quantum_s=quantum, boundary_bins_omitted=int(near.sum()))
    timestamps = np.round(t, 12)
    labels = np.searchsorted(starts, timestamps, side="right") - 1
    if np.any(labels < 0) or np.any(timestamps >= stops[np.maximum(labels, 0)]):
        raise ValueError("NLS timestamps fall outside saved measurement windows.")
    edges = []
    for index in range(len(windows) - 4, len(windows)):
        positions = np.flatnonzero(labels == index)
        if len(positions) < 2:
            raise ValueError("NLS needs at least two samples on every read edge.")
        edges.append(slice(int(positions[0]), int(positions[-1]) + 1))
    # The last 4 measurement windows are the ramps of the two read pulses: first read minus second (HalfPUND style).
    result = analyze_triangle_edges(first, second, None, channels=channels,
                                    area_cm2=params["area_cm2"], subtract_second_pulse=True,
                                    edge_slices=edges, label="NLS")
    result["processing"] = {**diagnostics, "analysis_input_points": len(first)}
    return result


def process_saved_nls(raw_file, *, output_dir=None, save_outputs=True):
    """Read saved settings, preserve raw data, write one processed workbook and I2 plots."""
    source = Path(raw_file)
    with pd.ExcelFile(source) as book:
        first, second = (pd.read_excel(book, name) for name in ("Raw_CH1", "Raw_CH2"))
        table = pd.read_excel(book, "Parameters")
        params = {}
        for name, value in table[["name", "value"]].itertuples(index=False, name=None):
            params[name] = parse_saved_value(value)
        # Normalize before window reconstruction AND map grouping, so legacy
        # files and explicit remaining_read files with equal conditions agree.
        params["Protocol"] = resolve_nls_protocol(params.get("Protocol"))
        if "MeasuredSegments" in book.sheet_names:
            windows = pd.read_excel(book, "MeasuredSegments")
        else:
            # Legacy NLS files saved settings but no windows. Before TotalDelay
            # was introduced, the waveform had no extra padding segment.
            from measurements.pmu.programmed.NLS_1C_switch import make_nls_seq_configs
            if "TotalDelay" not in params and params.get("Protocol") != "back_switch":
                params["TotalDelay"] = 2*params["Delaytime"] + 2*params["Rt_s"] + params["Dwell"]
            windows = segment_windows(make_nls_seq_configs(1, 2, params)[1][0])
    inferred = tuple(int(next(c for c in frame if c.startswith("Timestamp ")).split()[-1])
                     for frame in (first, second))
    channels = tuple(params.get("channels", inferred))
    data = analyze_nls(first, second, params, windows, channels)
    if not save_outputs:
        return {**data, "params": params}
    stem = reserve_output_stem(source.parent if output_dir is None else Path(output_dir), source.stem + "_processed")
    output = Path(f"{stem}.xlsx")
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        for name, frame in {"Raw_CH1": first, "Raw_CH2": second, "Parameters": table,
                            "MeasuredSegments": windows, "Total": data["df_total"],
                            "Analysis": data["analysis"]}.items():
            frame.to_excel(writer, sheet_name=name, index=False)
        pd.DataFrame([dict(
            **data["processing"],
            Protocol=params["Protocol"],
            ProtocolDescription=PROTOCOL_DESCRIPTIONS[params["Protocol"]],
            DeltaP_I2_uC_cm2=float(data["analysis"].Polarization.iloc[-1]),
            method="timestamp windows; normalized edge-time subtraction; trapezoidal integral",
            reference="zero at first read sample; no wait or endpoint extrapolation",
            current="-I(CH2); I1 retained in Analysis", voltage="V(CH1)-V(CH2)"
        )]).to_excel(writer, sheet_name="ProcessingSummary", index=False)
    for column, ylabel, suffix in (("Polarization", "Delta polarization (uC/cm^2)", "vp"),
                                    ("DiffCurrent", "Differential current I2 (A)", "iv")):
        fig, ax = plt.subplots(figsize=(7, 5))
        for branch, group in data["analysis"].groupby("Branch", sort=False):
            ax.plot(group.Voltage, group[column], label=branch)
        ax.set(xlabel="DUT voltage V1 - V2 (V)", ylabel=ylabel,
               title=f"NLS half-PUND: {params['Protocol']}")
        ax.grid(alpha=.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(f"{stem}_{suffix}.png", dpi=200)
        plt.close(fig)
    print(f"NLS processed: {output}")
    return {**data, "params": params, "processed_path": output}


def save_nls_map(points, output_dir, *, errors=None):
    """Plot protocol-aware differential readout and retain the measured values.

    Repeats remain individual points; lines connect their means and the workbook
    records count/std. The baseline is the same-width 0 V control. Back-switch
    runs plot the direct read, plus read-minus-control separately; legacy runs
    retain baseline-minus-remaining-read. No absolute value, division by two,
    clipping or normalization to a switched fraction is applied.
    """
    points = pd.DataFrame(points).copy()
    protocols = points.get("Protocol", pd.Series(None, index=points.index, dtype=object)).map(resolve_nls_protocol)
    if protocols.nunique() != 1:
        raise ValueError("NLS maps must contain one known protocol; do not mix old and new reads.")
    protocol = protocols.iloc[0]
    points["Protocol"] = protocols
    points["ProtocolDescription"] = PROTOCOL_DESCRIPTIONS[protocol]
    back_switch = protocol == "back_switch"
    required = ["Vsquare", "Dwell", "DeltaP_I2_uC_cm2"]
    valid = np.isfinite(points[required].to_numpy(dtype=float)).all(axis=1) & (points.Dwell > 0)
    # Reference each width to the mean 0 V disturb control at that same width.
    # Keep signed values: do not clip negative results or divide by two.
    baseline = points.loc[valid & np.isclose(points.Vsquare, 0, rtol=0, atol=1e-12)].groupby("Dwell").DeltaP_I2_uC_cm2.mean()
    points["Baseline_I2_uC_cm2"] = points.Dwell.map(baseline)
    points["SwitchedDeltaP_I2_uC_cm2"] = (points.DeltaP_I2_uC_cm2 - points.Baseline_I2_uC_cm2 if back_switch
                                         else points.Baseline_I2_uC_cm2 - points.DeltaP_I2_uC_cm2)
    points["BaselineMethod"] = ("read minus" if back_switch else "baseline minus read;") + " mean 0 V disturb control at identical Dwell"
    points["CorrectionFormula"] = ("DeltaP_I2_uC_cm2 - Baseline_I2_uC_cm2" if back_switch
                                   else "Baseline_I2_uC_cm2 - DeltaP_I2_uC_cm2")
    # Vsquare is the actual SIGNED disturb voltage, even though map input lists
    # now contain magnitudes. Never reinterpret saved signs using live settings.
    points["DisturbAmplitude_V"] = points.Vsquare.abs()
    selected = points.loc[valid]
    if selected.empty:
        raise ValueError("No valid NLS map points with positive Dwell.")
    stats = selected.groupby(["Vsquare", "Dwell"], sort=True).agg(
        mean=("DeltaP_I2_uC_cm2", "mean"), std=("DeltaP_I2_uC_cm2", "std"), count=("DeltaP_I2_uC_cm2", "count"),
        Baseline_I2_uC_cm2=("Baseline_I2_uC_cm2", "mean"),
        SwitchedDeltaP_mean=("SwitchedDeltaP_I2_uC_cm2", "mean"),
        SwitchedDeltaP_std=("SwitchedDeltaP_I2_uC_cm2", "std"),
        SwitchedDeltaP_count=("SwitchedDeltaP_I2_uC_cm2", "count")).reset_index()
    stem = reserve_output_stem(output_dir, f"NLS_map_{protocol}")
    with pd.ExcelWriter(f"{stem}.xlsx", engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        points.to_excel(writer, sheet_name="Points", index=False)
        stats.to_excel(writer, sheet_name="Statistics", index=False)
        pd.DataFrame(errors or [], columns=["file", "error"]).to_excel(writer, sheet_name="Errors", index=False)
    corrected = selected.SwitchedDeltaP_I2_uC_cm2.notna().any()
    plots = [("DeltaP_I2_uC_cm2", "mean", "Read delta P from I2 (uC/cm^2)", "" if back_switch else ("_remaining" if corrected else ""))]
    if corrected:
        plots.append(("SwitchedDeltaP_I2_uC_cm2", "SwitchedDeltaP_mean",
                      "Read - baseline delta P (uC/cm^2)" if back_switch else "Baseline - read delta P (uC/cm^2)",
                      "_corrected" if back_switch else ""))
    missing = int(selected.Baseline_I2_uC_cm2.isna().sum())
    if missing:
        print(f"NLS: {missing} points lack a matching 0 V control; corrected values remain blank.")
    for column, mean_column, ylabel, suffix in plots:
        fig, ax = plt.subplots(figsize=(8, 5))
        amplitudes = np.sort(stats.Vsquare.unique())
        norm = plt.Normalize(float(amplitudes.min()), float(amplitudes.max()) if len(amplitudes) > 1 else float(amplitudes.min()) + 1)
        for amplitude, curve in stats.groupby("Vsquare", sort=True):
            line, = ax.plot(curve.Dwell, curve[mean_column], "o-", color=plt.cm.viridis(norm(amplitude)), label=f"{amplitude:g} V", markersize=3)
            raw = selected[selected.Vsquare == amplitude]
            ax.scatter(raw.Dwell, raw[column], color=line.get_color(), alpha=.45, s=15)
        ax.set(xscale="log", xlabel="Disturb dwell (s)", ylabel=ylabel,
               title=f"NLS {protocol} — lines: mean; points: individual reads")
        if len(amplitudes) <= 20:
            ax.legend(title="Signed disturb voltage", fontsize=8, ncol=2)
        else:
            fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap="viridis"), ax=ax, label="Signed disturb voltage (V)")
        ax.grid(True, which="both", alpha=.25)
        fig.tight_layout()
        fig.savefig(f"{stem}{suffix}.png", dpi=250)
        plt.close(fig)
    print(f"NLS map saved: {stem}.png ({len(selected)} valid points)")
    return {"map_path": Path(f"{stem}.png"), "summary_path": Path(f"{stem}.xlsx"), "points": points}


def process_nls_map(data_dir, *, output_dir=None):
    """Reintegrate raw workbooks in one directory, excluding processed duplicates.

    Different read/timing/area/load conditions get separate maps. Errors are
    reported and recorded; a corrupt point does not discard other acquisitions.
    """
    directory = Path(data_dir)
    if not directory.is_dir():
        raise ValueError(f"NLS data directory does not exist: {directory}")
    groups, errors = {}, []
    condition_keys = ("Protocol", "PresetDelay", "ReadDelay", "Vp", "Rt_p", "Delaytime", "TotalDelay", "Rt_s", "offset", "area_cm2",
                      "ENABLE_LOAD_CONFIG", "LOAD_RESISTANCE", "ENABLE_CONNECTION_COMP", "ENABLE_LLEC")
    for source in sorted(directory.glob("*.xlsx")):
        if source.name.startswith("~$"):
            continue
        try:
            with pd.ExcelFile(source) as book:
                if not {"Raw_CH1", "Raw_CH2", "Parameters"}.issubset(book.sheet_names):
                    continue
                if "ProcessingSummary" in book.sheet_names:
                    continue
            print(f"NLS map: reading {source.name}", flush=True)
            result = process_saved_nls(source, save_outputs=False)
            params, analysis = result["params"], result["analysis"]
            key = tuple(repr(params.get(k)) for k in condition_keys)
            row = {k: params.get(k) for k in condition_keys}
            row.update(Vsquare=float(params["Vsquare"]), Dwell=float(params["Dwell"]),
                       DeltaP_I2_uC_cm2=float(analysis.Polarization.iloc[-1]-analysis.Polarization.iloc[0]),
                       saved_at=params.get("saved_at"), file=source.name)
            row.update(result["processing"])
            groups.setdefault(key, []).append(row)
        except Exception as exc:
            errors.append(dict(file=source.name, error=str(exc)))
            print(f"NLS map skipped {source.name}: {exc}", flush=True)
    if not groups:
        raise ValueError(f"No usable raw NLS workbooks in {directory}; {len(errors)} failed.")
    destination = directory if output_dir is None else Path(output_dir)
    if len(groups) > 1:
        print(f"Different read/timing settings: saving {len(groups)} separate maps.")
    return [save_nls_map(rows, destination, errors=errors) for rows in groups.values()]


if __name__ == "__main__":
    if DATA_DIR:
        process_nls_map(DATA_DIR, output_dir=OUTPUT_DIR)
    elif not RAW_FILE:
        raise SystemExit("Set DATA_DIR for a map, or RAW_FILE for a single NLS workbook.")
    else:
        process_saved_nls(RAW_FILE, output_dir=OUTPUT_DIR)
