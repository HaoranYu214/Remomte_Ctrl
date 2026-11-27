# Copyright (c) 2026 ssme / Haoran Yu.
"""Optional software voltage calibration; no instrument I/O or built-in LLEC.

The adapter must apply ``gain * nominal_voltage + offset_v`` to the driven
channel, hold the reference channel at zero, and compare time-aligned V1-V2
against the ORIGINAL nominal waveform. Timing, LOAD, and current ranges must
stay fixed. See voltage_calibration.md before connecting this to a test.

Status: implemented and tested but not yet used by any experiment script; kept on purpose, not dead code.
Purpose: the built-in LLEC (load-line compensation) is unavailable in Segment Arb mode, so this repeats the
waveform in software and corrects the programmed voltage until the measured device voltage meets the target. Every calibration applies the waveform to the device again.
"""

from __future__ import annotations

import math
from numbers import Integral

import numpy as np


class VoltageCalibrationError(RuntimeError):
    """Failed calibration, with completed attempt history and last raw result."""

    def __init__(self, message, history, last_result):
        super().__init__(message)
        self.history = history
        self.last_result = last_result


def _vector(values, name):
    array = np.asarray(values, dtype=float)
    if array.ndim != 1 or not len(array) or not np.all(np.isfinite(array)):
        raise ValueError(f"{name} must be a nonempty finite 1-D array.")
    return array


