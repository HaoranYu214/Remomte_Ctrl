# Copyright (c) 2026 ssme / Haoran Yu.
"""Shared CSV checkpoints, summary workbooks and plots for split FTJ reads."""
from pathlib import Path
from functools import partial
import ast
import sys
import time

import pandas as pd

from keithley4200.output import reserve_output_stem, save_atomic_workbook, saved_at
from .ftj_readout import (extract_read_pair, merge_read_frames, measured_voltage,
                          read_targets, save_read_csv as _save_read_csv, read_saved_csv, validate_extraction, validate_read_frames)


# Dutch Excel CSV format; retain the shared atomic writer and numeric precision.
save_read_csv = partial(_save_read_csv, sep=';', decimal=',', encoding='utf-8-sig')


def _plan_rows(plan, channels):
    rows, pulse, write_voltage = [], 0, None
    for index, entry in enumerate(plan, 1):
        if entry['name'].startswith('write'):
            pulse += 1
            write_voltage = entry.get('CommandedWriteVoltage', entry['seq_configs'][channels[0]][0][2][0])
        row = {k: v for k, v in entry.items() if k != 'seq_configs'}
        row.update(test_index=index, PulseNumber=entry.get('PulseNumber', pulse),
                   CommandedWriteVoltage=entry.get('CommandedWriteVoltage', write_voltage))
        row['seq_configs'] = repr(entry['seq_configs'])
        rows.append(row)
    return rows


def _parameters_frame(parameters):
    return pd.DataFrame({'name': list(parameters), 'value': [repr(v) for v in parameters.values()]})


def save_bipolar_plots(tables, stem, parameters, channels, *, kind, channel=None, show=False):
    """One figure per physical read polarity; retain write acquisition order."""
    import matplotlib.pyplot as plt

    channel = channels[1] if channel is None else channel
    column = f'CurrentDensity {channel} (A/cm^2)'
    paths = {}
    for polarity, table in tables.items():
        if table.empty:
            continue
        # Missing targets stay NaN so the line breaks instead of bridging them.
        values = table[column] if column in table else pd.Series(float('nan'), index=table.index)
        fig, axes = plt.subplots(1, 2 if kind == 'rv' else 1,
                                 figsize=(12, 4.6) if kind == 'rv' else (8.5, 4.6), squeeze=False)
        ax = axes[0, 0]
        line = ax.plot(table.PulseNumber, values, 'o-', ms=3, color='#176b9a', label=f'CH{channel} J')[0]
        ax.set(xlabel='Write pulse number', ylabel='Current density (A/cm$^2$)')
        voltage_axis = ax.twinx()
        voltage_line = voltage_axis.step(table.PulseNumber, table.CommandedWriteVoltage, where='mid',
                                        color='#c87522', alpha=.7, label='Commanded write voltage')[0]
        voltage_axis.set_ylabel('Write voltage (V)')
        ax.legend(handles=[line, voltage_line], fontsize=8, loc='best')
        ax.grid(alpha=.2)
        if kind == 'rv':
            ax = axes[0, 1]
            ax.plot(table.CommandedWriteVoltage, values, 'o-', ms=3, color='#176b9a')
            ax.set(xlabel='Commanded write voltage (V)', ylabel='Current density (A/cm$^2$)')
            ax.grid(alpha=.2)
        target = read_targets(parameters)[polarity]
        fig.suptitle(f'{polarity.capitalize()} read: {target:+g} V | {parameters["read_extract_method"]}'
                     f' | window +/-{parameters["read_window_v"]:g} V')
        fig.tight_layout()
        path = Path(f'{stem}_read_{polarity}.png')
        try:
            fig.savefig(path, dpi=180)
            paths[polarity] = path
            if show:
                plt.show()
        finally:
            plt.close(fig)
    return paths


