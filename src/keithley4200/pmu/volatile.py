"""Shared execution/saving for the three volatile-memristor entries."""
from __future__ import annotations

from pathlib import Path
from copy import deepcopy
from functools import partial
import json
import math
import sys
import time

import pandas as pd

from keithley4200.output import reserve_output_stem, save_atomic_workbook, saved_at
from keithley4200.pmu.data_processing import read_both_channels
from keithley4200.pmu.ftj_readout import save_read_csv as _save_read_csv
from keithley4200.pmu.pmu_tests import (
    execute_segARB_test, power_off_outputs, MAX_SEGMENTS_PER_SEQUENCE,
    MAX_SEQUENCES_PER_CHANNEL, KXCI_MAX_DATA_POINTS,
)
from keithley4200.pmu.preview import preview_sequence_configs
from keithley4200.pmu.session import PMUSession

from .volatile_protocol import parameters, build_word, build_conditioning, compile_plan, systematic_plan
from .volatile_results import merge_frames, extract_batch, plot_results, word_tables

# European Excel: semicolon columns, decimal comma, UTF-8 BOM for text.
save_read_csv = partial(_save_read_csv, sep=';', decimal=',', encoding='utf-8-sig')

INST = 'TCPIP0::192.0.2.1::1225::SOCKET'  # Instrument VISA address: public placeholder, set your own before measuring
CHANNELS = (1, 2)  # First drives the word/read; second stays at 0 V.
CURRENT_RANGES = {1: 1e-3, 2: 1e-3}  # Measurement ranges, NOT current compliance.
OPTIONS = {'ENABLE_LOAD_CONFIG': False, 'LOAD_RESISTANCE': 1e6,
           'ENABLE_CONNECTION_COMP': False, 'ENABLE_LLEC': False}
# Portable library fallback; experiment entries pass an explicit repository-based path.
SAVE_DIR = Path('data') / 'volatile_memristor'


def _preview(batches, channels, *, group_by_block=False, model_builder=None):
    """One representative trial per block/condition; show all windows together."""
    import matplotlib.pyplot as plt

    groups = {}
    for batch in batches:
        for model in batch['trials']:
            row = model['row']
            block = row.get('block', row['round']) if group_by_block else None
            key = (block, row['role'], model['word'], tuple(sorted(model['params'].items())))
            if key not in groups:
                groups[key] = {'model': model, 'count': 0, 'block': block}
            groups[key]['count'] += 1
    figures = []
    for group in groups.values():
        model = group['model']
        shown = min(model['params']['read_count'], 10)
        drawing_params = {**model['params'], 'read_count': shown, 'rest_s': 0}
        drawing = (model_builder(model['row'], drawing_params, channels) if model_builder
                   else build_word(model['word'], drawing_params, channels))
        configs = []
        for ch in channels:
            arrays = [[] for _ in range(6)]
            definitions = {c[0]: c for c in drawing['seq_configs'][ch]}
            for sid, loops in drawing['seq_list'][ch]:
                for _ in range(loops):
                    for target, source in zip(arrays, definitions[sid][1:]):
                        target.extend(source)
            configs.append((1, *arrays))
        prefix = f"Block {group['block']}: " if group['block'] is not None else ''
        role = 'reference ' if model['row']['role'] == 'reference' else ''
        rest_note = (f"PC rest {model['pc_rest_s']:g} s between EXECUTEs; not in waveform"
                     if model.get('pc_rest_s') else f"rest {model['params']['rest_s']:g} s omitted")
        label = (f"{prefix}{role}{model['word']} x{group['count']} | one trial shown\n"
                 f"{shown}/{model['params']['read_count']} reads; "
                 f"{rest_note}")
        figures.append(preview_sequence_configs(
            configs, output_path=None, title_prefix=label, show=False,
            channel_labels=[f'CH{channels[0]} - write/read voltage',
                            f'CH{channels[1]} - 0 V reference'],
        ))
    # Build every figure before blocking, rather than waiting for each to close.
    plt.show()
    return figures


