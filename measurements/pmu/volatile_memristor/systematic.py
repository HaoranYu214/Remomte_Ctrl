# -*- coding: utf-8 -*-
"""Part 1: repeat each selected word before moving to the next word."""
from pathlib import Path
import sys

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'pyproject.toml').is_file())
for path in (REPO_ROOT, REPO_ROOT / 'src'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.measurement_parameters import remap_channel_options
from keithley4200.pmu.volatile_protocol import build_word, ALL_WORDS, systematic_plan
from keithley4200.pmu.volatile import run_plan, run_conditioning
from keithley4200.pmu.volatile_results import analyze

# Instrument and output location; set per experiment.
INST = 'TCPIP0::192.0.2.1::1225::SOCKET'  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)  # The first channel outputs words/reads; the second stays at 0 V.
CURRENT_RANGES = {1: 1e-4, 2: 1e-4}  # Measurement range, A (not compliance).
PLOT_CHANNELS = (1, 2)  # Currents to plot: (1,) I1 only; (1, 2) I1 and I2 (one set of figures each). Both channels are always saved.
SAVE_DIR = Path("data/volatile_memristor/systematic")

SEGARB_OPTIONS = {
    "ENABLE_CONNECTION_COMP": False,
    "ENABLE_LOAD_CONFIG": True,
    "LOAD_RESISTANCE": 1e6,
    "ENABLE_LLEC": False,
}

# 1. Order: exactly 1111 x10, then 1001 x10. Alternatively [(w, 10) for w in ALL_WORDS].
BLOCKS = [ ('0000', 5), ('1111', 5), ('1001', 5), ('1100', 5)]
# BLOCKS = [('1000', 10), ('1100', 10), ('1110', 10), ('1111', 10)]
# BLOCKS = [('0000', 10), ('1100', 10), ('0011', 10), ('1001', 10), ('0110', 10), ('1010', 10), ('0101', 10), ('1111', 10), ('0111', 10), ('1011', 10), ('1101', 10), ('1110', 10), ('0010', 10), ('0100', 10), ('1000', 10), ('0001', 10)]
# BLOCKS = [('1111', 1), ('0000', 1)] * 10 + [('1001', 10)]

# BLOCKS = [('0000', 5), ('1111', 10), ('0000', 100)]  # Measures the decay after 1111.
REFERENCE_BEFORE_EACH = True  # True adds a separate 0000 reference before EACH word.

# 2. Execution: single = whole plan in ONE EXECUTE; separate = one trial per EXECUTE.
EXECUTION = 'separate'  # 'single' or 'separate'
PREVIEW_ONLY = False

# 3. Pulse/read settings. Write/read dwell both exclude their independent edges. Rest follows the last read.
params = {

    # -- Definition of a "1": rise -> plateau -> fall -> gap is one unit, repeated pulse_count times --
    # A "0" uses the same unit and count at 0 V, so every bit has the same duration and stays aligned.
    # Bit duration = pulse_count × (rise_s + dwell_s + fall_s + pulse_gap_s).
    'write_v': 7,  # Write voltage, V; a 1 bit outputs this voltage, a 0 bit stays at 0 V.
    'rise_s': 1e-7,  # Rise time, s.
    'dwell_s': 1e-5,  # Write plateau, s, without the edges.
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


def run_test(blocks=None, params_override=None, *, reference=None, execution=None,
             preview_only=None, inst=INST, channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR, segarb_options=None, raw_storage='excel', save_plots=True):
    p = {**params, **(params_override or {})}
    ref = REFERENCE_BEFORE_EACH if reference is None else reference
    chosen = BLOCKS if blocks is None else blocks
    plan = systematic_plan(chosen, p, reference=ref)
    return run_plan(plan, p, execution=EXECUTION if execution is None else execution,
                    preview_only=PREVIEW_ONLY if preview_only is None else preview_only,
                    inst=inst, channels=channels, current_ranges=CURRENT_RANGES if current_ranges is None else current_ranges,
                    segarb_options=remap_channel_options(SEGARB_OPTIONS, CHANNELS, channels, segarb_options),
                    save_dir=save_dir, raw_storage=raw_storage, save_plots=save_plots, plot_channels=PLOT_CHANNELS, label='systematic', metadata={'blocks': chosen, 'reference': ref})


def run_code(word, repeats=1, *, params_override=None, **kwargs):
    """Repeat the given words with this file's parameters, execution mode and preview setting."""
    return run_test([(word, repeats)], params_override=params_override, **kwargs)


if __name__ == '__main__':
    run_test()
