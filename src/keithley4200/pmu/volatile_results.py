"""Read-window extraction, explicit reference pairing, and scientific plots."""

from pathlib import Path

import json



import numpy as np

import pandas as pd



from keithley4200.output import save_atomic_workbook

from .volatile_protocol import DEFAULT_PARAMS, compile_plan, read_window_seconds
from .ftj_readout import read_saved_csv





def merge_frames(frames, channels, batch):

    """Preserve raw records before validation, including short/unequal buffers."""

    frame = pd.concat([f.reset_index(drop=True) for f in frames if f is not None], axis=1) if any(f is not None for f in frames) else pd.DataFrame()

    frame.insert(0, 'SampleIndex', np.arange(len(frame)))

    for ch in channels:

        frame[f'ExpectedPoints_CH{ch}'] = frames[channels.index(ch)].attrs.get('expected_points', len(frame)) if frames[channels.index(ch)] is not None else 0

        ts = f'Timestamp {ch}'

        if ts in frame:

            frame[f'Trial_CH{ch}'] = 0

            for model in batch['trials']:

                t0 = model['origin_s']

                mask = (frame[ts] >= t0) & (frame[ts] < t0 + model['duration_s'])

                frame.loc[mask, f'Trial_CH{ch}'] = model['row']['trial']

    return frame





def spot_timestamp_tolerance(timestamps):
    """Half a last digit for observed six-significant-digit KXCI timestamps.

    Spot timestamps can denote the start of their averaging window. At several
    seconds, decimal serialization can round that start outside the exact
    window. Never move a timestamp or apply this tolerance to waveform data.
    """
    magnitude = np.maximum(np.abs(timestamps), np.finfo(float).tiny)
    return np.maximum(1e-10, .5 * 10. ** (np.floor(np.log10(magnitude)) - 5))


def extract_batch(frames, batch, channels, current_ranges):

    if batch['estimated_points'] == 0:
        return [dict(model['row'], origin_in_execute_s=model['origin_s'],
                     duration_s=model['duration_s'], capture=model['params']['capture'],
                     **{f'I_CH{ch}_A': np.nan for ch in channels})
                for model in batch['trials']], []

    for f, ch in zip(frames, channels):

        if f is None or f.empty:

            raise ValueError(f'CH{ch}: empty buffer')

        if len(f) != f.attrs.get('expected_points', len(f)):

            raise ValueError(f'CH{ch}: incomplete DATA:GET buffer')

        cols = [f'{name} {ch}' for name in ('Voltage', 'Current', 'Timestamp')]

        if not np.isfinite(f[cols].to_numpy(float)).all():

            raise ValueError(f'CH{ch}: non-finite data')

        if np.any(np.diff(f[f'Timestamp {ch}']) <= 0):

            raise ValueError(f'CH{ch}: timestamps must increase')

        if f[f'Status {ch}'].isna().any():

            raise ValueError(f'CH{ch}: missing status')

    if len(frames[0]) != len(frames[1]) or not np.allclose(

        frames[0][f'Timestamp {channels[0]}'], frames[1][f'Timestamp {channels[1]}'], rtol=0, atol=1e-8,

    ):

        raise ValueError('Channels must have aligned timestamps and equal point counts')

    trials, reads = [], []

    used_spot_points = {ch: set() for ch in channels}

    for model in batch['trials']:

        p, row, origin = model['params'], model['row'], model['origin_s']

        trial = dict(row)

        trial.update(origin_in_execute_s=origin, duration_s=model['duration_s'], capture=p['capture'])

        if p['capture'] == 'off':

            trial.update({f'I_CH{ch}_A': np.nan for ch in channels})

            trials.append(trial)

            continue

        window_start, window_stop = read_window_seconds(p)

        for n, start in enumerate(model['read_starts'], 1):

            lo = origin + start + window_start

            hi = origin + start + window_stop

            read = dict(row, read=n, window_start_in_execute_s=lo, window_stop_in_execute_s=hi)

            for f, ch in zip(frames, channels):

                t = f[f'Timestamp {ch}'].to_numpy()

                tolerance = spot_timestamp_tolerance(t) if p['capture'] == 'spot' else np.full(len(t), 1e-10)

                indices = np.flatnonzero((t >= lo - tolerance - 1e-12) & (t <= hi + tolerance + 1e-12))

                selected = f.iloc[indices]

                minimum = 1 if p['capture'] == 'spot' else 3

                if len(selected) < minimum or (p['capture'] == 'spot' and len(selected) != 1):

                    nearest = float(t[np.argmin(np.abs(t - lo))])

                    raise ValueError(f"Trial {row['trial']} CH{ch} read {n}: missing/ambiguous read window; "
                                     f"expected [{lo:.12g}, {hi:.12g}] s, matched {len(selected)} points, "
                                     f"nearest timestamp {nearest:.12g} s")

                if p['capture'] == 'spot':

                    index = int(indices[0])

                    if index in used_spot_points[ch]:

                        raise ValueError(f"Trial {row['trial']} CH{ch} read {n}: ambiguous reused spot point")

                    used_spot_points[ch].add(index)

                    read[f'timestamp_tolerance_CH{ch}_s'] = float(tolerance[index])

                if p['capture'] == 'waveform':

                    sampled_t = selected[f'Timestamp {ch}'].to_numpy()

                    # Allow hardware rate adjustment but reject a visibly truncated window.

                    dt = float(np.median(np.diff(sampled_t)))  # Actual timestamps; KXCI may change any requested rate.

                    if sampled_t[0] - lo > 2 * dt or hi - sampled_t[-1] > 2 * dt:

                        raise ValueError(f"Trial {row['trial']} CH{ch}: incomplete read-window coverage")

                read[f'I_CH{ch}_A'] = float(selected[f'Current {ch}'].mean())

                read[f'V_CH{ch}_V'] = float(selected[f'Voltage {ch}'].mean())

                read[f't_after_word_CH{ch}_s'] = float(selected[f'Timestamp {ch}'].mean() - origin - model['word_end_s'])

                read[f'points_CH{ch}'] = len(selected)

                # Keep codes verbatim; nonzero is not assumed to mean one particular error.

                read[f'status_CH{ch}'] = '|'.join(sorted(set(selected[f'Status {ch}'].astype(str))))

                read[f'near_range_CH{ch}'] = bool((selected[f'Current {ch}'].abs() >= .9 * current_ranges[ch]).any())

                if n == 1:

                    trial[f'I_CH{ch}_A'] = read[f'I_CH{ch}_A']

            reads.append(read)

        trials.append(trial)

    return trials, reads





