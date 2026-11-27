"""Pulse-history experiments: old/new writes and matched-current decay.

Reuse the volatile runner, sequence compiler, pulse primitives and read extraction.
Reference trials contain reads only; their explicit role controls subtraction.
"""
from pathlib import Path
import csv
import math
import itertools

import numpy as np
import pandas as pd

from .volatile_protocol import (
    parameters, positive_integer, _pulse, _zero, _configs, _check_point_budget,
    _compile_models,
)

CONDITION_KEYS = ['experiment', 'recipe', 'prep_pulses', 'wait_s', 'new_pulses',
                  'read_delay_s', 'write_v', 'dwell_s', 'toff_s', 'n_reads']


def _count(value, name):
    if value == 0 and not isinstance(value, (bool, str)):
        return 0
    return positive_integer(value, name)


def _duration(value, name):
    if isinstance(value, (bool, str)) or not math.isfinite(value) or value < 0:
        raise ValueError(f'{name} must be finite and nonnegative')
    if value and (value < 20e-9 or not math.isclose(value / 1e-8, round(value / 1e-8), rel_tol=0, abs_tol=1e-5)):
        raise ValueError(f'{name} must use the 10 ns grid (minimum nonzero 20 ns)')
    return float(value)


def _condition(experiment, recipe, p, prep=0, wait=0., new=0, read_delay=1e-6):
    prep, new = _count(prep, 'prep_pulses'), _count(new, 'new_pulses')
    wait = _duration(wait, 'wait_s')
    delay = _duration(read_delay, 'read_delay_s')
    # word is a condition label for the shared extraction/storage layer, not bits.
    label = f'{recipe}: P{prep}, W{wait:g}s, N{new}, D{delay:g}s'
    return dict(experiment=experiment, recipe=str(recipe), word=label,
                prep_pulses=prep, wait_s=wait, new_pulses=new, read_delay_s=delay,
                write_v=p['write_v'], dwell_s=p['dwell_s'], toff_s=p['toff_s'],
                n_reads=p['read_count'])


def _append(rows, condition, round_id, pair, reference, source_trial=None):
    if reference:
        rows.append(dict(condition, trial=len(rows) + 1, pair=pair, round=round_id,
                         repeat=round_id, role='reference', word='read-only reference',
                         recipe='ref', prep_pulses=0, wait_s=0., new_pulses=0,
                         read_delay_s=0., source_trial=source_trial - 1 if source_trial else None))
    rows.append(dict(condition, trial=len(rows) + 1, pair=pair, round=round_id,
                     repeat=round_id, role='word', source_trial=source_trial))


def overwrite_plan(conditions=None, overrides=None, *, rounds=10, reference=False,
                   read_delay_s=None, essential_only=False):
    """Conditions are (old pulse count, wait in seconds, new pulse count)."""
    p = parameters(overrides)
    read_delay_s = p['read_delay_s'] if read_delay_s is None else read_delay_s
    conditions = list(itertools.product((0, 20), (.001, .01), (0, 1, 3, 10))) if conditions is None else list(conditions)
    prepared = [_condition('overwrite', 'P/W/n', p, *c, read_delay=read_delay_s) for c in conditions]
    if essential_only:
        prepared = [c for c in prepared if c['prep_pulses'] in (0, 20) and c['new_pulses'] in (0, 10) and math.isclose(c['wait_s'], .001)]
    if not prepared:
        raise ValueError('No overwrite conditions selected')
    rows, pair = [], 0
    for r in range(1, positive_integer(rounds, 'rounds') + 1):
        for condition in prepared:
            pair += 1
            _append(rows, condition, r, pair, reference)
    return pd.DataFrame(rows)


