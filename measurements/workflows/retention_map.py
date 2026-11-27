# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.
"""Map retention voltage and delays by calling retentionPV / retentionPUND.

Edit the configuration below, preview, then set PREVIEW_ONLY=False to acquire.
Waveforms, split execution, integration and individual saves stay in the readers.
"""

from datetime import datetime
from itertools import product
import math
from pathlib import Path
import sys
import time

import matplotlib.pyplot as plt
import pandas as pd

REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents
                 if (parent / "pyproject.toml").is_file())
for path in (REPO_ROOT / "src", REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.measurement_parameters import merge_parameters
from keithley4200.output import reserve_summary_stem, save_summary_workbook
from keithley4200.parameter_defaults import remember_current_ranges
from measurements.pmu.fe_cap import retentionPV, retentionPUND
from measurements.pmu.fe_cap._retention import validate_plan

# =============================================================================
# USER CONFIGURATION
# =============================================================================

# Loop order: voltage -> test type (PV, then PUND) -> timing combination; list order is kept.
# Vp sets BOTH preset and read amplitude; a negative Vp reverses all polarities.
VP_VALUES = [-5.0]
RUN_PV = True
RUN_PUND = True
PV_DELAY_VALUES_S = [1e-4, 1e-3, 1e-2, 1e-1, 0.5, 1.0, 10.0, 50, 100, 500]

# PUND timing mode: edit only the group of the selected mode; the other groups are not used.
PUND_DELAY_MODE = "linked"  # linked: equal values; pairs: given combinations; grid: all combinations.

# linked only: each t gives preset_delay=t and interval=t; a single list to maintain.
PUND_DELAY_VALUES_S = [1e-4, 1e-3, 1e-2, 1e-1, 0.5, 1.0, 10.0, 50, 100, 500]

# pairs only: each row is one (preset_delay, interval) in s, run in row order.
PUND_DELAY_PAIRS_S = [
    (1e-3, 1e-3),
    (0.1, 1e-3),
    (1.0, 1e-3),
    (10.0, 1e-3),
]

# grid only: preset_delay is the outer loop, interval the inner loop; 7 × 7 gives 49 combinations.
PUND_PRESET_DELAY_VALUES_S = [1e-3, 1e-2, 1e-1, 0.5, 1.0, 10.0, 100]
PUND_INTERVAL_VALUES_S = [1e-3, 1e-2, 1e-1, 0.5, 1.0, 10.0, 100]
# PV delay: preset end -> first PV loop; the two read loops are continuous.
# PUND preset delay: preset end -> P. Interval: P->U, U->N and N->D.
# Zero omits the hold. Existing readers split delays >=0.5 s into output-off
# host waits; shorter holds use driven 0 V. Actual timing is in ExecutionTiming.
# A long PUND interval splits every pulse, so even a short preset wait then
# becomes host timed and can overrun its requested duration.

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
SAVE_ROOT = Path("data/workflows/retention_map")
DEVICE_AREA_CM2 = math.pi * (15e-4) ** 2  # R20: circular electrode, radius 15 um.

# No Vp/delay fields here: the lists above supply those values at every point.
PV_BASE_PARAMS = {
    "rise_time": 2.5e-4,  # One 0->Vp ramp; 1 kHz triangle before adding waits.
    "offset": 0.0,  # Existing retention readers require zero offset.
    "area_cm2": DEVICE_AREA_CM2,  # Electrode area, cm², for current/polarization density
    "Irange1": 1e-05,  # CH1 current measurement range, A (not compliance)
    "Irange2": 1e-05,  # CH2 current measurement range, A (not compliance)
}
PUND_BASE_PARAMS = {
    "rise_time": 2.5e-4,  # Ramp time from offset to the peak, s
    "offset_ramp_time": 1e-4,  # Ramp time from 0 V to offset, s
    "offset": 0.0,  # DC offset added to the whole waveform, V
    "area_cm2": DEVICE_AREA_CM2,  # Electrode area, cm², for current/polarization density
    "Irange1": 1e-05,  # CH1 current measurement range, A (not compliance)
    "Irange2": 1e-05,  # CH2 current measurement range, A (not compliance)
}
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e3,
    "ENABLE_LLEC": False,
}

