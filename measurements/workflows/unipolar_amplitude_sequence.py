"""Ordered same-side PMU reads; amplitudes are a history, not independent tests."""
from pathlib import Path
import sys
import time
import math
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
for root in (REPO_ROOT, REPO_ROOT / "src"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
import pandas as pd
import matplotlib.pyplot as plt
from measurements.pmu.fe_cap import normaltriangle, halfpund
from keithley4200.output import reserve_output_stem, measurement_name, saved_at
from keithley4200.parameter_defaults import remember_current_ranges

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)
PEAK_VOLTAGES = [4.0, 5.0, 6.0]  # Explicit order; negative values select the other side.
READ_MODE = "normaltriangle"  # "normaltriangle" (one pulse) or "halfpund" (two).
TIMING_MODE = "fixed_rise_time"  # Or "fixed_slew_rate".
SLEW_RATE_V_PER_S = 20000.0
WAIT_S = 0.0  # Additional software wait AFTER saving; outputs are off.
AUTO_RANGE = False  # True may replay EACH amplitude, changing the device history.
PERSIST_RANGES = True  # Auto results update this workflow's params, not the reader file.
STOP_ON_CLIPPING = True
PREVIEW_ONLY = True
SAVE_DIR = REPO_ROOT / "data" / "UnipolarAmplitude"
params = dict(Vp=4.0, rise_time=250e-6, delay_time=1e-3, offset=0.0,
              offset_ramp_time=100e-6, area_cm2=3.141592653589793*(20e-4)**2,
              Irange1=1e-5, Irange2=1e-5)
SEGARB_OPTIONS = dict(ENABLE_CONNECTION_COMP=False, ENABLE_LOAD_CONFIG=True,
                      LOAD_RESISTANCE=1e6, ENABLE_LLEC=False)


def build_plan(peaks, parameters, timing_mode, slew_rate):
    if timing_mode not in ("fixed_rise_time", "fixed_slew_rate"):
        raise ValueError("Unknown timing mode.")
    if not peaks or any(not math.isfinite(v) or v == 0 for v in peaks):
        raise ValueError("Supply finite, nonzero peak voltages in execution order.")
    if timing_mode == "fixed_slew_rate" and (not math.isfinite(slew_rate) or slew_rate <= 0):
        raise ValueError("Slew rate must be finite and positive.")
    plan = []
    for v in peaks:
        p = {**parameters, "Vp": v}
        if timing_mode == "fixed_slew_rate":
            p["rise_time"] = abs(v)/slew_rate
        plan.append(p)
    return plan


def run_test(*, peak_voltages=None, params_override=None, read_mode=None,
             timing_mode=None, slew_rate=None, wait_s=None, auto_range=None,
             persist_ranges=None, stop_on_clipping=None, preview_only=None,
             save_dir=None, inst=None, channels=None, segarb_options=None):
    mode = READ_MODE if read_mode is None else read_mode
    if mode not in ("normaltriangle", "halfpund"):
        raise ValueError("read_mode must be normaltriangle or halfpund.")
    reader = normaltriangle if mode == "normaltriangle" else halfpund
    p = {**params, **(params_override or {})}
    timing = TIMING_MODE if timing_mode is None else timing_mode
    plan = build_plan(list(PEAK_VOLTAGES if peak_voltages is None else peak_voltages), p,
                      timing, SLEW_RATE_V_PER_S if slew_rate is None else slew_rate)
    wait = WAIT_S if wait_s is None else wait_s
    if not math.isfinite(wait) or wait < 0:
        raise ValueError("wait_s must be finite and nonnegative.")
    channels = CHANNELS if channels is None else channels
    for item in plan:
        reader.make_sequence_configs(parameters=item, channels=channels)
    preview = PREVIEW_ONLY if preview_only is None else preview_only
    if preview:
        return [reader.run_test(item, channels=channels, preview_only=True) for item in plan]
    auto = AUTO_RANGE if auto_range is None else auto_range
    persist = PERSIST_RANGES if persist_ranges is None else persist_ranges
    stop = STOP_ON_CLIPPING if stop_on_clipping is None else stop_on_clipping
    directory = SAVE_DIR if save_dir is None else Path(save_dir)
    stem = reserve_output_stem(directory, measurement_name("UnipolarAmplitude", plan[0]["Vp"], mode))
    rows, curves, results = [], [], []
    ranges = {key: p[key] for key in ("Irange1", "Irange2")}
    previous_end = None
    for index, item in enumerate(plan, 1):
        item.update(ranges)
        started = time.monotonic()
        row = dict(step=index, time=saved_at(), Vp=item["Vp"], rise_time=item["rise_time"],
                   read_mode=mode, auto_range=auto, extra_wait_s=wait, timing_mode=timing,
                   start_gap_s=None if previous_end is None else started-previous_end,
                   status="started", parameters=repr(item))
        rows.append(row)
        pd.DataFrame(rows).to_csv(f"{stem}_summary.csv", index=False)
        try:
            result = reader.run_test(item, channels=channels, inst=INST if inst is None else inst,
                preview_only=False, save_dir=directory,
                segarb_options={**SEGARB_OPTIONS, **(segarb_options or {})},
                auto_range=auto, persist_ranges=False, record_attempts=True)
            results.append(result)
            ranges = result["accepted_current_ranges"]
            if auto and persist:
                remember_current_ranges(params, ranges, __file__)
            used = result["params"]
            clipped = any(a["action"] in ("increase", "keep_max") for a in used["range_assessments"].values())
            row.update(status="clipped" if clipped else "complete", execution_count=used["execution_count"],
                       applied_pulses=used["execution_count"]*(1 if mode == "normaltriangle" else 2), **ranges)
            frame = pd.read_excel(result["output_path"], sheet_name="Analysis")
            curves.append((f"{index}: {item['Vp']:g} V", frame))
            if clipped and stop:
                raise RuntimeError("Possible clipping: raw data saved; sequence stopped without replay.")
        except Exception as exc:
            if row["status"] == "started":
                row["status"] = "failed"
            row["error"] = str(exc)
            raise
        finally:
            row["finished_at"] = saved_at()
            previous_end = time.monotonic()
            pd.DataFrame(rows).to_csv(f"{stem}_summary.csv", index=False)
        if index < len(plan):
            time.sleep(wait)
    for column, ylabel, suffix in (("Polarization", "Delta polarization (uC/cm^2)", "i2"),
                                  ("Current" if mode == "normaltriangle" else "DiffCurrent", "Current I2 (A)", "iv")):
        fig, ax = plt.subplots(figsize=(7,5))
        for label, frame in curves:
            ax.plot(frame.Voltage, frame[column], label=label)
        ax.set(xlabel="Voltage (V)", ylabel=ylabel); ax.legend(); ax.grid(alpha=.3)
        fig.tight_layout(); fig.savefig(f"{stem}_{suffix}.png", dpi=200); plt.close(fig)
    return {"results": results, "summary_path": Path(f"{stem}_summary.csv")}


if __name__ == "__main__":
    run_test()
