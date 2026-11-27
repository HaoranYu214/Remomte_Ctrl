"""Parameter sweep for the four-bit volatile word protocol.

One sweep = a list of conditions (each a complete parameter set) measured in
several passes. Every pass runs every condition once, conditions in a shuffled
order, so slow drift spreads over all conditions instead of biasing whichever
was measured last. One condition in one pass is one ordinary ``run_plan`` call
(words shuffled, 0000 reference before each word) saved in its own folder:

    <save_dir>/<label>_<time>_seed<seed>/pass_01/c03/run_r001.xlsx

After every pass ``sweep_summary.xlsx`` and the summary plots are rewritten, so
an interrupted sweep still leaves a usable summary.

Figure of merit per condition (metric channel, Delta I = word - its reference):
  * additive bit weights w1..w4 (least squares without intercept; 0000 -> 0);
  * sigma = pooled within-word SD of Delta I;
  * predicted single-shot accuracy for ALL 16 words, from the 16 model levels
    and sigma (Gaussian, nearest level). Chance is 1/16.
With the default screening words (four single-bit words + 1111) a condition
costs 10 trials per pass, yet still predicts how well all 16 words separate.
"""
from __future__ import annotations

import itertools
import json
import math
import random
import time
from pathlib import Path

import numpy as np
import pandas as pd

from keithley4200.output import save_atomic_workbook

from . import volatile as runner
from .volatile_protocol import DEFAULT_PARAMS, build_word, compile_plan, mixed_plan, parameters, word_string

SCREEN_WORDS = ('1000', '0100', '0010', '0001', '1111')
ALL_16 = tuple(f'{i:04b}' for i in range(16))
TRIAL_OVERHEAD_S = 1.2  # Measured overnight: 11.2 s per trial with rest_s = 10 (save + connect + download).
PIECE_OVERHEAD_S = 3.0  # Per run_plan call: workbook creation and session open/close.
SWEEPABLE = set(DEFAULT_PARAMS) | {'read_measure_type'}
_uA = 1e6


# ---------------------------------------------------------------- conditions

def _same(a, b):
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=0)
    except (TypeError, ValueError):
        return a == b