def _hardware_options(p, segarb_options=None):
    options = {**OPTIONS, **deepcopy(segarb_options or {})}
    if p['sample_rate'] is not None:
        options['SAMPLE_RATE'] = p['sample_rate']
    return options


def _validate_ranges(channels, ranges):
    allowed = (1e-7, 1e-6, 1e-5, 1e-4, 1e-3, .01, .2)
    if set(ranges) != set(channels) or any(value not in allowed for value in ranges.values()):
        raise ValueError('Specify a supported 10 V RPM fixed current range for BOTH channels')


def raw_sheets(frames):
    """Split only at Excel's row limit, keeping every raw record."""
    raw = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    limit = 1_048_575  # One row is reserved for headers.
    return {('Raw' if start == 0 else f'Raw_{start // limit + 1}'): raw.iloc[start:start + limit]
            for start in range(0, max(len(raw), 1), limit)}


def run_plan(plan, params_override=None, *, execution='separate', preview_only=True,
             inst=INST, channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR,
             label='words', metadata=None, segarb_options=None, protocol='words', raw_storage='excel', save_plots=True,
             plot_channels=(1,)):
    """Validate everything before connection. Checkpoint raw data before extraction and any subsequent INIT.

    No automatic replay, range changes, error clearing, or preparation pulses.
    """
    if raw_storage not in ('excel', 'csv'):
        raise ValueError('raw_storage must be excel or csv')
    p = parameters(params_override)
    channels = tuple(channels)
    ranges = dict(CURRENT_RANGES if current_ranges is None else current_ranges)
    _validate_ranges(channels, ranges)
    options = _hardware_options(p, segarb_options)
    if protocol == 'pulse_history':
        from . import volatile_history as backend
        compiler, previewer, plotter = backend.compile_plan, backend.preview, backend.plot_results
        tables_for = backend.analysis_tables
    elif protocol == 'words':
        compiler, previewer, plotter = compile_plan, _preview, plot_results
        tables_for = word_tables
    else:
        raise ValueError('protocol must be words or pulse_history')
    batches = compiler(plan, p, channels, execution=execution)
    # Peak per EXECUTE/channel, not a sum across separately downloaded runs.
    for ch in channels:
        segments = max(sum(len(c[3]) for c in b['seq_configs'][ch]) for b in batches)
        sequences = max(len(b['seq_configs'][ch]) for b in batches)
        entries = max(len(b['seq_list'][ch]) for b in batches)
        points = (str(max(b['spot_points'] for b in batches)) if not any(b['waveform_duration_s'] for b in batches)
                  else 'instrument-selected; timing feasibility checked')
        print(f"CH{ch} peak per EXECUTE: stored segments {segments}/{MAX_SEGMENTS_PER_SEQUENCE}, "
              f"sequence definitions {sequences}/{MAX_SEQUENCES_PER_CHANNEL}, list entries {entries}, "
              f"returned points {points} (buffer {KXCI_MAX_DATA_POINTS})")
    if preview_only:
        print(f"Preview: {len(plan)} trials, {len(batches)} EXECUTE(s), capture={p['capture']}")
        preview = previewer(batches, channels, group_by_block=bool(metadata and 'blocks' in metadata))
        return dict(preview=preview, output_path=None, directory=None,
                    planned_executes=len(batches), preview_only=True, params=p, plan=plan.copy())
    stem = reserve_output_stem(save_dir, 'run')
    directory = stem.parent if raw_storage == 'excel' else stem
    directory.mkdir(parents=True, exist_ok=True)
    workbook = Path(f'{stem}.xlsx') if raw_storage == 'excel' else directory / 'summary.xlsx'
    config = dict(p, read_measure_type={'off': 0, 'spot': 1, 'waveform': 2}[p['capture']], label=label, raw_storage=raw_storage, protocol=protocol, execution=execution, rest_timing='hardware' if execution == 'single' else 'pc',
                  preview_only=preview_only, instrument=inst, plot_channels=list(plot_channels),
                  channels=list(channels), current_ranges=ranges, options=options,
                  metadata=metadata or {}, created_at=saved_at(), planned_executes=len(batches),
                  temperature_note='Temperature is set/verified externally; preparation is an explicitly called library function.')
    if raw_storage == 'csv':
        (directory / 'settings.json').write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding='utf-8')
        save_read_csv(plan, directory / 'orders.csv')
    timing = []
    for b, batch in enumerate(batches, 1):
        for model in batch['trials']:
            timing.append(dict(model['row'], execute=b, start_in_execute_s=model['origin_s'],
                               duration_s=model['duration_s'], estimated_points=model['estimated_points']))
    timing = pd.DataFrame(timing)
    trials, reads, events = [], [], []
    raw_frames = []

    def checkpoint(state, error='', target=None):
        tables = tables_for(trials, reads, channels)
        save_atomic_workbook({
            'Parameters': pd.DataFrame([{'name': k, 'value': json.dumps(v, ensure_ascii=False)} for k, v in config.items()]),
            'Plan': timing, 'Trials': pd.DataFrame(trials), 'Reads': pd.DataFrame(reads),
            **tables,
            **(raw_sheets(raw_frames) if raw_storage == 'excel' else {}),
            'Execution': pd.DataFrame(events),
            'State': pd.DataFrame([dict(state=state, error=error, saved_at=saved_at())]),
        }, target or workbook)
        return tables['Statistics']

    def soft_checkpoint():
        # A workbook still locked after save_atomic_workbook's retries (virus
        # scanner, indexer, Excel) must not stop the measurement: everything is
        # still in memory and the next checkpoint rewrites the whole workbook.
        # Any other disk error still stops before the next EXECUTE.
        try:
            checkpoint('running')
        except PermissionError as exc:
            print(f'WARNING: could not update {workbook.name} ({type(exc).__name__}: {exc}); '
                  'data kept in memory, will retry at the next save.', file=sys.stderr, flush=True)

    checkpoint('planned')
    print(f"{len(plan)} trials, {len(batches)} EXECUTE(s), capture={p['capture']}; output: {directory}")
    try:
        with PMUSession(inst, channels=channels) as session:
            for b, batch in enumerate(batches, 1):
                event = dict(execute=b, started_at=saved_at(), planned_duration_s=batch['duration_s'],
                             first_trial=batch['trials'][0]['row']['trial'],
                             last_trial=batch['trials'][-1]['row']['trial'], state='running',
                             pc_rest_s=p['rest_s'] if execution == 'separate' and b < len(batches) else 0.)
                events.append(event)
                started = time.monotonic()
                raw_path = workbook if raw_storage == 'excel' else directory / f'execute_{b:04d}.csv'
                try:
                    execute_segARB_test(session.query, channels, batch['seq_configs'],
                                        seq_list=batch['seq_list'], current_ranges=ranges,
                                        options=options)
                    frames = read_both_channels(session.query, *channels)
                    raw = merge_frames(frames, channels, batch)
                    event.update(raw_file=raw_path.name, state='raw_saved')
                    if raw_storage == 'excel':
                        raw.insert(0, 'execute', b)
                        raw_frames.append(raw)
                        soft_checkpoint()
                    else:
                        save_read_csv(raw, raw_path)
                    new_trials, new_reads = extract_batch(frames, batch, channels, ranges)
                    for row in new_trials + new_reads:
                        row.update(execute=b, raw_file=raw_path.name)
                    trials.extend(new_trials)
                    reads.extend(new_reads)
                    event['state'] = 'complete'
                except BaseException as exc:
                    event.update(state='failed', error=f'{type(exc).__name__}: {exc}')
                    raise
                finally:
                    event.update(finished_at=saved_at(), host_elapsed_s=time.monotonic() - started)
                # On failure PMUSession owns shutdown; do not abort twice while unwinding.
                power_off_outputs(session.query, channels)
                soft_checkpoint()
                print(f'Completed EXECUTE {b}/{len(batches)}; saved {raw_path.name}')
                # Complete write/read -> download/save/shutdown -> PC wait -> next EXECUTE.
                # There is no rest sequence in separate mode and no final unused wait.
                if event['pc_rest_s']:
                    wait_started = time.monotonic()
                    try:
                        time.sleep(event['pc_rest_s'])
                    finally:
                        event['pc_rest_elapsed_s'] = time.monotonic() - wait_started
    except BaseException as exc:
        try:
            checkpoint('failed', f'{type(exc).__name__}: {exc}')
        except Exception as save_exc:
            print(f'Checkpoint failed: {save_exc}. Last successful checkpoint remains in {directory}')
        raise
    try:
        stats = checkpoint('complete')
    except PermissionError as exc:
        # Never lose a finished measurement to a locked file: save a copy beside it.
        fallback = workbook.with_name(f"{workbook.stem}_saved_{time.strftime('%H%M%S')}.xlsx")
        print(f'WARNING: could not write {workbook.name} ({type(exc).__name__}: {exc}); '
              f'complete data saved to {fallback.name} instead.', file=sys.stderr, flush=True)
        stats = checkpoint('complete', target=fallback)
        workbook = fallback
    plots = (plotter(pd.DataFrame(trials), pd.DataFrame(reads), stats, directory, channels,
                     prefix=stem.name + '_', plot_channels=plot_channels) if save_plots else [])
    return dict(output_path=workbook, directory=directory, plots=plots,
                trials=pd.DataFrame(trials), reads=pd.DataFrame(reads), planned_executes=len(batches))