def decay_plan(recipes, overrides=None, *, rounds=20, reference=False, read_delay_s=None):
    """Each recipe specifies n_pulses, toff_s, wait_s (delay after final write).

    A positive wait_s replaces read_delay_s; A's default delay is exactly 100 ms.
    """
    p = parameters(overrides)
    read_delay_s = p['read_delay_s'] if read_delay_s is None else read_delay_s
    prepared = []
    for name, recipe in recipes.items():
        rp = parameters({**p, 'toff_s': recipe['toff_s']})
        wait = _duration(recipe.get('wait_s', 0.), 'recipe wait_s')
        prepared.append(_condition('decay', name, rp, new=recipe['n_pulses'],
                                   read_delay=wait if wait else read_delay_s))
    if not prepared:
        raise ValueError('At least one recipe is required')
    rows, pair = [], 0
    for r in range(1, positive_integer(rounds, 'rounds') + 1):
        for condition in prepared:
            pair += 1
            _append(rows, condition, r, pair, reference)
    return pd.DataFrame(rows)


def load_orders(path, experiment, overrides=None, *, reference=False, rounds=None,
                read_delay_s=None, essential_only=False):
    """Read the supplied exp2/3 CSV in its original order. Numeric units: us/ms.

    CSV controls per-trial writes, delays and read counts. Common read voltage,
    edges, read gap/window and rest still come from the entry parameters.
    """
    if experiment not in ('overwrite', 'decay'):
        raise ValueError('experiment must be overwrite or decay')
    p = parameters(overrides)
    read_delay_s = p['read_delay_s'] if read_delay_s is None else read_delay_s
    if rounds is not None:
        rounds = positive_integer(rounds, 'rounds')
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        source = list(csv.DictReader(stream))
    rows, pair = [], 0
    for index, row in enumerate(source):
        if row['role'] == 'reference':
            continue
        if row['role'] != 'measure':
            raise ValueError('CSV role must be reference or measure')
        r, trial = int(row['round']), int(row['trial'])
        if rounds is not None and r > rounds:
            continue
        if essential_only and experiment == 'overwrite' and row['essential'] != '1':
            continue
        if reference:
            previous = source[index - 1] if index else None
            if not previous or previous['role'] != 'reference' or previous['round'] != row['round'] or int(previous['trial']) + 1 != trial:
                raise ValueError('Each selected measurement needs its preceding CSV reference')
            if int(previous['n_reads']) != int(row['n_reads']):
                raise ValueError('Reference and measurement read counts must match')
        rp = parameters({**p, 'write_v': float(row['v_write']), 'dwell_s': float(row['ton_us']) * 1e-6,
                         'toff_s': float(row['toff_us']) * 1e-6, 'read_count': int(row['n_reads'])})
        if experiment == 'overwrite':
            condition = _condition(experiment, 'P/W/n', rp, int(row['prep_pulses']),
                                   float(row['wait_ms']) * .001, int(row['new_pulses']), read_delay_s)
        else:
            wait = float(row['wait_ms']) * .001
            condition = _condition(experiment, row['recipe'], rp, new=int(row['n_pulses']),
                                   read_delay=wait if wait else read_delay_s)
        pair += 1
        _append(rows, condition, r, pair, reference, trial)
    if not rows:
        raise ValueError('No measurements selected from CSV')
    return pd.DataFrame(rows)


