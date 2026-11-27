"""Four-slot volatile-memristor waveforms and explicit execution schedules.

Reusable binary-word encoder, schedule validation and single/separate compilation.
Experiment entries supply their word order and pulse parameters.
"""
from __future__ import annotations

import math
import random

import numpy as np
import pandas as pd

from keithley4200.pmu.pmu_tests import (
    KXCI_MAX_DATA_POINTS, validate_segment_arb_configs, validate_sample_rate,
)

FIRST_ROUND = (
    '0101', '0001', '1011', '0111', '0110', '1000', '0100', '0000',
    '1100', '1010', '1001', '0011', '1101', '1110', '1111', '0010',
)
ALL_WORDS = tuple(f'{i:04b}' for i in range(16))

# Units: V and seconds. Write/read dwell are platform times; both have independent edges.
DEFAULT_PARAMS = {
    # 1. Definition of a "1": rise -> plateau -> fall -> gap is one unit, repeated pulse_count times.
    #    A "0" uses the same unit and count at 0 V, so every bit slot has a fixed width and stays aligned.
    #    Bit duration = pulse_count × (rise_s + dwell_s + fall_s + pulse_gap_s).
    'write_v': 7.0,
    'rise_s': 100e-9,
    'dwell_s': 100e-6,  # Write plateau, without edges.
    'fall_s': 100e-9,
    'pulse_gap_s': 0.0,  # 0 V wait at the end of each unit; also applied after the last unit. Not sampled.
    'pulse_count': 1,  # Units per bit; 1 = a single pulse.
    'write_measure_type': 0,  # 0: off; 1: plateau spot mean; 2: pulse waveform including edges.
    # 2. Between bits, and between write and read.
    'toff_s': 1e-6,  # Between adjacent bits: end of a bit's last unit to the start of the next bit.
    'read_delay_s': 1e-6,  # End of bit 4 (including its last pulse_gap_s) to the rise of the first read pulse.
    # 3. Read pulses; extraction fractions refer to the read plateau, excluding edges.
    'read_v': 2.0,
    'read_dwell_s': 100e-6,
    'read_rise_s': 100e-9,
    'read_fall_s': 100e-9,
    'read_count': 10,
    'read_gap_s': 1e-6,  # End of one read to start of the next.
    'read_window_start_fraction': 0.2,
    'read_window_stop_fraction': 0.8,
    'capture': 'waveform',  # waveform: type 2; spot: type 1 per read window.
    'sample_rate': None,  # No SAMPLE:RATE command; KXCI chooses/adjusts the rate.
    # 4. Unmeasured, hardware-timed 0 V tail after the LAST read.
    'rest_s': 2.0,
}


def word_string(word):
    if not isinstance(word, str) or len(word) != 4 or set(word) - {'0', '1'}:
        raise ValueError("word must be a four-character binary STRING, e.g. '0101'")
    return word


def positive_integer(value, label):
    if isinstance(value, (bool, str)) or not math.isfinite(float(value)) or value != int(value) or value < 1:
        raise ValueError(f'{label} must be a positive integer')
    return int(value)


def read_window_seconds(p):
    """Convert read-plateau fractions to pulse-relative seconds (including rise offset)."""
    start, stop = p['read_window_start_fraction'], p['read_window_stop_fraction']
    if not 0 <= start < stop <= 1:
        raise ValueError('Read fractions must satisfy 0 <= start < stop <= 1')
    return (p['read_rise_s'] + start * p['read_dwell_s'],
            p['read_rise_s'] + stop * p['read_dwell_s'])


