# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.

# Start here: standard two-channel pulse trains; edit params, INST, CH1/CH2 and TEST_MODE.
# Set the output directory in main's save_dir; flow: configure -> execute/read -> disable outputs -> save/display.
# main acquires data; TEST_MODE selects acquisition mode, not preview, and 0 does not mean offline.

"""Two-channel pulse-train test."""

from pathlib import Path
import sys
import time

REPO_ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / "pyproject.toml").is_file()
)
SRC_ROOT = REPO_ROOT / "src"
for path in (SRC_ROOT, REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.output import measurement_name, reserve_output_stem, time_tag
from keithley4200.pmu.data_processing import (
    add_resistance_columns,
    merge_channels,
    read_both_channels,
    save_channels_separate_excel,
    select_pulse_iv_level,
)
from keithley4200.pmu.plotting import PlotManager, plot_time_series
from keithley4200.pmu.pmu_tests import (
    _apply_common_pmu_options,
    _configure_pulse_iv_acquisition,
    _get_mode_num,
    power_off_outputs,
)
from keithley4200.pmu.session import PMUSession
from keithley4200.smu.common import clear_kxci_error, raise_for_kxci_error


# Configure and execute two-channel pulse trains through the existing connection; main reads and saves data.
def run_dual_channel_pulse_train(query, ch1, ch2, parameters, mode="D"):
    """Configure and run this entry's two-channel pulse-train waveform."""
    mode_number = _get_mode_num(mode)
    mode_names = {
        0: "no measurement",
        1: "spot measurement",
        2: "waveform measurement",
        3: "averaged spot measurement",
        4: "averaged waveform measurement",
    }
    print(
        "Configuring two-channel pulse train - "
        f"mode {mode_number}: {mode_names[mode_number]}"
    )

    clear_kxci_error(query)  # Commands return ACK even on error; check once before EXECUTE.
    query(":PMU:INIT 0")
    query(f":PMU:RPM:CONFIGURE PMU1-{ch1}, 0")
    query(f":PMU:RPM:CONFIGURE PMU1-{ch2}, 0")
    _apply_common_pmu_options(query, (ch1, ch2), options=parameters)

    query(f":PMU:MEASURE:RANGE {ch1}, 2, {parameters['CH1_RANGE']}")
    query(
        f":PMU:PULSE:TRAIN {ch1}, "
        f"{parameters['CH1_BASE']}, {parameters['CH1_AMPLITUDE']}"
    )
    query(
        f":PMU:PULSE:TIMES {ch1}, {parameters['CH1_PERIOD']}, "
        f"{parameters['CH1_WIDTH']}, {parameters['CH1_RISE']}, "
        f"{parameters['CH1_FALL']}, {parameters['CH1_DELAY']}"
    )
    query(f":PMU:MEASURE:RANGE {ch2}, 2, {parameters['CH2_RANGE']}")
    query(
        f":PMU:PULSE:TRAIN {ch2}, "
        f"{parameters['CH2_BASE']}, {parameters['CH2_AMPLITUDE']}"
    )
    query(
        f":PMU:PULSE:TIMES {ch2}, {parameters['CH2_PERIOD']}, "
        f"{parameters['CH2_WIDTH']}, {parameters['CH2_RISE']}, "
        f"{parameters['CH2_FALL']}, {parameters['CH2_DELAY']}"
    )

    query(f":PMU:MEASURE:MODE {mode_number}")
    if mode_number in (1, 3):
        _configure_pulse_iv_acquisition(query, (ch1, ch2), parameters)
        query(
            f":PMU:TIMES:PIV {ch1}, "
            f"{parameters['MEASURE_START_D']}, {parameters['MEASURE_STOP_D']}"
        )
        query(
            f":PMU:TIMES:PIV {ch2}, "
            f"{parameters['MEASURE_START_D']}, {parameters['MEASURE_STOP_D']}"
        )
    elif mode_number in (2, 4):
        query(
            f":PMU:TIMES:WAVEFORM {ch1}, "
            f"{parameters['MEASURE_START_W']}, {parameters['MEASURE_STOP_W']}"
        )
        query(
            f":PMU:TIMES:WAVEFORM {ch2}, "
            f"{parameters['MEASURE_START_W']}, {parameters['MEASURE_STOP_W']}"
        )

    query(f":PMU:PULSE:BURST:COUNT {parameters['PULSE_COUNT']}")
    query(f":PMU:OUTPUT:STATE {ch1}, 1")
    query(f":PMU:OUTPUT:STATE {ch2}, 1")
    raise_for_kxci_error(query, context="PMU pulse setup")
    query(":PMU:EXECUTE")

    while int(query(":PMU:TEST:STATUS?")) != 0:
        time.sleep(0.3)

params = dict(
    CH1_BASE=0.0,  # CH1 base voltage, V
    CH1_AMPLITUDE=-2,  # CH1 pulse amplitude, V
    CH1_PERIOD=2000e-6,  # CH1 period, s
    CH1_WIDTH=800e-6,  # CH1 pulse width, s
    CH1_RISE=50e-6,  # CH1 rise time, s
    CH1_FALL=50e-6,  # CH1 fall time, s
    CH1_DELAY=50e-6,  # CH1 delay from period start to the pulse, s
    CH1_RANGE=1e-3,  # CH1 current measurement range, A (not compliance)
    CH2_BASE=0.0,  # CH2 base voltage, V
    CH2_AMPLITUDE=0.2,  # CH2 pulse amplitude, V
    CH2_PERIOD=2000e-6,  # CH2 period, s
    CH2_WIDTH=800e-6,  # CH2 pulse width, s
    CH2_RISE=50e-6,  # CH2 rise time, s
    CH2_FALL=50e-6,  # CH2 fall time, s
    CH2_DELAY=1050e-6,  # CH2 delay from period start to the pulse, s
    CH2_RANGE=1e-4,  # CH2 current measurement range, A (not compliance)
    PULSE_COUNT=100,  # Number of pulses
    ACQUIRE_HIGH=True,  # Return data at the pulse high level
    ACQUIRE_LOW=False,  # Return data at the base level
    MEASURE_START_D=0.6,  # Spot-mode window start (fraction of the pulse top, 0–1)
    MEASURE_STOP_D=0.8,  # Spot-mode window end (fraction of the pulse top, 0–1)
    MEASURE_START_W=0.2,  # Waveform mode: extra fraction sampled before the pulse (0–1)
    MEASURE_STOP_W=0.2,  # Waveform mode: extra fraction sampled after the pulse (0–1)
    ENABLE_LOAD_CONFIG=True,  # True sends LOAD_RESISTANCE
    LOAD_RESISTANCE=1e6,  # Load resistance setting, Ω
    ENABLE_LLEC=False,  # Load-line effect compensation (LLEC)
    ENABLE_CONNECTION_COMP=False,  # Connection compensation
    CURRENT_EPS=1e-12,  # Resistance is not computed when |I| is below this, A
    RES_MIN=1.0,  # Lower valid resistance, Ω; values outside the range are left empty
    RES_MAX=1e15,  # Upper valid resistance, Ω; values outside the range are left empty
)

INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
SAVE_DIR = Path("data/pulse/pulse_train")  # Output folder
CH1, CH2 = 1, 2
TEST_MODE = 1
RESISTANCE_SCALE = "linear"


# Connect to the PMU, configure/execute both channels, read data, disable outputs, save Excel and display plots.
# TEST_MODE selects acquisition behavior; it is not an offline preview switch.
def main():
    """Run the configured measurement only when explicitly invoked."""
    width_us = int(params["CH1_WIDTH"] * 1e6)


    with PMUSession(INST, channels=(CH1, CH2)) as session:
        Q = session.query
        print("Running pulse train...")
        run_dual_channel_pulse_train(Q, CH1, CH2, params, mode=TEST_MODE)
        df1, df2 = read_both_channels(
            Q,
            CH1,
            CH2,
            pulse_iv=(params["ACQUIRE_HIGH"], params["ACQUIRE_LOW"]),
        )
        power_off_outputs(Q, (CH1, CH2))
        if df1 is None or df2 is None or df1.empty or df2.empty:
            raise ValueError("Pulse train returned empty channel data.")

        dfs = {1: df1, 2: df2}
        selected_level = "High" if params["ACQUIRE_HIGH"] else "Low"
        analysis_dfs = {
            1: select_pulse_iv_level(df1, CH1, selected_level),
            2: select_pulse_iv_level(df2, CH2, selected_level),
        }
        merged = add_resistance_columns(
            merge_channels(analysis_dfs),
            eps=params.get("CURRENT_EPS", 1e-12),
            res_min=params.get("RES_MIN", 1.0),
            res_max=params.get("RES_MAX", 1e15),
        )

        save_dir = SAVE_DIR
        save_dir.mkdir(parents=True, exist_ok=True)
        fname_base = reserve_output_stem(save_dir, measurement_name(
            "PulseTrain", params["CH1_AMPLITUDE"], "tw" + time_tag(params["CH1_WIDTH"]),
            f"n{params['PULSE_COUNT']}", f"mode{TEST_MODE}",
        ))
        save_channels_separate_excel(
            dfs, f"{fname_base}.xlsx", parameters={**params, "TEST_MODE": TEST_MODE},
        )

        with PlotManager(mode="batched", block=True, close_after_show=False) as pm:
            pm.add(
                plot_time_series(
                    merged,
                    width_us=width_us,
                    amp_v=params["CH1_AMPLITUDE"],
                    resistance_scale=RESISTANCE_SCALE,
                    show=False,
                    return_fig=True,
                )
            )
        print("Pulse train complete.")


if __name__ == "__main__":
    main()
