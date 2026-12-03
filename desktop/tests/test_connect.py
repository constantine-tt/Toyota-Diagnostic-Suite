"""TelemetryWorker K-Line connect: retries, bus-idle pause and no false CAN connection."""

import ctypes
import unittest
from unittest import mock

from fake_j2534 import FakeJ2534

import toyota_studio
from toyota_studio import TelemetryWorker

FIVE_BAUD_INIT = 0x04


class InitFake(FakeJ2534):
    """5-Baud Init succeeds on the Nth attempt (0 = never)."""

    def __init__(self, succeed_on):
        super().__init__()
        self.succeed_on = succeed_on
        self.inits = 0
        self.connects = 0

    def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
        self.connects += 1
        ch_ref._obj.value = self.connects
        return 0

    def PassThruIoctl(self, ch_id, ioctl_id, *args):
        if ioctl_id == FIVE_BAUD_INIT:
            self.inits += 1
            if self.inits == self.succeed_on:
                out = ctypes.cast(args[1], ctypes.POINTER(toyota_studio.SBYTE_ARRAY)).contents
                out.BytePtr[0], out.BytePtr[1] = 0x08, 0x08
                return 0
            return 8
        return 0


class KLineConnectTests(unittest.TestCase):
    def setUp(self):
        sleeper = mock.patch.object(toyota_studio.time, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)
        self.worker = TelemetryWorker(data_queue=mock.Mock())

    def test_first_attempt_success_needs_no_pause(self):
        fake = InitFake(succeed_on=1)
        ch, err = self.worker._connect_kline_channel(fake, ctypes.c_ulong(1), attempts=3)
        self.assertIsNone(err)
        self.assertEqual((ch.value, fake.inits), (1, 1))
        self.sleep.assert_not_called()

    def test_retries_after_a_bus_idle_pause(self):
        fake = InitFake(succeed_on=3)
        ch, err = self.worker._connect_kline_channel(fake, ctypes.c_ulong(1), attempts=3)
        self.assertIsNone(err)
        self.assertEqual(fake.inits, 3)
        self.assertEqual(fake.disconnected, [1, 2])          # failed channels are released
        idle = sum(c.args[0] for c in self.sleep.call_args_list)
        self.assertGreaterEqual(idle, 2 * 1.0)               # well above the 300 ms W5 minimum, twice

    def test_gives_up_after_all_attempts(self):
        fake = InitFake(succeed_on=0)
        ch, err = self.worker._connect_kline_channel(fake, ctypes.c_ulong(1), attempts=3)
        self.assertIsNone(ch)
        self.assertIn("5-Baud", err)
        self.assertEqual(fake.inits, 3)

    def test_idle_first_pauses_before_the_only_attempt(self):
        fake = InitFake(succeed_on=1)
        self.worker._connect_kline_channel(fake, ctypes.c_ulong(1), attempts=1, idle_first=True)
        self.assertGreaterEqual(sum(c.args[0] for c in self.sleep.call_args_list), 1.0)

    def test_disconnect_during_pause_stops_retrying(self):
        fake = InitFake(succeed_on=0)
        self.sleep.side_effect = lambda _s: setattr(self.worker, "running", False)
        ch, _ = self.worker._connect_kline_channel(fake, ctypes.c_ulong(1), attempts=3)
        self.assertIsNone(ch)
        self.assertEqual(fake.inits, 1)


if __name__ == "__main__":
    unittest.main()