def parameters(overrides=None):
    overrides = dict(overrides or {})
    if 'read_measure_type' in overrides:
        read_mode = overrides.pop('read_measure_type')
        if isinstance(read_mode, bool) or read_mode not in (0, 1, 2):
            raise ValueError('read_measure_type must be 0, 1, or 2')
        # Explicit legacy capture overrides remain supported for existing callers.
        overrides.setdefault('capture', {0: 'off', 1: 'spot', 2: 'waveform'}[read_mode])
    unknown = overrides.keys() - DEFAULT_PARAMS.keys()
    if unknown:
        raise ValueError(f'Unknown parameters: {sorted(unknown)}')
    p = {**DEFAULT_PARAMS, **overrides}
    for name, value in p.items():
        if name not in ('capture', 'sample_rate') and (isinstance(value, bool) or not math.isfinite(float(value))):
            raise ValueError(f'{name} must be finite and numeric')
    if p['capture'] not in ('off', 'waveform', 'spot'):
        raise ValueError('capture must be off, waveform or spot')
    if p['write_measure_type'] not in (0, 1, 2):
        raise ValueError('write_measure_type must be 0, 1, or 2')
    p['write_measure_type'] = int(p['write_measure_type'])
    p['read_count'] = positive_integer(p['read_count'], 'read_count')
    p['pulse_count'] = positive_integer(p['pulse_count'], 'pulse_count')
    if p['pulse_count'] > 1e12:
        raise ValueError('pulse_count exceeds the KXCI loop range 1..1e12')
    p['sample_rate'] = validate_sample_rate(p['sample_rate'], 'sample_rate')
    if max(abs(p['write_v']), abs(p['read_v'])) > 10:
        raise ValueError('This entry uses the INIT default 10 V source range')
    for name in ('dwell_s', 'toff_s', 'read_delay_s', 'rise_s', 'fall_s', 'pulse_gap_s', 'read_dwell_s', 'read_rise_s', 'read_fall_s', 'read_gap_s', 'rest_s'):
        value = p[name]
        if value < 0 or (value == 0 and name not in ('toff_s', 'read_delay_s', 'pulse_gap_s', 'read_gap_s', 'rest_s')):
            raise ValueError(f'Invalid duration: {name}')
        if value and (value < 20e-9 or not math.isclose(value / 1e-8, round(value / 1e-8), abs_tol=1e-5, rel_tol=0)):
            raise ValueError(f'{name} must be >=20 ns on the 10 ns grid, or an allowed zero gap')
    window_start, window_stop = read_window_seconds(p)
    if not (p['read_rise_s'] <= window_start < window_stop <= p['read_rise_s'] + p['read_dwell_s']):
        raise ValueError('Read window must be inside the flat part of the read pulse')
    for value in (window_start, window_stop):
        if not math.isclose(value / 1e-8, round(value / 1e-8), abs_tol=1e-5, rel_tol=0):
            raise ValueError('Read rise plus fraction times read_dwell_s must use the 10 ns grid')
    return p


def _segment(start, stop, duration, mode=0, window=None):
    if not 20e-9 <= duration <= 1 or not math.isclose(duration / 1e-8, round(duration / 1e-8), abs_tol=1e-5, rel_tol=0):
        raise ValueError('Each hardware segment must be 20 ns to 1 s, on the 10 ns grid')
    lo, hi = window if window is not None else (0., duration)
    return (float(start), float(stop), float(duration), mode, lo if mode else 0., hi if mode else 0.)


def _zero(duration, mode=0, *, minimum_segments=1):
    # Split evenly to avoid a tiny floating-point remainder after integer seconds.
    if not duration:
        return []
    ticks = round(duration / 1e-8)
    n = max(minimum_segments, math.ceil(ticks / 100_000_000))
    if ticks < 2 * n:
        raise ValueError('A standalone zero-voltage sequence needs at least 60 ns for 3 segments; inline pulse gaps may still be 20 ns')
    if n > 2048:
        raise ValueError('Zero-voltage gap is too long for this sequence')
    q, r = divmod(ticks, n)
    return [_segment(0, 0, (q + (i < r)) * 1e-8, mode) for i in range(n)]


def _pulse(voltage, dwell, p, *, read=False):
    measure = {'off': 0, 'spot': 1, 'waveform': 2}[p['capture']] if read else p['write_measure_type']
    mode = 2 if measure == 2 else 0
    rise = p['read_rise_s'] if read else p['rise_s']
    fall = p['read_fall_s'] if read else p['fall_s']
    window = tuple(p[key] * p['read_dwell_s'] for key in ('read_window_start_fraction', 'read_window_stop_fraction'))
    return [
        _segment(0, voltage, rise, mode),
        _segment(voltage, voltage, dwell, measure,
                 window if read and measure == 1 else None),
        _segment(voltage, 0, fall, mode),
    ]


