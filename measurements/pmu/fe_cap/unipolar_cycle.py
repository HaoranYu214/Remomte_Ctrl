"""Repeat a same-polarity triangle without implicit readback or autoranging."""
from pathlib import Path
import sys
import json
import math
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
for root in (REPO_ROOT, REPO_ROOT / "src"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
from measurements.pmu.fe_cap import normaltriangle
from keithley4200.measurement_parameters import merge_parameters
from keithley4200.output import measurement_name, reserve_output_stem, time_tag, saved_at
from keithley4200.pmu.pmu_tests import execute_segARB_test, power_off_outputs, validate_segment_arb_configs
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.preview import preview_sequence_configs

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
params = dict(Vp=3.0, offset=0.0, rise_time=25e-6, delay_time=0.0,
              Irange1=1e-4, Irange2=1e-4)
N_CYCLES = 10000  # One 0 -> Vp -> 0 triangle is ONE cycle.
SEGARB_OPTIONS = dict(ENABLE_CONNECTION_COMP=False, ENABLE_LOAD_CONFIG=True,
                      LOAD_RESISTANCE=1e6, ENABLE_LLEC=False)
SAVE_DIR = REPO_ROOT / "data" / "UnipolarCycle"
PREVIEW_ONLY = True


def make_sequence_configs(*, parameters=None, channels=None):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    # Use the existing validation but keep offset ramp OUT of the repeated cycle.
    normaltriangle.make_sequence_configs(parameters={**normaltriangle.params, **p}, channels=channels)
    if not math.isfinite(p["Vp"]) or p["Vp"] == 0:
        raise ValueError("Vp must be finite and nonzero.")
    base, peak = p["offset"], p["offset"]+p["Vp"]
    start, stop, times = [base, peak], [peak, base], [p["rise_time"]]*2
    if p["delay_time"]:
        start.append(base); stop.append(base); times.append(p["delay_time"])
    configs = {channels[0]: [(1, start, stop, times, [0]*len(times))],
               channels[1]: [(1, [0.0]*len(times), [0.0]*len(times), times.copy(), [0]*len(times))]}
    validate_segment_arb_configs(configs)
    return configs


def run_cycle_block(query, n_cycles, *, parameters=None, channels=None, segarb_options=None):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    if isinstance(n_cycles, bool) or not isinstance(n_cycles, int) or not 1 <= n_cycles <= 10**12:
        raise ValueError("n_cycles must be an integer in 1..1e12 (KXCI loop limit).")
    configs = make_sequence_configs(parameters=p, channels=channels)
    try:
        execute_segARB_test(query, list(channels), configs,
            current_ranges={channels[0]: p["Irange1"], channels[1]: p["Irange2"]},
            seq_list={ch: [(1, n_cycles)] for ch in channels},
            options={**SEGARB_OPTIONS, **(segarb_options or {})})
    finally:
        power_off_outputs(query, channels)


def run_test(params_override=None, *, n_cycles=None, channels=None, inst=None,
             save_dir=None, preview_only=None, segarb_options=None):
    p = merge_parameters(params, params_override)
    n = N_CYCLES if n_cycles is None else n_cycles
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 10**12:
        raise ValueError("n_cycles must be an integer in 1..1e12.")
    channels = (CH1, CH2) if channels is None else tuple(channels)
    configs = make_sequence_configs(parameters=p, channels=channels)
    if PREVIEW_ONLY if preview_only is None else preview_only:
        return {"preview": preview_sequence_configs(configs[channels[0]], title_prefix=f"Unipolar: {n} cycles"),
                "output_path": None, "params": p}
    stem = reserve_output_stem(SAVE_DIR if save_dir is None else save_dir,
        measurement_name("UnipolarCycle", p["Vp"], "tr"+time_tag(p["rise_time"]),
                         "td"+time_tag(p["delay_time"]), f"cycles{n}"))
    path = Path(f"{stem}.json")
    record = dict(time=saved_at(), params=p, requested_cycles=n, completed_cycles=None,
                  status="started", channels=channels, inst=INST if inst is None else inst,
                  segarb_options={**SEGARB_OPTIONS, **(segarb_options or {})})
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    try:
        with PMUSession(record["inst"], channels=channels) as session:
            run_cycle_block(session.query, n, parameters=p, channels=channels, segarb_options=segarb_options)
        record.update(status="complete", completed_cycles=n)
    except Exception as exc:
        record.update(status="failed", error=str(exc))
        raise
    finally:
        record["finished_at"] = saved_at()
        path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return {"output_path": path, **record}


if __name__ == "__main__":
    run_test()