def summarize(trials, channels):

    """Subtract ONLY the immediately preceding, explicitly marked reference."""

    records = trials.to_dict('records') if isinstance(trials, pd.DataFrame) else trials

    records = [dict(row, read_delay_s=row.get('read_delay_s', row['toff_s'])) for row in records]

    corrected = []

    for i, row in enumerate(records):

        if row['role'] != 'word':

            continue

        item = dict(row)

        ref = records[i - 1] if i else None

        matched = bool(ref and ref['role'] == 'reference' and ref['pair'] == row['pair']

                       and ref['trial'] + 1 == row['trial'] and all(ref[k] == row[k] for k in ('write_v', 'dwell_s', 'toff_s', 'read_delay_s')))

        item['reference_trial'] = ref['trial'] if matched else np.nan

        for ch in channels:

            item[f'delta_I_CH{ch}_A'] = row[f'I_CH{ch}_A'] - ref[f'I_CH{ch}_A'] if matched else np.nan

        corrected.append(item)

    frame = pd.DataFrame(corrected)

    stats = []

    if not frame.empty:

        keys = ['word', 'write_v', 'dwell_s', 'toff_s', 'read_delay_s']

        for values, group in frame.groupby(keys, sort=False):

            for ch in channels:

                for kind, column in (('raw', f'I_CH{ch}_A'), ('corrected', f'delta_I_CH{ch}_A')):

                    valid = group[column].dropna()

                    if len(valid):

                        stats.append(dict(zip(keys, values), channel=ch, kind=kind, n=len(valid),

                                          mean_A=valid.mean(), sd_A=valid.std(ddof=1)))

    return frame, pd.DataFrame(stats)





CONDITION_KEYS = ['word', 'write_v', 'dwell_s', 'toff_s', 'read_delay_s']
# Only CH1 (I1) is plotted by default; plot_channels=(1, 2) also plots I2. Both channels are always saved.
DEFAULT_PLOT_CHANNELS = (1,)


def _plotted(channels, plot_channels):
    wanted = DEFAULT_PLOT_CHANNELS if plot_channels is None else tuple(plot_channels)
    return tuple(ch for ch in channels if ch in wanted)


