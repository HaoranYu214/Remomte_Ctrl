"""Post-acquisition plots for FTJ voltage and pulse-width sweeps."""
from pathlib import Path

import numpy as np
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
from .ftj_density import validate_area, with_current_density


def _current(table, channels, channel, parameters):
    channel = channels[1] if channel is None else channel
    if channel not in channels:
        raise ValueError(f"plot_channel must be one of {channels}")
    table = with_current_density(table, parameters)
    values = table[f"CurrentDensityI{channels.index(channel) + 1}_A_cm2"].to_numpy(dtype=float)
    return values, f"Read current density CH{channel} (A/cm²)"


def _finish(fig, path, note, show, area_cm2):
    note = f"Area = {area_cm2:.6g} cm². " + note
    fig.text(.5, .025, note, ha="center", fontsize=9)
    fig.tight_layout(rect=(0, .07, 1, 1))
    try:
        fig.savefig(path, dpi=180)
        if show:
            plt.show()
    finally:
        plt.close(fig)
    return Path(path)


def _pulse_trace(numbers, writes, read, base):
    x, y = [], []
    for n, write in zip(numbers, writes):
        x.extend([n-.8, n-.72, n-.64, n-.42, n-.34, n-.2, n-.12, n+.12, n+.2, np.nan])
        y.extend([base, base, write, write, base, base, read, read, base, np.nan])
    return x, y


def _legs(levels):
    """Monotonic sweep legs, sharing each turning point and preserving order."""
    start, direction = 0, 0
    for i in range(1, len(levels)):
        sign = np.sign(levels[i] - levels[i-1])
        if sign and direction and sign != direction:
            yield start, i
            start = i - 1
        if sign:
            direction = sign
    if len(levels):
        yield start, len(levels)


def save_rv_plots(table, output_stem, parameters, waveform, *, channels=(1, 2), channel=None, show=False):
    """Use physical commanded voltages (including offset), never sorted voltages."""
    values, ylabel = _current(table, tuple(channels), channel, parameters)
    levels = table['CommandedWriteVoltage'].to_numpy(dtype=float)
    numbers = np.arange(1, len(table) + 1)
    base, read = parameters['base_v'], parameters['read_v']
    prepost = waveform.get('ch1_prepost_config')
    fig, current = plt.subplots(figsize=(12, 5))
    voltage = current.twinx()
    voltage.plot(*_pulse_trace(numbers, levels, read, base), color='#d18b36', alpha=.6,
                 lw=1, label='Programmed write/read voltage')
    if prepost is not None:
        preset = prepost[2][0]
        voltage.plot([-.8, -.7, -.6, -.3, -.2], [base, base, preset, preset, base],
                     color='#888888', lw=1.2, label='Preset (no read point)')
    current.set_zorder(voltage.get_zorder() + 1)
    current.patch.set_visible(False)
    current.plot(numbers, values, 'o-', color='#2364aa', ms=3, lw=1.2, label='Read current density')
    current.set(xlabel='Program pulse number', ylabel=ylabel, title='FTJ RV: acquisition order')
    current.xaxis.set_major_locator(MaxNLocator(integer=True))
    voltage.set_ylabel('Programmed voltage (V)')
    current.grid(alpha=.2)
    h, l = current.get_legend_handles_labels()
    h2, l2 = voltage.get_legend_handles_labels()
    current.legend(h+h2, l+l2, loc='best', fontsize=8)
    preset_note = 'Preset excluded from count.' if prepost is not None else 'Prepost disabled.'
    process = _finish(fig, f'{output_stem}_current_density_pulses.png',
                      f'Schematic widths, not elapsed time. {preset_note} Read = {read:g} V.', show, validate_area(parameters))

    fig, axis = plt.subplots(figsize=(9, 5))
    for leg, (start, stop) in enumerate(_legs(levels), 1):
        direction = 'up' if levels[stop-1] >= levels[start] else 'down'
        cycle = (leg + 1)//2 if 'scan_cycles' in parameters else 1
        axis.plot(levels[start:stop], values[start:stop], 'o-', ms=3, lw=1.2,
                  label=f'Cycle {cycle}, leg {leg} ({direction})')
    axis.set(xlabel='Commanded write voltage (V)', ylabel=ylabel, title='FTJ RV: read current density vs write voltage')
    axis.grid(alpha=.2)
    axis.legend(fontsize=8, loc='best')
    analysis = _finish(fig, f'{output_stem}_current_density_voltage.png',
                       f'Lines follow acquisition order. Read = {read:g} V; write dwell = {parameters["write_dwell"]:g} s.', show, validate_area(parameters))
    return {'process': process, 'analysis': analysis}


def save_pwm_plots(table, output_stem, parameters, *, channels=(1, 2), channel=None, show=False):
    values, ylabel = _current(table, tuple(channels), channel, parameters)
    data = table.reset_index(drop=True).copy()
    data['PulseNumber'] = np.arange(1, len(data) + 1)
    data['PlotCurrent'] = values
    if (data['WriteWidth_s'] <= 0).any():
        raise ValueError('PWM logarithmic plots require positive write widths')
    colors = {'positive': '#2364aa', 'negative': '#b94c50'}
    styles = ['-', '--', '-.', ':']
    fig, current = plt.subplots(figsize=(12, 5))
    width = current.twinx()
    for (repeat, polarity), group in data.groupby(['RepeatIndex', 'Polarity'], sort=False):
        current.plot(group.PulseNumber, group.PlotCurrent, marker='o', ms=3,
                     color=colors.get(polarity, '#555555'), linestyle=styles[(int(repeat)-1)%4],
                     label=f'Cycle {repeat}, {polarity} ({group.WriteVoltage.iloc[0]:g} V)')
        width.plot(group.PulseNumber, group.WriteWidth_s*1e6, 's:', color='#888888', ms=3, alpha=.7)
    width.set(yscale='log', ylabel='Programmed write dwell (us, log scale)')
    current.set(xlabel='Program pulse number', ylabel=ylabel, title='FTJ PWM: acquisition order')
    current.xaxis.set_major_locator(MaxNLocator(integer=True))
    current.grid(alpha=.2)
    current.legend(fontsize=8, loc='best')
    note = f'Read = {parameters["read_v"]:g} V. Sequential writes without per-point reset; gray squares show write dwell.'
    process = _finish(fig, f'{output_stem}_current_density_width_sequence.png', note, show, validate_area(parameters))

    fig, axis = plt.subplots(figsize=(9, 5))
    for (repeat, polarity), group in data.groupby(['RepeatIndex', 'Polarity'], sort=False):
        axis.plot(group.WriteWidth_s*1e6, group.PlotCurrent, marker='o', ms=4,
                  color=colors.get(polarity, '#555555'), linestyle=styles[(int(repeat)-1)%4],
                  label=f'Cycle {repeat}, {polarity} ({group.WriteVoltage.iloc[0]:g} V)')
    axis.set(xscale='log', xlabel='Programmed write dwell (us)', ylabel=ylabel,
             title='FTJ PWM: read current density vs write dwell')
    axis.grid(alpha=.2, which='both')
    axis.legend(fontsize=8, loc='best')
    analysis = _finish(fig, f'{output_stem}_current_density_width.png',
                       f'Read = {parameters["read_v"]:g} V. Sequential writes without per-point reset.', show, validate_area(parameters))
    return {'process': process, 'analysis': analysis}