def _key(p):
    return tuple(sorted((k, float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                        for k, v in p.items()))


def format_value(name, value):
    if name.endswith('_s') and isinstance(value, (int, float)):
        for unit, scale in (('s', 1), ('ms', 1e-3), ('us', 1e-6), ('ns', 1e-9)):
            if abs(value) >= scale or unit == 'ns':
                return f'{value / scale:g} {unit}'
    return f'{value:g}' if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


def build_conditions(base, sweep=None, *, mode='one_at_a_time', extra=None):
    """Expand a sweep into explicit conditions.

    one_at_a_time: baseline + each listed value of each parameter alone (the
    others stay at baseline). grid: every combination. ``extra`` appends
    hand-written changes such as {'dwell_s': 20e-6, 'pulse_count': 125}.
    Identical parameter sets are kept once (the first label wins).
    """
    sweep = {k: list(v) for k, v in (sweep or {}).items()}
    unknown = set(sweep) - SWEEPABLE
    for change in extra or []:
        unknown |= set(change) - SWEEPABLE
    if unknown:
        raise ValueError(f'Unknown sweep parameters: {sorted(unknown)}')
    if any(not values for values in sweep.values()):
        raise ValueError('Every swept parameter needs at least one value')
    if mode == 'one_at_a_time':
        changes = [{}] + [{k: v} for k, values in sweep.items() for v in values
                          if not (k in base and _same(v, base[k]))]
    elif mode == 'grid':
        changes = [dict(zip(sweep, combo)) for combo in itertools.product(*sweep.values())] if sweep else [{}]
    else:
        raise ValueError("mode must be 'one_at_a_time' or 'grid'")
    changes += [dict(c) for c in extra or []]
    conditions, seen = [], set()
    for change in changes:
        p = parameters({**base, **change})
        key = _key(p)
        if key in seen:
            continue
        seen.add(key)
        number = len(conditions) + 1
        label = ', '.join(f'{k}={format_value(k, v)}' for k, v in change.items()
                          if not (k in base and _same(v, base[k]))) or 'baseline'
        conditions.append(dict(condition=number, name=f'c{number:02d}', label=label,
                               changes=change, params=p))
    if not conditions:
        raise ValueError('No conditions to measure')
    return conditions


def bit_slot_s(p):
    return p['pulse_count'] * (p['rise_s'] + p['dwell_s'] + p['fall_s'] + p['pulse_gap_s'])


def conditions_table(conditions, words, *, execution='separate'):
    rows = []
    for c in conditions:
        p = c['params']
        model = build_word('1111', {**p, 'rest_s': 0.})
        trial_s = model['duration_s'] + (p['rest_s'] + TRIAL_OVERHEAD_S if execution == 'separate' else p['rest_s'])
        rows.append(dict(condition=c['condition'], name=c['name'], label=c['label'],
                         **{f'set_{k}': v for k, v in c['changes'].items()},
                         write_v=p['write_v'], dwell_s=p['dwell_s'], pulse_count=p['pulse_count'],
                         pulse_gap_s=p['pulse_gap_s'], toff_s=p['toff_s'], read_delay_s=p['read_delay_s'],
                         read_v=p['read_v'], read_dwell_s=p['read_dwell_s'], read_count=p['read_count'],
                         rest_s=p['rest_s'], bit_slot_ms=bit_slot_s(p) * 1e3,
                         write_on_time_per_one_ms=p['pulse_count'] * p['dwell_s'] * 1e3,
                         word_ms=model['word_end_s'] * 1e3,
                         seconds_per_pass=2 * len(words) * trial_s + PIECE_OVERHEAD_S))
    return pd.DataFrame(rows)


def sweep_schedule(conditions, passes, seed, *, shuffle_conditions=True):
    """Every pass runs every condition once; same seed -> same order."""
    passes = int(passes)
    if passes < 1:
        raise ValueError('passes must be >= 1')
    rng = random.Random(seed)
    schedule = []
    for pass_index in range(1, passes + 1):
        order = [c['condition'] for c in conditions]
        if shuffle_conditions:
            rng.shuffle(order)
        for position, number in enumerate(order, 1):
            schedule.append(dict(pass_index=pass_index, position=position, condition=number,
                                 word_seed=rng.randrange(1, 2**31)))
    return schedule


def piece_plan(words, p, word_seed):
    """One condition, one pass: each word once, shuffled, 0000 reference before each."""
    return mixed_plan(list(words), p, rounds=1, toffs=[p['toff_s']], shuffle=True,
                      shuffle_first=True, seed=word_seed, reference=True)


# ---------------------------------------------------------------- running

def run_sweep(base, conditions, *, words=SCREEN_WORDS, passes=8, seed=None, shuffle_conditions=True,
              execution='separate', preview_only=True, inst=None, channels=(1, 2), current_ranges=None,
              segarb_options=None, save_dir, label='sweep', metric_channel=1, plot_channels=(1,),
              save_piece_plots=False, metadata=None, raw_storage='excel'):
    words = [word_string(w) for w in words]
    if len(set(words)) != len(words) or '0000' in words:
        raise ValueError('words must be distinct and must not include 0000 (0000 is the reference)')
    if metric_channel not in channels:
        raise ValueError('metric_channel must be one of the measured channels')
    if seed is None:
        seed = random.SystemRandom().randrange(1, 2**31)
    channels = tuple(channels)
    # Validate every condition before connecting.
    for c in conditions:
        compile_plan(piece_plan(words, c['params'], 1), c['params'], channels, execution=execution)
    table = conditions_table(conditions, words, execution=execution)
    schedule = sweep_schedule(conditions, passes, seed, shuffle_conditions=shuffle_conditions)
    total_s = float(table.seconds_per_pass.sum()) * passes
    with pd.option_context('display.width', 200, 'display.max_columns', 12):
        print(table[['name', 'label', 'bit_slot_ms', 'word_ms', 'seconds_per_pass']].to_string(index=False))
    print(f'sweep: {len(conditions)} conditions x {passes} passes, words {words}, seed {seed}; '
          f'estimated {total_s / 3600:.1f} h ({table.seconds_per_pass.sum() / 60:.0f} min per pass)')
    if preview_only:
        return dict(preview_only=True, conditions=table, schedule=pd.DataFrame(schedule),
                    estimated_s=total_s, seed=seed)

    top = Path(save_dir) / f"{label}_{time.strftime('%Y%m%d_%H%M%S')}_seed{seed}"
    top.mkdir(parents=True, exist_ok=False)
    settings = dict(label=label, seed=seed, words=words, passes=passes, execution=execution,
                    shuffle_conditions=shuffle_conditions, metric_channel=metric_channel,
                    channels=list(channels), current_ranges=current_ranges, instrument=inst,
                    base=base, metadata=metadata or {}, created_at=time.strftime('%Y-%m-%d %H:%M:%S'),
                    conditions=[dict(condition=c['condition'], name=c['name'], label=c['label'],
                                     changes=c['changes'], params=c['params']) for c in conditions])
    (top / 'sweep_settings.json').write_text(json.dumps(settings, indent=2, ensure_ascii=False, default=str),
                                             encoding='utf-8')
    by_id = {c['condition']: c for c in conditions}
    pieces, trials, reads = [], [], []
    started = time.time()

    def summarize():
        if trials:
            write_summary(top, conditions, pd.concat(reads, ignore_index=True), pd.DataFrame(pieces),
                          metric_channel=metric_channel, words=words)

    try:
        for index, item in enumerate(schedule, 1):
            c = by_id[item['condition']]
            p = c['params']
            folder = top / f"pass_{item['pass_index']:02d}" / c['name']
            print(f"=== piece {index}/{len(schedule)}: pass {item['pass_index']}/{passes}, "
                  f"{c['name']} ({c['label']})")
            piece_started = time.time()
            result = runner.run_plan(
                piece_plan(words, p, item['word_seed']), p, execution=execution, preview_only=False,
                inst=inst, channels=channels, current_ranges=current_ranges, save_dir=folder,
                label=label, segarb_options=segarb_options, raw_storage=raw_storage,
                save_plots=save_piece_plots, plot_channels=plot_channels,
                metadata=dict(metadata or {}, sweep=top.name, seed=seed, **item,
                              condition_label=c['label'], changes=c['changes']))
            piece = dict(piece=index, **item, name=c['name'], label=c['label'],
                         elapsed_h=(piece_started - started) / 3600,
                         output=str(Path(result['output_path']).relative_to(top)))
            pieces.append(piece)
            tags = dict(piece=index, pass_index=item['pass_index'], condition=item['condition'],
                        elapsed_h=piece['elapsed_h'])
            trials.append(result['trials'].assign(**tags))
            reads.append(result['reads'].assign(**tags))
            last = index == len(schedule)
            if last or schedule[index]['pass_index'] != item['pass_index']:
                try:
                    summarize()
                    print(f"pass {item['pass_index']} done; summary updated: {top / 'sweep_summary.xlsx'}")
                except Exception as exc:  # A plotting problem must not stop an overnight sweep.
                    print(f'Summary failed (data are saved per piece): {type(exc).__name__}: {exc}')
            if not last and execution == 'separate' and p['rest_s']:
                time.sleep(p['rest_s'])  # Same spacing as between trials.
    finally:
        (top / 'pieces.json').write_text(json.dumps(pieces, indent=2, ensure_ascii=False), encoding='utf-8')
        if trials and len(pieces) != len(schedule):
            try:
                summarize()
            except Exception as exc:
                print(f'Summary failed: {type(exc).__name__}: {exc}')
    return dict(directory=top, output_path=top / 'sweep_summary.xlsx', pieces=pd.DataFrame(pieces),
                conditions=table, seed=seed)


# ---------------------------------------------------------------- analysis

def _phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2))) if math.isfinite(x) else (1. if x > 0 else 0.)