def read_statistics(trials, reads, channels):
    """Statistics per read index.

    The n-th read after a word is subtracted only from the n-th read of the reference just before it, then grouped by
    (condition, read index) for mean / SD. Returns (per-read paired table, statistics table).
    """
    trials, reads = pd.DataFrame(trials), pd.DataFrame(reads)
    if trials.empty or reads.empty or 'read' not in reads:
        return pd.DataFrame(), pd.DataFrame()
    if 'read_delay_s' not in reads:  # Older data without this column: use toff_s, the earlier definition.
        reads = reads.assign(read_delay_s=reads['toff_s'])
    records = [dict(row, read_delay_s=row.get('read_delay_s', row['toff_s'])) for row in trials.to_dict('records')]
    references = {}
    for i, row in enumerate(records):
        ref = records[i - 1] if i else None
        if (row['role'] == 'word' and ref and ref['role'] == 'reference' and ref['pair'] == row['pair']
                and ref['trial'] + 1 == row['trial']
                and all(ref[k] == row[k] for k in ('write_v', 'dwell_s', 'toff_s', 'read_delay_s'))):
            references[row['trial']] = ref['trial']
    lookup = reads.set_index(['trial', 'read'])
    corrected = reads[reads.role == 'word'].copy()
    corrected['reference_trial'] = corrected.trial.map(references)
    for ch in channels:
        column = f'I_CH{ch}_A'
        if column not in corrected:
            continue
        corrected[f'delta_{column}'] = [
            r[column] - lookup.loc[(references[r['trial']], r['read']), column]
            if r['trial'] in references and (references[r['trial']], r['read']) in lookup.index else np.nan
            for r in corrected.to_dict('records')]
    stats = []
    for values, group in corrected.groupby(CONDITION_KEYS + ['read'], sort=False):
        for ch in channels:
            for kind, column in (('raw', f'I_CH{ch}_A'), ('corrected', f'delta_I_CH{ch}_A')):
                if column not in group:
                    continue
                valid = group[column].dropna()
                if len(valid):
                    stats.append(dict(zip(CONDITION_KEYS + ['read'], values), channel=ch, kind=kind, n=len(valid),
                                      mean_A=valid.mean(), sd_A=valid.std(ddof=1),
                                      t_after_word_s=group[f't_after_word_CH{ch}_s'].mean()))
    return corrected, pd.DataFrame(stats)


def _has_repeated_reads(reads):
    reads = pd.DataFrame(reads)
    return not reads.empty and 'read' in reads and reads['read'].max() > 1


def word_tables(trials, reads, channels):
    """All analysis tables of the word protocol. The main tables use the first read only; repeated reads get extra tables."""
    corrected, stats = summarize(trials, channels)
    tables = {'Corrected': corrected, 'Statistics': stats, 'BlockStatistics': block_statistics(corrected, channels)}
    if _has_repeated_reads(reads):
        tables['CorrectedReads'], tables['ReadStatistics'] = read_statistics(trials, reads, channels)
    return tables


def block_statistics(corrected, channels=(1,)):
    """One first-read observation per cycle; systematic round is its block ID."""
    rows = []
    if corrected.empty:
        return pd.DataFrame()
    key = 'block' if 'block' in corrected else 'round'
    for block, group in corrected.groupby(key, sort=False):
        words = ', '.join(dict.fromkeys(group.word.astype(str)))
        for ch in channels:
            for kind, column in (('absolute', f'I_CH{ch}_A'), ('delta', f'delta_I_CH{ch}_A')):
                values = group[column].dropna()
                if kind == 'absolute':
                    values = values.abs()
                if len(values):
                    rows.append(dict(block=block, word=words, channel=ch, kind=kind, n=len(values),
                                     mean_A=values.mean(), sd_A=values.std(ddof=1)))
    return pd.DataFrame(rows)


