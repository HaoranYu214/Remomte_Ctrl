# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline checks for Identical V2 empty reads and interrupted checkpoints."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock
import tempfile
import pandas as pd
from measurements.pmu.ftj import ftj_Identical_V2 as module


class IdenticalCheckpointTests(TestCase):
    def test_empty_read_stops_and_records_failure(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(module, 'PMUSession') as session, \
             mock.patch.object(module, 'run_single_test', return_value=(None, None)) as acquire, \
             mock.patch.object(module.time, 'sleep'):
            session.return_value.__enter__.return_value = SimpleNamespace(query=mock.Mock())
            with self.assertRaisesRegex(RuntimeError, 'Read step 2 returned no data'):
                module.run_test(dict(read_mode='spot', positive_repeat_count=2, negative_repeat_count=0,
                                     plan_repeat_count=1), save_dir=tmp, preview_only=False)
            self.assertEqual(acquire.call_count, 2)
            files = list(Path(tmp).glob('*.xlsx'))
            self.assertEqual(len(files), 1)
            with pd.ExcelFile(files[0]) as book:
                rows = pd.read_excel(book, 'Summary')
            self.assertEqual(rows['status'].tolist(), ['ok', 'failed'])
            self.assertIn('returned no data', rows.iloc[-1]['error'])

    def test_completed_read_is_saved_before_next_acquisition_and_survives_interrupt(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(module, 'PMUSession') as session, \
             mock.patch.object(module.time, 'sleep'):
            session.return_value.__enter__.return_value = SimpleNamespace(query=mock.Mock())
            counter = 0
            def acquire(*args, **kwargs):
                nonlocal counter
                counter += 1
                if counter == 1:
                    return None, None
                if counter == 2:
                    return (pd.DataFrame({'Voltage 3': [1.0], 'Current 3': [1e-6]}),
                            pd.DataFrame({'Voltage 4': [0.0], 'Current 4': [-1e-6]}))
                with pd.ExcelFile(next(Path(tmp).glob('*.xlsx'))) as book:
                    raw = pd.read_excel(book, 'RawCombined')
                    self.assertEqual(len(raw), 1)
                    self.assertIn('Voltage 4', raw)
                raise KeyboardInterrupt()
            with mock.patch.object(module, 'run_single_test', side_effect=acquire):
                with self.assertRaises(KeyboardInterrupt):
                    module.run_test(dict(read_mode='spot', positive_repeat_count=2, negative_repeat_count=0,
                                         plan_repeat_count=1), channels=(3, 4),
                                    save_dir=tmp, preview_only=False)
            with pd.ExcelFile(next(Path(tmp).glob('*.xlsx'))) as book:
                self.assertEqual(len(pd.read_excel(book, 'RawCombined')), 1)
                self.assertEqual(pd.read_excel(book, 'Summary').iloc[-1]['status'], 'interrupted')


class IdenticalReadCommandTests(TestCase):
    def read_step(self):
        parameters = dict(module.params, read_mode='spot', positive_repeat_count=1, negative_repeat_count=0,
                          plan_repeat_count=1, read_dwell=50e-6, read_trf=1e-6, read_idle=1e-3,
                          read_window_start_fraction=0.5, read_window_stop_fraction=0.9)
        return module.build_waveform(parameters=parameters)['test_plan'][1]

    def test_read_window_and_local_sequence_one_are_sent_before_execute(self):
        commands = []
        def query(command):
            commands.append(command)
            if command == ':ERROR:LAST:GET':
                return 'No error (0)'
            if command == ':PMU:TEST:STATUS?':
                return '0'
            if command.startswith(':PMU:DATA:COUNT?'):
                return '1'
            if command.startswith(':PMU:DATA:GET'):
                return '-2, 1e-6, 3e-5, 0;'
            return 'ACK'
        first, second = module.run_single_test(query, self.read_step())
        self.assertEqual((len(first), len(second)), (1, 1))
        for channel in (1, 2):
            for command in (
                f':PMU:SARB:SEQ:MEAS:TYPE {channel}, 1, 0, 1, 0, 0',
                f':PMU:SARB:SEQ:MEAS:START {channel}, 1, 0, 2.5e-05, 0, 0',
                f':PMU:SARB:SEQ:MEAS:STOP {channel}, 1, 0, 4.5e-05, 0, 0',
                f':PMU:SARB:WFM:SEQ:LIST {channel}, 1, 1',
            ):
                self.assertLess(commands.index(command), commands.index(':PMU:EXECUTE'))
        self.assertLess(commands.index(':PMU:DATA:GET 2, 0, 2048'),
                        commands.index(':PMU:OUTPUT:STATE 2, 0'))
        # Both buffers must be fetched before either channel is shut down;
        # no later INIT/EXECUTE/ABORT may intervene in the completed read.
        execute_index = commands.index(':PMU:EXECUTE')
        last_read = commands.index(':PMU:DATA:GET 2, 0, 2048')
        for channel in (1, 2):
            self.assertGreater(commands.index(f':PMU:OUTPUT:STATE {channel}, 0'), last_read)
            self.assertEqual(commands.count(f':PMU:DATA:COUNT? {channel}'), 1)
        self.assertFalse(any(command in (':PMU:INIT 1', ':PMU:EXECUTE', ':PMU:ABORT')
                             for command in commands[execute_index+1:last_read]))

    def test_configuration_and_execute_errors_stop_before_fetching_data(self):
        for failure_phase in ('configuration', 'execute'):
            commands = []
            def query(command):
                commands.append(command)
                if command == ':PMU:TEST:STATUS?':
                    return '0'
                if command == ':ERROR:LAST:GET':
                    if failure_phase == 'configuration' or ':PMU:EXECUTE' in commands:
                        return 'KXCI command error. (-992)'
                    return 'No error (0)'
                return 'ACK'
            with self.subTest(phase=failure_phase), self.assertRaisesRegex(RuntimeError, '-992'):
                module.run_single_test(query, self.read_step())
            self.assertFalse(any(c.startswith(':PMU:DATA:') for c in commands))
            if failure_phase == 'configuration':
                self.assertNotIn(':PMU:EXECUTE', commands)
            self.assertEqual(commands[-2:], [':PMU:OUTPUT:STATE 1, 0', ':PMU:OUTPUT:STATE 2, 0'])
            # The PMU reports idle, so no ABORT (an ABORT to an idle PMU can hang KXCI).
            self.assertNotIn(':PMU:ABORT', commands)

    def test_no_error_query_between_execute_and_confirmed_idle(self):
        commands = []
        running = False
        polls = 0
        idle_at = None

        def query(command):
            nonlocal running, polls, idle_at
            commands.append(command)
            if command == ':PMU:EXECUTE':
                running = True
            elif command == ':PMU:TEST:STATUS?':
                if running:
                    polls += 1
                    if polls < 3:
                        return '1'
                    running = False
                    idle_at = len(commands) - 1
                return '0'
            elif running:
                self.fail(f'Command sent while executing: {command}')
            if command == ':ERROR:LAST:GET':
                return 'No error (0)'
            if command.startswith(':PMU:DATA:COUNT?'):
                return '1'
            if command.startswith(':PMU:DATA:GET'):
                return '-2, 1e-6, 3e-5, 0;'
            return 'ACK'

        first, second = module.run_single_test(query, self.read_step())
        self.assertEqual((len(first), len(second)), (1, 1))
        self.assertEqual(polls, 3)
        executed = commands.index(':PMU:EXECUTE')
        self.assertEqual(commands[executed+1:idle_at+1], [':PMU:TEST:STATUS?'] * 3)
        self.assertEqual(commands[idle_at+1], ':ERROR:LAST:GET')
        self.assertNotIn(':PMU:ABORT', commands)