def predicted_accuracy(levels, sigma):
    """Mean probability that one Gaussian read lands closest to its own level."""
    levels = np.sort(np.asarray(levels, float))
    if not (sigma > 0) or len(levels) < 2:
        return float('nan')
    gaps = np.diff(levels)
    total = 0.
    for k in range(len(levels)):
        below = gaps[k - 1] / 2 if k else math.inf
        above = gaps[k] / 2 if k < len(gaps) else math.inf
        total += _phi(above / sigma) - _phi(-below / sigma)
    return total / len(levels)


def _bits(word):
    return [int(b) for b in word]


def _mad(x):
    x = np.asarray(x, float)
    return 1.4826 * float(np.median(np.abs(x - np.median(x)))) if len(x) else float('nan')


def delta_table(reads, metric_channel=1):
    """Delta I per word trial (mean of all its reads minus the same for its reference)."""
    column = f'I_CH{metric_channel}_A'
    reads = pd.DataFrame(reads)
    if reads.empty or column not in reads:
        raise ValueError(f'No {column} reads to analyze (capture must not be off)')
    reads = reads.assign(word=reads['word'].astype(str).str.zfill(4))
    per_trial = (reads.groupby(['piece', 'trial'], as_index=False)
                 .agg(role=('role', 'first'), word=('word', 'first'), pair=('pair', 'first'),
                      condition=('condition', 'first'), pass_index=('pass_index', 'first'),
                      elapsed_h=('elapsed_h', 'first'), current=(column, 'mean')))
    ref = per_trial[per_trial.role == 'reference'][['piece', 'pair', 'current']].rename(columns={'current': 'ref'})
    words = per_trial[per_trial.role == 'word'].merge(ref, on=['piece', 'pair'], how='left')
    words['delta_uA'] = (words['current'] - words['ref']) * _uA
    words['ref_uA'] = words['ref'] * _uA
    words['current_uA'] = words['current'] * _uA
    words['outlier'] = False
    for _, index in words.groupby(['condition', 'word']).groups.items():
        values = words.loc[index, 'delta_uA']
        mad = _mad(values.dropna())
        if len(values) >= 5 and mad > 0:
            words.loc[index, 'outlier'] = (values - values.median()).abs() > 5 * mad
    words['used'] = ~words.outlier & words.delta_uA.notna()
    return words.drop(columns=['current', 'ref'])