def plot_block_means(corrected, directory, channels=(1,), *, prefix='', plot_channels=None):
    import matplotlib.pyplot as plt
    channels = _plotted(channels, plot_channels)
    table = block_statistics(corrected, channels)
    if table.empty:
        return []
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for ch in channels:
        fig, axes = plt.subplots(1, 2, figsize=(11, 5), constrained_layout=True)
        for ax, kind, title, ylabel in zip(axes, ('absolute', 'delta'),
                ('Mean absolute first-read current', 'Mean paired first-read difference'),
                ('Mean |I| (uA)', 'Mean delta I (uA)')):
            selected = table[(table.kind == kind) & (table.channel == ch)]
            if selected.empty:
                ax.text(.5, .5, 'No paired reference data', ha='center', transform=ax.transAxes)
            else:
                x = range(len(selected))
                ax.errorbar(list(x), selected.mean_A * 1e6, yerr=selected.sd_A.fillna(0) * 1e6,
                            fmt='o', capsize=5, color='#2563eb' if kind == 'absolute' else '#d97706')
                ax.set_xticks(list(x), [f'Block {r.block}: {r.word}\nn={r.n}' for r in selected.itertuples()])
            ax.set(title=title, xlabel='Block', ylabel=ylabel)
            ax.grid(axis='y', alpha=.2)
            ax.spines[['top', 'right']].set_visible(False)
        axes[1].axhline(0, color='0.5', linestyle='--', linewidth=.7)
        fig.suptitle(f'CH{ch} | Mean across cycles in each block (error bars: sample SD)')
        path = directory / f'{prefix}block_mean_absI_deltaI_CH{ch}.png'
        fig.savefig(path, dpi=180)
        plt.close(fig)
        paths.append(path)
    return paths


def plot_delta_current(corrected, directory, channels, *, prefix='', plot_channels=None):
    """Plot paired first-read differences; never invent a missing reference."""
    channels = _plotted(channels, plot_channels)
    import matplotlib.pyplot as plt

    paths = []
    directory = Path(directory)
    for ch in channels:
        column = f'delta_I_CH{ch}_A'
        if corrected.empty or column not in corrected:
            continue
        valid = corrected.dropna(subset=[column, 'reference_trial'])
        if valid.empty:
            continue
        directory.mkdir(parents=True, exist_ok=True)
        fig, ax = plt.subplots(figsize=(10, 5), constrained_layout=True)
        # Mark each trial separately: connecting different conditions would
        # imply a continuous response that was not measured.
        ax.plot(valid.trial, valid[column] * 1e6, 'o', label='I(word) - I(reference)')
        ax.axhline(0, color='0.5', linewidth=.8, linestyle='--')
        ax.set(xlabel='Measurement trial number', ylabel=f'CH{ch} first-read delta I (uA)',
               title='Paired reference subtraction')
        ax.legend()
        path = directory / f'{prefix}deltaI_CH{ch}.png'
        fig.savefig(path, dpi=180)
        plt.close(fig)
        paths.append(path)
    return paths


