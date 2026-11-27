# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.
"""Fixed-reference reads around separate HZO/LSMO conditioning experiments.

Edit the settings below, select ONE protocol, and use a fresh pad for each arm.
This file only orders existing run_test functions; waveform generation and
acquisition remain in PV2, PUND_tri, endurance and segmented_voltage_sweep.
"""

import csv
from copy import deepcopy
from datetime import datetime
import importlib
import json
import math
from pathlib import Path
import sys
import time
from uuid import uuid4

REPO_ROOT = next(p for p in Path(__file__).resolve().parents
                 if (p / "pyproject.toml").is_file())
for path in (REPO_ROOT / "src", REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


# Instrument and wiring defaults.
INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)
AVAILABLE_CHANNELS = (1, 2, 3, 4)
SMU_CONNECTIONS = {1: "rpm:PMU1-1", 2: "rpm:PMU1-2", 3: "direct", 4: "direct"}
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}

# Select the physical pad before acquisition. L20_1 already has a stress history.
SAMPLE_DIR = Path("data/workflows/FEcap_history")
DEVICE = "6-5Vendurance"  # Output folder; repeated runs reserve new measurement filenames.
DEVICE_HISTORY = ""  # Optional note when reusing a previously measured device.
# Shape choices: square, rectangle, circle. Circle uses RADIUS, not diameter.
ELECTRODE_SHAPE = "circle"
WIDTH_UM = 20.0
HEIGHT_UM = 20.0  # Only used for rectangle.
RADIUS_UM = 20.0  # Only used for circle.

PREVIEW_ONLY = False # True: print the complete plan and preview unique waveforms.
KXCI_PLOT = False
PROTOCOL = "endurance_return"
# Choices: read_control, amplitude_return, endurance_return, iv_return.
BASELINE_READS = 1
CONTROL_EXTRA_READS = 5
SETTLE_TIME_S = 1.0  # Host wait AFTER each completed call, not a timed pulse delay.

# Reference voltage and timing stay unchanged; ranges below are starting guesses.
# Existing PV2/PUND auto-ranging chooses suitable ranges and may repeat a read.
READ_VP = 5 
offsetall= 0 
# READ_VP is resolved when building each plan. Add Vp in a dictionary only
# when that measurement intentionally needs a different reference voltage.
PV2_READ = dict(rise_time=250e-6, delay_time=1e-3,
               offset=offsetall, Irange1=1e-5, Irange2=1e-5)
PUND_READ = dict(rise_time=250e-6, delay_time=1e-3,
                offset_ramp_time=100e-6, offset=offsetall,
                Irange1=1e-5, Irange2=1e-5)

# Each amplitude exposure is a complete PV2 + PUND pair, NOT one pulse.
# The sequence accumulates history on one pad; use fresh pads for dose controls.
AMPLITUDES_V = [4, 4.5, 5.0, 5.5, 6, 6.5, 7, 7.5, 8]
AMPLITUDE_RANGES = {"Irange1": 1e-5, "Irange2": 1e-5}

# Stress timing is independent of read timing. Targets are cumulative cycles.
CYCLE_PARAMS = dict(Vp=5, rise_time=25e-6, delay_time=0, offset=0.0,
                    Irange1=1e-4, Irange2=1e-4)
CYCLE_TARGETS = [1, 10, 100, 1000, 10000, 1e5,1e6,1e7]

# Each path is one existing segmented SMU run, followed immediately by a read pair.
# For polarity arms on separate pads, use e.g. [0, 4, 0] or [0, -4, 0].
IV_PATHS = [
    ("bipolar_3V", [0, 3, 0, -3, 0]),
    ("bipolar_4V", [0, 3.5, 0, -3.5, 0]),
    ("bipolar_5V", [0, 4, 0, -4, 0]),
    ("bipolar_6V", [0, 4.5, 0, -4.5, 0]),
    # ("bipolar_6.5V", [0, 6.5, 0, -6.5, 0]),
]
IV_STEP = 0.1
IV_PARAMS = {
    "sweep_current_compliance": 1e-4,  # Sweep channel compliance, A
    "bias_voltage": 0.0,  # Bias channel voltage, V
    "bias_current_compliance": 1e-4,  # Bias channel compliance, A
    "sweep_current_range": "auto",  # Sweep channel current range: "auto" or a fixed value, A
    "bias_current_range": "auto",  # Bias channel current range: "auto" or a fixed value, A
    "hold_time": 0.0,  # Hold time at the start value before the sweep, s
    "sweep_delay": 0.02,  # Delay per sweep point, s
    "integration": "IT3",  # SMU integration time: IT1 short / IT2 medium / IT3 long
    "timeout_s": None,  # Measurement timeout, s; None for no limit
}
# Accepted ranges seed the next measurement of the same type in this run.
# Range changes are recorded and do not stop the workflow.