def _decode_16(rows):
    """Leave-one-pass-out nearest-mean decoding; only when all 16 words were measured."""
    if set(rows.word) != set(ALL_16[1:]) or rows.pass_index.nunique() < 2:
        return float('nan')
    hits = total = 0
    for held in rows.pass_index.unique():
        train, test = rows[rows.pass_index != held], rows[rows.pass_index == held]
        means = train.groupby('word').delta_uA.mean()
        means.loc['0000'] = 0.  # Reference definition.
        for _, r in test.iterrows():
            hits += means.index[np.argmin(np.abs(means.values - r.delta_uA))] == r.word
            total += 1
    return hits / total if total else float('nan')


def _fit(rows):
    """Weights, their SE, pooled within-word sigma and predicted 16-word accuracy."""
    stats = rows.groupby('word').delta_uA.agg(['size', 'mean', 'std'])
    dof = int((stats['size'] - 1).clip(lower=0).sum())
    sigma = math.sqrt(float(((stats['size'] - 1) * stats['std'].fillna(0) ** 2).sum()) / dof) if dof else float('nan')
    x = np.array([_bits(w) for w in rows.word], float).reshape(-1, 4)
    y = rows.delta_uA.to_numpy(float)
    w = se = np.full(4, np.nan)
    if len(rows) > 4 and np.linalg.matrix_rank(x) == 4:
        w, *_ = np.linalg.lstsq(x, y, rcond=None)
        resid = y - x @ w
        s2 = float(resid @ resid) / (len(y) - 4)
        se = np.sqrt(np.diag(s2 * np.linalg.inv(x.T @ x)))
    levels = np.array([_bits(word) for word in ALL_16], float) @ w
    accuracy = predicted_accuracy(levels, sigma) if np.all(np.isfinite(w)) else float('nan')
    return stats, w, se, sigma, levels, accuracy