def build_trial(row, overrides=None, channels=(1, 2)):
    """One old/write/read trial, using hardware loops for each pulse train."""
    p = parameters(overrides)
    if p['pulse_count'] != 1 or p['pulse_gap_s'] != 0:
        # Pulse counts here come from prep_pulses/new_pulses; the pulse spacing is toff_s.
        raise ValueError('Pulse-history trials use prep_pulses/new_pulses and toff_s; '
                         'pulse_count must be 1 and pulse_gap_s must be 0.')
    prep, new = _count(row['prep_pulses'], 'prep_pulses'), _count(row['new_pulses'], 'new_pulses')
    wait = _duration(row['wait_s'], 'wait_s')
    delay = _duration(row['read_delay_s'], 'read_delay_s')
    if max(prep, new) > 1e12:
        raise ValueError('Pulse train count exceeds the KXCI loop range 1..1e12')
    mode = 2 if p['capture'] == 'waveform' else 0
    sequences, order = {}, []
    elapsed, last_write_end = 0., 0.

    def add(segments, loops=1):
        nonlocal elapsed
        if not segments:
            return
        sid = len(sequences) + 1
        sequences[sid] = segments
        order.append((sid, loops))
        elapsed += sum(s[2] for s in segments) * loops

    def train(count):
        nonlocal last_write_end
        if count:
            pulse = _pulse(p['write_v'], p['dwell_s'], p)
            if count > 1:
                add(pulse + _zero(p['toff_s']), count - 1)
            add(pulse)
            last_write_end = elapsed

    train(prep)
    add(_zero(wait))  # Deliberate inter-train wait is not acquired.
    train(new)
    add(_zero(delay))  # A's 100 ms waiting period is not acquired.
    first_read = elapsed
    read = _pulse(p['read_v'], p['read_dwell_s'], p, read=True)
    if p['read_count'] > 1:
        add(read + _zero(p['read_gap_s'], mode), p['read_count'] - 1)
    # Append rest to the final read, outside the repeated-read loop.
    add(read + _zero(p['rest_s']))
    wave_duration, shortest, spots = 0., None, 0
    for sid, loops in order:
        for _, _, _, measure, lo, hi in sequences[sid]:
            if measure == 1:
                spots += loops
            elif measure == 2:
                duration = hi - lo
                wave_duration += loops * duration
                shortest = duration if shortest is None else min(shortest, duration)
    points = _check_point_budget(wave_duration, shortest, spots)
    read_period = p['read_rise_s'] + p['read_dwell_s'] + p['read_fall_s'] + p['read_gap_s']
    return dict(params=p, word=row['word'], seq_configs=_configs(sequences, channels),
                seq_list={ch: order.copy() for ch in channels},
                read_starts=first_read + np.arange(p['read_count']) * read_period,
                word_end_s=last_write_end, duration_s=elapsed, estimated_points=points,
                waveform_duration_s=wave_duration, shortest_window_s=shortest, spot_points=spots)


def compile_plan(plan, overrides=None, channels=(1, 2), *, execution='separate', hardware_rest=None):
    p = parameters(overrides)
    hardware_rest = execution == 'single' if hardware_rest is None else hardware_rest
    pc_rest = 0. if hardware_rest else p['rest_s']
    p = {**p, 'rest_s': p['rest_s'] if hardware_rest else 0.}
    if plan.empty or not set(CONDITION_KEYS + ['trial', 'pair', 'round', 'repeat', 'role', 'word']).issubset(plan.columns):
        raise ValueError('A nonempty pulse-history plan is required')
    records = plan.to_dict('records')
    if [r['trial'] for r in records] != list(range(1, len(records) + 1)):
        raise ValueError('trial must be sequential, starting at 1')
    pairs = set()

    def models():
        for index, row in enumerate(records):
            if row['role'] == 'reference':
                nxt = records[index + 1] if index + 1 < len(records) else None
                if not nxt or nxt['role'] != 'word' or nxt['pair'] != row['pair'] or nxt['n_reads'] != row['n_reads']:
                    raise ValueError('Reference must immediately precede its paired measurement')
                if any(row[k] != 0 for k in ('prep_pulses', 'new_pulses', 'wait_s', 'read_delay_s')):
                    raise ValueError('Reference is read-only and starts reading immediately')
            elif row['role'] == 'word':
                if row['pair'] in pairs:
                    raise ValueError('Measurement pair identifiers must be unique')
                pairs.add(row['pair'])
            else:
                raise ValueError('role must be word or reference')
            rp = parameters({**p, **{k: row[k] for k in ('write_v', 'dwell_s', 'toff_s', 'read_delay_s')}, 'read_count': row['n_reads']})
            yield row, build_trial(row, rp, channels)
    batches = _compile_models(models(), channels, execution=execution)
    for batch in batches:
        for model in batch['trials']:
            model['pc_rest_s'] = pc_rest
    return batches