def _positive_integer(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
        raise ValueError(f"{name} must be a positive integer.")


def _bounds(values, name):
    if len(values) != 2:
        raise ValueError(f"{name} must contain two bounds.")
    low, high = map(float, values)
    if not math.isfinite(low) or not math.isfinite(high) or low >= high:
        raise ValueError(f"{name} must be finite and increasing.")
    return low, high


def assess_voltage_waveform(
    target_voltage,
    measured_voltage,
    *,
    atol_v=0.05,
    rtol=0.01,
    min_points=20,
    segment_ids=None,
):
    """Compare aligned voltage samples and fit measured = slope*target + bias.

    No sorting, peak matching, interpolation, or removal of invalid points is
    performed. ``segment_ids`` optionally labels EACH expected measured segment;
    each label must occur at least min_points times. The adapter must ensure no
    expected segment is missing and must reject clipping/invalid status flags.
    Tolerance at each sample is atol_v + rtol*abs(target_voltage).
    """
    _positive_integer(min_points, "min_points")
    if not math.isfinite(atol_v) or atol_v <= 0:
        raise ValueError("atol_v must be finite and positive.")
    if not math.isfinite(rtol) or rtol < 0:
        raise ValueError("rtol must be finite and nonnegative.")
    target = _vector(target_voltage, "target_voltage")
    measured = _vector(measured_voltage, "measured_voltage")
    if target.shape != measured.shape or len(target) < min_points:
        raise ValueError("Voltage arrays must have equal lengths and enough samples.")
    if segment_ids is not None:
        ids = np.asarray(segment_ids)
        if ids.shape != target.shape:
            raise ValueError("segment_ids must match the voltage arrays.")
        if np.min(np.unique(ids, return_counts=True)[1]) < min_points:
            raise ValueError("Too few samples in at least one measured segment.")
    if np.ptp(target) <= 2 * atol_v:
        raise ValueError("Target voltage span is too small to calibrate gain and offset.")

    slope, bias = np.linalg.lstsq(
        np.column_stack((target, np.ones(len(target)))), measured, rcond=None
    )[0]
    error = measured - target
    residual = measured - (slope * target + bias)
    tolerance = atol_v + rtol * np.abs(target)
    accepted = bool(np.all(np.abs(error) <= tolerance))
    # An affine correction cannot fix rounded/delayed/clipped waveform shapes.
    shape_ok = bool(np.all(np.abs(residual) <= tolerance))
    correctable = bool(slope > 0 and shape_ok)
    return {
        "accepted": accepted,
        "correctable": correctable,
        "slope": float(slope),
        "bias_v": float(bias),
        "max_error_v": float(np.max(np.abs(error))),
        "rms_error_v": float(np.sqrt(np.mean(error**2))),
        "max_shape_residual_v": float(np.max(np.abs(residual))),
        "measured_min_v": float(np.min(measured)),
        "measured_max_v": float(np.max(measured)),
        "points": len(target),
    }


def acquire_with_auto_voltage_calibration(
    acquire_once,
    voltage_extractor,
    *,
    nominal_levels,
    voltage_limits,
    enabled=False,
    initial_drive=None,
    max_attempts=4,
    gain_limits=(0.5, 1.5),
    offset_limits_v=(-1.0, 1.0),
    max_gain_step=0.1,
    max_offset_step_v=0.2,
    atol_v=0.05,
    rtol=0.01,
    min_points=20,
    on_acquired=None,
):
    """Return (last_result, applied_drive, report), or raise on non-convergence.

    ``acquire_once(drive)`` receives {gain, offset_v} and returns raw data.
    ``voltage_extractor(result)`` returns keyword arguments for
    assess_voltage_waveform: target_voltage, measured_voltage, optional
    segment_ids. It must use ORIGINAL targets and actual sample times.

    ``nominal_levels`` includes ALL commanded segment endpoints, including
    unmeasured preset/prepost levels. voltage_limits are explicitly chosen
    programmed-output limits, not current compliance or a hardware interlock.

    ``on_acquired(attempt, drive, result)`` is called before assessment so the
    adapter can persist every raw acquisition, including an invalid one.
    Disabled mode executes exactly once, without extracting or changing voltage.
    Enabled mode accepts the last calibration acquisition; it does NOT silently
    add a separate formal measurement. Each callback invocation may pulse the DUT.
    """
    _positive_integer(max_attempts, "max_attempts")
    levels = _vector(nominal_levels, "nominal_levels")
    vlow, vhigh = _bounds(voltage_limits, "voltage_limits")
    glow, ghigh = _bounds(gain_limits, "gain_limits")
    olow, ohigh = _bounds(offset_limits_v, "offset_limits_v")
    if glow <= 0:
        raise ValueError("gain_limits must be positive.")
    for value, name in ((max_gain_step, "max_gain_step"),
                        (max_offset_step_v, "max_offset_step_v")):
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive.")
    # Validate assessment settings before any acquisition, even in disabled mode.
    _positive_integer(min_points, "min_points")
    if not math.isfinite(atol_v) or atol_v <= 0 or not math.isfinite(rtol) or rtol < 0:
        raise ValueError("Invalid voltage tolerances.")
    drive = dict(initial_drive if initial_drive is not None else
                 {"gain": 1.0, "offset_v": 0.0})
    if set(drive) != {"gain", "offset_v"}:
        raise ValueError("initial_drive must contain gain and offset_v only.")
    drive = {key: float(value) for key, value in drive.items()}
    history = []
    result = None

    def check_drive(candidate):
        if not all(math.isfinite(v) for v in candidate.values()):
            raise ValueError("Non-finite drive correction.")
        if not glow <= candidate["gain"] <= ghigh or not olow <= candidate["offset_v"] <= ohigh:
            raise ValueError("Required correction exceeds gain/offset limits.")
        commanded = candidate["gain"] * levels + candidate["offset_v"]
        if np.any(commanded < vlow) or np.any(commanded > vhigh):
            raise ValueError("Corrected waveform exceeds programmed voltage limits.")

    check_drive(drive)
    for attempt in range(1, (max_attempts if enabled else 1) + 1):
        # Never catch KeyboardInterrupt: the acquisition/session owns ABORT.
        result = acquire_once(dict(drive))
        record = {"attempt": attempt, "drive": dict(drive)}
        history.append(record)
        try:
            if on_acquired is not None:
                on_acquired(attempt, dict(drive), result)
            if not enabled:
                return result, dict(drive), {
                    "status": "disabled", "converged": None,
                    "attempts": attempt, "history": history,
                }
            assessment = assess_voltage_waveform(
                **voltage_extractor(result), atol_v=atol_v, rtol=rtol,
                min_points=min_points,
            )
            record["assessment"] = assessment
            if assessment["accepted"]:
                return result, dict(drive), {
                    "status": "converged", "converged": True,
                    "attempts": attempt, "history": history,
                }
            if not assessment["correctable"]:
                raise ValueError("Waveform distortion or reversed response cannot be corrected by gain/offset.")
            if attempt == max_attempts:
                raise ValueError("Voltage calibration did not converge within max_attempts.")
            slope, bias = assessment["slope"], assessment["bias_v"]
            desired_gain = drive["gain"] / slope
            desired_offset = drive["offset_v"] - drive["gain"] * bias / slope
            candidate = {
                "gain": drive["gain"] + float(np.clip(
                    desired_gain - drive["gain"], -max_gain_step, max_gain_step)),
                "offset_v": drive["offset_v"] + float(np.clip(
                    desired_offset - drive["offset_v"], -max_offset_step_v, max_offset_step_v)),
            }
            check_drive(candidate)
            drive = candidate
        except Exception as exc:
            record["error"] = str(exc)
            raise VoltageCalibrationError(str(exc), history, result) from exc

