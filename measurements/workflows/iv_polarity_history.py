"""Independent outbound SMU ramps, with output-off intervals between ramps."""
from pathlib import Path
import sys
import importlib
import math
import time
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
for root in (REPO_ROOT, REPO_ROOT / "src"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from keithley4200.output import reserve_output_stem, saved_at, set_workbook_author
iv = importlib.import_module("measurements.smu.2terminal.segmented_voltage_sweep")

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
PEAK_VOLTAGES = [5.0, 5.0, -5.0, -5.0, -5.0, 5.0]
SEGMENT_STEP = 0.1
WAIT_S = 1.0  # Extra wait after each completed/saved ramp; NOT a peak-voltage hold.
SWEEP_CHANNEL, BIAS_CHANNEL = 1, 2
AVAILABLE_CHANNELS = (1, 2, 3, 4)
SMU_CONNECTIONS = {1: "rpm:PMU1-1", 2: "rpm:PMU1-2", 3: "direct", 4: "direct"}
DEVICE_AREA_CM2 = 3.1416*(20e-4)**2  # cm^2; circular electrode with radius 20 um.
PARAMS = dict(sweep_current_compliance=1e-3, bias_voltage=0.0,
              bias_current_compliance=1e-3, sweep_current_range="auto",
              bias_current_range="auto", hold_time=0.0, sweep_delay=0.02,
              integration="IT3", timeout_s=None)
SAVE_DIR = Path("data/workflows/iv_polarity_history")
PREVIEW_ONLY = False


def save_summary(output_paths, peak_voltages, output_stem, run_records=None):
    """Collect measured points in acquisition order; preserve unequal scan lengths."""
    paths, peaks = list(output_paths), list(peak_voltages)
    if len(paths) != len(peaks):
        raise ValueError("Provide one peak voltage for each ordered data file.")
    path = Path(f"{output_stem}_summary.xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)
    if run_records is None:
        run_records = (pd.read_excel(path, sheet_name="Runs").to_dict("records") if path.exists()
                       else [dict(step=i, peak=v) for i, v in enumerate(peaks, 1)])
    curves, combined = [], []
    run_records = [dict(record) for record in run_records]
    for index, (source, peak) in enumerate(zip(paths, peaks), 1):
        frame = pd.read_excel(source, sheet_name="PlotData")
        if frame.empty or not {"V1", "V2", "I2"} <= set(frame.columns):
            raise ValueError(f"Missing IV samples/columns in {source}.")
        settings = pd.read_excel(source, sheet_name="Parameters")
        saved_parameters = dict(zip(settings["name"], settings["value"]))
        area = float(saved_parameters["DEVICE_AREA_CM2"])
        if not math.isfinite(area) or area <= 0:
            raise ValueError(f"Invalid saved DEVICE_AREA_CM2 in {source}.")
        points = frame.copy()
        points.insert(0, "Point", np.arange(len(points)))
        points.insert(0, "TargetVoltage", peak)
        points.insert(0, "Step", index)
        points["Voltage"] = points["V1"]-points["V2"]
        points["CurrentI2"] = -points["I2"]
        points["AbsCurrentI2"] = points["I2"].abs()
        points["Area_cm2"] = area
        points["CurrentDensityI2_A_per_cm2"] = points["CurrentI2"]/area
        points["AbsCurrentDensityI2_A_per_cm2"] = points["AbsCurrentI2"]/area
        curves.append((f"{index}: 0 to {peak:g} V", points))
        for record in run_records:
            if record.get("step") == index:
                record["DEVICE_AREA_CM2"] = area
        combined.append(points)
    data = pd.concat(combined, ignore_index=True) if combined else pd.DataFrame(
        columns=["Step", "TargetVoltage", "Point", "Voltage", "CurrentI2", "AbsCurrentI2"])
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        set_workbook_author(writer.book)
        data.to_excel(writer, sheet_name="Data", index=False)
        pd.DataFrame(run_records).to_excel(writer, sheet_name="Runs", index=False)
    return curves


def process_results(output_paths, peak_voltages, output_stem):
    """Offline overlay from explicitly ordered saved files, without instrument access.

    Keep measured voltages and sample order; do not interpolate, subtract scans,
    or infer resistance at zero voltage. Call again to replot existing files.
    """
    paths, peaks = list(output_paths), list(peak_voltages)
    if not paths or len(paths) != len(peaks):
        raise ValueError("Provide one peak voltage for each ordered data file.")
    curves = save_summary(paths, peaks, output_stem)
    path = Path(f"{output_stem}_iv.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    for logarithmic, destination in ((False, path), (True, Path(f"{output_stem}_log.png"))):
        fig, ax = plt.subplots(figsize=(7, 5))
        try:
            if logarithmic:
                ax.set_yscale("log")
            for label, frame in curves:
                voltage = frame["V1"]-frame["V2"]
                current = frame["CurrentDensityI2_A_per_cm2"]
                if logarithmic:
                    current = current.abs()
                # Mask, rather than remove, invalid samples to preserve line gaps.
                valid = np.isfinite(voltage) & np.isfinite(current)
                if logarithmic:
                    valid &= current > 0
                ax.plot(voltage.where(valid), current.where(valid), label=label)
            ax.set(xlabel="V1 - V2 (V)", ylabel="|J2| (A/cm^2)" if logarithmic else "-I2 / Area (A/cm^2)",
                   title="Outbound J-V history")
            ax.legend(); ax.grid(alpha=.3, which="both"); fig.tight_layout()
            fig.savefig(destination, dpi=200)
        finally:
            plt.close(fig)
    return path


def run_test(*, peak_voltages=None, params_override=None, wait_s=None,
             segment_step=None, save_dir=None, inst=None, preview_only=None,
             sweep_channel=None, bias_channel=None, available_channels=None, smu_connections=None,
             device_area_cm2=None):
    peaks = list(PEAK_VOLTAGES if peak_voltages is None else peak_voltages)
    wait = WAIT_S if wait_s is None else wait_s
    step = SEGMENT_STEP if segment_step is None else segment_step
    if not peaks or any(not math.isfinite(v) or v == 0 for v in peaks):
        raise ValueError("Provide finite nonzero peaks in execution order.")
    if not math.isfinite(wait) or wait < 0:
        raise ValueError("wait_s must be finite and nonnegative.")
    for peak in peaks:
        if len(iv.build_points([0.0, peak], step)) > 4096:
            raise ValueError("Each ramp must fit within the 4096-point KXCI list limit.")
    p = {**PARAMS, **(params_override or {})}
    area = DEVICE_AREA_CM2 if device_area_cm2 is None else device_area_cm2
    if not math.isfinite(area) or area <= 0:
        raise ValueError("device_area_cm2 must be finite and positive.")
    directory = SAVE_DIR if save_dir is None else Path(save_dir)
    preview = PREVIEW_ONLY if preview_only is None else preview_only
    stem = None if preview else reserve_output_stem(directory, "IVPolarityHistory")
    rows, results = [], []
    for index, peak in enumerate(peaks, 1):
        row = dict(step=index, time=saved_at(), peak=peak, status="started", extra_wait_s=wait,
                   DEVICE_AREA_CM2=area,
                   stop_mode="standby/output_off; unsampled transition from endpoint", parameters=repr(p))
        rows.append(row)
        if stem:
            save_summary([r["output_path"] for r in results], peaks[:len(results)], stem, rows)
        try:
            result = iv.run_test(p, turning_points=[0.0, peak], segment_step=step,
                save_dir=directory, file_stem=f"IVHistory_{index:02d}_{'pos' if peak > 0 else 'neg'}",
                inst=INST if inst is None else inst, preview_only=preview, save_plots=False,
                sweep_channel=SWEEP_CHANNEL if sweep_channel is None else sweep_channel,
                bias_channel=BIAS_CHANNEL if bias_channel is None else bias_channel,
                available_channels=AVAILABLE_CHANNELS if available_channels is None else available_channels,
                smu_connections=SMU_CONNECTIONS if smu_connections is None else smu_connections,
                device_area_cm2=area)
            results.append(result); row["status"] = "complete"
        except Exception as exc:
            row.update(status="failed", error=str(exc)); raise
        finally:
            row["finished_at"] = saved_at()
            if stem:
                save_summary([r["output_path"] for r in results], peaks[:len(results)], stem, rows)
        if not preview and index < len(peaks):
            time.sleep(wait)
    plot_path = None if preview else process_results([r["output_path"] for r in results], peaks, stem)
    return {"results": results, "summary_path": None if preview else Path(f"{stem}_summary.xlsx"),
            "iv_plot_path": plot_path,
            "log_plot_path": None if preview else Path(f"{stem}_log.png")}


if __name__ == "__main__":
    run_test()
