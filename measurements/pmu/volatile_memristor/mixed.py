# -*- coding: utf-8 -*-
"""Part 2: interleave words in an explicit or optionally shuffled order."""
from pathlib import Path
import sys

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'pyproject.toml').is_file())
for path in (REPO_ROOT, REPO_ROOT / 'src'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.measurement_parameters import remap_channel_options
import random

from keithley4200.pmu.volatile_protocol import build_word, ALL_WORDS, FIRST_ROUND, mixed_plan, mixed_blocks_plan
from keithley4200.pmu.volatile import run_plan, run_plan_by_round, run_conditioning
from keithley4200.pmu.volatile_results import analyze

# Instrument and output location; set per experiment.
INST = 'TCPIP0::192.0.2.1::1225::SOCKET'  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)  # The first channel outputs words/reads; the second stays at 0 V.
CURRENT_RANGES = {1: 1e-3, 2: 1e-3}  # Measurement range, A (not compliance).
PLOT_CHANNELS = (1, 2)  # Currents to plot: (1,) I1 only; (1, 2) I1 and I2 (one set of figures each). Both channels are always saved.
SAVE_DIR = Path("data/volatile_memristor/mixed")  # Output folder; with SAVE_EACH_ROUND each round gets its own folder plus all_rounds.xlsx.

SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}

# 1. Free blocks: the last item of each tuple is the block repeat count; any number of four-bit words can precede it.
BLOCKS = None  # None uses WORDS + ROUNDS below; a list lets each block set its own repeat count.
# BLOCKS = [('1111', '0000', 10), ('1001', 5)]  # (1111 -> 0000) x10, then 1001 x5.
# Each word keeps its own reads and rest_s; the words are not joined into an 8-bit word.
# WORDS + ROUNDS mode: each round runs the complete WORDS list once.
# Random 16-word test: each round writes all 16 words once in a new random order; a 0000 reference precedes each word.
# One round = 32 trials (16 references + 16 words), about 6 min with separate and rest_s=10; 10 rounds take about 1 h.
WORDS = list(ALL_WORDS)  # All 16 words 0000…1111; list(FIRST_ROUND) or any subset also works.
ROUNDS = 75
# toff_s cycles through the list by round: round 1 uses the first value, round 2 the second, and so on, starting over at the end.
# For example [1e-6, 10e-6, 100e-6] gives 1/10/100 µs in turn, to compare how the bit spacing affects memory.
# A single value = the same for every round. These values override params['toff_s'] below.
TOFF_VALUES_S = [1e-7]
SHUFFLE = True             # True: shuffle the word order within each round (order only, bits unchanged).
SHUFFLE_FIRST_ROUND = True  # True: shuffle round 1 too; False: round 1 follows WORDS.
RANDOM_SEED = 838  # None: a new seed is generated for each run; an integer reproduces the same order. The seed used is saved in Parameters (metadata.seed).
REFERENCE_BEFORE_EACH = True  # True adds a separate 0000 reference before EACH word.

# 2. Single/separate and acquisition are independent switches.
EXECUTION = 'separate'  # 'single' or 'separate'
SAVE_EACH_ROUND = True  # True: each round in its own folder (own Excel and figures), then combined into all_rounds.xlsx.
PREVIEW_ONLY = False

