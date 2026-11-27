# -*- coding: utf-8 -*-
# Copyright (c) 2026 ssme / Haoran Yu.
"""Pulse-by-pulse R–V: same write path as ftj_RV from_peak (+Vp -> -Vp -> +Vp),
each write/read pulse runs as its own execution, as in Identical V2.

Edit the settings below. PREVIEW_ONLY=True draws commanded pulses without
connecting. Host waits happen with outputs off and include additional command,
readout and checkpoint overhead; they are not precision pulse delays.
"""
from pathlib import Path
import math
import sys
import time

import pandas as pd

REPO_ROOT = next(parent for parent in Path(__file__).resolve().parents
                 if (parent / 'pyproject.toml').is_file())
for path in (REPO_ROOT / 'src', REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from keithley4200.measurement_parameters import merge_parameters, remap_channel_options
from keithley4200.output import measurement_name, reserve_output_stem, time_tag, voltage_tag, saved_at, save_atomic_workbook
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.ftj_density import validate_area, with_current_density
from keithley4200.pmu.ftj_readout import waveform_read_enabled, bipolar_read_configs
from keithley4200.pmu.ftj_split_read import run_waveform_plan
from keithley4200.pmu.pmu_tests import validate_segment_arb_configs
from keithley4200.pmu.preview import preview_sequence_configs
from keithley4200.pmu.ftj_plotting import save_rv_plots
from keithley4200.pmu.ftj_waveform import rv_scan_levels
from keithley4200.analysis.ftj import rv_readback_table
# Reuse the corrected executor: local sequence 1, status polling until idle,
# acquire -> checkpoint callback -> output shutdown. No new error commands.
from measurements.pmu.ftj.ftj_Identical_V2 import run_single_test

INST = 'TCPIP0::192.0.2.1::1225::SOCKET'  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
SAVE_DIR = Path("data/ftj/ftj_RV_stepwise")
FILE_STEM = 'RV_stepwise'  # Data file prefix.
# PREVIEW_ONLY = True
PREVIEW_ONLY = False
CURRENT_RANGES = {CH1: 1e-7, CH2: 1e-7}
SEGARB_OPTIONS = {
    'ENABLE_CONNECTION_COMP': False,
    'ENABLE_LOAD_CONFIG': False,
    'LOAD_RESISTANCE': 1e6,
    'ENABLE_LLEC': False,
}

# Parameters grouped by purpose; voltages in V, times in s unless stated otherwise.
# Choose read_mode first, then edit that mode's group; host waits are not part of the in-pulse idle.
params = {
    # -- 1. Device and baseline --
    "area_cm2": 3.1416 * (15e-4)**2,  # Area, cm²; circular electrode, radius 15 µm (diameter 30 µm).
    # "area_cm2": (20e-4)**2,  # Area, cm²; square electrode, 20 µm side.
    "base_v": 0.0,  # Baseline for write, preset and spot pulses; the three-segment sweep always starts/ends at 0 V.

    # -- 2. Write scan path --
    "offset_v": 0,  # Shifts write and preset voltages; read_v is not shifted.
    "vp": 6.5,  # Path +vp -> -vp -> +vp; a negative value reverses the direction.
    "write_level_step": 0.5,  # Step between write levels, V.
    "scan_cycles": 2,  # Number of complete scan paths.

    # -- 3. Timing of each write pulse (s) --
    "write_rise": 1e-5,  # Ramp to the write level.
    "write_dwell": 1e-4,  # Time held at the write level.
    "write_fall": 1e-5,  # Ramp back to base_v.
    "write_idle": 1e-3,  # Time at base_v inside the pulse.

    # -- 4. Preset pulse before the scan (switch and timing, s) --
    "enable_prepost": False,  # True: preset first; False: start write/read directly and skip the post-preset wait.
    "prepost_rise": 1e-5,  # Ramp to the preset level offset_v - vp.
    "prepost_dwell": 5e-4,  # Time held at the preset level.
    "prepost_fall": 1e-5,  # Ramp back to base_v.
    "prepost_idle": 1e-6,  # Time at base_v inside the pulse.

    # -- 5. Read mode and amplitude (both modes) --
    "read_mode": 'spot',  # spot: plateau read; bipolar_waveform: three-segment sweep read.
    "read_v": -1.0,  # Sign is kept; the sweep mode runs 0 -> -read_v -> read_v -> 0.

    # -- 6. Plateau read timing (read_mode="spot" only, s) --
    "read_rise": 1e-5,  # base_v → read_v。
    "read_dwell": 1e-4,  # read_v plateau; averaged inside the plateau (type 1).
    "read_fall": 1e-5,  # read_v → base_v。
    "read_idle": 1e-5,  # Time at base_v inside the pulse.

    # -- 7. Three-segment sweep: waveform and acquisition (read_mode="bipolar_waveform" only) --
    "read_ramp_in_s": 1e-5,  # Segment 1: 0 -> -read_v, not sampled.
    "read_sweep_s": 1e-3,  # Segment 2: -read_v -> read_v, sampled point by point (type 2).
    "read_ramp_out_s": 1e-5,  # Segment 3: read_v -> 0, not sampled.
    "read_sample_rate": None,  # None: set by the instrument; a number requests that rate in samples/s.

    # -- 8. Three-segment sweep: data extraction (post-processing only, the applied waveform is unchanged) --
    "read_target_fraction": 0.8,  # Targets are ±fraction × read_v; 0.8 with read_v=-2 gives ±1.6 V.
    "read_extract_method": 'mean',  # mean: local average; interpolate: linear interpolation; nearest: nearest point.
    "read_window_v": 0.05,  # Half-width of the voltage window, V; 0.05 means ±0.05 V around the target.

    # -- 9. Host waits between steps (both read modes, s) --
    "wait_after_prepost_s": 1.0,  # Wait after the preset has finished and outputs are off, before writing; only with the preset enabled.
    "wait_after_write_s": 2.0,  # Wait after a write has finished and outputs are off, before reading.
    "wait_after_read_s": 2.0,  # Wait after a read has finished and outputs are off, before the next step.
}


def build_waveform(*, parameters=None, channels=None):
    """Build independent preset/write/read executions, each using sequence 1."""
    p = params if parameters is None else parameters
    enable_prepost = p.get("enable_prepost", True)
    if not isinstance(enable_prepost, bool):
        raise ValueError("enable_prepost must be True or False")
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    if len(channels) != 2 or channels[0] == channels[1]:
        raise ValueError('Two distinct channels are required')
    use_waveform = waveform_read_enabled(p)
    read_configs = bipolar_read_configs(p, channels) if use_waveform else None
    if any(not math.isfinite(float(v)) for key, v in p.items()
           if key not in ('read_mode', 'read_extract_method', 'read_sample_rate')):
        raise ValueError('RV stepwise parameters must be finite')
    if float(p['write_level_step']) <= 0 or float(p['vp']) == 0:
        raise ValueError('write_level_step must be positive and vp nonzero')
    if int(p['scan_cycles']) != p['scan_cycles'] or p['scan_cycles'] < 1:
        raise ValueError('scan_cycles must be a positive integer')
    for key, value in p.items():
        if key.startswith('wait_after_') and value < 0:
            raise ValueError(f'{key} cannot be negative')
        if key.endswith(('_rise', '_fall', '_dwell', '_idle')) and value <= 0:
            raise ValueError(f'{key} must be positive')

    levels = rv_scan_levels(float(p['vp']), float(p['write_level_step']), path='from_peak',
                            cycles=int(p['scan_cycles']))
    voltages = [float(p['offset_v']) + level for level in levels]
    base = float(p['base_v'])

    def step(name, target, prefix, number, write_level, write_voltage):
        durations = [p[f'{prefix}_rise'], p[f'{prefix}_dwell'],
                     p[f'{prefix}_fall'], p[f'{prefix}_idle']]
        measuring = name == 'read'
        types = [0, 1 if measuring else 0, 0, 0]
        starts = [0., durations[1]*.5 if measuring else 0., 0., 0.]
        stops = [0., durations[1]*.9 if measuring else 0., 0., 0.]
        first = (1, [base, target, target, base], [target, target, base, base],
                 durations, types, starts, stops)
        second = (1, [0.]*4, [0.]*4, durations, types, starts, stops)
        configs = {channels[0]: [first], channels[1]: [second]}
        if measuring and use_waveform:
            configs = read_configs
        validate_segment_arb_configs(configs)
        return dict(name=name, seq_configs=configs, wait_after_s=float(p[f'wait_after_{prefix}_s']),
                    PulseNumber=number, CommandedWriteLevel=write_level,
                    CommandedWriteVoltage=write_voltage, AppliedVoltage_V=target)

    preset = float(p['offset_v']) - float(p['vp'])
    plan = [step('prepost', preset, 'prepost', 0, -float(p['vp']), preset)] if enable_prepost else []
    prepost_config = plan[0]['seq_configs'][channels[0]][0] if enable_prepost else None
    for n, (level, voltage) in enumerate(zip(levels, voltages), 1):
        plan.append(step('write', voltage, 'write', n, level, voltage))
        plan.append(step('read', float(p['read_v']), 'read', n, level, voltage))
    return dict(test_plan=plan, scan_levels=levels, scan_voltages=voltages,
                ch1_prepost_config=prepost_config)


def preview_waveform(output_path=None, *, show=True, channels=None, parameters=None, waveform=None):
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    waveform = build_waveform(parameters=parameters, channels=channels) if waveform is None else waveform
    arrays = [[] for _ in range(6)]
    for entry in waveform['test_plan']:
        config = entry['seq_configs'][channels[0]][0]
        for values, source in zip(arrays, config[1:]):
            values.extend(source)
    # This flattened configuration is for display only, never sent to hardware.
    return preview_sequence_configs([(0, *arrays)], output_path, show=show,
                                    title_prefix='FTJ RV stepwise commands (host waits omitted)')


def run_test(params_override=None, *, save_results=True, save_dir=None, file_stem=None,
             channels=None, current_ranges=None, inst=None, preview_only=None,
             segarb_options=None, plot_channel=None, show_plot=False):
    p = merge_parameters(params, params_override)
    validate_area(p)
    channels = tuple(channels) if channels is not None else (CH1, CH2)
    options = remap_channel_options(SEGARB_OPTIONS, (CH1, CH2), channels, segarb_options)
    ranges = dict(current_ranges) if current_ranges is not None else dict(zip(channels, (CURRENT_RANGES[CH1], CURRENT_RANGES[CH2])))
    inst = INST if inst is None else inst
    waveform = build_waveform(parameters=p, channels=channels)
    if PREVIEW_ONLY if preview_only is None else preview_only:
        return dict(preview=preview_waveform(channels=channels, parameters=p, waveform=waveform),
                    output_path=None, params=dict(p), accepted_current_ranges={})
    if plot_channel is not None and plot_channel not in channels:
        raise ValueError('plot_channel must be one of the configured channels')
    if waveform_read_enabled(p):
        return run_waveform_plan(
            parameters=p, waveform=waveform, channels=channels, current_ranges=ranges,
            inst=inst, segarb_options=options, session_factory=PMUSession, step_executor=run_single_test,
            save_results=save_results, save_dir=SAVE_DIR if save_dir is None else Path(save_dir),
            file_stem=FILE_STEM if file_stem is None else str(file_stem), kind='rv',
            plot_channel=plot_channel, show_plot=show_plot)
    saved = dict(saved_at=saved_at(), **p, inst=inst, channels=channels, current_ranges=ranges, segarb_options=options)
    params_df = pd.DataFrame({'name': saved.keys(), 'value': list(map(repr, saved.values()))})
    plan_df = pd.DataFrame([dict(test_index=i, **{k: v for k, v in entry.items() if k != 'seq_configs'})
                            for i, entry in enumerate(waveform['test_plan'], 1)])
    output_path = None
    if save_results:
        folder = SAVE_DIR if save_dir is None else Path(save_dir)
        folder.mkdir(parents=True, exist_ok=True)
        stem = reserve_output_stem(folder, measurement_name(FILE_STEM if file_stem is None else str(file_stem), None,
                                   'Vp'+voltage_tag(p['offset_v']+abs(p['vp'])),
                                   'Vn'+voltage_tag(p['offset_v']-abs(p['vp'])), 'tw'+time_tag(p['write_dwell'])))
        output_path = Path(f'{stem}.xlsx')
    summary, raw, readbacks = [], [], []

    def combined(frames):
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def checkpoint():
        if save_results:
            save_atomic_workbook({'Summary': pd.DataFrame(summary), 'RawCombined': combined(raw),
                                  'RV_ReadOnly': combined(readbacks), 'Plan': plan_df,
                                  'Parameters': params_df}, output_path)

    index, entry = 0, {'name': 'session', 'PulseNumber': 0}
    try:
        checkpoint()
        with PMUSession(inst, channels=channels) as session:
            for index, entry in enumerate(waveform['test_plan'], 1):
                print(f"RV stepwise {index}/{len(waveform['test_plan'])}: {entry['name']}, pulse {entry['PulseNumber']}, {entry['AppliedVoltage_V']:g} V")

                def capture(first, second):
                    # Preserve raw data before validation and before output shutdown.
                    first = with_current_density(first, p)
                    second = with_current_density(second, p)
                    frames = [f.reset_index(drop=True).copy() for f in (first, second) if f is not None]
                    merged = pd.concat(frames, axis=1) if frames else pd.DataFrame()
                    if not merged.empty:
                        for key, value in reversed(list(dict(test_index=index, test_name=entry['name'],
                                                             PulseNumber=entry['PulseNumber'],
                                                             CommandedWriteVoltage=entry['CommandedWriteVoltage']).items())):
                            merged.insert(0, key, value)
                        raw.append(merged)
                    summary.append(dict(test_index=index, test_name=entry['name'], PulseNumber=entry['PulseNumber'],
                                        CommandedWriteVoltage=entry['CommandedWriteVoltage'],
                                        wait_after_s=entry['wait_after_s'],
                                        **{f'points_ch{ch}': 0 if frame is None else len(frame)
                                           for ch, frame in zip(channels, (first, second))}, status='ok', error=''))
                    try:
                        if entry['name'] == 'read':
                            if any(f is None or len(f) != 1 for f in (first, second)):
                                raise RuntimeError(f"RV stepwise read step {index}: expected one point on each channel; stopping before next write")
                            one = dict(scan_levels=[entry['CommandedWriteLevel']], scan_voltages=[entry['CommandedWriteVoltage']])
                            result = rv_readback_table(first, second, one, channels=channels, parameters=p)
                            result.insert(0, 'PulseNumber', entry['PulseNumber'])
                            result.insert(1, 'test_index', index)
                            readbacks.append(result)
                    except BaseException as exc:
                        summary[-1].update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed', error=str(exc))
                        raise
                    finally:
                        checkpoint()

                run_single_test(session.query, entry, channels=channels, current_ranges=ranges,
                                segarb_options=options, on_acquired=capture)
                if entry['wait_after_s']:
                    time.sleep(entry['wait_after_s'])
    except BaseException as exc:
        status = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed'
        if summary and summary[-1]['test_index'] == index:
            summary[-1].update(status=status, error=str(exc))
        else:
            summary.append(dict(test_index=index, test_name=entry['name'], PulseNumber=entry['PulseNumber'],
                                status=status, error=str(exc)))
        try:
            checkpoint()
        except Exception as save_error:
            print(f'RV stepwise failure checkpoint could not be saved: {save_error}', file=sys.stderr)
        raise
    checkpoint()
    rv_df = combined(readbacks)
    plot_paths = save_rv_plots(rv_df, stem, p, waveform, channels=channels, channel=plot_channel, show=show_plot) if save_results else {}
    return dict(summary_df=pd.DataFrame(summary), combined_df=combined(raw), rv_df=rv_df,
                plan_df=plan_df, output_path=output_path, plot_paths=plot_paths, params=dict(p),
                accepted_current_ranges={}, settings=dict(inst=inst, channels=channels, segarb_options=options))


if __name__ == '__main__':
    run_test()
