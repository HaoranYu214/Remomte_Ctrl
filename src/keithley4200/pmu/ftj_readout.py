# Copyright (c) 2026 ssme / Haoran Yu.
"""Three-segment FTJ reads and offline extraction from measured waveforms.

KXCI manual Rev. D: 7-40/42 (segment-relative windows), 7-44 (type 2),
7-23/24 (sample rate), 7-7/8 (buffer size and lifetime).
"""
from pathlib import Path
import math
import os
import tempfile

import numpy as np
import pandas as pd

from .ftj_density import validate_area, with_current_density
from .pmu_tests import validate_segment_arb_configs, validate_sample_rate


def waveform_read_enabled(parameters):
    mode = parameters.get('read_mode', 'spot')
    if mode not in ('spot', 'bipolar_waveform'):
        raise ValueError("read_mode must be 'spot' or 'bipolar_waveform'")
    return mode == 'bipolar_waveform'


def _finite(parameters, key):
    value = parameters[key]
    if isinstance(value, bool):
        raise ValueError(f'{key} must be a finite number')
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f'{key} must be a finite number')
    return number


def read_targets(parameters):
    """Label targets by physical polarity; signed read_v still sets scan order."""
    voltage = _finite(parameters, 'read_v')
    fraction = _finite(parameters, 'read_target_fraction')
    if voltage == 0 or not 0 < fraction < 1:
        raise ValueError('read_v must be nonzero and 0 < read_target_fraction < 1')
    target = fraction * voltage
    return {'positive': max(target, -target), 'negative': min(target, -target)}


def validate_extraction(parameters):
    targets = read_targets(parameters)
    if parameters['read_extract_method'] not in ('mean', 'interpolate', 'nearest'):
        raise ValueError('read_extract_method must be mean, interpolate or nearest')
    window = _finite(parameters, 'read_window_v')
    if not 0 < window < targets['positive']:
        raise ValueError('read_window_v must be positive and smaller than the target magnitude')
    validate_area(parameters)
    return targets


def bipolar_read_configs(parameters, channels, seq_id=1):
    """0 -> -Vread -> Vread -> 0. Acquire ONLY the entire middle ramp."""
    validate_extraction(parameters)
    if len(channels) != 2 or channels[0] == channels[1]:
        raise ValueError('Two distinct channels are required')
    voltage = _finite(parameters, 'read_v')
    times = [_finite(parameters, key) for key in
             ('read_ramp_in_s', 'read_sweep_s', 'read_ramp_out_s')]
    minimum = 20e-9 if -10 <= voltage <= 10 else 50e-9
    if any(not minimum <= t <= 1 or not math.isclose(t / 1e-8, round(t / 1e-8), abs_tol=1e-6, rel_tol=0)
           for t in times):
        raise ValueError(f'Read segment times must be {minimum:g} to 1 s, in multiples of 10 ns')
    validate_sample_rate(parameters.get('read_sample_rate'), 'read_sample_rate')
    # KXCI raises/lowers the rate to fit the measured ramp. Do not reject a
    # long ramp using requested_rate * duration; actual data is checked later.
    types, starts, stops = [0, 2, 0], [0., 0., 0.], [0., times[1], 0.]
    first = (seq_id, [0., -voltage, voltage], [-voltage, voltage, 0.],
             times, types, starts, stops)
    second = (seq_id, [0.] * 3, [0.] * 3, times.copy(), types.copy(), starts.copy(), stops.copy())
    configs = {channels[0]: [first], channels[1]: [second]}
    validate_segment_arb_configs(configs)
    return configs


def merge_read_frames(first, second, parameters):
    """Preserve all returned rows, even incomplete reads, before validating them."""
    frames = [with_current_density(f, parameters).reset_index(drop=True)
              for f in (first, second) if f is not None]
    result = pd.concat(frames, axis=1) if frames else pd.DataFrame()
    result.insert(0, 'SampleIndex', np.arange(len(result)))
    return result


def validate_read_frames(first, second, channels):
    for frame, channel in zip((first, second), channels):
        if frame is None or len(frame) < 3:
            raise ValueError(f'CH{channel}: missing waveform (at least 3 points required)')
        expected = frame.attrs.get('expected_points', len(frame))
        if len(frame) != expected:
            raise ValueError(f'CH{channel}: incomplete buffer, received {len(frame)} of {expected} points')
    if len(first) != len(second):
        raise ValueError('Read channels have unequal point counts')