PREVIEW_ONLY = False
AUTO_RANGE_PRESET = True
# True: each point can add isolated preset probes, then restarts its formal
# preset + read. Formal reads are not replayed. False: use fixed current ranges.
# Accepted ranges carry forward per reader and are written into its defaults
# AND this workflow's corresponding BASE_PARAMS, as in the existing PV/PUND map.
STOP_ON_ERROR = True
# If False, a failed point has unknown applied ranges; the next point starts
# from the last successfully returned ranges (and probes again if auto is on).
SETTLE_TIME_S = 0.1  # Extra host wait BETWEEN complete tests, not retention time.


def build_pund_timings(mode, *, delays=None, pairs=None, preset_delays=None, intervals=None):
    """Expand only the selected timing mode; preserve order and repetitions."""
    def values(source, label):
        if source is None or isinstance(source, (str, bytes)):
            raise ValueError(f'{label} must be a nonempty list')
        result = list(source)
        if not result:
            raise ValueError(f'{label} must not be empty')
        return result

    def seconds(value):
        if isinstance(value, bool):
            raise ValueError('PUND delays must be finite, nonnegative seconds')
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError('PUND delays must be finite, nonnegative seconds')
        return number

    if mode == 'linked':
        selected = [(t, t) for t in values(delays, 'PUND_DELAY_VALUES_S')]
    elif mode == 'pairs':
        selected = []
        for pair in values(pairs, 'PUND_DELAY_PAIRS_S'):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError('Each PUND delay pair must be (preset_delay, interval)')
            selected.append(pair)
    elif mode == 'grid':
        selected = product(values(preset_delays, 'PUND_PRESET_DELAY_VALUES_S'),
                           values(intervals, 'PUND_INTERVAL_VALUES_S'))
    else:
        raise ValueError('PUND_DELAY_MODE must be linked, pairs or grid')
    return [dict(preset_delay=seconds(p), delay_time=seconds(t)) for p, t in selected]


def build_plan(vp_values, pv_delays, pund_preset_delays=None, pund_intervals=None, *,
               run_pv, run_pund, pv_params, pund_params, channels, auto_range,
               pund_delay_mode='grid', pund_delays=None, pund_delay_pairs=None):
    """Validate before acquisition. Legacy positional PUND axes retain grid mode."""
    if not run_pv and not run_pund:
        raise ValueError("Enable RUN_PV and/or RUN_PUND.")
    if len(channels) != 2 or len(set(channels)) != 2:
        raise ValueError("Two distinct PMU channels are required.")
    voltages = list(vp_values)
    if not voltages or any(not math.isfinite(float(v)) or float(v) == 0 for v in voltages):
        raise ValueError("VP_VALUES must contain finite, nonzero voltages.")
    tests = []
    if run_pv:
        tests.append(("PV", retentionPV, pv_params,
                      [dict(delay_time=float(t)) for t in pv_delays]))
    if run_pund:
        tests.append(("PUND", retentionPUND, pund_params,
                      build_pund_timings(pund_delay_mode, delays=pund_delays, pairs=pund_delay_pairs,
                                         preset_delays=pund_preset_delays, intervals=pund_intervals)))
    plan = []
    for voltage in voltages:
        for name, module, base, delays in tests:
            if not delays:
                raise ValueError(f"{name}: enabled delay lists must not be empty.")
            for timing_index, timing in enumerate(delays, 1):
                parameters = merge_parameters(module.params, base)
                parameters.update(Vp=float(voltage), **timing)
                stages = module.make_retention_plan(channels=channels, parameters=parameters)
                validate_plan(stages, channels, parameters)
                if auto_range:
                    probe = module.make_preset_range_configs(channels=channels, parameters=parameters)
                    validate_plan([dict(label="PresetRangeCheck", configs=probe,
                                        delay_before_s=0.0)], channels, parameters)
                plan.append(dict(test=name, parameters=parameters, stages=stages,
                                 timing_mode=pund_delay_mode if name == "PUND" else "independent",
                                 timing_case_index=timing_index))
    return plan


