"""Exercise shutdown against a running instrument that rejects OUTPUT (-980)."""
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import contextlib
import io

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from keithley4200.pmu.pmu_tests import power_off_outputs
from keithley4200.pmu.session import PMUSession


class Instrument:
    def __init__(self, running=True):
        self.running = running
        self.events = []
        self.buffer = [1, 2, 3]

    def query(self, cmd):
        self.events.append(cmd)
        if cmd == ":PMU:ABORT":
            self.running = False
        elif cmd == ":PMU:TEST:STATUS?":
            return str(int(self.running))
        elif cmd.startswith(":PMU:OUTPUT") and self.running:
            return "ERROR -980"
        return "ACK"


class ShutdownTests(unittest.TestCase):
    def test_running_stop_before_output_and_preserve_buffer(self):
        device = Instrument()
        power_off_outputs(device.query, (1, 2))
        self.assertEqual(device.events, [":PMU:TEST:STATUS?", ":PMU:ABORT",
                         ":PMU:TEST:STATUS?", ":PMU:OUTPUT:STATE 1, 0",
                         ":PMU:OUTPUT:STATE 2, 0"])
        self.assertEqual(device.buffer, [1, 2, 3])

    def test_idle_does_not_abort(self):
        device = Instrument(False)
        power_off_outputs(device.query, (1, 2))
        self.assertNotIn(":PMU:ABORT", device.events)

    def test_ctrl_c_in_finally_aborts_first_then_session_disconnects(self):
        device = Instrument()
        session = PMUSession("unused", channels=(1, 2))
        session.client = Mock(query=device.query)
        client = session.client
        with self.assertRaises(KeyboardInterrupt):
            try:
                raise KeyboardInterrupt()
            finally:
                session.__exit__(*sys.exc_info())
        self.assertEqual(device.events[:2], [":PMU:TEST:STATUS?", ":PMU:ABORT"])
        client.close.assert_called_once()

    def test_failure_after_test_finished_does_not_abort_idle_pmu(self):
        # 2026-11-21: a file error after a finished test sent ABORT to an idle
        # PMU; KXCI never answered it, nor the next query (VISA timeouts).
        device = Instrument(running=False)
        with self.assertRaises(PermissionError):
            try:
                raise PermissionError("locked workbook")
            finally:
                power_off_outputs(device.query, (1, 2))
        self.assertEqual(device.events, [":PMU:TEST:STATUS?", ":PMU:OUTPUT:STATE 1, 0",
                                         ":PMU:OUTPUT:STATE 2, 0"])

    def test_unknown_status_still_sends_abort(self):
        device = Instrument()
        def query(cmd):
            if not device.events and cmd == ":PMU:TEST:STATUS?":
                device.events.append(cmd)
                raise TimeoutError("status timeout")
            return device.query(cmd)
        power_off_outputs(query, (1, 2))
        self.assertIn(":PMU:ABORT", device.events)

    @patch("keithley4200.pmu.pmu_tests.time.sleep")
    def test_abort_failure_is_loud_and_does_not_send_running_output(self, sleep):
        events = []
        def query(cmd):
            events.append(cmd)
            return "1" if cmd.endswith("STATUS?") else "ERROR -980"
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, "NOT CONFIRMED"):
            power_off_outputs(query, (1, 2))
        self.assertFalse(any("OUTPUT" in cmd for cmd in events))
        self.assertLessEqual(events.count(":PMU:TEST:STATUS?"), 21)

    def test_output_failure_attempts_other_channel(self):
        events = []
        def query(cmd):
            events.append(cmd)
            if cmd.endswith("STATUS?"): return "0"
            if "STATE 1" in cmd: raise TimeoutError("output timeout")
            return "ACK"
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            power_off_outputs(query, (1, 2))
        self.assertIn(":PMU:OUTPUT:STATE 2, 0", events)

    def test_failure_during_interrupt_keeps_original_exception(self):
        error = KeyboardInterrupt()
        def query(cmd): raise TimeoutError("disconnected")
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(KeyboardInterrupt) as raised:
            try:
                raise error
            finally:
                power_off_outputs(query, (1, 2))
        self.assertIs(raised.exception, error)
        self.assertIn("SHUTDOWN NOT CONFIRMED", output.getvalue())


if __name__ == "__main__":
    unittest.main()