def plot_results(trials, reads, stats, directory, channels, *, prefix='', plot_channels=None):

    channels = _plotted(channels, plot_channels)
    import matplotlib.pyplot as plt

    directory = Path(directory)

    directory.mkdir(parents=True, exist_ok=True)

    paths = []

    if trials.empty or ('capture' in trials and trials.capture.eq('off').all()):

        return paths

    for ch in channels:

        fig, axes = plt.subplots(1, 2, figsize=(12, 4.5), constrained_layout=True)

        for role, group in trials.groupby('role', sort=False):

            axes[0].plot(group.trial, group[f'I_CH{ch}_A'] * 1e6, '.-', label=role)

        axes[0].set(xlabel='Trial number', ylabel=f'CH{ch} first-read current (uA)')

        axes[0].legend()

        # With repeated reads each read index is averaged and plotted as its own group (offset sideways), never mixed.
        source = read_statistics(trials, reads, channels)[1] if _has_repeated_reads(reads) else stats
        if not source.empty:
            selected = source[source.channel == ch]
            kind = 'corrected' if (selected.kind == 'corrected').any() else 'raw'
            selected = selected[selected.kind == kind]
            words = sorted(selected.word.unique())
            x = {word: i for i, word in enumerate(words)}
            by_read = 'read' in selected
            keys = ['write_v', 'dwell_s', 'toff_s', 'read_delay_s'] + (['read'] if by_read else [])
            series = selected.groupby(keys).ngroups
            for k, (condition, group) in enumerate(selected.groupby(keys)):
                v, width, gap, delay = condition[:4]
                offset = (k - (series - 1) / 2) * min(0.8 / series, 0.12) if series > 1 else 0
                label = f'{v:g} V / dwell {width*1e6:g} us / gap {gap*1e6:g} us / read delay {delay*1e6:g} us'
                if by_read:
                    label += f' / read {condition[4]}'
                # n=1 has undefined SD; draw its mean marker without an error bar.
                axes[1].errorbar([x[w] + offset for w in group.word], group.mean_A * 1e6,
                                 yerr=group.sd_A.fillna(0).to_numpy() * 1e6, fmt='o', capsize=3, label=label)
            axes[1].set_xticks(list(x.values()), list(x.keys()), rotation=60)
            axes[1].set(xlabel='Word', ylabel=f'CH{ch} {kind} current (uA), mean +/- SD'
                        + (' per read' if by_read else ''))

            axes[1].legend(fontsize=7)

        path = directory / f'{prefix}response_CH{ch}.png'

        fig.savefig(path, dpi=180)

        plt.close(fig)

        paths.append(path)

        if not reads.empty:

            fig, ax = plt.subplots(figsize=(8, 5), constrained_layout=True)

            for _, group in reads[reads.role == 'word'].groupby(['word', 'write_v', 'dwell_s', 'toff_s', 'read_delay_s'], sort=False):

                # Aggregate repeated trials at matching read number, never mix conditions.

                avg = group.groupby('read').agg(t=(f't_after_word_CH{ch}_s', 'mean'),

                                                current=(f'I_CH{ch}_A', 'mean'))

                first = group.iloc[0]

                ax.plot(avg.t, avg.current * 1e6, '.-', label=f"{first.word}, {first.write_v:g} V, gap {first.toff_s*1e6:g} us, read delay {first.read_delay_s*1e6:g} us")

            ax.set(xlabel='Time after word end (s)', ylabel=f'CH{ch} current (uA)')

            if len(reads[reads.role == 'word']):

                ax.legend(fontsize=7)

            path = directory / f'{prefix}relaxation_CH{ch}.png'

            fig.savefig(path, dpi=180)

            plt.close(fig)

            paths.append(path)

    corrected, _ = summarize(trials, channels)

    paths.extend(plot_delta_current(corrected, directory, channels, prefix=prefix, plot_channels=channels))

    paths.extend(plot_block_means(corrected, directory, channels, prefix=prefix, plot_channels=channels))

    return paths