# 3. Word, read, window and acquisition parameters.
params = {

    # -- Definition of a "1": rise -> plateau -> fall -> gap is one unit, repeated pulse_count times --
    # A "0" uses the same unit and count at 0 V, so every bit has the same duration and stays aligned.
    # Bit duration = pulse_count × (rise_s + dwell_s + fall_s + pulse_gap_s).
    'write_v': 7,  # Write voltage, V; a 1 bit outputs this voltage, a 0 bit stays at 0 V.
    'rise_s': 1e-7,  # Rise time, s.
    'dwell_s': 1e-4,  # Write plateau, s, without the edges.
    'fall_s': 1e-7,  # Fall time, s.
    'pulse_gap_s': 1e-6,  # 0 V wait after each unit's fall, s; also applied after the last unit.
    'pulse_count': 25,  # Units per bit; 1 = a single pulse.
    'write_measure_type': 0,  # 0: not sampled; 1: spot mean of each write plateau; 2: write-pulse waveform (with edges). Applies to all pulse_count units.

    # -- Between bits, and between write and read --
    'toff_s': 1e-7,  # 0 V gap from the end of a bit's last unit to the start of the next bit, s.
    'read_delay_s': 1e-7,  # 0 V wait from the end of bit 4 (including its last pulse_gap_s) to the first read rise, s.

    'read_measure_type': 1,  # 0: not sampled (read pulses still applied); 1: read-window mean; 2: full read waveform (with edges).
    'read_v': 2.0,  # Read voltage, V.
    'read_dwell_s': 1e-4,  # Read plateau, s, without edges.
    'read_rise_s': 1e-7,  # Read rise time, s, independent of the write edges.
    'read_fall_s': 1e-7,  # Read fall time, s, independent of the write edges.
    'read_count': 1,  # Reads after each word.
    'read_gap_s': 1e-6,  # Gap from the end of one read pulse to the start of the next, s.

    'read_window_start_fraction': 0.5,  # Window start = this fraction × read_dwell_s, counted from the start of the read plateau.
    'read_window_stop_fraction': 0.8,  # Window end = 0.8 × read_dwell_s, counted from the start of the read plateau.

    'sample_rate': None,  # None: set by the instrument; a number requests that rate in samples/s.

    'rest_s': 10,  # single: hardware 0 V wait; separate: PC wait after saving, none after the last trial.
}


# Optional preparation: runs only when run_preparation() is called explicitly; run_test() never calls it.
PREPARATION = {
    'count': 200, 'gap_s': 1e-6,
    'recovery_s': 600.0, 'thermal_wait_s': 1200.0,
    'temperature_K': 373.0,  # Recorded only; reach the target temperature with the external controller first.
}


def build_waveform(word, params_override=None, *, channels=CHANNELS):
    """Build one word plus its reads with this experiment's parameters, using the library four-bit encoder."""
    return build_word(word, {**params, **(params_override or {})}, channels)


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


def run_test(words=None, params_override=None, *, blocks=_USE_CONFIG, rounds=None, toffs=None, shuffle=None,
             seed=None, reference=None, execution=None, preview_only=None,
             inst=INST, channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR, segarb_options=None, raw_storage='excel', save_plots=True):
    # Explicit words select the legacy API; explicit blocks=None also selects it.
    selected = (BLOCKS if words is None else None) if blocks is _USE_CONFIG else blocks
    if selected is not None and (words is not None or rounds is not None):
        raise ValueError('Use blocks OR words/rounds; block repeat counts are specified inside each tuple')
    p = {**params, **(params_override or {})}
    seed = RANDOM_SEED if seed is None else seed
    if seed is None:
        seed = random.SystemRandom().randrange(1, 2**31)
    print(f'mixed: random seed = {seed}')
    settings = dict(toffs=TOFF_VALUES_S if toffs is None else toffs,
                    shuffle=SHUFFLE if shuffle is None else shuffle,
                    shuffle_first=SHUFFLE_FIRST_ROUND,
                    seed=seed,
                    reference=REFERENCE_BEFORE_EACH if reference is None else reference)
    if selected is None:
        settings['rounds'] = ROUNDS if rounds is None else rounds
        plan = mixed_plan(WORDS if words is None else words, p, **settings)
    else:
        selected = list(selected)
        plan = mixed_blocks_plan(selected, p, **settings)
        settings['blocks'] = selected
    preview_only = PREVIEW_ONLY if preview_only is None else preview_only
    if SAVE_EACH_ROUND and not preview_only and selected is None:
        return run_plan_by_round(plan, p, execution=EXECUTION if execution is None else execution,
                                 preview_only=False, inst=inst, channels=channels,
                                 current_ranges=CURRENT_RANGES if current_ranges is None else current_ranges,
                                 segarb_options=remap_channel_options(SEGARB_OPTIONS, CHANNELS, channels, segarb_options),
                                 save_dir=save_dir, raw_storage=raw_storage, save_plots=save_plots,
                                 plot_channels=PLOT_CHANNELS, label='mixed', metadata=settings)
    return run_plan(plan, p, execution=EXECUTION if execution is None else execution,
                    preview_only=preview_only,
                    inst=inst, channels=channels, current_ranges=CURRENT_RANGES if current_ranges is None else current_ranges,
                    segarb_options=remap_channel_options(SEGARB_OPTIONS, CHANNELS, channels, segarb_options),
                    save_dir=save_dir, raw_storage=raw_storage, save_plots=save_plots, plot_channels=PLOT_CHANNELS, label='mixed', metadata=settings)


if __name__ == '__main__':
    run_test()