def _configs(sequences, channels):
    if tuple(channels) not in ((1, 2), (2, 1)):
        raise ValueError('Use the two PMU1 channels, (1, 2) or (2, 1)')
    result = {ch: [] for ch in channels}
    for sid, segments in sequences.items():
        # KXCI -958: each sequence needs at least 3 segments. Only redivide
        # unmeasured 0 V waits; never add time or split measured windows.
        if len(segments) < 3:
            if not segments or any(s[0] != 0 or s[1] != 0 or s[3] != 0 for s in segments):
                raise ValueError(f'Sequence {sid} needs at least 3 segments')
            ticks = sum(round(s[2] / 1e-8) for s in segments)
            segments = _zero(ticks * 1e-8, minimum_segments=3)
        arrays = [list(items) for items in zip(*segments)]
        result[channels[0]].append((sid, *arrays))
        result[channels[1]].append((sid, [0.] * len(segments), [0.] * len(segments),
                                     *[a.copy() for a in arrays[2:]]))
    validate_segment_arb_configs(result)
    return result


def _check_point_budget(waveform_duration, shortest_window, spot_points):
    """Check unavoidable limits, never a requested-rate point estimate.

    KXCI 7-24 requires 1/shortest window <= 65536/total measured duration.
    Type 1 produces one returned average per window; type 2 count is unknown
    until acquisition. Unmeasured idle/rest does not enter the duration.
    """
    if spot_points >= KXCI_MAX_DATA_POINTS:
        raise ValueError('Spot measurements reach/exceed the 65536-point buffer; reduce the plan or use separate execution')
    if waveform_duration:
        fastest = (KXCI_MAX_DATA_POINTS - spot_points) / waveform_duration
        slowest = 1. / shortest_window
        if slowest > min(200e6, fastest) * (1 + 1e-12):
            minimum_points = math.ceil(waveform_duration * slowest + spot_points - 1e-8)
            raise ValueError(
                'No sample rate can fit both the shortest measurement window and the 65536-point buffer: '
                f'measured waveform={waveform_duration:.9g} s, shortest measured segment={shortest_window:.9g} s, '
                f'required rate>={slowest:.9g} Sa/s, buffer allows<={fastest:.9g} Sa/s, '
                f'minimum points={minimum_points}/channel at this compiled prefix. '
                "Use EXECUTION='separate' or fewer trials per EXECUTE; "
                'alternatively reduce waveform acquisition (write_measure_type=0/1, capture=spot). '
                'Separate execution uses PC rest instead of hardware-timed rest. '
                'Changing sample_rate alone cannot satisfy these conflicting bounds.')
        return None  # Do not present a requested/default rate as the real rate.
    return spot_points