def analyze(directory, plot_channels=None):

    directory = Path(directory)

    flat = directory.is_file()

    workbook = directory if flat else directory / 'summary.xlsx'

    if flat:

        directory = workbook.parent

    excel_raw = False

    if workbook.exists():

        with pd.ExcelFile(workbook) as book:

            parameters = pd.read_excel(book, sheet_name='Parameters', dtype=str, keep_default_na=False)

            settings = {row['name']: json.loads(row['value']) for _, row in parameters.iterrows()}

            excel_raw = settings.get('raw_storage') == 'excel'

            execution_log = pd.read_excel(book, sheet_name='Execution') if 'Execution' in book.sheet_names else pd.DataFrame()

            if excel_raw:

                plan = pd.read_excel(book, sheet_name='Plan', dtype={'word': str}, keep_default_na=False)

                plan = plan.drop(columns=['execute', 'start_in_execute_s', 'duration_s', 'estimated_points'], errors='ignore')

                names = [name for name in book.sheet_names if name == 'Raw' or name.startswith('Raw_')]

                raw_data = pd.concat([pd.read_excel(book, sheet_name=name,

                    dtype={f'Status {ch}': str for ch in settings['channels']}) for name in names], ignore_index=True)

    if not excel_raw:

        settings = json.loads((directory / 'settings.json').read_text(encoding='utf-8'))

    history = settings.get('protocol') == 'pulse_history'

    if history:

        from . import volatile_history as backend

        compiler, plotter = backend.compile_plan, backend.plot_results

    else:

        compiler, plotter = compile_plan, plot_results

    # Historical files used slot_s as TOTAL bit width. Convert only on offline

    # readback so the old timestamps retain their original physical meaning.

    legacy = 'dwell_s' not in settings and 'slot_s' in settings

    if legacy:

        settings['dwell_s'] = settings['slot_s'] - settings['rise_s'] - settings['fall_s']

    # Legacy reads used total read_width_s and shared write/read edges.

    # Preserve both waveform timing and absolute extraction windows on replay.

    if 'read_dwell_s' not in settings:

        rise, fall = settings['rise_s'], settings['fall_s']

        width = settings['read_width_s']

        dwell = width - rise - fall

        if dwell <= 0:

            raise ValueError('Legacy read width does not contain a positive plateau')

        for edge in ('start', 'stop'):

            key = f'read_window_{edge}_fraction'

            absolute = settings[key] * width if key in settings else settings[f'read_window_{edge}_s']

            settings[key] = (absolute - rise) / dwell

        settings.update(read_rise_s=rise, read_fall_s=fall, read_dwell_s=dwell)

    legacy_delay = 'read_delay_s' not in settings

    # Old word data used each row's toff for the final gap as well. Preserve it.

    settings.setdefault('read_delay_s', DEFAULT_PARAMS['read_delay_s'] if history else settings['toff_s'])

    # Old waveform runs also acquired writes; old spot runs did not.

    settings.setdefault('write_measure_type', 2 if settings['capture'] == 'waveform' else 0)

    p = {k: settings[k] for k in DEFAULT_PARAMS}

    channels = tuple(settings['channels'])

    ranges = {int(ch): value for ch, value in settings['current_ranges'].items()}

    if not excel_raw:

        plan = read_saved_csv(directory / 'orders.csv', dtype={'word': str}, keep_default_na=False)

    if legacy_delay and not history and 'read_delay_s' not in plan:

        plan['read_delay_s'] = plan['toff_s']

    if legacy:

        plan['dwell_s'] = plan.pop('slot_s') - p['rise_s'] - p['fall_s']

    batches = compiler(plan, p, channels, execution=settings['execution'],

                       hardware_rest=settings.get('rest_timing', 'hardware') == 'hardware')

    trials, reads = [], []

    completed = 0

    for b, batch in enumerate(batches, 1):

        path = directory / f'execute_{b:04d}.csv'

        if excel_raw:

            if batch['estimated_points'] == 0 and (execution_log.empty or not ((execution_log['execute'] == b) & (execution_log['state'] == 'complete')).any()):

                break

            raw = raw_data.loc[raw_data['execute'] == b].reset_index(drop=True)

            if raw.empty and batch['estimated_points'] != 0:

                break

        else:

            if not path.exists():

                break  # Only a contiguous acquired prefix can be paired safely.

            raw = read_saved_csv(path, dtype={f'Status {ch}': str for ch in channels})

        frames = []

        for ch in channels:

            if batch['estimated_points'] == 0:

                frames.append(None)

                continue

            cols = [f'{key} {ch}' for key in ('Voltage', 'Current', 'Timestamp', 'Status')]

            frame = raw[cols].copy()

            frame.attrs['expected_points'] = int(raw[f'ExpectedPoints_CH{ch}'].iloc[0]) if len(raw) else 0

            frames.append(frame)

        ts, rs = extract_batch(frames, batch, channels, ranges)

        for row in ts + rs:

            row.update(execute=b, raw_file=workbook.name if excel_raw else path.name)

        trials.extend(ts)

        reads.extend(rs)

        completed += 1

    if history:

        tables = backend.analysis_tables(trials, reads, channels)

        stats = tables['Statistics']

    else:

        tables = word_tables(trials, reads, channels)

        stats = tables['Statistics']

    output = directory if flat else directory / 'analysis'

    analysis_path = directory / f'{workbook.stem}_analysis.xlsx' if flat else output / 'analysis.xlsx'

    output.mkdir(exist_ok=True)

    save_atomic_workbook({'Trials': pd.DataFrame(trials), 'Reads': pd.DataFrame(reads),

                          **tables,

                          'State': pd.DataFrame([dict(completed_executes=completed, planned_executes=len(batches), complete=completed == len(batches))])},

                         analysis_path)

    # Without an explicit setting use the one saved with the measurement; older data without it plot CH1 only.
    plot_channels = settings.get('plot_channels', DEFAULT_PLOT_CHANNELS) if plot_channels is None else plot_channels
    plotter(pd.DataFrame(trials), pd.DataFrame(reads), stats, output, channels,
            prefix=workbook.stem + '_analysis_' if flat else '', plot_channels=plot_channels)

    print(f'Rebuilt {completed}/{len(batches)} executions: {output}')

    return analysis_path if flat else output





if __name__ == '__main__':

    import argparse

    parser = argparse.ArgumentParser(description='Rebuild volatile-memristor analysis from summary.xlsx (or legacy CSV files).')

    parser.add_argument('directory', type=Path)

    analyze(parser.parse_args().directory)