def preview(batches, channels, **kwargs):
    from .volatile import _preview
    return _preview(batches, channels, model_builder=build_trial)


def analysis_tables(trials, reads, channels):
    trials, reads = pd.DataFrame(trials), pd.DataFrame(reads)
    tables = {key: pd.DataFrame() for key in ('Corrected', 'Statistics', 'CorrectedReads', 'CurveStatistics',
                                            'Comparison', 'ComparisonStatistics', 'DecayMetrics', 'DecayStatistics')}
    if reads.empty:
        return tables
    records = trials.to_dict('records')
    references = {}
    for i, row in enumerate(records):
        previous = records[i - 1] if i else None
        if row['role'] == 'word' and previous and previous['role'] == 'reference' and previous['pair'] == row['pair'] and previous['trial'] + 1 == row['trial']:
            references[row['trial']] = previous['trial']
    lookup = reads.set_index(['trial', 'read'])
    corrected = reads[reads.role == 'word'].copy()
    corrected['reference_trial'] = corrected.trial.map(references)
    for ch in channels:
        column = f'I_CH{ch}_A'
        corrected[f'delta_{column}'] = [r[column] - lookup.loc[(references[r['trial']], r['read']), column]
                                       if r['trial'] in references else np.nan for r in corrected.to_dict('records')]
        corrected[f't_after_write_CH{ch}_s'] = corrected[f't_after_word_CH{ch}_s']
    tables['CorrectedReads'] = corrected
    first = corrected[corrected['read'] == 1].copy()
    tables['Corrected'] = first
    stats = []
    for condition, group in corrected.groupby(CONDITION_KEYS + ['read'], sort=False):
        for ch in channels:
            for kind, column in (('raw', f'I_CH{ch}_A'), ('corrected', f'delta_I_CH{ch}_A')):
                valid = group[column].dropna()
                if len(valid):
                    stats.append(dict(zip(CONDITION_KEYS + ['read'], condition), channel=ch, kind=kind,
                                      word=group.iloc[0]['word'], n=len(valid), mean_A=valid.mean(), sd_A=valid.std(ddof=1),
                                      t_after_write_s=group[f't_after_write_CH{ch}_s'].mean()))
    curves = pd.DataFrame(stats)
    tables['CurveStatistics'] = curves
    tables['Statistics'] = curves[curves['read'] == 1].copy() if not curves.empty else curves
    comparisons, decay = [], []
    for ch in channels:
        for kind, column in (('raw', f'I_CH{ch}_A'), ('corrected', f'delta_I_CH{ch}_A')):
            subset = first[(first.experiment == 'overwrite') & first[column].notna()]
            keys = ['round', 'wait_s', 'write_v', 'dwell_s', 'toff_s', 'n_reads', 'read_delay_s']
            for values, group in subset.groupby(keys, sort=False):
                means = group.groupby(['prep_pulses', 'new_pulses'])[column].mean()
                if all(key in means.index for key in ((20, 10), (20, 0), (0, 10), (0, 0))):
                    old = means.loc[(20, 10)] - means.loc[(20, 0)]
                    fresh = means.loc[(0, 10)] - means.loc[(0, 0)]
                    comparisons.append(dict(zip(keys, values), channel=ch, kind=kind,
                                            increment_after_P20_A=old, increment_after_P0_A=fresh, interaction_A=old - fresh))
            for trial, group in corrected[(corrected.experiment == 'decay') & corrected[column].notna()].groupby('trial', sort=False):
                group = group.sort_values('read')
                r = group.iloc[0]
                initial = r[column]
                ratio50 = group.loc[group['read'] == 50, column]
                half = group[group[column] / initial <= .5] if initial else group.iloc[:0]
                decay.append(dict(trial=trial, round=r['round'], recipe=r['recipe'], channel=ch, kind=kind,
                                  first_I_A=initial, read50_over_read1=float(ratio50.iloc[0] / initial) if initial and len(ratio50) else np.nan,
                                  first_half_read=int(half.iloc[0]['read']) if not half.empty else np.nan))
    tables['Comparison'] = pd.DataFrame(comparisons)
    tables['DecayMetrics'] = pd.DataFrame(decay)
    if comparisons:
        keys = ['wait_s', 'write_v', 'dwell_s', 'toff_s', 'n_reads', 'read_delay_s', 'channel', 'kind']
        items = []
        for condition, group in tables['Comparison'].groupby(keys, sort=False):
            for metric in ('increment_after_P20_A', 'increment_after_P0_A', 'interaction_A'):
                values = group[metric].dropna()
                items.append(dict(zip(keys, condition), metric=metric, n=len(values),
                                  mean_A=values.mean(), sd_A=values.std(ddof=1)))
        tables['ComparisonStatistics'] = pd.DataFrame(items)
    if decay:
        items = []
        # Trial links retain complete recipe settings, so unlike recipes are not pooled.
        decay_frame = tables['DecayMetrics'].merge(first[['trial'] + CONDITION_KEYS], on=['trial', 'recipe'], validate='many_to_one')
        for condition, group in decay_frame.groupby(CONDITION_KEYS + ['channel', 'kind'], sort=False):
            for metric in ('first_I_A', 'read50_over_read1', 'first_half_read'):
                values = group[metric].dropna()
                items.append(dict(zip(CONDITION_KEYS + ['channel', 'kind'], condition), metric=metric,
                                  n=len(values), mean=values.mean(), sd=values.std(ddof=1)))
        tables['DecayStatistics'] = pd.DataFrame(items)
    return tables