def _jackknife_se(rows):
    """Standard error of predicted accuracy, leaving out one whole pass at a time."""
    passes = rows.pass_index.unique()
    if len(passes) < 3:
        return float('nan')
    values = np.array([_fit(rows[rows.pass_index != p])[-1] for p in passes], float)
    if not np.all(np.isfinite(values)):
        return float('nan')
    n = len(values)
    return float(math.sqrt((n - 1) / n * np.sum((values - values.mean()) ** 2)))


def condition_metrics(deltas, conditions):
    metrics, weights_rows, word_rows = [], [], []
    for c in conditions:
        rows = deltas[(deltas.condition == c['condition']) & deltas.used]
        all_rows = deltas[deltas.condition == c['condition']]
        out = dict(condition=c['condition'], name=c['name'], label=c['label'], n_used=len(rows),
                   n_excluded=int(all_rows.outlier.sum()), passes=int(rows.pass_index.nunique()) if len(rows) else 0)
        stats, w, se, sigma, levels, accuracy = _fit(rows)
        for word, s in stats.iterrows():
            word_rows.append(dict(condition=c['condition'], name=c['name'], word=word, n=int(s['size']),
                                  delta_mean_uA=s['mean'], delta_sd_uA=s['std'],
                                  delta_sem_uA=s['std'] / math.sqrt(s['size']) if s['size'] > 1 else float('nan')))
        accuracy_se = _jackknife_se(rows)
        finite = np.all(np.isfinite(w))
        gaps = np.diff(np.sort(levels)) if finite else np.array([np.nan])
        misfit = (max(abs(stats.loc[word, 'mean'] - np.dot(_bits(word), w)) for word in stats.index)
                  if finite and len(stats) else float('nan'))
        refs = all_rows.ref_uA.dropna()
        out.update({f'w{i + 1}_uA': w[i] for i in range(4)})
        out.update({f'w{i + 1}_se_uA': se[i] for i in range(4)})
        out.update(sigma_uA=sigma, delta_1111_model_uA=float(np.sum(w)) if finite else float('nan'),
                   snr_1111=float(np.sum(w)) / sigma if finite and sigma > 0 else float('nan'),
                   min_gap_uA=float(np.min(gaps)) if finite else float('nan'),
                   dprime_min=float(np.min(gaps)) / sigma if finite and sigma > 0 else float('nan'),
                   predicted_acc_16=accuracy, predicted_acc_16_se=accuracy_se,
                   decoded_acc_16=_decode_16(rows), max_word_misfit_uA=misfit,
                   ref_mean_uA=float(refs.mean()) if len(refs) else float('nan'),
                   ref_sd_uA=float(refs.std()) if len(refs) > 1 else float('nan'))
        metrics.append(out)
        for i in range(4):
            weights_rows.append(dict(condition=c['condition'], name=c['name'], bit=i + 1,
                                     weight_uA=w[i], se_uA=se[i]))
    metrics = pd.DataFrame(metrics)
    if not metrics.empty:
        metrics.insert(3, 'rank', metrics.predicted_acc_16.rank(ascending=False, method='min'))
    return metrics, pd.DataFrame(weights_rows), pd.DataFrame(word_rows)


def write_summary(top, conditions, reads, pieces, *, metric_channel=1, words=SCREEN_WORDS):
    top = Path(top)
    deltas = delta_table(reads, metric_channel)
    metrics, weights, word_stats = condition_metrics(deltas, conditions)
    table = conditions_table(conditions, words)
    save_atomic_workbook({
        'Ranking': metrics.sort_values(['predicted_acc_16', 'condition'], ascending=[False, True]),
        'Conditions': table, 'Weights': weights, 'WordStats': word_stats,
        'Deltas': deltas, 'Pieces': pieces,
    }, top / 'sweep_summary.xlsx')
    plot_sweep(top, conditions, metrics, deltas)
    return metrics


