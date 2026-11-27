"""RV prepost on/off: commands, preview, saved data and plot consistency."""
from contextlib import ExitStack, redirect_stdout
import io
from pathlib import Path
import tempfile
from unittest import TestCase, mock

import matplotlib
matplotlib.use('Agg')
import pandas as pd
from measurements.pmu.ftj import ftj_RV as rv, ftj_RV_stepwise as stepwise
from keithley4200.pmu.ftj_waveform import SCAN_PATHS
from keithley4200.tools.dry_run import DryRunSession
from keithley4200.pmu import ftj_plotting


def settings(module, enabled, path=None):
    p = dict(module.params, enable_prepost=enabled, vp=1, write_level_step=1)
    if path is not None:
        p['scan_path'] = path
    if 'scan_cycles' in p:
        p['scan_cycles'] = 1
    return p


class RVPrepostTests(TestCase):
    def test_rv_both_paths_execution_preview_and_trace_skip_only_preset(self):
        module = rv
        for path in SCAN_PATHS:
            with self.subTest(path=path), mock.patch.object(module, 'MAX_SEGMENTS_PER_SEQUENCE', 16):
                on = module.build_waveform(parameters=settings(module, True, path), channels=(3, 4))
                off = module.build_waveform(parameters=settings(module, False, path), channels=(3, 4))
                self.assertEqual(on['scan_voltages'], off['scan_voltages'])
                self.assertIsNone(off['ch1_prepost_config'])
                for ch in (3, 4):
                    self.assertEqual([c[1:] for c in on['seq_configs'][ch][1:]], [c[1:] for c in off['seq_configs'][ch]])
                    self.assertEqual(off['seq_list'][ch], [(c[0], 1) for c in off['seq_configs'][ch]])
                    self.assertEqual([c[0] for c in off['seq_configs'][ch]], list(range(1, len(off['seq_configs'][ch])+1)))
                with mock.patch.object(module, 'preview_sequence_configs') as preview:
                    module.preview_waveform(waveform=off, channels=(3, 4), show=False)
                    self.assertEqual(preview.call_args.args[0], off['seq_configs'][3])
                trace = module.build_waveform_trace_table(waveform=off)
                self.assertTrue(trace.Time_Prepost_s.isna().all())
                self.assertTrue(trace.Voltage_Prepost_V.isna().all())
                self.assertEqual(trace.Time_Write_s.iloc[0], 0.)
                trace_on = module.build_waveform_trace_table(waveform=on)
                self.assertAlmostEqual(trace_on.Time_Write_s.iloc[0], sum(on['ch1_prepost_config'][3]))

    def test_rv3_plan_preview_and_pulse_numbers(self):
        on = stepwise.build_waveform(parameters=settings(stepwise, True), channels=(3, 4))
        off = stepwise.build_waveform(parameters=settings(stepwise, False), channels=(3, 4))
        self.assertEqual(off['test_plan'], on['test_plan'][1:])
        self.assertEqual(off['test_plan'][0]['name'], 'write')
        self.assertEqual(off['test_plan'][0]['PulseNumber'], 1)
        self.assertIsNone(off['ch1_prepost_config'])
        with mock.patch.object(stepwise, 'preview_sequence_configs') as preview:
            stepwise.preview_waveform(waveform=off, channels=(3, 4), show=False)
            durations = preview.call_args.args[0][0][3]
            self.assertEqual(len(durations), 4*len(off['test_plan']))
            self.assertAlmostEqual(sum(durations), sum(sum(t['seq_configs'][3][0][3]) for t in off['test_plan']))

    def test_both_states_save_same_reads_and_matching_plot_and_metadata(self):
        for module, scan_path in ((rv, 'from_zero'), (rv, 'from_peak'), (stepwise, None)):
            results = []
            for enabled in (False, True):
                with self.subTest(module=module.__name__, scan_path=scan_path, enabled=enabled), tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                    stack.enter_context(redirect_stdout(io.StringIO()))
                    stack.enter_context(mock.patch.object(module, 'PMUSession', DryRunSession))
                    stack.enter_context(mock.patch('keithley4200.parameter_defaults.write_current_range_defaults'))
                    finish = stack.enter_context(mock.patch.object(ftj_plotting, '_finish', wraps=ftj_plotting._finish))
                    p = settings(module, enabled, scan_path)
                    if module is stepwise:
                        p.update(wait_after_prepost_s=7, wait_after_write_s=0, wait_after_read_s=0)
                        sleep = stack.enter_context(mock.patch.object(stepwise.time, 'sleep'))
                    result = module.run_test(p, channels=(3, 4), preview_only=False, save_dir=tmp)
                    sheets = pd.read_excel(result['output_path'], sheet_name=None)
                    metadata = sheets['Parameters'].set_index('name')['value']
                    self.assertEqual(metadata['enable_prepost'], str(enabled))
                    results.append(result['rv_df'])
                    fig, path, note = finish.call_args_list[0].args[:3]
                    labels = [line.get_label() for line in fig.axes[1].lines]
                    self.assertEqual('Preset (no read point)' in labels, enabled)
                    self.assertEqual('Prepost disabled.' in note, not enabled)
                    self.assertTrue(Path(path).is_file())
                    if module is stepwise:
                        names = sheets['Plan']['name'].tolist()
                        self.assertEqual(names.count('prepost'), int(enabled))
                        self.assertEqual(len(sheets['Summary']), 2*len(result['rv_df'])+int(enabled))
                        self.assertEqual([c for c in sleep.call_args_list if c.args == (7.,)], [mock.call(7.)] if enabled else [])
            columns = ['CommandedWriteVoltage', 'CurrentI1', 'CurrentI2', 'CurrentDensityI2_A_cm2']
            pd.testing.assert_frame_equal(results[0][columns], results[1][columns])

    def test_invalid_switch_rejected_before_hardware(self):
        for module in (rv, stepwise):
            for value in ('False', 0, None):
                with self.subTest(module=module.__name__, value=value), mock.patch.object(module, 'PMUSession') as session:
                    with self.assertRaisesRegex(ValueError, 'enable_prepost'):
                        module.run_test({'enable_prepost': value}, preview_only=False)
                    session.assert_not_called()