MODULE_PATHS = {
    "PV2": "measurements.pmu.fe_cap.PV2",
    "PUND_tri": "measurements.pmu.fe_cap.PUND_tri",
    "endurance": "measurements.pmu.fe_cap.endurance",
    "IV": "measurements.smu.2terminal.segmented_voltage_sweep",
}


def device_area_cm2():
    """Calculate the active top-pad area from the selected geometry."""
    if ELECTRODE_SHAPE == "circle":
        dimensions = [RADIUS_UM]
        area_um2 = math.pi * RADIUS_UM ** 2
    elif ELECTRODE_SHAPE == "square":
        dimensions = [WIDTH_UM]
        area_um2 = WIDTH_UM ** 2
    elif ELECTRODE_SHAPE == "rectangle":
        dimensions = [WIDTH_UM, HEIGHT_UM]
        area_um2 = WIDTH_UM * HEIGHT_UM
    else:
        raise ValueError("ELECTRODE_SHAPE must be square, rectangle or circle.")
    if any(not math.isfinite(v) or v <= 0 for v in dimensions):
        raise ValueError("Electrode dimensions must be finite and positive.")
    return area_um2 * 1e-8


def build_plan(protocol=None):
    """Expand the selected protocol into explicit existing run_test calls."""
    protocol = PROTOCOL if protocol is None else protocol
    if protocol not in ("read_control", "amplitude_return", "endurance_return", "iv_return"):
        raise ValueError(f"Unknown protocol: {protocol}")
    for name, value in (("BASELINE_READS", BASELINE_READS),
                        ("CONTROL_EXTRA_READS", CONTROL_EXTRA_READS)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer.")
    if not math.isfinite(SETTLE_TIME_S) or SETTLE_TIME_S < 0:
        raise ValueError("SETTLE_TIME_S must be finite and nonnegative.")
    if len(CHANNELS) != 2 or len(set(CHANNELS)) != 2:
        raise ValueError("CHANNELS must contain two distinct channels.")
    if not DEVICE or DEVICE in (".", "..") or any(c in DEVICE for c in '/\\:'):
        raise ValueError("DEVICE must be a single folder name.")

    # A read always means PV2 followed by PUND, including baseline and return reads.
    stages = [("read", f"baseline_{i:02d}", READ_VP)
              for i in range(1, BASELINE_READS + 1)]
    if protocol == "read_control":
        stages += [("read", f"control_{i:02d}", READ_VP)
                   for i in range(1, CONTROL_EXTRA_READS + 1)]
    elif protocol == "amplitude_return":
        if not AMPLITUDES_V or any(not math.isfinite(v) or v <= 0 for v in AMPLITUDES_V):
            raise ValueError("AMPLITUDES_V must contain finite positive voltages.")
        for i, vp in enumerate(AMPLITUDES_V, 1):
            stages += [("amplitude", f"exposure_{i:02d}_{vp:g}V", vp),
                       ("read", f"return_after_exposure_{i:02d}", READ_VP)]
    elif protocol == "endurance_return":
        stages.append(("endurance", "cycling_with_fixed_reference_reads", None))
        stages.append(("read", "return_after_endurance", READ_VP))
    else:
        if not IV_PATHS:
            raise ValueError("IV_PATHS must not be empty.")
        for i, (label, points) in enumerate(IV_PATHS, 1):
            if not label or any(c in label for c in '/\\:'):
                raise ValueError("IV labels must be single folder names.")
            stages += [("IV", f"iv_{i:02d}_{label}", points),
                       ("read", f"return_after_iv_{i:02d}", READ_VP)]

    area = device_area_cm2()
    reference_pv2 = {"Vp": READ_VP, **PV2_READ, "area_cm2": area}
    reference_pund = {"Vp": READ_VP, **PUND_READ, "area_cm2": area}
    plan = []
    for index, (kind, label, value) in enumerate(stages, 1):
        folder = f"{index:02d}_{label}"
        common = dict(inst=INST, channels=CHANNELS, segarb_options=deepcopy(SEGARB_OPTIONS))
        if kind in ("read", "amplitude"):
            for name, reference in (("PV2", reference_pv2), ("PUND_tri", reference_pund)):
                parameters = deepcopy(reference)
                if kind == "amplitude":
                    parameters.update(Vp=value, **AMPLITUDE_RANGES)
                plan.append(dict(stage=folder, module=name,
                                 kwargs=dict(**deepcopy(common), params_override=parameters)))
        elif kind == "endurance":
            plan.append(dict(stage=folder, module="endurance", kwargs=dict(
                **common, cycle_params_override=deepcopy(CYCLE_PARAMS),
                pv2_params_override=deepcopy(reference_pv2), pund_params_override=deepcopy(reference_pund),
                cycle_targets=list(CYCLE_TARGETS), auto_range_readback=True)))
        else:
            plan.append(dict(stage=folder, module="IV", kwargs=dict(
                inst=INST, params_override=deepcopy(IV_PARAMS), turning_points=list(value),
                segment_step=IV_STEP, device_area_cm2=area,
                sweep_channel=CHANNELS[0], bias_channel=CHANNELS[1],
                available_channels=AVAILABLE_CHANNELS, smu_connections=deepcopy(SMU_CONNECTIONS),
                kxci_plot=KXCI_PLOT)))
    return plan


def append_log_event(path, row, *, event):
    """Append one checkpoint without replacing records from earlier devices/runs."""
    path = Path(path)
    new_file = not path.exists() or path.stat().st_size == 0
    # UTF-8 BOM on a new file lets Excel display device notes correctly.
    with path.open("a", encoding="utf-8-sig" if new_file else "utf-8", newline="") as handle:
        record = dict(row, event=event)
        writer = csv.DictWriter(handle, fieldnames=list(record))
        if new_file:
            writer.writeheader()
        writer.writerow(record)
        handle.flush()


def run_workflow(*, protocol=None, preview_only=None, modules=None, save_dir=None):
    """Preflight every call, then preview or execute it; stop on the first failure.

    Unlike older workflow entries, this function itself honors PREVIEW_ONLY.
    Save directly in the device folder; append events to the sample-level CSV.
    Failed runs are never auto-resumed.
    """
    protocol_source = "PROTOCOL" if protocol is None else "protocol argument"
    directory_source = "SAMPLE_DIR / DEVICE" if save_dir is None else "save_dir argument"
    protocol = PROTOCOL if protocol is None else protocol
    preview_only = PREVIEW_ONLY if preview_only is None else preview_only
    if not isinstance(preview_only, bool):
        raise ValueError("preview_only must be True or False.")
    plan = build_plan(protocol)
    run_dir = (Path(save_dir) if save_dir is not None else Path(SAMPLE_DIR) / DEVICE).resolve()
    print(f"Workflow file: {Path(__file__).resolve()}")
    print(f"Protocol: {protocol} (from {protocol_source})")
    print(f"Preview only: {preview_only}")
    print(f"Measurement directory: {run_dir} (from {directory_source})")
    print(f"Workflow log: {run_dir.parent / 'measurement_log.csv'}")
    modules = modules if modules is not None else {
        name: importlib.import_module(MODULE_PATHS[name])
        for name in dict.fromkeys(call["module"] for call in plan)
    }

    # Freeze effective parameters once, before preview/preflight/acquisition.
    # Missing keys must use the same leaf defaults in every path (e.g. prepost).
    from keithley4200.measurement_parameters import merge_parameters
    for call in plan:
        name, args = call["module"], call["kwargs"]
        module = modules[name]
        if name in ("PV2", "PUND_tri", "IV"):
            defaults = module.PARAMS if name == "IV" else module.params
            args["params_override"] = merge_parameters(defaults, args["params_override"])
        else:
            for key, defaults in (("cycle_params_override", module.params_cycle),
                                  ("pv2_params_override", module.params_pv2),
                                  ("pund_params_override", module.params_pund)):
                args[key] = merge_parameters(defaults, args[key])

    # Validate all waveforms before any baseline acquisition can alter the device.
    from keithley4200.pmu.pmu_tests import validate_segment_arb_configs
    for call in plan:
        name, args = call["module"], call["kwargs"]
        module = modules[name]
        if name in ("PV2", "PUND_tri"):
            builder = module.make_pv2_seq_configs if name == "PV2" else module.make_pund_seq_configs
            validate_segment_arb_configs(builder(
                parameters=args["params_override"], channels=CHANNELS))
        elif name == "endurance":
            module.build_cycle_schedule(args["cycle_targets"])
            configs = (
                module.make_cycle_seq_configs(parameters=args["cycle_params_override"], channels=CHANNELS),
                module.make_pv2_seq_configs(parameters=args["pv2_params_override"], channels=CHANNELS),
                module.make_pund_seq_configs(parameters=args["pund_params_override"], channels=CHANNELS))
            module.validate_plan(args["cycle_params_override"], args["pv2_params_override"],
                                 args["pund_params_override"], configs)
        else:
            module.build_points(args["turning_points"], args["segment_step"])
        print(f"{call['stage']} / {name}: {json.dumps(args, default=str)}")

    if preview_only:
        # Repeated reference calls share a preview; the printed plan shows every call.
        seen = set()
        for call in plan:
            signature = json.dumps([call["module"], call["kwargs"]], sort_keys=True, default=str)
            if signature not in seen:
                modules[call["module"]].run_test(**deepcopy(call["kwargs"]), preview_only=True)
                seen.add(signature)
        return {"plan": plan, "output_path": None, "preview_only": True}

    run_dir.mkdir(parents=True, exist_ok=True)
    summary_path = run_dir.parent / "measurement_log.csv"
    # This identifier only links CSV events; it is not a folder or filename.
    run_id = uuid4().hex
    context = dict(device=run_dir.name, protocol=protocol, run_id=run_id,
                   shape=ELECTRODE_SHAPE, width_um=WIDTH_UM, height_um=HEIGHT_UM,
                   radius_um=RADIUS_UM, area_cm2=device_area_cm2(),
                   device_history=DEVICE_HISTORY, settle_time_s=SETTLE_TIME_S)
    rows = []
    accepted_by_test = {}
    for call in plan:
        name, args = call["module"], deepcopy(call["kwargs"])
        if name in ("PV2", "PUND_tri"):
            args["params_override"].update(accepted_by_test.get(name, {}))
        elif name == "endurance":
            args["pv2_params_override"].update(accepted_by_test.get("PV2", {}))
            args["pund_params_override"].update(accepted_by_test.get("PUND_tri", {}))
        row = dict(**context, stage=call["stage"], measurement=name,
                   started_at=datetime.now().astimezone().isoformat(), finished_at="",
                   status="running", requested=json.dumps(args, default=str), error="",
                   accepted_ranges="", actual_parameters="", output_path="", readback_paths="")
        rows.append(row)
        append_log_event(summary_path, row, event="started")
        try:
            # Direct calls to the existing experiment entry; no measurement implementation here.
            result = modules[name].run_test(
                **args, preview_only=False, save_dir=run_dir)
            result = result or {}
            accepted = result.get("accepted_current_ranges", {})
            row.update(accepted_ranges=json.dumps(accepted),
                       actual_parameters=json.dumps(result.get("params", {}), default=str),
                       output_path=str(result.get("output_path") or ""),
                       readback_paths=json.dumps(result.get("readback_paths", []), default=str))
            expected = args.get("params_override", {})
            changed = any(accepted[k] != expected[k] for k in ("Irange1", "Irange2")
                          if k in accepted and k in expected)
            if name in ("PV2", "PUND_tri"):
                accepted_by_test[name] = {k: accepted[k] for k in ("Irange1", "Irange2")
                                          if k in accepted}
            elif name == "endurance":
                for read_name in ("PV2", "PUND_tri"):
                    if read_name in accepted:
                        accepted_by_test[read_name] = dict(accepted[read_name])
            if changed:
                print(f"{name}: accepted ranges {accepted}; continuing.")
            row["status"] = "ok_range_changed" if changed else "ok"
        except BaseException as exc:
            if row["status"] == "running":
                row["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            row["error"] = str(exc)
            raise
        finally:
            row["finished_at"] = datetime.now().astimezone().isoformat()
            append_log_event(summary_path, row, event="finished")
        if SETTLE_TIME_S and call is not plan[-1]:
            time.sleep(SETTLE_TIME_S)
    return {"plan": plan, "output_path": summary_path, "run_dir": run_dir, "rows": rows,
            "status": "complete"}


if __name__ == "__main__":
    run_workflow()
