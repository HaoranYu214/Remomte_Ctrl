# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline analysis of ferroelectric capacitors (FeCap): PV loops, triangular PUND differences, triangular-pulse integrals.

Inputs are the two-channel data returned by read_both_channels and the segARB configuration built by the experiment script.
Conventions: device voltage = V(ch1) − V(ch2); polarization uses I2 = −I(ch2), the I1 result is kept as well.
Units: time s, current A, area cm², charge C, polarization µC/cm².
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

# Pulse order of the triangular PUND. Only the two ramps (rise, fall) of each pulse are sampled; waits are not.
PUND_PULSE_LABELS = ("Preset", "P", "U", "N", "D")
# (minuend pulse, subtrahend pulse, result segment name)
PUND_PAIRS = (("P", "U", "P-U"), ("N", "D", "N-D"))


# ---------------------------------------------------------------- common

def allocate_segment_slices(total_points, measured_segments, measured_durations):
    """Split the returned continuous samples among the measured segments in proportion to their durations.

    The PMU does not tag samples with segment numbers, so splitting by duration is the only option. Remainders go
    to the segments with the largest fractional parts, so equal-length segments differ by at most one point.
    """
    total_duration = sum(measured_durations)
    if not measured_segments or total_duration <= 0:
        raise ValueError("No valid measured segments in the current seq config.")

    exact_counts = [total_points * duration / total_duration for duration in measured_durations]
    counts = [int(np.floor(value)) for value in exact_counts]
    remainder = total_points - sum(counts)
    fractions = [value - count for value, count in zip(exact_counts, counts)]
    for pick in np.argsort(fractions)[::-1][:remainder]:
        counts[int(pick)] += 1

    segment_slices = {}
    cursor = 0
    for segment_index, point_count in zip(measured_segments, counts):
        segment_slices[segment_index] = slice(cursor, cursor + point_count)
        cursor += point_count
    return segment_slices, counts


# ---------------------------------------------------------------- PV2 loops

def split_complete_loops(time, voltage, current):
    """Split PV2 samples in half into two loops: first "with wait", then "without wait"."""
    point_count = len(voltage)
    split_index = point_count // 2
    if split_index < 3 or point_count - split_index < 3:
        raise ValueError("PV2 returned too few points to split into two loops.")
    return (
        (time[:split_index], voltage[:split_index], current[:split_index]),
        (time[split_index:], voltage[split_index:], current[split_index:]),
    )


def build_loop_sheet(delay_loop, no_delay_loop):
    """Place the two loops side by side as four columns; pad with NaN when the lengths differ."""
    return pd.DataFrame(
        {
            "Voltage_Delay": pd.Series(delay_loop["Voltage"].to_numpy()),
            "Polarization_Delay": pd.Series(delay_loop["Polarization"].to_numpy()),
            "Voltage_NoDelay": pd.Series(no_delay_loop["Voltage"].to_numpy()),
            "Polarization_NoDelay": pd.Series(no_delay_loop["Polarization"].to_numpy()),
        }
    )