def build_word(word, overrides=None, channels=(1, 2)):
    """ONE EXECUTE: four slots, N reads, then zero-voltage rest.

    Hardware loops repeat only the read sequence; they never repeat the word.
    """
    word = word_string(word)
    p = parameters(overrides)
    mode = 2 if p['capture'] == 'waveform' else 0
    n = p['pulse_count']
    sequences, execution, inline = {}, [], []

    def add(segments, loops, reuse=False, sid=None):
        # reuse=True: loop units with identical content are defined once (e.g. the four units of 1111).
        key = tuple(segments)
        if sid is None and reuse:
            sid = next((k for k, v in sequences.items() if tuple(v) == key), None)
        if sid not in sequences:
            sid = max(sequences, default=0) + 1 if sid is None else sid
            sequences[sid] = list(segments)
        execution.append((sid, loops))

    def flush():
        if inline:
            add(inline.copy(), 1)
            inline.clear()

    for index, bit in enumerate(word):
        # "0" and "1" use the same unit with a different voltage, so every bit slot has the same width.
        unit = _pulse(p['write_v'] if bit == '1' else 0., p['dwell_s'], p) + _zero(p['pulse_gap_s'])
        if n > 1:
            # The first n-1 units use a hardware loop; the last unit and the following gap join the next segment,
            # so a very short toff never becomes a sequence of fewer than 3 segments on its own.
            flush()
            add(unit, n - 1, reuse=True)
        inline.extend(unit)
        gap = p['toff_s'] if index < 3 else p['read_delay_s']
        inline.extend(_zero(gap))  # Inter-write/read-delay gaps are not acquired.
    flush()
    read = _pulse(p['read_v'], p['read_dwell_s'], p, read=True)
    read_duration = p['read_rise_s'] + p['read_dwell_s'] + p['read_fall_s']
    write_sequences = max(sequences)
    if p['read_count'] > 1:
        add(read + _zero(p['read_gap_s'], mode), p['read_count'] - 1, sid=write_sequences + 1)
    # Only the final read carries rest; repeated reads keep their normal gap.
    # The sequence number is fixed at "write sequences + 2", matching the 1/2/3 numbering of single-pulse words.
    add(read + _zero(p['rest_s']), 1, sid=write_sequences + 2)
    configs = _configs(sequences, channels)
    wave_duration, shortest, spot_points = 0., None, 0
    for sid, loops in execution:
        for _, _, _, mt, lo, hi in sequences[sid]:
            if mt == 2:
                duration = hi - lo
                wave_duration += loops * duration
                shortest = duration if shortest is None else min(shortest, duration)
            elif mt == 1:
                spot_points += loops
    points = _check_point_budget(wave_duration, shortest, spot_points)
    bit_duration = n * (p['rise_s'] + p['dwell_s'] + p['fall_s'] + p['pulse_gap_s'])
    word_end = 4 * bit_duration + 3 * p['toff_s']
    starts = word_end + p['read_delay_s'] + np.arange(p['read_count']) * (read_duration + p['read_gap_s'])
    return dict(params=p, word=word, seq_configs=configs,
                seq_list={ch: execution.copy() for ch in channels},
                read_starts=starts, word_end_s=word_end, estimated_points=points,
                waveform_duration_s=wave_duration, shortest_window_s=shortest, spot_points=spot_points,
                duration_s=float(starts[-1] + read_duration + p['rest_s']))


def build_conditioning(overrides=None, *, count=200, gap_s=1e-6, recovery_s=600., channels=(1, 2)):
    p = parameters({**(overrides or {}), 'capture': 'spot', 'write_measure_type': 0})
    count = positive_integer(count, 'conditioning count')
    if count > 1e12:
        raise ValueError('Conditioning count exceeds the hardware loop limit')
    if not math.isfinite(gap_s) or gap_s < 0 or not math.isclose(gap_s / 1e-8, round(gap_s / 1e-8), abs_tol=1e-5, rel_tol=0):
        raise ValueError('Conditioning gap must be nonnegative and on the 10 ns grid')
    # One pulse per loop; a final pulse omits the gap so recovery starts at its end.
    pulse = _pulse(p['write_v'], p['dwell_s'], p)
    gap = _zero(gap_s)
    if not math.isfinite(recovery_s) or not 0 <= recovery_s <= 1e12:
        raise ValueError('Recovery must be finite, nonnegative and within the loop limit')
    recovery_ticks = round(recovery_s / 1e-8)
    if not math.isclose(recovery_ticks * 1e-8, recovery_s, abs_tol=1e-12, rel_tol=0):
        raise ValueError('Recovery must be nonnegative and on the 10 ns grid')
    seqs, order = {1: pulse + gap, 2: pulse}, []
    if count > 1:
        order.append((1, count - 1))
    order.append((2, 1))
    seconds, remainder = divmod(recovery_ticks, 100_000_000)
    if seconds:
        seqs[3] = _zero(1.)
        order.append((3, seconds))
    if remainder:
        seqs[4] = _zero(remainder * 1e-8)
        order.append((4, 1))
    return dict(seq_configs=_configs(seqs, channels), seq_list={ch: order.copy() for ch in channels},
                duration_s=count * (p['rise_s'] + p['dwell_s'] + p['fall_s']) + (count - 1) * gap_s + recovery_s)