def run_plan_by_round(plan, params_override=None, *, save_dir, label='words', metadata=None,
                      save_plots=True, plot_channels=(1,), channels=(1, 2), **kwargs):
    """Run a multi-round plan one round at a time; each round gets its own folder.

    Folder layout: <save_dir>/<label>_<time>/round_001/run_r001.xlsx (+ plots), ...
    After the last round, all_rounds.xlsx and all_rounds_* plots combine every round.
    The order is exactly the order in ``plan`` (already shuffled with its seed).
    Between rounds the PC waits rest_s as between trials, so spacing stays the same
    except for the extra time spent saving and plotting.
    """
    p = parameters(params_override)
    rounds = list(dict.fromkeys(plan['round']))
    seed = (metadata or {}).get('seed')
    top = Path(save_dir) / (f"{label}_{time.strftime('%Y%m%d_%H%M%S')}" + (f'_seed{seed}' if seed is not None else ''))
    top.mkdir(parents=True, exist_ok=False)
    all_trials, all_reads, results = [], [], []
    for index, number in enumerate(rounds, 1):
        part = plan[plan['round'] == number].copy()
        part.insert(0, 'global_trial', part['trial'].to_numpy())
        part['trial'] = range(1, len(part) + 1)  # run_plan needs 1..n inside each run
        print(f'=== round {index}/{len(rounds)} (round id {number}) -> {top.name}/round_{index:03d}')
        result = run_plan(part.reset_index(drop=True), p, save_dir=top / f'round_{index:03d}', label=label,
                          metadata=dict(metadata or {}, round_index=index, rounds=len(rounds)),
                          save_plots=save_plots, plot_channels=plot_channels, channels=channels, **kwargs)
        results.append(result)
        for frame, sink in ((result['trials'], all_trials), (result['reads'], all_reads)):
            frame = frame.copy()
            frame['trial'] = frame['global_trial']  # global numbering keeps reference/word pairing
            sink.append(frame)
        if index < len(rounds) and p['rest_s'] and kwargs.get('execution', 'separate') == 'separate':
            time.sleep(p['rest_s'])  # same gap as between trials
    trials = pd.concat(all_trials, ignore_index=True)
    reads = pd.concat(all_reads, ignore_index=True)
    tables = word_tables(trials, reads, tuple(channels))
    combined = top / 'all_rounds.xlsx'
    save_atomic_workbook({'Trials': trials, 'Reads': reads, **tables,
                          'Rounds': pd.DataFrame([dict(round_index=i, output=str(r['output_path']))
                                                  for i, r in enumerate(results, 1)])}, combined)
    plots = (plot_results(trials, reads, tables['Statistics'], top, tuple(channels), prefix='all_rounds_',
                          plot_channels=plot_channels) if save_plots else [])
    print(f'All rounds combined: {combined}')
    return dict(directory=top, output_path=combined, rounds=results, trials=trials, reads=reads, plots=plots)


