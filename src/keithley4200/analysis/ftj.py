# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline FTJ analysis: R–V readback table."""

from __future__ import annotations

import pandas as pd

from keithley4200.pmu.ftj_density import with_current_density


def rv_readback_table(df_ch1, df_ch2, waveform, *, channels, parameters):
    """One readback row per write level; resistance I1 = V1/I1, I2 = (V1−V2)/(−I2).

    waveform needs scan_levels / scan_voltages; the number of readback points must equal the number of write levels, otherwise an error is raised.
    """
    ch1, ch2 = channels
    if df_ch1 is None or df_ch2 is None or df_ch1.empty or df_ch2.empty:
        raise ValueError("RV run returned empty data.")

    expected_count = len(waveform["scan_voltages"])
    actual_counts = (len(df_ch1), len(df_ch2))
    if actual_counts != (expected_count, expected_count):
        raise ValueError(
            "RV readback count mismatch: "
            f"expected {expected_count}, got CH{ch1}={actual_counts[0]} "
            f"and CH{ch2}={actual_counts[1]}."
        )
    count = expected_count
    rv_df = pd.DataFrame(
        {
            "CommandedWriteLevel": waveform["scan_levels"][:count],
            "CommandedWriteVoltage": waveform["scan_voltages"][:count],
            "TimestampI1": df_ch1[f"Timestamp {ch1}"].values[:count],
            "TimestampI2": df_ch2[f"Timestamp {ch2}"].values[:count],
            "ReadVoltageI1": df_ch1[f"Voltage {ch1}"].values[:count],
            "ReadVoltageI2": df_ch2[f"Voltage {ch2}"].values[:count],
            "CurrentI1": df_ch1[f"Current {ch1}"].values[:count],
            "CurrentI2": df_ch2[f"Current {ch2}"].values[:count],
        }
    )
    rv_df["ReadVoltageDiff"] = rv_df["ReadVoltageI1"] - rv_df["ReadVoltageI2"]
    rv_df["ResistanceI1"] = rv_df["ReadVoltageI1"] / rv_df["CurrentI1"].replace(0, pd.NA)
    rv_df["ResistanceI2"] = rv_df["ReadVoltageDiff"] / (-rv_df["CurrentI2"]).replace(0, pd.NA)
    return with_current_density(rv_df, parameters)
