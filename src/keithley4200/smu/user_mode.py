# Copyright (c) 2026 ssme / Haoran Yu.
"""4200A-SCS SMU User Mode spot-source and measurement helpers."""

from __future__ import annotations

from .common import clear_kxci_error, validate_channel
from .data_processing import parse_kxci_reading
from .routing import connect_smus_to_probes, restore_rpms_to_pulse


def initialize_user_mode(query, *, active_channels=(), smu_connections=None):
    """Reset User Mode and optionally connect RPM-backed SMUs to probes.

    Returns the RPM targets that the caller must restore after turning off all
    active SMU sources.
    """
    query("EM 1,0")
    clear_kxci_error(query)
    query("BC")
    query("*RST")
    rpm_targets = ()
    if active_channels:
        rpm_targets = connect_smus_to_probes(
            query,
            active_channels,
            smu_connections,
        )
    query("US")
    return rpm_targets


def restore_user_mode_rpms(query, rpm_targets, *, best_effort=False):
    """Restore RPMs after User Mode sources have been turned off."""
    restore_rpms_to_pulse(query, rpm_targets, best_effort=best_effort)


def measure_current(query, channel):
    channel = validate_channel(channel)
    value, _status = parse_kxci_reading(query(f"TI{channel}"))
    return value


