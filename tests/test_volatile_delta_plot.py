import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from keithley4200.pmu.volatile_results import plot_results, summarize


class DeltaPlotTests(unittest.TestCase):
    def test_delta_uses_paired_first_read_and_retains_raw_plots(self):
        base = dict(round=1, write_v=8., dwell_s=1e-4, toff_s=1e-6, read_delay_s=1e-6)
        trials = pd.DataFrame([
            dict(base, trial=1, pair=1, role='reference', word='0000', I_CH1_A=2e-6, I_CH2_A=-2e-6),
            dict(base, trial=2, pair=1, role='word', word='1111', I_CH1_A=5e-6, I_CH2_A=-5e-6),
            dict(base, trial=3, pair=2, role='word', word='0000', I_CH1_A=7e-6, I_CH2_A=-7e-6),
        ])
        _, stats = summarize(trials, (1, 2))
        with tempfile.TemporaryDirectory() as tmp, patch('matplotlib.pyplot.close'):
            try:
                paths = plot_results(trials, pd.DataFrame(), stats, tmp, (1, 2), prefix='run_r001_')
                self.assertEqual({p.name for p in paths}, {
                    'run_r001_response_CH1.png',
                    'run_r001_deltaI_CH1.png', 'run_r001_block_mean_absI_deltaI_CH1.png'})
                self.assertTrue(all(p.stat().st_size > 1000 for p in paths))
                figures = [plt.figure(i) for i in plt.get_fignums()]
                deltas = [f for f in figures if 'delta I' in f.axes[0].get_ylabel()]
                self.assertEqual(len(deltas), 1)
                for fig, expected in zip(deltas, (3., -3.)):
                    np.testing.assert_array_equal(fig.axes[0].lines[0].get_xdata(), [2])
                    np.testing.assert_allclose(fig.axes[0].lines[0].get_ydata(), [expected])
            finally:
                pass
        plt.close('all')

    def test_plot_channels_switch_adds_i2_figures(self):
        base = dict(round=1, write_v=8., dwell_s=1e-4, toff_s=1e-6, read_delay_s=1e-6)
        trials = pd.DataFrame([
            dict(base, trial=1, pair=1, role='reference', word='0000', I_CH1_A=2e-6, I_CH2_A=-2e-6),
            dict(base, trial=2, pair=1, role='word', word='1111', I_CH1_A=5e-6, I_CH2_A=-5e-6),
        ])
        _, stats = summarize(trials, (1, 2))
        with tempfile.TemporaryDirectory() as tmp:
            paths = plot_results(trials, pd.DataFrame(), stats, tmp, (1, 2), plot_channels=(1, 2))
            names = {p.name for p in paths}
        plt.close('all')
        for ch in (1, 2):
            self.assertTrue({f'response_CH{ch}.png', f'deltaI_CH{ch}.png',
                             f'block_mean_absI_deltaI_CH{ch}.png'} <= names)

    def test_no_reference_does_not_create_delta_plot(self):
        from keithley4200.pmu.volatile_results import plot_delta_current
        with tempfile.TemporaryDirectory() as tmp:
            frame = pd.DataFrame([dict(trial=1, reference_trial=np.nan, delta_I_CH1_A=np.nan)])
            self.assertEqual(plot_delta_current(frame, tmp, (1,)), [])
            self.assertEqual(list(Path(tmp).iterdir()), [])