def _append(rows, word, p, round_id, repeat, reference):
    pair = 1 + sum(row['role'] == 'word' for row in rows)
    for role, value in ([('reference', '0000'), ('word', word)] if reference else [('word', word)]):
        rows.append(dict(trial=len(rows) + 1, pair=pair, round=round_id, repeat=repeat,
                         role=role, word=word_string(value), write_v=p['write_v'],
                         dwell_s=p['dwell_s'], toff_s=p['toff_s'], read_delay_s=p['read_delay_s'],
                         pulse_count=p['pulse_count'], pulse_gap_s=p['pulse_gap_s']))


def systematic_plan(blocks, overrides=None, *, reference=True):
    """[(word, repeats), ...], in exactly the caller's order."""
    p = parameters(overrides)
    rows = []
    for block_id, (word, repeats) in enumerate(blocks, 1):
        word_string(word)
        for repeat in range(1, positive_integer(repeats, 'repeats') + 1):
            _append(rows, word, p, block_id, repeat, reference)
    if not rows:
        raise ValueError('At least one word is required')
    return pd.DataFrame(rows)


def mixed_blocks_plan(blocks, overrides=None, *, toffs=(1e-6, 10e-6, 100e-6),
                      shuffle=False, seed=20261104, reference=True, shuffle_first=False):
    """[(word1, word2, ..., repeats), ...]; repeat each block's complete word list.

    Round numbers and the toff cycle continue across blocks. Repeat is local to
    the block. By default each block's first repetition preserves its supplied
    order and shuffling affects only later repetitions; shuffle_first=True
    shuffles every repetition. The same seed always gives the same order.
    Every word remains a complete encoding/read/rest trial.
    """
    p = parameters(overrides)
    parsed = []
    for block in blocks:
        if not isinstance(block, (tuple, list)) or len(block) < 2:
            raise ValueError("Each block must be (word1, ..., repeats), e.g. ('1111', '0000', 10)")
        words = [word_string(word) for word in block[:-1]]
        parsed.append((words, positive_integer(block[-1], 'block repeats')))
    toffs = list(toffs)
    if not parsed or not toffs:
        raise ValueError('blocks and toffs cannot be empty')
    conditions = [parameters({**p, 'toff_s': value}) for value in toffs]
    rows = []
    rng = random.Random(seed)
    round_id = 0
    for block_id, (words, repeats) in enumerate(parsed, 1):
        for repeat in range(1, repeats + 1):
            round_params = conditions[round_id % len(conditions)]
            round_id += 1
            order = words.copy()
            if shuffle and (repeat > 1 or shuffle_first):
                rng.shuffle(order)
            for word in order:
                first = len(rows)
                _append(rows, word, round_params, round_id, repeat, reference)
                for row in rows[first:]:
                    row['block'] = block_id
    return pd.DataFrame(rows)


def mixed_plan(words=FIRST_ROUND, overrides=None, *, rounds=30, toffs=(1e-6, 10e-6, 100e-6),
               shuffle=False, seed=20261104, reference=True, shuffle_first=False):
    """Repeat a complete word list each round; shuffle_first=True also shuffles round 1."""
    words = list(words)
    if not words:
        raise ValueError('words cannot be empty')
    # Keep the legacy plan schema while sharing the same scheduling engine.
    return mixed_blocks_plan([(*words, rounds)], overrides, toffs=toffs, shuffle=shuffle, seed=seed,
                             reference=reference, shuffle_first=shuffle_first).drop(columns='block')


