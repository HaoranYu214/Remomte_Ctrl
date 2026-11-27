# Copyright (c) 2026 ssme / Haoran Yu.
"""4200A-SCS SMU System Mode configuration and execution helpers.

System Mode is used for Clarius-style sweeps. It is separate from User Mode
DV/DI/TI/TV commands.
"""

from __future__ import annotations

import time

from .common import (
    clear_kxci_error,
    normalize_channels,
    raise_for_kxci_error,
)


DEFAULT_AVAILABLE_CHANNELS = (1, 2, 3, 4)


def disable_system_channels(query, channels):
    """Disable explicitly listed System Mode channels on the DE page."""
    channels = normalize_channels(channels, name="available_channels")
    query("DE")
    for channel in channels:
        query(f"CH{channel}")
    return channels


def initialize_system_mode(query, *, available_channels=DEFAULT_AVAILABLE_CHANNELS):
    """Reset System Mode and disable every known SMU before redefining use."""
    query("EM 1,0")
    clear_kxci_error(query)
    query("BC")
    query("*RST")
    return disable_system_channels(query, available_channels)


def shutdown_system_mode(query, channels):
    """Best-effort channel disable after setup or execution has stopped.

    ``execute_and_wait`` owns test abortion because it knows whether ``ME1``
    may have reached the instrument.  In particular, do not send ``MD`` while
    B4 (Busy) is set: KXCI rejects page changes during test execution (-980).
    """
    commands = ["DE"]
    try:
        channels = normalize_channels(channels, name="available_channels")
    except (TypeError, ValueError):
        channels = ()
    commands.extend(f"CH{channel}" for channel in channels)
    for command in commands:
        try:
            query(command)
        except BaseException:
            pass


def linear_sweep_point_count(start, stop, step):
    """Return the KXCI VAR1 point count defined by the programming manual."""
    start = float(start)
    stop = float(stop)
    step = float(step)
    if step == 0:
        raise ValueError("Linear sweep step must be nonzero.")
    return int(abs((stop - start) / step) + 1.5)


def estimate_smu_timeout_s(
    point_count,
    *,
    hold_time=0.0,
    sweep_delay=0.0,
    integration="IT1",
    line_frequency_hz=50.0,
    safety_factor=3.0,
    fixed_overhead_s=60.0,
    minimum_timeout_s=300.0,
):
    """Return a conservative wall-clock timeout for one System Mode sweep.

    IT1, IT2, and IT3 use 0.1, 1, and 10 power-line cycles respectively.
    For a custom ``IT4,...`` command, the fourth field is used as its aperture
    in PLC.  An unrecognised custom form falls back to 10 PLC so automatic
    timeout remains conservative.  This is only a software watchdog; it does
    not change instrument timing or the programmed waveform.
    """
    point_count = int(point_count)
    if point_count <= 0:
        raise ValueError("point_count must be positive.")
    hold_time = float(hold_time)
    sweep_delay = float(sweep_delay)
    line_frequency_hz = float(line_frequency_hz)
    safety_factor = float(safety_factor)
    fixed_overhead_s = float(fixed_overhead_s)
    minimum_timeout_s = float(minimum_timeout_s)
    if hold_time < 0 or sweep_delay < 0:
        raise ValueError("hold_time and sweep_delay must be nonnegative.")
    if line_frequency_hz <= 0 or safety_factor <= 0:
        raise ValueError("line_frequency_hz and safety_factor must be positive.")
    if fixed_overhead_s < 0 or minimum_timeout_s <= 0:
        raise ValueError("Timeout overhead must be nonnegative and minimum positive.")

    integration_text = str(integration).strip().upper()
    aperture_plc = {"IT1": 0.1, "IT2": 1.0, "IT3": 10.0}.get(integration_text)
    if aperture_plc is None and integration_text.startswith("IT4"):
        fields = [field.strip() for field in integration_text.split(",")]
        try:
            aperture_plc = float(fields[3])
        except (IndexError, ValueError):
            aperture_plc = 10.0
    if aperture_plc is None or aperture_plc <= 0:
        aperture_plc = 10.0

    aperture_s = aperture_plc / line_frequency_hz
    programmed_time_s = hold_time + point_count * (sweep_delay + aperture_s)
    return max(
        minimum_timeout_s,
        programmed_time_s * safety_factor + fixed_overhead_s,
    )


def resolve_smu_timeout_s(
    timeout_s,
    *,
    point_count,
    hold_time=0.0,
    sweep_delay=0.0,
    integration="IT1",
):
    """Resolve the optional sweep watchdog policy.

    ``None``/``"off"`` means no overall test deadline. ``"auto"`` requests a
    point-count estimate, and a positive numeric value is a fixed number of
    seconds. VISA still applies its own timeout to each individual query.
    """
    if timeout_s is None or (
        isinstance(timeout_s, str)
        and timeout_s.strip().lower() in {"", "none", "off", "disabled"}
    ):
        return None
    if isinstance(timeout_s, str) and timeout_s.strip().lower() in {
        "auto",
        "default",
    }:
        return estimate_smu_timeout_s(
            point_count,
            hold_time=hold_time,
            sweep_delay=sweep_delay,
            integration=integration,
        )
    resolved = float(timeout_s)
    if resolved <= 0:
        raise ValueError("timeout_s must be positive, None/'off', or 'auto'.")
    return resolved


def execute_and_wait(
    query,
    *,
    execution_mode=1,
    timeout_s=300.0,
    poll_interval_s=0.2,
):
    """Start a System Mode test and wait for SP to report completion."""
    poll_interval_s = float(poll_interval_s)
    if timeout_s is not None:
        timeout_s = float(timeout_s)
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive or None.")
    if poll_interval_s < 0:
        raise ValueError("poll_interval_s must be nonnegative.")
    query("MD")
    measurement_may_be_running = False
    try:
        # Set this before query(): the command may reach KXCI even if reading
        # its ACK later raises a VISA exception.
        measurement_may_be_running = True
        query(f"ME{execution_mode}")
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while True:
            response = query("SP").strip()
            try:
                status = int(response)
            except ValueError:
                status = None
                raise_for_kxci_error(query, context="SMU execution")
            data_ready = status is not None and bool(status & 0b00000001)
            busy = status is not None and bool(status & 0b00010000)
            if data_ready and not busy:
                raise_for_kxci_error(query, context="SMU execution")
                return status
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(
                    f"SMU System Mode test did not finish within {timeout_s:g} s; "
                    f"last SP response={response!r}."
                )
            time.sleep(poll_interval_s)
    except BaseException:
        if measurement_may_be_running:
            try:
                # ME1/ME2/ME3 were issued from the MD page.  ME4 is therefore
                # the valid first command while the test is still Busy; an MD
                # page command here would itself generate KXCI error -980.
                query("ME4")
            except BaseException:
                pass
        raise
