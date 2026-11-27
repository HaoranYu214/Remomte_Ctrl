# Copyright (c) 2026 ssme / Haoran Yu.
"""FTJ write-voltage scan paths: relative levels (V) only, no segARB segments."""

from __future__ import annotations

# from_zero: 0 -> +Vp -> 0 -> -Vp -> 0
# from_peak: +Vp -> -Vp -> +Vp (also used by ftj_RV_stepwise)
SCAN_PATHS = ("from_zero", "from_peak")


def _leg_to_target(target_level, step):
    """Levels from 0 to target, excluding the starting 0; the last level equals target exactly."""
    if target_level == 0:
        return []
    if step <= 0:
        raise ValueError("step must be positive.")
    sign = 1 if target_level > 0 else -1
    n_steps = max(1, int(round(abs(target_level) / step)))
    levels = [round(sign * step * i, 10) for i in range(1, n_steps + 1)]
    levels[-1] = round(target_level, 10)
    return levels


def _levels_between(start_level, stop_level, step):
    """Levels from start to stop, both included; the last step may be shorter than step."""
    if start_level == stop_level:
        return [round(start_level, 10)]
    if step <= 0:
        raise ValueError("step must be positive.")
    direction = 1 if stop_level > start_level else -1
    step *= direction
    levels = []
    current = start_level
    while (direction > 0 and current < stop_level) or (direction < 0 and current > stop_level):
        levels.append(round(current, 10))
        current += step
    levels.append(round(stop_level, 10))
    return levels


def rv_scan_levels(vp, step, *, path="from_peak", cycles=1):
    """Relative write levels of an R–V scan; the sign of Vp sets which side comes first.

    from_zero ends every cycle at 0 and the next cycle starts again from the first step;
    from_peak cycles share the +Vp end point, which is not repeated.
    """
    if path not in SCAN_PATHS:
        raise ValueError(f"scan_path must be one of {SCAN_PATHS}, got {path!r}.")
    if int(cycles) != cycles or cycles < 1:
        raise ValueError("scan_cycles must be a positive integer.")
    cycles = int(cycles)

    if path == "from_zero":
        first_leg = _leg_to_target(vp, step)
        second_leg = _leg_to_target(-vp, step)
        first_return = list(reversed(first_leg[:-1])) + [0.0] if first_leg else [0.0]
        second_return = list(reversed(second_leg[:-1])) + [0.0] if second_leg else [0.0]
        return (first_leg + first_return + second_leg + second_return) * cycles

    if vp == 0:
        return []
    levels = []
    for cycle_index in range(cycles):
        down_leg = _levels_between(vp, -vp, step)
        up_leg = _levels_between(-vp, vp, step)
        levels.extend(down_leg if cycle_index == 0 else down_leg[1:])
        levels.extend(up_leg[1:])
    return levels


def rv_file_stem(path):
    """Data file prefix: RV_fromzero / RV_frompeak."""
    if path not in SCAN_PATHS:
        raise ValueError(f"scan_path must be one of {SCAN_PATHS}, got {path!r}.")
    return "RV_" + path.replace("_", "")