def plot_results(trials, reads, stats, directory, channels, *, prefix='', plot_channels=None):
    from .volatile_results import _plotted
    channels = _plotted(channels, plot_channels)
    import matplotlib.pyplot as plt
    tables = analysis_tables(trials, reads, channels)
    curves = tables['CurveStatistics']
    if curves.empty:
        return []
    paths = []
    for ch in channels:
        selected = curves[curves.channel == ch]
        kind = 'corrected' if (selected.kind == 'corrected').any() else 'raw'
        selected = selected[selected.kind == kind]
        first = selected[selected['read'] == 1]
        fig, ax = plt.subplots(figsize=(12, 5), constrained_layout=True)
        ax.errorbar(np.arange(len(first)), first.mean_A * 1e6, yerr=first.sd_A.fillna(0) * 1e6, fmt='o', capsize=3)
        ax.set_xticks(np.arange(len(first)), first.word, rotation=55, ha='right', fontsize=7)
        ax.set(xlabel='Write condition', ylabel=f'CH{ch} {kind} first-read current (uA), mean +/- SD')
        path = Path(directory) / f'{prefix}response_CH{ch}.png'
        fig.savefig(path, dpi=180)
        plt.close(fig)
        paths.append(path)
        fig, ax = plt.subplots(figsize=(10, 6), constrained_layout=True)
        for _, group in selected.groupby(CONDITION_KEYS, sort=False):
            group = group.sort_values('read')
            x, y = group['read'].to_numpy(), group.mean_A.to_numpy() * 1e6
            sd = group.sd_A.fillna(0).to_numpy() * 1e6
            ax.plot(x, y, label=group.iloc[0].word)
            ax.fill_between(x, y - sd, y + sd, alpha=.12)
        ax.set(xlabel='Read pulse number', ylabel=f'CH{ch} {kind} current (uA), mean +/- SD')
        ax.legend(fontsize=6, loc='best')
        path = Path(directory) / f'{prefix}decay_CH{ch}.png'
        fig.savefig(path, dpi=180)
        plt.close(fig)
        paths.append(path)
    from .volatile_results import plot_delta_current
    paths.extend(plot_delta_current(tables['Corrected'], directory, channels, prefix=prefix, plot_channels=channels))
    return paths


def analyze(directory, plot_channels=None):
    from .volatile_results import analyze as shared_analyze
    return shared_analyze(directory, plot_channels=plot_channels)