def integrate_loop_from_zero(time, voltage, current, area_cm2, *, parameters):
    """Integrate one loop starting from Q=0, then shift it so the two Pr values are symmetric about zero.

    parameters needs rise_time (s), offset (V) and Vp (V, may be negative).
    """
    if len(current) < 3:
        raise ValueError("PV2 loop has too few points for integration.")
    if area_cm2 <= 0:
        raise ValueError("area_cm2 must be positive.")

    raw_time = np.asarray(time, dtype=float)
    voltage = np.asarray(voltage, dtype=float)
    current = np.asarray(current, dtype=float)
    # PMU timestamps are quantised to 100 ns while sampling can be denser (currently 20 ns).
    # The integration step is therefore spread evenly over the programmed loop time (4 × rise_time) instead of the timestamps.
    loop_duration = 4.0 * parameters["rise_time"]
    local_time = np.linspace(0.0, loop_duration, len(current))
    charge = np.zeros(len(current), dtype=float)
    dt = np.diff(local_time)
    charge[1:] = np.cumsum(0.5 * (current[:-1] + current[1:]) * dt)
    polarization = charge / area_cm2 * 1e6

    offset = parameters["offset"]
    # The sign of Vp sets the first sweep direction (Vp<0 is a reverse scan). Only the two extrema in that direction are searched
    # to locate the two return branches; the measured signs of voltage, current and polarization are kept.
    direction = 1 if parameters["Vp"] > 0 else -1
    sweep_voltage = direction * (voltage - offset)
    first_peak = int(np.argmax(sweep_voltage))
    second_peak = first_peak + int(np.argmin(sweep_voltage[first_peak:]))
    if second_peak <= first_peak:
        raise ValueError("PV2 loop does not contain both sweep extrema in acquisition order.")

    # Pr is the point on each return branch where the voltage is back at offset.
    first_pr_index = first_peak + int(
        np.argmin(np.abs(voltage[first_peak : second_peak + 1] - offset))
    )
    second_pr_index = second_peak + int(
        np.argmin(np.abs(voltage[second_peak:] - offset))
    )
    pr_center = 0.5 * (polarization[first_pr_index] + polarization[second_pr_index])

    return pd.DataFrame(
        {
            "Time": local_time,
            "RawTime": raw_time,
            "Voltage": voltage,
            "Current": current,
            "Polarization": polarization - pr_center,
        }
    )


def analyze_pv2(df_ch1, df_ch2, *, channels, parameters):
    """PV2 analysis: split the samples in half into two loops and integrate each from zero.

    parameters needs area_cm2 (1.0 if missing) plus the keys used by integrate_loop_from_zero.
    """
    ch1, ch2 = channels
    if df_ch1 is None or df_ch2 is None or df_ch1.empty or df_ch2.empty:
        raise ValueError("PV2 returned empty channel data.")

    point_count = min(len(df_ch1), len(df_ch2))
    time = df_ch1[f"Timestamp {ch1}"].values[:point_count]
    voltage = (
        df_ch1[f"Voltage {ch1}"].values[:point_count]
        - df_ch2[f"Voltage {ch2}"].values[:point_count]
    )
    current_i1 = df_ch1[f"Current {ch1}"].values[:point_count]
    current_i2 = -df_ch2[f"Current {ch2}"].values[:point_count]
    area_cm2 = parameters.get("area_cm2", 1.0)

    df_total = pd.DataFrame(
        {"Time": time, "Voltage": voltage, "CurrentI1": current_i1, "CurrentI2": current_i2}
    )

    i1_parts = split_complete_loops(time, voltage, current_i1)
    i2_parts = split_complete_loops(time, voltage, current_i2)
    i1_delay = integrate_loop_from_zero(*i1_parts[0], area_cm2, parameters=parameters)
    i1_no_delay = integrate_loop_from_zero(*i1_parts[1], area_cm2, parameters=parameters)
    i2_delay = integrate_loop_from_zero(*i2_parts[0], area_cm2, parameters=parameters)
    i2_no_delay = integrate_loop_from_zero(*i2_parts[1], area_cm2, parameters=parameters)

    return {
        "df_total": df_total,
        "i1_delay": i1_delay,
        "i1_no_delay": i1_no_delay,
        "i2_delay": i2_delay,
        "i2_no_delay": i2_no_delay,
        "i1_loops": build_loop_sheet(i1_delay, i1_no_delay),
        "i2_loops": build_loop_sheet(i2_delay, i2_no_delay),
    }


# ---------------------------------------------------------------- triangular PUND

def pund_channel_data(df_ch1, df_ch2, channels):
    """Return the arrays used by PUND: (voltage, I1, I2, Total table). I2 = −I(ch2)."""
    ch1, ch2 = channels
    v_total = df_ch1[f"Voltage {ch1}"].values - df_ch2[f"Voltage {ch2}"].values
    i1_total = df_ch1[f"Current {ch1}"].values
    i_total = -df_ch2[f"Current {ch2}"].values
    df_total = pd.DataFrame(
        {
            "Time": df_ch1[f"Timestamp {ch1}"].values,
            "Voltage": v_total,
            "CurrentI1": i1_total,
            "CurrentI2": i_total,
        }
    )
    return v_total, i1_total, i_total, df_total


