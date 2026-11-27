"""Offline regression checks for selectable fatigue cycles; never use a device."""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from measurements.pmu.fe_cap import endurance


class FatigueWaveformTests(unittest.TestCase):
    def test_all_modes_polarities_holds_and_channels(self):
        for mode in endurance.CYCLE_WAVEFORMS:
            for vp in (6, -6):
                for delay in (0, 50e-6):
                    with self.subTest(mode=mode, vp=vp, delay=delay):
                        p = {**endurance.params_cycle, 'waveform': mode, 'Vp': vp,
                             'offset': 0.5, 'rise_time': 25e-6,
                             'pulse_width': 40e-6, 'delay_time': delay}
                        cfgs = endurance.make_cycle_seq_configs(parameters=p, channels=(2, 1))
                        cfg, ground = cfgs[2][0], cfgs[1][0]
                        start, stop, times = cfg[1:4]
                        half, square = mode.startswith('half'), mode.endswith('square')
                        pulses = 1 if half else 2
                        peaks = [0.5 + vp] if half else [0.5 - vp, 0.5 + vp]
                        self.assertEqual([b for a, b in zip(start, stop) if a == 0.5 and b != a], peaks)
                        self.assertEqual(start[0], 0.5)
                        self.assertEqual(stop[-1], 0.5)
                        self.assertEqual(stop[:-1], start[1:])
                        self.assertEqual(len(times), pulses * (3 if square else 2) +
                                         (pulses if delay else int(half and not square)))
                        expected = pulses * (50e-6 + (40e-6 if square else 0) + delay)
                        if half and not square and delay == 0:
                            expected += 20e-9
                            self.assertEqual((start[-1], stop[-1], times[-1]), (0.5, 0.5, 20e-9))
                        self.assertAlmostEqual(sum(times), expected, places=15)
                        self.assertEqual(ground[1:3], ([0.0] * len(times), [0.0] * len(times)))
                        self.assertEqual(ground[3:], cfg[3:])
                        for values in cfg[4:]:
                            self.assertTrue(all(v == 0 for v in values))
                        plateaus = [(a, t) for a, b, t in zip(start, stop, times) if a == b and a != 0.5]
                        self.assertEqual(plateaus, [(peak, 40e-6) for peak in peaks] if square else [])

    def test_legacy_dictionary_retains_full_triangle(self):
        p = dict(rise_time=25e-6, delay_time=0, Vp=3, offset=3, Irange1=1e-4, Irange2=1e-4)
        cfg = endurance.make_cycle_seq_configs(parameters=p)[endurance.CH1][0]
        self.assertEqual(cfg[1], [3, 0, 3, 6])
        self.assertEqual(cfg[2], [0, 3, 6, 3])
        self.assertEqual(cfg[3], [25e-6] * 4)

    def test_invalid_cycles_rejected_before_any_instrument_command(self):
        cases = [{'waveform': 'half'}, {'Vp': 0}, {'Vp': float('nan')}, {'offset': float('inf')},
                 {'Vp': 11}, {'Vp': 6, 'offset': 6}, {'rise_time': 0}, {'rise_time': 10e-9},
                 {'rise_time': float('nan')}, {'delay_time': -1}, {'delay_time': float('inf')},
                 {'delay_time': 10e-9}, {'waveform': 'half_square', 'pulse_width': 0},
                 {'waveform': 'full_square', 'pulse_width': 10e-9},
                 {'waveform': 'half_square', 'pulse_width': 1.1}]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                query = mock.Mock()
                with self.assertRaises(ValueError):
                    endurance.run_cycle_block(query, 1, parameters={**endurance.params_cycle, **overrides})
                query.assert_not_called()

    def test_mode_changes_do_not_change_hardware_cycle_count(self):
        for mode in endurance.CYCLE_WAVEFORMS:
            with self.subTest(mode=mode), mock.patch.object(endurance, 'execute_segARB_test') as run, \
                    mock.patch.object(endurance, 'power_off_outputs'):
                endurance.run_cycle_block(mock.Mock(), 9, channels=(2, 1),
                    parameters={**endurance.params_cycle, 'waveform': mode})
                self.assertEqual(run.call_args.kwargs['seq_list'], {2: [(1, 9)], 1: [(1, 9)]})
                self.assertGreaterEqual(len(run.call_args.args[2][2][0][3]), 3)

    def test_negative_readback_and_negative_fatigue_preview_work(self):
        with mock.patch.object(endurance, 'PMUSession') as session, mock.patch.object(endurance.plt, 'show'):
            for mode in endurance.CYCLE_WAVEFORMS:
                result = endurance.run_test(cycle_params_override={'waveform': mode, 'Vp': -6},
                                            pv2_params_override={'Vp': -6}, pund_params_override={'Vp': -6},
                                            cycle_targets=[1, 10], preview_only=True)
                self.assertEqual(result['cycle_metadata']['cycle_waveform'], mode)
                self.assertEqual(result['schedule'], [(1, 1), (10, 9)])
                endurance.plt.close('all')
            for name in ('pv2_params_override', 'pund_params_override'):
                with self.subTest(readback=name), self.assertRaisesRegex(ValueError, 'finite and nonzero'):
                    endurance.run_test(**{name: {'Vp': 0}}, preview_only=False)
            session.assert_not_called()


if __name__ == '__main__':
    unittest.main()
