# -*- coding: utf-8 -*-
"""Experiment 3: consecutive reads after F/S/A writes, comparing decay at similar first-read currents."""
from pathlib import Path
import sys

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'pyproject.toml').is_file())
for path in (REPO_ROOT, REPO_ROOT / 'src'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.measurement_parameters import remap_channel_options
from keithley4200.pmu.volatile import run_plan, run_conditioning
from keithley4200.pmu.volatile_history import overwrite_plan, decay_plan, load_orders, build_trial, analyze

# 1. Instrument and output. Current ranges are measurement ranges, not compliance.
INST = 'TCPIP0::192.0.2.1::1225::SOCKET'  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)
CURRENT_RANGES = {1: 1e-3, 2: 1e-3}
PLOT_CHANNELS = (1,)  # Currents to plot: (1,) I1 only; (1, 2) I1 and I2 (one set of figures each). Both channels are always saved.
SAVE_DIR = REPO_ROOT / 'data' / 'volatile_memristor'
SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": False,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}

# 2. Write and read; every dwell is the plateau time without edges.
params = {
    'write_v': 7.0,  # Write voltage, V
    'write_measure_type': 0,  # 0: not sampled; 1: spot mean of each write plateau; 2: write-pulse waveform (with edges).
    'dwell_s': 100e-6,  # Write plateau time, s
    'toff_s': 1e-6,              # Inside a write train: end of one fall to start of the next rise.
    'rise_s': 100e-9,  # Write rise time, s
    'fall_s': 100e-9,  # Write fall time, s
    'read_delay_s': 1e-06,  # End of writing/intermediate wait to start of the first read; independent of the in-train toff_s.
    'read_measure_type': 1,  # 0: not sampled (read pulses still applied); 1: read-window mean; 2: full read waveform (with edges).
    'read_v': 2.0,  # Read voltage, V
    'read_dwell_s': 100e-6,  # Read plateau time, s
    'read_rise_s': 100e-9,  # Read rise time, s
    'read_fall_s': 100e-9,  # Read fall time, s
    'read_count': 100,  # Reads after each word
    'read_gap_s': 1e-6,  # 0 V gap between consecutive reads, s
    'read_window_start_fraction': 0.6,  # Read window 60%–90% of the plateau; 0.2/0.8 also works.
    'read_window_stop_fraction': 0.9,  # Window end (fraction of the read plateau)
    'sample_rate': None,         # Set by the instrument by default; a number sends a rate request.
    'rest_s': 2.0,  # single: hardware 0 V wait; separate: PC wait after saving, none after the last trial.
}

# 3. Execution and reference; by default measured directly, without extra references.
EXECUTION = 'single'            # single: whole plan in one execution; separate: one execution per trial.
PREVIEW_ONLY = True             # Preview in a window only, nothing is saved.
ENABLE_REFERENCE = False        # True: insert a read-only reference before each measurement and subtract it point by point.

# Optional original order table; None uses the conditions/recipes and ROUNDS in this file.
ORDER_CSV = None
# ORDER_CSV = Path("data/volatile_memristor/exp3_orders.csv")
# With a CSV, write parameters, waits and n_reads come from each row; read voltage, edges, window, read gap and rest still come from params.

# 4. Recipes. Calibrate with rounds=2 (preview/measure) and adjust pulse counts until the three first-read currents are close, then run the full repetitions.
# A positive wait_s is the wait from the end of the last write pulse to the read; 0 uses params['read_delay_s'].
RECIPES = {
    'F': {'n_pulses': 2, 'toff_s': 1e-6, 'wait_s': 0.0},
    'S': {'n_pulses': 8, 'toff_s': 100e-6, 'wait_s': 0.0},
    'A': {'n_pulses': 10, 'toff_s': 1e-6, 'wait_s': 100e-3},
}
ROUNDS = 20

# Optional preparation: runs only when called explicitly.
PREPARATION = {
    'count': 200, 'gap_s': 1e-6,
    'recovery_s': 600.0, 'thermal_wait_s': 1200.0,
    'temperature_K': 373.0,  # Recorded only; reach the target temperature with the external controller first.
}

def run_preparation(params_override=None, *, preview_only=None, inst=INST,
                    channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR, segarb_options=None, **overrides):
    """Run the optional preparation explicitly; preview only by default."""
    return run_conditioning({**params, **(params_override or {})},
                            **{**PREPARATION, **overrides},
                            preview_only=PREVIEW_ONLY if preview_only is None else preview_only,
                            inst=inst, channels=channels,
                            current_ranges=CURRENT_RANGES if current_ranges is None else current_ranges,
                            save_dir=save_dir,
                            segarb_options=remap_channel_options(SEGARB_OPTIONS, CHANNELS, channels, segarb_options))

_USE_CONFIG = object()


def run_test(recipes=None, params_override=None, *, rounds=None, reference=None,
             order_csv=_USE_CONFIG, execution=None, preview_only=None,
             inst=INST, channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR, segarb_options=None, raw_storage='excel', save_plots=True):
    p = {**params, **(params_override or {})}
    count = ROUNDS if rounds is None else rounds
    reference = ENABLE_REFERENCE if reference is None else reference
    csv_path = ORDER_CSV if order_csv is _USE_CONFIG else order_csv
    if recipes is not None and csv_path is not None:
        raise ValueError('Use either an explicit recipes plan or order_csv; set order_csv=None for manual conditions')

    if csv_path is not None:
        plan = load_orders(csv_path, 'decay', p, rounds=count, reference=reference,
                           read_delay_s=p['read_delay_s'])
    else:
        plan = decay_plan(RECIPES if recipes is None else recipes, p, rounds=count, reference=reference,
                          read_delay_s=p['read_delay_s'])
    return run_plan(plan, p, raw_storage=raw_storage, save_plots=save_plots, plot_channels=PLOT_CHANNELS, protocol='pulse_history', label='matched_current_decay',
                    metadata={'experiment': 'decay', 'order_csv': str(csv_path) if csv_path else None,
                              'reference': reference, 'rounds': count, 'read_delay_s': p['read_delay_s']},
                    execution=EXECUTION if execution is None else execution,
                    preview_only=PREVIEW_ONLY if preview_only is None else preview_only,
                    inst=inst, channels=channels,
                    current_ranges=CURRENT_RANGES if current_ranges is None else current_ranges,
                    save_dir=save_dir,
                    segarb_options=remap_channel_options(SEGARB_OPTIONS, CHANNELS, channels, segarb_options))


if __name__ == '__main__':
    run_test()