def measured_segment_layout(config):
    """Return the indices of the measured segments and their measurement-window durations (s) from one segARB config."""
    time_values = config[3]
    meas_types = config[4]
    meas_start = config[5] if len(config) > 5 else [0.0] * len(time_values)
    meas_stop = config[6] if len(config) > 6 else list(time_values)
    measured_segments = [index for index, mode in enumerate(meas_types) if mode != 0]
    measured_durations = [
        max(0.0, meas_stop[index] - meas_start[index]) for index in measured_segments
    ]
    return measured_segments, measured_durations


def pulse_segments_by_order(measured_segments, labels=PUND_PULSE_LABELS):
    """Assign measured segments to pulses in sampling order, two per pulse (one rising and one falling ramp).

    Fixed segment numbers are not used: with delay_time=0 the wait segments are removed and the numbers shift, but the order stays.
    """
    return {label: measured_segments[2 * i : 2 * i + 2] for i, label in enumerate(labels)}


def integrate_branches(branches, area_cm2):
    """Integrate a group of subtracted branches continuously; wait segments are not integrated.

    Each item of branches is (branch name, voltage, differential current I2, differential current I1, duration s).
    """
    if area_cm2 <= 0:
        raise ValueError("area_cm2 must be positive for polarization calculation.")

    frames = []
    elapsed = 0.0
    charge = 0.0
    charge_i1 = 0.0
    for branch_name, voltage, current, current_i1, duration in branches:
        point_count = len(current)
        if point_count == 0:
            continue
        sample_dt = duration / (point_count - 1) if point_count > 1 else 0.0
        local_time = elapsed + np.arange(point_count, dtype=float) * sample_dt
        charge_values = np.empty(point_count, dtype=float)
        charge_i1_values = np.empty(point_count, dtype=float)
        charge_values[0] = charge
        charge_i1_values[0] = charge_i1
        for index in range(1, point_count):
            charge_values[index] = (
                charge_values[index - 1]
                + 0.5 * (current[index - 1] + current[index]) * sample_dt
            )
            charge_i1_values[index] = (
                charge_i1_values[index - 1]
                + 0.5 * (current_i1[index - 1] + current_i1[index]) * sample_dt
            )
        frames.append(
            pd.DataFrame(
                {
                    "Time": local_time,
                    "Voltage": voltage,
                    "DiffCurrent": current,
                    "DiffCurrentI1": current_i1,
                    "Charge": charge_values,
                    "ChargeI1": charge_i1_values,
                    "Polarization": charge_values / area_cm2 * 1e6,
                    "PolarizationI1": charge_i1_values / area_cm2 * 1e6,
                    "Branch": branch_name,
                }
            )
        )
        charge = charge_values[-1]
        charge_i1 = charge_i1_values[-1]
        elapsed += duration

    if not frames:
        raise ValueError("PUND triangular branch integration received no samples.")
    return pd.concat(frames, ignore_index=True)


def connect_and_center_pairs(frames, area_cm2):
    """Join the P-U and N-D halves end to end, then shift the loop so it is symmetric about zero."""
    connected = []
    elapsed = 0.0
    charge_offset = 0.0
    charge_i1_offset = 0.0
    for frame in frames:
        frame = frame.copy()
        frame["Time"] += elapsed
        frame["Charge"] += charge_offset
        frame["ChargeI1"] += charge_i1_offset
        connected.append(frame)
        elapsed = float(frame["Time"].iloc[-1])
        charge_offset = float(frame["Charge"].iloc[-1])
        charge_i1_offset = float(frame["ChargeI1"].iloc[-1])

    loop = pd.concat(connected, ignore_index=True)
    negative_start = loop.index[loop["Segment"] == "N-D"][0]
    charge_center = 0.5 * (loop["Charge"].iloc[0] + loop["Charge"].iloc[negative_start])
    charge_i1_center = 0.5 * (loop["ChargeI1"].iloc[0] + loop["ChargeI1"].iloc[negative_start])
    loop["Polarization"] = (loop["Charge"] - charge_center) / area_cm2 * 1e6
    loop["PolarizationI1"] = (loop["ChargeI1"] - charge_i1_center) / area_cm2 * 1e6
    return loop


