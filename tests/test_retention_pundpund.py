"""Independent preset timing and offline acquisition/analysis regression checks."""
import os
os.environ.setdefault("MPLBACKEND", "Agg")
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from measurements.pmu.fe_cap import retentionPUND as four, retentionPUNDPUND as eight
from measurements.pmu.fe_cap import _retention as support
from keithley4200.tools.dry_run import DryRunState


class IndependentDelayTests(unittest.TestCase):
    def test_plans_and_zero_waits(self):
        for module, edges in ((four, 10), (eight, 18)):
            for delay in (0., .001, .5, 10.):
                for internal in (0., .001):
                    p = dict(module.params, preset_delay=delay, delay_time=internal, Vp=-4.)
                    plan = module.make_retention_plan(parameters=p, channels=(3, 4))
                    support.validate_plan(plan, (3, 4), p)
                    self.assertEqual(len(plan), 1 if delay < .5 else 2)
                    self.assertEqual(sum(sum(m != 0 for m in s['configs'][3][0][4]) for s in plan), edges)
                    if len(plan) == 2:
                        self.assertEqual(plan[1]['delay_before_s'], delay)
                        self.assertNotIn(delay, plan[1]['configs'][3][0][3])

    def test_saved_analysis_for_single_and_split(self):
        for module in (four, eight):
            for delay in (0., .5):
                with self.subTest(module=module.__name__, delay=delay), tempfile.TemporaryDirectory() as tmp:
                    state = DryRunState()
                    clock = [0.]
                    def now():
                        clock[0] += .001
                        return clock[0]
                    def sleep(t):
                        clock[0] += t
                    def execute(*args, **kwargs):
                        return support.execute_plan(*args, **kwargs, clock=now, sleep=sleep)
                    with mock.patch.object(module, 'PMUSession') as session, mock.patch.object(module, 'execute_plan', side_effect=execute), mock.patch.object(module, 'find_preset_ranges', return_value=({'Irange1': 1e-4, 'Irange2': 1e-4}, {})) as probe, mock.patch.object(module, 'remember_current_ranges') as remember:
                        session.return_value.__enter__.return_value.query = state.query_response
                        result = module.run_test({'preset_delay': delay, 'delay_time': 0.},
                                                 auto_range=True, preview_only=False, save_dir=tmp)
                        probe.assert_called_once()
                        remember.assert_called_once_with(module.params, result["accepted_current_ranges"], module.__file__)
                    sheets = pd.read_excel(result['output_path'], sheet_name=None)
                    self.assertIn('RangeCheck', sheets)
                    self.assertEqual(len(sheets['ExecutionTiming']), 1 if delay < .5 else 2)
                    if module is eight:
                        self.assertEqual(sheets['analysis'].Window.nunique(), 3)
                        self.assertEqual(sheets['pairs'].Pair.nunique(), 4)
                        self.assertEqual(len(list(Path(tmp).glob('*.png'))), 2)

    def test_readout_unchanged_when_preset_delay_changes(self):
        for module in (four, eight):
            plans = [module.make_retention_plan(parameters=dict(module.params, preset_delay=t, delay_time=.001)) for t in (1., 10.)]
            self.assertEqual(plans[0][1]['configs'], plans[1][1]['configs'])


if __name__ == '__main__':
    unittest.main()