def run_map(*, vp_values=None, pv_delays=None, pund_preset_delays=None,
            pund_intervals=None, run_pv=None, run_pund=None, pv_params=None,
            pund_params=None, inst=None, channels=None, segarb_options=None,
            save_root=None, auto_range=None, preview_only=None,
            pund_delay_mode=None, pund_delays=None, pund_delay_pairs=None):
    """Run file defaults or explicit overrides; preview never opens a session.

    Each point starts its own preset; previous map points still affect device
    history. Changing Vp changes both writing and reading, not just writing.
    Explicit timing arguments select their mode when pund_delay_mode is omitted:
    pund_delays -> linked, pund_delay_pairs -> pairs, legacy axes -> grid.
    Conflicting active-mode arguments are rejected instead of silently ignored.
    """
    channels = (CH1, CH2) if channels is None else tuple(channels)
    inst = INST if inst is None else inst
    root = Path(SAVE_ROOT if save_root is None else save_root)
    options = {**SEGARB_OPTIONS, **(segarb_options or {})}
    auto = AUTO_RANGE_PRESET if auto_range is None else bool(auto_range)
    preview = PREVIEW_ONLY if preview_only is None else bool(preview_only)
    bases = {
        "PV": {**PV_BASE_PARAMS, **(pv_params or {})},
        "PUND": {**PUND_BASE_PARAMS, **(pund_params or {})},
    }
    pund_enabled = RUN_PUND if run_pund is None else run_pund
    selected_mode = PUND_DELAY_MODE if pund_delay_mode is None else pund_delay_mode
    if pund_enabled:
        explicit = [name for name, present in (
            ('linked', pund_delays is not None), ('pairs', pund_delay_pairs is not None),
            ('grid', pund_preset_delays is not None or pund_intervals is not None)) if present]
        if pund_delay_mode is None and len(explicit) == 1:
            selected_mode = explicit[0]
        if any(name != selected_mode for name in explicit):
            raise ValueError('Conflicting PUND timing arguments: supply only the selected mode settings')
    plan = build_plan(
        VP_VALUES if vp_values is None else vp_values,
        PV_DELAY_VALUES_S if pv_delays is None else pv_delays,
        PUND_PRESET_DELAY_VALUES_S if pund_preset_delays is None else pund_preset_delays,
        PUND_INTERVAL_VALUES_S if pund_intervals is None else pund_intervals,
        run_pv=RUN_PV if run_pv is None else run_pv,
        run_pund=pund_enabled,
        pv_params=bases["PV"], pund_params=bases["PUND"], channels=channels, auto_range=auto,
        pund_delay_mode=selected_mode,
        pund_delays=PUND_DELAY_VALUES_S if pund_delays is None else pund_delays,
        pund_delay_pairs=PUND_DELAY_PAIRS_S if pund_delay_pairs is None else pund_delay_pairs,
    )
    if not math.isfinite(SETTLE_TIME_S) or SETTLE_TIME_S < 0:
        raise ValueError("SETTLE_TIME_S must be finite and nonnegative.")
    modules = {"PV": retentionPV, "PUND": retentionPUND}
    defaults = {"PV": PV_BASE_PARAMS, "PUND": PUND_BASE_PARAMS}
    rows = []
    for index, point in enumerate(plan, 1):
        name, p, stages = point["test"], point["parameters"], point["stages"]
        rows.append(dict(
            run_index=index, test=name, status="planned", **p,
            timing_mode=point["timing_mode"], timing_case_index=point["timing_case_index"],
            requested_Irange1=p["Irange1"], requested_Irange2=p["Irange2"],
            applied_Irange1=None, applied_Irange2=None,
            preset_to_read_requested_s=p["delay_time"] if name == "PV" else p["preset_delay"],
            pund_interval_requested_s=p["delay_time"] if name == "PUND" else None,
            formal_executions=len(stages),
            execution_mode="split_execute" if len(stages) > 1 else "hardware_sequence",
            auto_range_preset=auto, inst=inst, CH1=channels[0], CH2=channels[1],
            settle_between_tests_s=SETTLE_TIME_S, **options,
        ))
    print(pd.DataFrame(rows)[["run_index", "test", "Vp", "timing_mode", "timing_case_index", "preset_to_read_requested_s",
                              "pund_interval_requested_s", "formal_executions"]].to_string(index=False))
    print(f"{len(plan)} formal tests; preset range probes are {'enabled (extra pulses)' if auto else 'disabled'}.")
    if preview:
        # Print every point; draw one representative waveform per execution mode
        # and test type, so a large map does not open hundreds of figure windows.
        shown = set()
        for point in plan:
            key = (point["test"], len(point["stages"]))
            if key not in shown:
                modules[point["test"]].preview_waveform(
                    parameters=point["parameters"], channels=channels, show=False,
                    title_prefix=f"Retention map: {point['test']} ({key[1]} executions)")
                shown.add(key)
        plt.show()
        return pd.DataFrame(rows)

    summary_stem, run_time = reserve_summary_stem(root, "retention_map_summary")
    summary_path = Path(f"{summary_stem}.xlsx")
    for row in rows:
        row["time"] = run_time
    save_summary_workbook(rows, summary_path)
    try:
        for point, row in zip(plan, rows):
            name = point["test"]
            parameters = dict(point["parameters"])
            # Keep accepted ranges separate from planned points; later points
            # must not restore the original static ranges from build_plan.
            parameters.update({key: bases[name][key] for key in ("Irange1", "Irange2")})
            row.update(parameters, status="running", start_time=datetime.now())
            row.update(requested_Irange1=parameters["Irange1"],
                       requested_Irange2=parameters["Irange2"])
            save_summary_workbook(rows, summary_path)
            print(f"[{row['run_index']}/{len(plan)}] retention{name}: Vp={parameters['Vp']:g} V, "
                  f"preset wait={row['preset_to_read_requested_s']:g} s")
            try:
                result = modules[name].run_test(
                    params_override=parameters, inst=inst, channels=channels,
                    segarb_options=dict(options), save_dir=root / f"retention{name}",
                    auto_range=auto, preview_only=False,
                )
                actual = result["params"]
                bases[name].update({key: actual[key] for key in ("Irange1", "Irange2")})
                accepted = result.get("accepted_current_ranges", {})
                remember_current_ranges(defaults[name], accepted, __file__, f"{name}_BASE_PARAMS")
                row.update(actual, status="ok", applied_Irange1=actual["Irange1"],
                           applied_Irange2=actual["Irange2"])
            except KeyboardInterrupt:
                row.update(status="interrupted", error="KeyboardInterrupt")
                raise
            except Exception as exc:
                row.update(status="failed", error=f"{type(exc).__name__}: {exc}")
                if STOP_ON_ERROR:
                    raise
                print(row["error"])
            finally:
                row["end_time"] = datetime.now()
                row["duration_s"] = (row["end_time"] - row["start_time"]).total_seconds()
                save_summary_workbook(rows, summary_path)
            if row["run_index"] < len(plan) and SETTLE_TIME_S:
                time.sleep(SETTLE_TIME_S)
    finally:
        save_summary_workbook(rows, summary_path)
        print(f"Saved retention map summary: {summary_path}")
    return pd.DataFrame(rows)


if __name__ == "__main__":
    run_map()