def run_waveform_plan(*, parameters, waveform, channels, current_ranges, inst, segarb_options,
                      session_factory, step_executor, save_results, save_dir, file_stem, kind,
                      plot_channel=None, show_plot=False):
    """Reuse the caller's executor; introduce no hardware reset/error commands.

    Raw data is saved in the acquisition callback before output shutdown and
    before another INIT/EXECUTE can purge the instrument buffer. Raw arrays are
    not accumulated in RAM or copied into Excel. No-save mode returns summaries.
    """
    validate_extraction(parameters)
    if plot_channel is not None and plot_channel not in channels:
        raise ValueError('plot_channel must be one of the configured channels')
    rows = _plan_rows(waveform['test_plan'], channels)
    plan_df = pd.DataFrame(rows)
    settings = dict(inst=inst, channels=channels, current_ranges=current_ranges,
                    segarb_options=segarb_options, waveform_kind=kind,
                    plot_channel=channels[1] if plot_channel is None else plot_channel)
    saved = dict(saved_at=saved_at(), **parameters, **settings)
    params_df = _parameters_frame(saved)
    output_path, stem, csv_dir = None, None, None
    if save_results:
        stem = reserve_output_stem(save_dir, f'{file_stem}_bipolar')
        output_path, csv_dir = Path(f'{stem}.xlsx'), Path(f'{stem}_reads')
    summary = []
    results = {'positive': [], 'negative': []}

    def tables():
        return {key: pd.DataFrame(value) for key, value in results.items()}

    def checkpoint():
        if save_results:
            extracted = tables()
            save_atomic_workbook({'Parameters': params_df, 'Plan': plan_df, 'Summary': pd.DataFrame(summary),
                                  'ReadPositive': extracted['positive'], 'ReadNegative': extracted['negative']},
                                 output_path)

    index, entry = 0, {'name': 'session'}
    try:
        checkpoint()
        with session_factory(inst, channels=channels) as session:
            for index, entry in enumerate(waveform['test_plan'], 1):
                row = {k: v for k, v in rows[index - 1].items() if k != 'seq_configs'}
                row.update(status='started', error='', csv_path='')
                summary.append(row)
                options = dict(segarb_options)
                if entry['name'] == 'read' and parameters.get('read_sample_rate') is not None:
                    options['SAMPLE_RATE'] = parameters['read_sample_rate']
                print(f"{file_stem} {index}/{len(rows)}: {entry['name']}, pulse {row['PulseNumber']}")
                captured = False

                def capture(first, second):
                    nonlocal captured
                    if captured:
                        raise RuntimeError('Acquisition callback invoked more than once')
                    captured = True
                    for ch, frame in zip(channels, (first, second)):
                        row[f'points_ch{ch}'] = 0 if frame is None else len(frame)
                        row[f'expected_points_ch{ch}'] = (0 if frame is None else
                                                          frame.attrs.get('expected_points', len(frame)))
                    if entry['name'] == 'read':
                        raw = merge_read_frames(first, second, parameters)
                        if save_results:
                            csv_path = csv_dir / f"read_{row['PulseNumber']:06d}_step_{index:06d}.csv"
                            save_read_csv(raw, csv_path)
                            row['csv_path'] = csv_path.relative_to(output_path.parent).as_posix()
                        validate_read_frames(first, second, channels)
                        voltage = measured_voltage(raw, channels)
                        row.update(MeasuredVoltageMin_V=float(voltage.min()), MeasuredVoltageMax_V=float(voltage.max()))
                        points = extract_read_pair(raw, parameters, channels)
                        for polarity, point in points.items():
                            metadata = {key: row.get(key) for key in
                                        ('test_index', 'PulseNumber', 'CommandedWriteVoltage', 'CommandedWriteLevel', 'csv_path')}
                            results[polarity].append(dict(**metadata, **point))
                            row[f'{polarity}_analysis'] = 'ok' if point['valid'] else point['error']
                        # Release the waveform after this step; keep only two derived points.
                    row['status'] = 'ok'
                    checkpoint()

                acquired = step_executor(session.query, entry, channels=channels, current_ranges=current_ranges,
                                         segarb_options=options, on_acquired=capture)
                if not captured:
                    capture(*acquired)
                del acquired
                if entry['wait_after_s'] > 0:
                    time.sleep(entry['wait_after_s'])
    except BaseException as exc:
        if not summary or summary[-1]['test_index'] != index:
            summary.append(dict(test_index=index, name=entry['name']))
        summary[-1].update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed', error=str(exc))
        try:
            checkpoint()
        except Exception as save_error:
            print(f'Failure checkpoint could not be saved: {save_error}', file=sys.stderr)
        raise
    extracted = tables()
    plots = save_bipolar_plots(extracted, stem, parameters, channels, kind=kind,
                               channel=plot_channel, show=show_plot) if save_results else {}
    return dict(summary_df=pd.DataFrame(summary), plan_df=plan_df, positive_df=extracted['positive'],
                negative_df=extracted['negative'], output_path=output_path, csv_dir=csv_dir,
                plot_paths=plots, params=dict(parameters), settings=settings, accepted_current_ranges={})