def measured_voltage(frame, channels):
    """Validate aligned channels; return measured voltage across the device."""
    ch1, ch2 = channels
    columns = [f'{kind} {ch}' for ch in channels for kind in ('Voltage', 'Current', 'Timestamp')]
    if len(frame) < 3 or any(c not in frame for c in columns):
        raise ValueError('Missing waveform columns or fewer than 3 points')
    if not np.isfinite(frame[columns].to_numpy(dtype=float)).all():
        raise ValueError('Waveform contains missing or non-finite voltage/current/time samples')
    for ch in channels:
        if f'Status {ch}' not in frame or frame[f'Status {ch}'].isna().any():
            raise ValueError(f'Missing raw status codes on CH{ch}')
        if np.any(np.diff(frame[f'Timestamp {ch}'].to_numpy(dtype=float)) <= 0):
            raise ValueError(f'CH{ch} timestamps must increase strictly')
    if not np.allclose(frame[f'Timestamp {ch1}'], frame[f'Timestamp {ch2}'], rtol=1e-9, atol=1e-10):
        raise ValueError('Channel timestamps do not align; cannot calculate device voltage')
    return (frame[f'Voltage {ch1}'] - frame[f'Voltage {ch2}']).to_numpy(dtype=float)


def extract_read_point(frame, parameters, channels, target):
    """Local mean, adjacent-sample interpolation or nearest point, never extrapolate.

    The window is a HALF width in volts. Instrument status codes are retained
    verbatim for inspection, not interpreted as Boolean valid/invalid flags.
    """
    validate_extraction(parameters)
    voltage = measured_voltage(frame, channels)
    target = float(target)
    if not np.isfinite(target) or not voltage.min() <= target <= voltage.max():
        raise ValueError(f'Target {target:g} V is outside the measured voltage span')
    distance = np.abs(voltage - target)
    window = float(parameters['read_window_v'])
    method = parameters['read_extract_method']
    if method == 'mean':
        indices = np.flatnonzero(distance <= window + 1e-12)
        if not len(indices):
            raise ValueError(f'No samples within {window:g} V of target {target:g} V')
        weights = np.full(len(indices), 1. / len(indices))
    elif method == 'nearest':
        indices = np.array([int(np.argmin(distance))])
        if distance[indices[0]] > window + 1e-12:
            raise ValueError('Nearest sample is outside read_window_v')
        weights = np.array([1.])
    else:
        exact = np.flatnonzero(distance <= 1e-12)
        if len(exact):
            indices, weights = exact[:1], np.array([1.])
        else:
            # Preserve time adjacency even with a noisy/reversed voltage trace.
            pairs = np.flatnonzero(((voltage[:-1] - target) * (voltage[1:] - target) < 0)
                                   & (distance[:-1] <= window + 1e-12)
                                   & (distance[1:] <= window + 1e-12))
            if not len(pairs):
                raise ValueError('No adjacent samples bracket the target within read_window_v')
            low = pairs[np.argmin(distance[pairs] + distance[pairs + 1])]
            indices = np.array([low, low + 1])
            fraction = (target - voltage[low]) / (voltage[low + 1] - voltage[low])
            weights = np.array([1. - fraction, fraction])
    area = validate_area(parameters)
    selected_voltage = voltage[indices]
    result = dict(TargetVoltage_V=target, EffectiveVoltage_V=float(weights @ selected_voltage),
                  VoltageMin_V=float(selected_voltage.min()), VoltageMax_V=float(selected_voltage.max()),
                  SampleCount=len(indices), SampleFirst=int(indices.min()), SampleLast=int(indices.max()),
                  Method=method, WindowHalfWidth_V=window, valid=True, error='')
    for ch in channels:
        current = float(weights @ frame[f'Current {ch}'].to_numpy(dtype=float)[indices])
        result[f'Current {ch}'] = current
        result[f'CurrentDensity {ch} (A/cm^2)'] = current / area
        result[f'Timestamp {ch}'] = float(weights @ frame[f'Timestamp {ch}'].to_numpy(dtype=float)[indices])
        result[f'StatusCodes {ch}'] = '|'.join(dict.fromkeys(str(v) for v in frame[f'Status {ch}'].iloc[indices]))
    return result


def extract_read_pair(frame, parameters, channels):
    """Keep a missing target explicit; raw acquisition remains available to reprocess."""
    targets = validate_extraction(parameters)
    measured_voltage(frame, channels)  # Structural data faults must stop the run.
    result = {}
    for polarity, target in targets.items():
        try:
            result[polarity] = extract_read_point(frame, parameters, channels, target)
        except ValueError as exc:
            result[polarity] = dict(TargetVoltage_V=target, Method=parameters['read_extract_method'],
                                    WindowHalfWidth_V=parameters['read_window_v'], valid=False, error=str(exc))
    return result


def save_read_csv(frame, path, *, sep=',', decimal='.', encoding='utf-8'):
    """Flush a full-precision CSV and atomically publish it before the next INIT."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.stem}_', suffix='.csv', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding=encoding, newline='') as stream:
            frame.to_csv(stream, index=False, float_format='%.17g', sep=sep, decimal=decimal)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


def read_saved_csv(path, **kwargs):

    """Read European exports or the previous comma/dot CSV format."""

    with Path(path).open(encoding='utf-8-sig', newline='') as stream:

        european = ';' in stream.readline()

    return pd.read_csv(path, sep=';' if european else ',',

                       decimal=',' if european else '.', encoding='utf-8-sig',

                       float_precision='round_trip', **kwargs)