def run_code(word, repeats=1, *, reference=False, params_override=None, **kwargs):
    """Composable API: run_code('0101', repeats=10, execution='single', ...)."""
    plan = systematic_plan([(word, repeats)], params_override, reference=reference)
    return run_plan(plan, params_override, **kwargs)


def run_conditioning(params_override=None, *, count=200, gap_s=1e-6, recovery_s=600.,
                     thermal_wait_s=1200., temperature_K=373., preview_only=True,
                     inst=INST, channels=CHANNELS, current_ranges=None, save_dir=SAVE_DIR, segarb_options=None):
    """Optional PDF preparation, separate from all code-test runs.

    Operator must establish the temperature before starting the software wait.
    Recovery is a hardware 0 V sequence; thermal wait does not connect the PMU.
    """
    p = parameters(params_override)
    if not math.isfinite(thermal_wait_s) or thermal_wait_s < 0 or not math.isfinite(temperature_K) or temperature_K <= 0:
        raise ValueError('Invalid thermal wait or temperature metadata')
    channels = tuple(channels)
    ranges = dict(CURRENT_RANGES if current_ranges is None else current_ranges)
    _validate_ranges(channels, ranges)
    options = _hardware_options(p, segarb_options)
    model = build_conditioning(p, count=count, gap_s=gap_s, recovery_s=recovery_s, channels=channels)
    if preview_only:
        first_sid = model['seq_list'][channels[0]][0][0]
        configs = [next(c for c in model['seq_configs'][ch] if c[0] == first_sid) for ch in channels]
        preview = preview_sequence_configs(
            configs, output_path=None, show=True,
            channel_labels=[f'CH{channels[0]} - conditioning voltage', f'CH{channels[1]} - 0 V reference'],
            title_prefix=f'Conditioning: one of {count} pulses; {recovery_s:g} s recovery omitted',
        )
        return dict(preview=preview, output_path=None, directory=None, preview_only=True, params=p)
    stem = reserve_output_stem(save_dir, 'run')
    directory = stem.parent
    workbook = Path(f'{stem}.xlsx')
    record = dict(label='conditioning', params=p, count=count, gap_s=gap_s, recovery_s=recovery_s,
                  thermal_wait_s=thermal_wait_s, temperature_K=temperature_K,
                  instrument=inst, current_ranges=ranges, options=options,
                  state='preview' if preview_only else 'planned', created_at=saved_at())

    def save():
        save_atomic_workbook({'Preparation': pd.DataFrame([{'name': k, 'value': json.dumps(v)} for k, v in record.items()]),
                              'SequenceList': pd.DataFrame(model['seq_list'][channels[0]], columns=['sequence', 'loops'])},
                             workbook)
    save()
    if not preview_only:
        try:
            print(f'Externally establish {temperature_K:g} K BEFORE starting this entry. Waiting {thermal_wait_s:g} s now.')
            remaining = thermal_wait_s
            while remaining > 0:
                step = min(remaining, 60.)
                time.sleep(step)
                remaining -= step
                print(f'Thermal wait remaining: {remaining:g} s')
            with PMUSession(inst, channels=channels) as session:
                record['state'] = 'executing'
                save()
                execute_segARB_test(session.query, channels, model['seq_configs'], seq_list=model['seq_list'],
                                    current_ranges=ranges, options=options)
            record['state'] = 'complete'
        except BaseException as exc:
            record.update(state='failed', error=f'{type(exc).__name__}: {exc}')
            raise
        finally:
            record['finished_at'] = saved_at()
            save()
    return dict(directory=directory, output_path=workbook)