def analyze_sweep(directory):
    """Rebuild sweep_summary.xlsx and plots from the saved per-piece workbooks."""
    top = Path(directory)
    settings = json.loads((top / 'sweep_settings.json').read_text(encoding='utf-8'))
    conditions = settings['conditions']
    pieces = json.loads((top / 'pieces.json').read_text(encoding='utf-8')) if (top / 'pieces.json').exists() else []
    if not pieces:  # Interrupted before pieces.json: find workbooks instead.
        raise ValueError('pieces.json is missing; nothing to analyze')
    reads = []
    for piece in pieces:
        path = top / piece['output']
        tags = dict(piece=piece['piece'], pass_index=piece['pass_index'], condition=piece['condition'],
                    elapsed_h=piece['elapsed_h'])
        reads.append(pd.read_excel(path, sheet_name='Reads', dtype={'word': str}).assign(**tags))
    return write_summary(top, conditions, pd.concat(reads, ignore_index=True),
                         pd.DataFrame(pieces), metric_channel=settings.get('metric_channel', 1),
                         words=settings.get('words', SCREEN_WORDS))


# ---------------------------------------------------------------- plots

_BIT_COLORS = ('#9ec5f4', '#5b9be6', '#2a6fc9', '#0d3f86')  # bit 1 (earliest) light -> bit 4 dark


def _style(ax):
    ax.grid(True, color='#e6e6e6', linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)