def subtract_branch(first_branch, second_branch, *, label=""):
    """Subtract matching ramps (e.g. rising ramp of P − rising ramp of U).

    Both ramps have the same duration and should have the same number of points; splitting by duration can differ by one.
    Both are interpolated onto the same normalised time axis before subtracting: with equal point counts the result equals point-by-point subtraction.
    A difference of more than one point usually means an acquisition problem, and a warning is given.
    """
    n_first = len(first_branch["current"])
    n_second = len(second_branch["current"])
    point_count = min(n_first, n_second)
    if point_count < 2:
        raise ValueError(f"Too few samples in PUND branch {label}.")
    if abs(n_first - n_second) > 1:
        warnings.warn(
            f"PUND branch {label}: point counts differ ({n_first} vs {n_second}); "
            "check the acquisition.",
            RuntimeWarning,
            stacklevel=3,
        )
    grid = np.linspace(0.0, 1.0, point_count)

    def resample(branch, key):
        values = branch[key]
        return np.interp(grid, np.linspace(0.0, 1.0, len(values)), values)

    return (
        resample(first_branch, "voltage"),
        resample(first_branch, "current") - resample(second_branch, "current"),
        resample(first_branch, "current_i1") - resample(second_branch, "current_i1"),
        min(first_branch["duration"], second_branch["duration"]),
    )


def pund_diff_from_slices(v_total, i1_total, i_total, segment_slices, measured_segments,
                          measured_durations, pulse_segments, area_cm2):
    """Once the sample range of every segment is known: group by pulse, subtract P−U / N−D, integrate and centre.

    pulse_segments: {pulse name: (rising-ramp segment, falling-ramp segment)}. Returns (pund_diff, names of the pulses actually measured).
    """
    pulses = {}
    for label, segments in pulse_segments.items():
        branches = []
        for segment_index in segments:
            segment_slice = segment_slices.get(segment_index)
            if segment_slice is None:
                continue
            branches.append(
                {
                    "voltage": v_total[segment_slice],
                    "current_i1": i1_total[segment_slice],
                    "current": i_total[segment_slice],
                    "duration": measured_durations[measured_segments.index(segment_index)],
                }
            )
        if len(branches) == 2:
            pulses[label] = branches

    frames = []
    for first, second, label in PUND_PAIRS:
        if first not in pulses or second not in pulses:
            raise ValueError(f"Missing measured triangular pulse data for {label}.")
        branches = []
        for branch_index, branch_name in enumerate(("outbound", "return")):
            branches.append(
                (branch_name,)
                + subtract_branch(
                    pulses[first][branch_index],
                    pulses[second][branch_index],
                    label=f"{label} {branch_name}",
                )
            )
        pair_frame = integrate_branches(branches, area_cm2)
        pair_frame["Segment"] = label
        frames.append(pair_frame)

    return connect_and_center_pairs(frames, area_cm2), list(pulses)


def analyze_pund_triangle(df_ch1, df_ch2, ch1_config, *, channels, area_cm2,
                          pulse_labels=PUND_PULSE_LABELS):
    """Triangular PUND analysis of one acquisition. ch1_config is the ch1 segARB config actually sent."""
    if df_ch1 is None or df_ch2 is None or df_ch1.empty or df_ch2.empty:
        raise ValueError("PUND returned empty channel data.")

    v_total, i1_total, i_total, df_total = pund_channel_data(df_ch1, df_ch2, channels)
    measured_segments, measured_durations = measured_segment_layout(ch1_config)
    segment_slices, segment_counts = allocate_segment_slices(
        len(i_total), measured_segments, measured_durations
    )
    pund_diff, measured_pulses = pund_diff_from_slices(
        v_total, i1_total, i_total, segment_slices, measured_segments, measured_durations,
        pulse_segments_by_order(measured_segments, pulse_labels), area_cm2,
    )
    return {
        "df_total": df_total,
        "pund_diff": pund_diff,
        "meta": {
            "measured_segments": measured_segments,
            "segment_point_counts": dict(zip(measured_segments, segment_counts)),
            "measured_pulses": measured_pulses,
            "pairs": list(PUND_PAIRS),
        },
    }