def reprocess_waveform_run(workbook, *, target_fraction=None, window_v=None, method=None, show_plot=False):
    """Re-extract saved CSVs into a NEW workbook/plots, without an instrument.

    Keep the source workbook beside its *_reads directory when moving a run.
    Failed/incomplete acquisitions are not silently promoted to successful data.
    """
    workbook = Path(workbook).resolve()
    with pd.ExcelFile(workbook) as source:
        # Preserve the literal "None" used for automatic sample rate settings.
        saved = pd.read_excel(source, 'Parameters', keep_default_na=False)
        parameters = {row['name']: ast.literal_eval(str(row['value'])) for _, row in saved.iterrows()}
        plan = pd.read_excel(source, 'Plan')
        summary = pd.read_excel(source, 'Summary', keep_default_na=False)
    for name, value in [('read_target_fraction', target_fraction), ('read_window_v', window_v),
                        ('read_extract_method', method)]:
        if value is not None:
            parameters[name] = value
    validate_extraction(parameters)
    channels = tuple(parameters['channels'])
    results = {'positive': [], 'negative': []}
    for index, row in summary.iterrows():
        if row['name'] != 'read' or not row['csv_path']:
            continue
        path = (workbook.parent / row['csv_path']).resolve()
        if not path.is_relative_to(workbook.parent):
            raise ValueError('CSV path must stay within the run directory')
        frame = read_saved_csv(path, dtype={f'Status {ch}': str for ch in channels})
        for ch in channels:
            if len(frame) != int(row[f'points_ch{ch}']) or len(frame) != int(row[f'expected_points_ch{ch}']):
                raise ValueError(f'Incomplete waveform: {path.name}, CH{ch}')
        for polarity, point in extract_read_pair(frame, parameters, channels).items():
            metadata = {key: row.get(key) for key in
                        ('test_index', 'PulseNumber', 'CommandedWriteVoltage', 'CommandedWriteLevel', 'csv_path')}
            results[polarity].append(dict(**metadata, acquisition_status=row['status'], **point))
            summary.loc[index, f'{polarity}_analysis'] = 'ok' if point['valid'] else point['error']
    tables = {key: pd.DataFrame(value) for key, value in results.items()}
    parameters.update(source_workbook=workbook.name, reprocessed_at=saved_at())
    stem = reserve_output_stem(workbook.parent, workbook.stem + '_reprocessed')
    output = Path(f'{stem}.xlsx')
    save_atomic_workbook({'Parameters': _parameters_frame(parameters), 'Plan': plan, 'Summary': summary,
                          'ReadPositive': tables['positive'], 'ReadNegative': tables['negative']}, output)
    plots = save_bipolar_plots(tables, stem, parameters, channels, kind=parameters['waveform_kind'],
                               channel=parameters['plot_channel'], show=show_plot)
    return dict(output_path=output, positive_df=tables['positive'], negative_df=tables['negative'], plot_paths=plots)