def plot_sweep(top, conditions, metrics, deltas):
    import matplotlib
    import matplotlib.ticker
    import matplotlib.pyplot as plt

    top = Path(top)
    paths = []
    if metrics.empty:
        return paths
    order = metrics.sort_values(['predicted_acc_16', 'condition'], ascending=[True, False])
    labels = [f"{r['name']}  {r['label']}" for _, r in order.iterrows()]

    # 1. Ranking by predicted 16-word accuracy.
    fig, ax = plt.subplots(figsize=(9, 0.42 * len(order) + 1.6), constrained_layout=True)
    y = np.arange(len(order))
    err = order.predicted_acc_16_se.to_numpy(float) * 100
    ax.barh(y, order.predicted_acc_16 * 100, color='#2a6fc9', height=0.6, label='predicted from weights and sigma',
            xerr=None if np.isnan(err).all() else err, error_kw=dict(elinewidth=1, ecolor='#444444', capsize=3))
    if order.decoded_acc_16.notna().any():
        ax.plot(order.decoded_acc_16 * 100, y, 'o', color='#e8663d', label='measured (leave-one-pass-out)')
    ax.axvline(100 / 16, color='#555555', linestyle='--', linewidth=1, label='chance 6.25 %')
    ax.set_yticks(y, labels, fontsize=8)
    ax.set_xlabel('Single-shot accuracy, all 16 words (%)')
    ax.set_title('Conditions ranked by 16-word separability (± SE, leave-one-pass-out)')
    ax.legend(loc='lower right', fontsize=8, frameon=False)
    _style(ax)
    paths.append(top / 'sweep_ranking.png')
    fig.savefig(paths[-1], dpi=150)
    plt.close(fig)

    # 2. Bit weights and sigma per condition (same order).
    fig, ax = plt.subplots(figsize=(9, 0.55 * len(order) + 1.6), constrained_layout=True)
    height = 0.18
    for i in range(4):
        ax.barh(y + (i - 1.5) * height, order[f'w{i + 1}_uA'], height=height * 0.9,
                xerr=order[f'w{i + 1}_se_uA'], color=_BIT_COLORS[i], label=f'bit {i + 1}',
                error_kw=dict(elinewidth=0.8, ecolor='#444444'))
    ax.plot(order.sigma_uA, y, marker='|', markersize=16, linestyle='none', color='#222222',
            label='sigma (single trial)')
    ax.set_yticks(y, labels, fontsize=8)
    ax.set_xlabel('Delta I (uA)')
    ax.set_title('Additive bit weights (bit 1 = earliest) vs single-trial noise')
    ax.legend(loc='lower right', fontsize=8, frameon=False)
    _style(ax)
    paths.append(top / 'sweep_weights.png')
    fig.savefig(paths[-1], dpi=150)
    plt.close(fig)

    # 3. One-at-a-time view: each swept parameter on its own x axis.
    by_id = {c['condition']: c for c in conditions}
    base = next((c for c in conditions if not c['changes']), None)
    swept = []
    for c in conditions:
        if len(c['changes']) == 1:
            name = next(iter(c['changes']))
            if name not in swept:
                swept.append(name)
    if base is not None and swept:
        fig, axes = plt.subplots(2, len(swept), figsize=(3.4 * len(swept) + 0.6, 6.2),
                                 constrained_layout=True, squeeze=False, sharey='row')
        indexed = metrics.set_index('condition')
        for j, name in enumerate(swept):
            members = [base] + [c for c in conditions if list(c['changes']) == [name]]
            points = sorted(((c['params'][name], c['condition']) for c in members if c['condition'] in indexed.index),
                            key=lambda t: t[0])
            xs = np.array([t[0] for t in points], float)
            rows = indexed.loc[[t[1] for t in points]]
            top_ax, bottom_ax = axes[0, j], axes[1, j]
            for i in range(4):
                top_ax.errorbar(xs, rows[f'w{i + 1}_uA'], yerr=rows[f'w{i + 1}_se_uA'], marker='o', markersize=4,
                                color=_BIT_COLORS[i], linewidth=1.6, capsize=2, label=f'bit {i + 1}')
            top_ax.plot(xs, rows.sigma_uA, color='#222222', linestyle='--', linewidth=1.2, label='sigma')
            band = rows.predicted_acc_16_se.to_numpy(float) * 100
            bottom_ax.errorbar(xs, rows.predicted_acc_16 * 100, yerr=None if np.isnan(band).all() else band,
                               marker='o', color='#2a6fc9', linewidth=1.8, capsize=3, label='predicted (± SE)')
            if rows.decoded_acc_16.notna().any():
                bottom_ax.plot(xs, rows.decoded_acc_16 * 100, marker='s', color='#e8663d', linestyle='none',
                               label='measured')
            bottom_ax.axhline(100 / 16, color='#555555', linestyle=':', linewidth=1)
            base_value = base['params'][name]
            for ax in (top_ax, bottom_ax):
                ax.axvline(base_value, color='#bbbbbb', linewidth=1)
                if len(xs) > 1 and xs.min() > 0 and xs.max() / xs.min() >= 10:
                    ax.set_xscale('log')
                ax.xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
                ax.set_xticks(xs, [format_value(name, v) for v in xs], fontsize=8)
                _style(ax)
            top_ax.set_title(name, fontsize=10)
            bottom_ax.set_xlabel(name)
        axes[0, 0].set_ylabel('Weight / sigma (uA)')
        axes[1, 0].set_ylabel('16-word accuracy (%)')
        axes[0, 0].legend(fontsize=7, frameon=False)
        axes[1, 0].legend(fontsize=7, frameon=False)
        fig.suptitle('One parameter at a time (grey line = baseline)', fontsize=11)
        paths.append(top / 'sweep_by_parameter.png')
        fig.savefig(paths[-1], dpi=150)
        plt.close(fig)

    # 4. Drift check: reference current per trial over the whole sweep.
    fig, ax = plt.subplots(figsize=(9, 3.4), constrained_layout=True)
    piece_ref = deltas.groupby('piece').agg(t=('elapsed_h', 'first'), ref=('ref_uA', 'mean'),
                                            passes=('pass_index', 'first'))
    ax.plot(deltas.elapsed_h, deltas.ref_uA, '.', color='#9ec5f4', markersize=3, label='reference (each trial)')
    ax.plot(piece_ref.t, piece_ref.ref, color='#0d3f86', linewidth=1.4, label='mean per piece')
    for t in piece_ref.groupby('passes').t.min().iloc[1:]:
        ax.axvline(t, color='#cccccc', linewidth=0.8)
    ax.set_xlabel('Time since start (h); grey lines = new pass')
    ax.set_ylabel('Reference current (uA)')
    ax.set_title('Drift check')
    ax.legend(fontsize=8, frameon=False)
    _style(ax)
    paths.append(top / 'sweep_drift.png')
    fig.savefig(paths[-1], dpi=150)
    plt.close(fig)
    return paths