def validate_plan(plan, overrides=None, channels=(1, 2)):
    """Validate every condition BEFORE connecting; do not infer role from word=0000."""
    p = parameters(overrides)
    columns = {'trial', 'pair', 'round', 'repeat', 'role', 'word', 'write_v', 'dwell_s', 'toff_s'}
    if not columns.issubset(plan.columns) or plan.empty:
        raise ValueError(f'Plan needs nonempty columns {sorted(columns)}')
    if list(plan.trial) != list(range(1, len(plan) + 1)):
        raise ValueError('trial must be sequential, starting at 1')
    plan = plan.copy()
    if 'read_delay_s' not in plan:
        plan['read_delay_s'] = p['read_delay_s']
    records = plan.to_dict('records')
    seen_pairs, checked = set(), set()
    for i, row in enumerate(records):
        word_string(row['word'])
        for name in ('pair', 'round', 'repeat'):
            positive_integer(row[name], name)
        if row['role'] not in ('reference', 'word'):
            raise ValueError('role must be reference or word')
        if row['role'] == 'reference':
            if row['word'] != '0000' or i + 1 == len(records):
                raise ValueError('Reference must be 0000 immediately before its word')
            nxt = records[i + 1]
            if nxt['role'] != 'word' or any(row[k] != nxt[k] for k in ('pair', 'round', 'repeat', 'write_v', 'dwell_s', 'toff_s', 'read_delay_s')):
                raise ValueError('Reference and word conditions/pair must match')
        else:
            if row['pair'] in seen_pairs:
                raise ValueError('Each word must have a unique pair identifier')
            seen_pairs.add(row['pair'])
        key = (row['word'], row['write_v'], row['dwell_s'], row['toff_s'], row['read_delay_s'])
        if key not in checked:
            build_word(row['word'], {**p, **{k: row[k] for k in ('write_v', 'dwell_s', 'toff_s', 'read_delay_s')}}, channels)
            checked.add(key)
    return plan.copy()


def compile_plan(plan, overrides=None, channels=(1, 2), *, execution='separate', hardware_rest=None):
    """Compile explicit batches. Never silently split a requested single EXECUTE."""
    if execution not in ('separate', 'single'):
        raise ValueError('execution must be separate or single')
    p = parameters(overrides)
    hardware_rest = execution == 'single' if hardware_rest is None else hardware_rest
    pc_rest = 0. if hardware_rest else p['rest_s']
    p = {**p, 'rest_s': p['rest_s'] if hardware_rest else 0.}
    plan = validate_plan(plan, p, channels)
    models = ((row, build_word(row['word'], {**p, **{k: row[k] for k in ('write_v', 'dwell_s', 'toff_s', 'read_delay_s')}}, channels))
              for row in plan.to_dict('records'))
    batches = _compile_models(models, channels, execution=execution)
    for batch in batches:
        for model in batch['trials']:
            model['pc_rest_s'] = pc_rest
    return batches


def _compile_models(models, channels=(1, 2), *, execution='separate'):
    """Shared sequence deduplication and batching for word and pulse-history trials."""
    if execution not in ('separate', 'single'):
        raise ValueError('execution must be separate or single')
    batches = []
    batch = None
    for row, model in models:
        if batch is None or execution == 'separate':
            batch = dict(seq_configs={ch: [] for ch in channels}, seq_list={ch: [] for ch in channels},
                         trials=[], duration_s=0., estimated_points=0, definitions={},
                         waveform_duration_s=0., shortest_window_s=None, spot_points=0)
            batches.append(batch)
        remap = {}
        for cfg in model['seq_configs'][channels[0]]:
            key = tuple(tuple(a) for a in cfg[1:])
            if key not in batch['definitions']:
                sid = len(batch['definitions']) + 1
                batch['definitions'][key] = sid
                for ch in channels:
                    original = next(c for c in model['seq_configs'][ch] if c[0] == cfg[0])
                    batch['seq_configs'][ch].append((sid, *original[1:]))
            remap[cfg[0]] = batch['definitions'][key]
        for ch in channels:
            for sid, loops in model['seq_list'][ch]:
                mapped = (remap[sid], loops)
                if batch['seq_list'][ch] and batch['seq_list'][ch][-1][0] == mapped[0]:
                    previous = batch['seq_list'][ch].pop()
                    mapped = (mapped[0], previous[1] + mapped[1])
                batch['seq_list'][ch].append(mapped)
        model['origin_s'] = batch['duration_s']
        model['row'] = row
        batch['trials'].append(model)
        batch['duration_s'] += model['duration_s']
        batch['waveform_duration_s'] += model['waveform_duration_s']
        batch['spot_points'] += model['spot_points']
        if model['shortest_window_s'] is not None:
            previous = batch['shortest_window_s']
            batch['shortest_window_s'] = model['shortest_window_s'] if previous is None else min(previous, model['shortest_window_s'])
        batch['estimated_points'] = _check_point_budget(batch['waveform_duration_s'], batch['shortest_window_s'], batch['spot_points'])
        validate_segment_arb_configs(batch['seq_configs'])
    return batches