# ---------------------------------------------------------------- triangular pulses (HalfPUND / NormalTriangle)

def analyze_triangle_edges(df_ch1, df_ch2, config, *, channels, area_cm2,
                           subtract_second_pulse, edge_slices=None, label="Triangle"):
    """Integrate the two ramps of a triangular pulse; waits are not integrated, integration starts at zero, no loop centring.

    subtract_second_pulse=True (HalfPUND): each ramp of the first pulse minus the matching ramp of the second,
    aligned after normalising each by its own timestamps. The integration step uses the measured timestamps.
    edge_slices: optional sample ranges of the four ramps (used by NLS); when given, no config is needed
    and samples are not split by duration.
    """
    ch1, ch2 = channels
    if any(frame is None or frame.empty for frame in (df_ch1, df_ch2)):
        raise ValueError("Triangle acquisition returned empty channel data.")
    if len(df_ch1) != len(df_ch2):
        raise ValueError("Channel sample counts differ.")
    t = df_ch1[f"Timestamp {ch1}"].to_numpy(dtype=float)
    t2 = df_ch2[f"Timestamp {ch2}"].to_numpy(dtype=float)
    v = df_ch1[f"Voltage {ch1}"].to_numpy() - df_ch2[f"Voltage {ch2}"].to_numpy()
    i1 = df_ch1[f"Current {ch1}"].to_numpy()
    i2 = -df_ch2[f"Current {ch2}"].to_numpy()
    if not np.isfinite(np.column_stack([t, t2, v, i1, i2])).all():
        raise ValueError("Non-finite triangle samples.")
    if not np.allclose(t, t2, rtol=0, atol=1e-8):
        raise ValueError("Channel timestamps are not aligned.")

    if edge_slices is not None:
        if len(edge_slices) != 4:
            raise ValueError(f"{label} requires four explicit edge slices.")
        measured = [0, 1, 2, 3]
        slices = dict(zip(measured, edge_slices))
        counts = [s.stop - s.start for s in edge_slices]
    else:
        measured = [index for index, mode in enumerate(config[4]) if mode]
        slices, counts = allocate_segment_slices(len(t), measured, [config[3][i] for i in measured])
    if min(counts) < 2:
        raise ValueError("At least two samples per triangular edge are required.")

    # Column names match the original script output so post-processing of older data is unaffected.
    current_key, segment_name = ("DiffCurrent", "First-Second") if subtract_second_pulse \
        else ("Current", "Triangle")
    total = pd.DataFrame(dict(Time=t, Voltage=v, CurrentI1=i1, CurrentI2=i2))
    frames, charges, elapsed = [], np.zeros(2), 0.0
    for branch, name in enumerate(("outbound", "return")):
        first = slices[measured[branch]]
        local = t[first] - t[first][0]
        if np.any(np.diff(local) <= 0):
            raise ValueError("Edge timestamps must be strictly increasing.")
        currents = np.column_stack([i1[first], i2[first]])
        if subtract_second_pulse:
            second = slices[measured[branch + 2]]
            other_time = t[second] - t[second][0]
            if np.any(np.diff(other_time) <= 0):
                raise ValueError("Second-pulse timestamps must be strictly increasing.")
            other = np.column_stack([i1[second], i2[second]])
            currents -= np.column_stack([
                np.interp(local / local[-1], other_time / other_time[-1], other[:, column])
                for column in (0, 1)
            ])
        integral = np.vstack([np.zeros(2), np.cumsum(
            (currents[1:] + currents[:-1]) * np.diff(local)[:, None] / 2, axis=0)]) + charges
        frames.append(pd.DataFrame({
            "Time": elapsed + local,
            "Voltage": v[first],
            current_key: currents[:, 1],
            current_key + "I1": currents[:, 0],
            "Charge": integral[:, 1],
            "ChargeI1": integral[:, 0],
            "Polarization": integral[:, 1] / area_cm2 * 1e6,
            "PolarizationI1": integral[:, 0] / area_cm2 * 1e6,
            "Branch": name,
            "Segment": segment_name,
        }))
        charges = integral[-1]
        elapsed += local[-1]
    return {"df_total": total, "analysis": pd.concat(frames, ignore_index=True)}
