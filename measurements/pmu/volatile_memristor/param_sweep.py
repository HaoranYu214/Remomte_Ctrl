# -*- coding: utf-8 -*-
"""Parameter sweep: find the write/read parameters that make the 16 words easiest to tell apart.

Organisation
  * A "condition" is a complete parameter set. Default "one at a time": baseline + each parameter changed alone.
  * A "pass" measures every condition once, in a new random order each pass (spreads slow drift); PASSES passes in total.
  * Each condition in each pass: every word in WORDS once (shuffled), each preceded by a 0000 reference.
  * The default WORDS are the four single-bit words + 1111: they give the four bit weights and the single-shot noise sigma,
    from which the single-shot accuracy for all 16 words is predicted (predicted_acc_16). Three times faster than measuring all 16.
    Confirm the best one or two conditions with a full random 16-word run in mixed.py.

Output: SAVE_DIR/sweep_<time>_seed<seed>/
  pass_01/c03/run_r001.xlsx ...  one file per condition per pass (raw data, same format as systematic/mixed)
  sweep_summary.xlsx              Ranking (by 16-word accuracy), Conditions, Weights, WordStats, Deltas, Pieces
  sweep_ranking.png / sweep_weights.png / sweep_by_parameter.png / sweep_drift.png
  The summary is rewritten after every pass, so a stopped sweep is still usable. analyze_results(folder) rebuilds it later.
"""
from pathlib import Path
import sys

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'pyproject.toml').is_file())
for path in (REPO_ROOT, REPO_ROOT / 'src'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.measurement_parameters import remap_channel_options
from keithley4200.pmu.volatile_sweep import SCREEN_WORDS, ALL_16, build_conditions, run_sweep, analyze_sweep

# Instrument and output location; set per experiment.
INST = 'TCPIP0::192.0.2.1::1225::SOCKET'  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)  # The first channel outputs words/reads; the second stays at 0 V.
CURRENT_RANGES = {1: 1e-4, 2: 1e-4}  # Measurement range, A (not compliance).
SAVE_DIR = Path("data/volatile_memristor/param_sweep")

SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}

# 1. Baseline parameters: parameters that are not swept keep these values (copied from mixed.py).
params = {

    # -- Definition of a "1": rise -> plateau -> fall -> gap is one unit, repeated pulse_count times --
    'write_v': 7,  # Write voltage, V.
    'rise_s': 1e-7,  # Rise time, s.
    'dwell_s': 1e-4,  # Write plateau, s.
    'fall_s': 1e-7,  # Fall time, s.
    'pulse_gap_s': 1e-6,  # 0 V wait after each unit's fall, s.
    'pulse_count': 25,  # Units per bit.
    'write_measure_type': 0,  # 0: write pulses not sampled.

    # -- Between bits, and between write and read --
    'toff_s': 1e-7,  # 0 V gap from the end of one bit to the start of the next, s.
    'read_delay_s': 1e-7,  # 0 V wait from the end of bit 4 to the first read rise, s.

    'read_measure_type': 1,  # 1: read-window mean (spot).
    'read_v': 2.0,  # Read voltage, V.
    'read_dwell_s': 1e-4,  # Read plateau, s.
    'read_rise_s': 1e-7,  # Read rise time, s
    'read_fall_s': 1e-7,  # Read fall time, s
    'read_count': 1,  # Reads after each word; with >1 the summary uses their mean.
    'read_gap_s': 1e-6,  # 0 V gap between consecutive reads, s

    'read_window_start_fraction': 0.5,  # Sampling window: 50%–80% of the read plateau.
    'read_window_stop_fraction': 0.8,  # Window end (fraction of the read plateau)

    'sample_rate': None,  # None: sample rate set by the instrument, Sa/s

    'rest_s': 10,  # PC wait after each word, s (10 s was verified to be enough for recovery; not swept here).
}

# 2. Parameters to sweep and their values. Including the baseline value or not makes no difference (duplicates run once).
#    'one_at_a_time': baseline + each parameter changed alone (conditions = 1 + number of non-baseline values).
#    'grid': every combination (conditions = product of the list lengths; grows fast, best for two parameters in a second round).
MODE = 'one_at_a_time'
SWEEP = {
    'write_v': [6.5, 7, 7.5],  # Confirm the device tolerates the highest voltage before sweeping it.
    'dwell_s': [1e-5, 1e-4],
    'pulse_count': [5, 10, 25],
    'read_delay_s': [1e-7, 1e-5, 1e-4, 1e-3],  # Gap from the end of writing to the read (end of bit 4 -> read rise).
    'toff_s': [1e-7, 1e-4, 1e-3],  # Gap between bits: directly changes the ratio of the four bit weights.
}
# Extra hand-written conditions (any combination), e.g. the same total write time split differently:
EXTRA_CONDITIONS = [
    # {'dwell_s': 20e-6, 'pulse_count': 125},
    # {'dwell_s': 500e-6, 'pulse_count': 5},
]

# 3. Words measured per condition and number of passes.
WORDS = list(SCREEN_WORDS)  # 1000/0100/0010/0001/1111; list(ALL_16[1:]) measures all 15 non-zero words (3x slower).
PASSES = 8  # Passes = repeats of each word per condition; sigma and weights are reasonably stable from 6.
SHUFFLE_CONDITIONS = True  # Shuffle the condition order within each pass (recommended).
RANDOM_SEED = None  # None: generated automatically and written into the folder name; an integer reproduces the same order.
METRIC_CHANNEL = 1  # Current used for Delta I (I1).
PLOT_CHANNELS = (1,)  # Currents plotted in each piece folder (only when SAVE_PIECE_PLOTS=True).
SAVE_PIECE_PLOTS = True  # True: draw the systematic figures for every condition and pass (a few seconds each); summary figures are always drawn.

EXECUTION = 'separate'
PREVIEW_ONLY = False  # True: list conditions, check parameters and estimate the time without connecting.


def conditions():
    return build_conditions(params, SWEEP, mode=MODE, extra=EXTRA_CONDITIONS)


def run_test(params_override=None, *, sweep=None, mode=None, words=None, passes=None, seed=None,
             preview_only=None, inst=INST, channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR,
             segarb_options=None, raw_storage='excel'):
    base = {**params, **(params_override or {})}
    selected = build_conditions(base, SWEEP if sweep is None else sweep, mode=MODE if mode is None else mode,
                                extra=EXTRA_CONDITIONS)
    return run_sweep(base, selected, words=WORDS if words is None else words,
                     passes=PASSES if passes is None else passes,
                     seed=RANDOM_SEED if seed is None else seed, shuffle_conditions=SHUFFLE_CONDITIONS,
                     execution=EXECUTION, preview_only=PREVIEW_ONLY if preview_only is None else preview_only,
                     inst=inst, channels=channels,
                     current_ranges=CURRENT_RANGES if current_ranges is None else current_ranges,
                     segarb_options=remap_channel_options(SEGARB_OPTIONS, CHANNELS, channels, segarb_options),
                     save_dir=save_dir, label='sweep', metric_channel=METRIC_CHANNEL,
                     plot_channels=PLOT_CHANNELS, save_piece_plots=SAVE_PIECE_PLOTS,
                     metadata=dict(mode=MODE if mode is None else mode, sweep=SWEEP if sweep is None else sweep,
                                   extra=EXTRA_CONDITIONS),
                     raw_storage=raw_storage)


def analyze_results(directory):
    """Rebuild the summary of an existing sweep folder (for example after a stopped run)."""
    return analyze_sweep(directory)


if __name__ == '__main__':
    run_test()
