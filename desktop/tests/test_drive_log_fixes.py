"""Changes made after the 2026-11-30 drive log: E12 Active Tests, 15 V threshold, warm-up trims, FAST lock."""

import unittest
from unittest import mock

from fake_j2534 import FakeJ2534

import toyota_active_tests as act
import toyota_analyzer as analyzer
from toyota_logger import extract_kline_payload

ISO9141 = 3
ISO14230 = 4
BITMAP_E12 = [0xDC, 0x82, 0x00, 0x00]          # ids 01 02 04 05 06 09 0F, as read from the car
E12_IDS = [0x01, 0x02, 0x04, 0x05, 0x06, 0x09, 0x0F]
EF_IDLE = [0x00, 0x00, 0x02]
E6_IDLE = [0x67]


class E12Ecu(FakeJ2534):
    """Engine ECU as seen on the car: answers 30 00 with its bitmap, acks Mode 30, reports PID 01 EF."""

    def __init__(self, bitmap=BITMAP_E12, ack_tests=True, rpm=0):
        super().__init__()
        self.bitmap = bitmap
        self.ack_tests = ack_tests
        self.rpm = rpm          # None = the ECU does not answer PID 0C
        self.active = None      # (test id, mask or value) currently switched on

    def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
        rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
        frame = self.sent[-1]
        payload = extract_kline_payload(frame)
        reply = None
        if payload[0] == 0x01 and payload[1:] == [0xEF]:
            status = list(EF_IDLE)
            if self.active and self.active[0] == 0x05:
                status[1] = self.active[1]                    # as in the capture: EF byte 2
            reply = [0x41, 0xEF] + status
        elif payload[0] == 0x01 and payload[1:] == [0x0C]:
            reply = [0x41, 0x0C, (self.rpm * 4) >> 8, (self.rpm * 4) & 0xFF] if self.rpm is not None else None
        elif payload[0] == 0x01 and payload[1:] == [0xE6]:
            reply = [0x41, 0xE6] + ([self.active[1]] if self.active and self.active[0] == 0x02 else E6_IDLE)
        elif payload == [0x30, 0x00]:
            reply = [0x70, 0x00] + list(self.bitmap) if self.bitmap else None
        elif payload == [0x30]:
            self.active = None
            reply = [0x70]
        elif payload[0] == 0x30 and self.ack_tests:
            test_id, params = payload[1], payload[2:]
            self.active = (test_id, params[-1]) if params[-1] else None
            reply = [0x70, test_id] + params
        self.rx_queue = [(frame, 0x01)] + ([[0x48, 0x6B, 0x10] + reply] if reply else [])
        return rc

    def mode30_frames(self):
        return [f for f in self.sent if extract_kline_payload(f)[0] == 0x30]


def by_key(key):
    return next(t for t in act.E12_ACTIVE_TESTS if t["key"] == key)


class E12TestTableTests(unittest.TestCase):
    def test_frames_are_exactly_the_captured_techstream_frames(self):
        captured = act.E12_MODE30_COMMANDS
        self.assertEqual(act.e12_test_frames(by_key("T05_B02")), (captured["RELAY_05_BIT02_ON"], captured["RELAY_05_BIT02_OFF"]))
        self.assertEqual(act.e12_test_frames(by_key("T05_B10")), (captured["RELAY_05_BIT10_ON"], captured["RELAY_05_BIT10_OFF"]))
        self.assertEqual(act.e12_test_frames(by_key("T09_B01")), (captured["ACT_09_BIT01_ON"], captured["ACT_09_BIT01_OFF"]))
        self.assertEqual(act.e12_test_frames(by_key("T09_B02")), (captured["ACT_09_BIT02_ON"], captured["ACT_09_BIT02_OFF"]))
        self.assertEqual(act.e12_test_frames(by_key("T04_B01")), (captured["ACT_04_BIT01_ON"], captured["ACT_04_BIT01_OFF"]))
        self.assertEqual(act.e12_test_frames(by_key("T01_V40")), (captured["INJ_OR_STEP_01"], None))
        self.assertEqual(act.e12_test_frames(by_key("T02_V66")), (captured["STEP_02_ADJUST"], None))

    def test_every_offered_test_id_is_one_the_car_declared(self):
        self.assertTrue({t["id"] for t in act.E12_ACTIVE_TESTS} <= set(E12_IDS))

    def test_byte_tests_use_only_captured_values(self):
        values = {(t["id"], t["value"]) for t in act.E12_ACTIVE_TESTS if t["kind"] == "byte"}
        self.assertEqual(values, {(0x01, 0x40), (0x01, 0xFF), (0x02, 0x66), (0x02, 0x5D)})


class RunE12ActiveTestTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(act, "log_test_result")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sleep = mock.Mock()

    def run_test(self, ecu, test, **kw):
        return act.run_e12_active_test(ecu, 1, test, hold_s=1.5, sleep_fn=self.sleep, **kw)

    def test_mask_test_switches_on_then_off_then_returns_control(self):
        ecu = E12Ecu()
        result = self.run_test(ecu, by_key("T05_B02"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "ok")
        self.assertEqual(result["supported"], E12_IDS)
        self.assertEqual(ecu.mode30_frames(), [
            [0x68, 0x6A, 0xF0, 0x30, 0x00],
            [0x68, 0x6A, 0xF0, 0x30, 0x05, 0x02, 0x02],
            [0x68, 0x6A, 0xF0, 0x30, 0x05, 0x02, 0x00],
            [0x68, 0x6A, 0xF0, 0x30],
        ])
        self.assertEqual(result["watch_pid"], 0xEF)
        self.assertEqual(result["before"], EF_IDLE)
        self.assertEqual(result["during"], [0x00, 0x02, 0x02])      # the ECU reported the switched bit
        self.assertEqual(result["after"], EF_IDLE)
        self.assertEqual(self.sleep.call_count, 3)                  # held for the requested time

    def test_byte_test_has_no_off_frame_but_still_returns_control(self):
        ecu = E12Ecu()
        result = self.run_test(ecu, by_key("T02_V66"))
        self.assertTrue(result["ok"])
        self.assertEqual(ecu.mode30_frames()[1:], [[0x68, 0x6A, 0xF0, 0x30, 0x02, 0x66], [0x68, 0x6A, 0xF0, 0x30]])
        self.assertEqual(result["watch_pid"], 0xE6)                 # Techstream started the 0x02 sweep at E6
        self.assertEqual((result["before"], result["during"], result["after"]), (E6_IDLE, [0x66], E6_IDLE))
        self.assertIn([0x68, 0x6A, 0xF0, 0x01, 0xE6], ecu.sent)

    def test_engine_speed_is_read_and_reported(self):
        result = self.run_test(E12Ecu(rpm=742), by_key("T04_B01"))
        self.assertTrue(result["ok"])                                # tests without a guard run at any speed
        self.assertEqual(result["rpm_before"], 742)

    def test_isc_test_is_refused_while_the_engine_runs(self):
        for key in ("T02_V66", "T02_V5D"):
            ecu = E12Ecu(rpm=700)
            result = self.run_test(ecu, by_key(key))
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "engine_running")
            self.assertEqual(ecu.mode30_frames(), [[0x68, 0x6A, 0xF0, 0x30, 0x00]])   # only the list query
            self.sleep.assert_not_called()

    def test_isc_test_is_refused_when_the_engine_speed_is_unknown(self):
        ecu = E12Ecu(rpm=None)
        result = self.run_test(ecu, by_key("T02_V5D"))
        self.assertEqual(result["reason"], "no_rpm")
        self.assertEqual(ecu.mode30_frames(), [[0x68, 0x6A, 0xF0, 0x30, 0x00]])

    def test_unguarded_test_still_runs_when_the_engine_speed_is_unknown(self):
        result = self.run_test(E12Ecu(rpm=None), by_key("T05_B02"))
        self.assertTrue(result["ok"])
        self.assertIsNone(result["rpm_before"])

    def test_id_missing_from_the_ecu_list_is_never_sent(self):
        ecu = E12Ecu(bitmap=[0x80, 0x00, 0x00, 0x00])               # only id 0x01
        result = self.run_test(ecu, by_key("T05_B02"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "not_declared")
        self.assertEqual(ecu.mode30_frames(), [[0x68, 0x6A, 0xF0, 0x30, 0x00]])

    def test_nothing_is_sent_when_the_ecu_gives_no_list(self):
        ecu = E12Ecu(bitmap=None)
        result = self.run_test(ecu, by_key("T05_B02"))
        self.assertEqual(result["reason"], "no_bitmap")
        self.assertEqual(ecu.mode30_frames(), [[0x68, 0x6A, 0xF0, 0x30, 0x00]])

    def test_off_and_return_control_are_sent_even_without_acknowledgement(self):
        ecu = E12Ecu(ack_tests=False)
        result = self.run_test(ecu, by_key("T09_B01"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "no_reply")
        self.assertEqual(ecu.mode30_frames()[-2:], [[0x68, 0x6A, 0xF0, 0x30, 0x09, 0x01, 0x00], [0x68, 0x6A, 0xF0, 0x30]])
        self.sleep.assert_not_called()

    def test_off_and_return_control_are_sent_when_the_hold_raises(self):
        ecu = E12Ecu()
        self.sleep.side_effect = RuntimeError("thread interrupted")
        with self.assertRaises(RuntimeError):
            self.run_test(ecu, by_key("T04_B01"))
        self.assertEqual(ecu.mode30_frames()[-2:], [[0x68, 0x6A, 0xF0, 0x30, 0x04, 0x01, 0x00], [0x68, 0x6A, 0xF0, 0x30]])
        self.assertIsNone(ecu.active)

    def test_stop_request_ends_the_hold_early(self):
        ecu = E12Ecu()
        result = self.run_test(ecu, by_key("T05_B10"), stop_fn=lambda: True)
        self.assertEqual(result["reason"], "stopped")
        self.sleep.assert_not_called()
        self.assertEqual(ecu.mode30_frames()[-2:], [[0x68, 0x6A, 0xF0, 0x30, 0x05, 0x10, 0x00], [0x68, 0x6A, 0xF0, 0x30]])

    def test_known_list_skips_the_bitmap_query(self):
        ecu = E12Ecu()
        self.run_test(ecu, by_key("T05_B02"), supported_ids=E12_IDS)
        self.assertNotIn([0x68, 0x6A, 0xF0, 0x30, 0x00], ecu.sent)


class LegacyGenericTestGuardTests(unittest.TestCase):
    def setUp(self):
        for name in ("log_test_result", "print"):
            target = mock.patch.object(act, name) if name == "log_test_result" else mock.patch("builtins.print")
            target.start()
            self.addCleanup(target.stop)
        sleeper = mock.patch.object(act.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_generic_tests_send_nothing_to_an_iso9141_ecu(self):
        for fn in (act.test_fuel_pump, act.test_cylinder_cut, act.test_vvti_actuator, act.test_cooling_fan,
                   act.test_ac_clutch, act.test_check_engine_light, act.test_purge_vsv):
            with self.subTest(fn=fn.__name__):
                ecu = E12Ecu()
                self.assertFalse(fn(ecu, 1, ecu_addr=0x6A, protocol_id=ISO9141))
                self.assertEqual(ecu.sent, [])

    def test_generic_tests_still_run_on_kwp2000(self):
        ecu = FakeJ2534([[0x83, 0xF1, 0x10, 0x70, 0x02, 0x01]])
        self.assertTrue(act.test_fuel_pump(ecu, 1, ecu_addr=0x10, protocol_id=ISO14230))
        self.assertEqual(ecu.sent[0][-3:], [0x30, 0x02, 0x01])


def rec(idx, rpm=800.0, volt=14.1, coolant=88.0, stft=0.0, ltft=0.0, **extra):
    r = {
        "idx": idx, "timestamp": f"2026-11-30 08:00:{idx:02d}.000", "dt": None, "epoch": float(idx),
        "ecu_volt": volt, "rpm": rpm, "speed_kmh": 0.0, "load_pct": 0.0, "tps_pct": 0.0, "coolant_c": coolant,
        "stft_pct": stft, "ltft_pct": ltft, "maf_gs": 2.5, "ign_adv": 10.0, "fuel_sys": 2,
        "total_trim": round(stft + ltft, 2),
    }
    r.update(extra)
    return r


class AnalyzerThresholdTests(unittest.TestCase):
    def test_overvoltage_threshold_is_15_volts(self):
        self.assertEqual(analyzer.OVERVOLT_V, 15.0)
        normal_cold_charging = [rec(i, volt=v) for i, v in enumerate([14.2, 14.65, 14.8, 14.95, 15.0, 14.3])]
        self.assertEqual(analyzer.analyze_electrical(normal_cold_charging)["spike_count"], 0)
        with_spike = [rec(i, volt=v) for i, v in enumerate([14.2, 15.2, 14.2, 15.99, 14.1])]
        elec = analyzer.analyze_electrical(with_spike)
        self.assertEqual(elec["spike_count"], 2)
        self.assertEqual([e["v_max"] for e in elec["spike_events"]], [15.2, 15.99])

    def test_lean_samples_are_always_counted_and_split_by_warm_up(self):
        cold = [rec(i, coolant=55.0, stft=23.4, ltft=2.3) for i in range(5)]           # warm-up idle, as logged
        cold_warn = [rec(10 + i, coolant=60.0, stft=16.0, ltft=1.0) for i in range(2)]
        warm_ok = [rec(20 + i, coolant=88.0, stft=1.6, ltft=-3.1) for i in range(10)]
        fuel = analyzer.analyze_fuel_and_timing(cold + cold_warn + warm_ok, engine_cc=1398)
        self.assertEqual((fuel["lean_danger_samples"], fuel["lean_danger_warmup"]), (5, 5))
        self.assertEqual((fuel["lean_warn_samples"], fuel["lean_warn_warmup"]), (2, 2))
        self.assertEqual(fuel["warmup"]["count"], 7)                                    # trims shown for warm-up too
        self.assertAlmostEqual(fuel["warmup"]["max_total"], 25.7)

    def test_lean_on_a_warm_engine_is_not_attributed_to_warm_up(self):
        warm_lean = [rec(i, coolant=90.0, stft=22.0, ltft=3.0) for i in range(4)]
        fuel = analyzer.analyze_fuel_and_timing(warm_lean, engine_cc=1398)
        self.assertEqual((fuel["lean_danger_samples"], fuel["lean_danger_warmup"]), (4, 0))
        self.assertIsNone(fuel["warmup"])


class PollingModeLockTests(unittest.TestCase):
    def test_mode_cannot_change_while_a_log_file_is_open(self):
        from toyota_studio import TelemetryWorker
        worker = TelemetryWorker(data_queue=mock.Mock(), fast_mode=False)
        self.assertTrue(worker.set_fast_mode(True))
        self.assertTrue(worker.fast_mode)
        worker.is_logging = True
        self.assertFalse(worker.set_fast_mode(False))
        self.assertTrue(worker.fast_mode)                 # the log keeps the mode it started with
        worker.is_logging = False
        self.assertTrue(worker.set_fast_mode(False))
        self.assertFalse(worker.fast_mode)


class KLineEngineEcu(FakeJ2534):
    """Idle engine on ISO 9141-2: accepts the 0x33 init and answers Mode 01 PIDs with fixed values."""

    VALUES = {
        0x0C: [0x0C, 0x80],   # 800 rpm
        0x06: [0x82],         # STFT +1.6 %
        0x10: [0x00, 0xFA],   # MAF 2.5 g/s
        0x0E: [0x8A],         # advance +5.0
        0x11: [0x11],         # TPS 6.7 %
        0x07: [0x7C],         # LTFT -3.1 %
        0x05: [0x80],         # coolant 88 C
        0x0D: [0x00], 0x04: [0x10], 0x03: [0x02],
    }

    def __init__(self):
        super().__init__()
        self.pid_log = []

    def PassThruOpen(self, _name, dev_ref):
        dev_ref._obj.value = 7
        return 0

    def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
        ch_ref._obj.value = 9
        return 0

    def PassThruIoctl(self, ch_id, ioctl_id, *args):
        return 0                                   # 5-Baud Init OK, READ_VBATT gives 0 mV

    def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
        rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
        payload = extract_kline_payload(self.sent[-1])
        self.rx_queue = [(self.sent[-1], 0x01)]
        if payload[0] == 0x01 and payload[1] in self.VALUES:
            self.pid_log.append(payload[1])
            self.rx_queue.append([0x48, 0x6B, 0x10, 0x41, payload[1]] + self.VALUES[payload[1]])
        return rc


class FastModePollingTests(unittest.TestCase):
    def run_worker(self, fast, samples=6):
        import queue
        import threading
        import toyota_studio
        ecu = KLineEngineEcu()
        q = queue.Queue()
        worker = toyota_studio.TelemetryWorker(q, fast_mode=fast, protocol_pref="K-LINE")
        rows = []
        with mock.patch.object(toyota_studio, "find_mvci_dll", return_value=__file__), \
                mock.patch.object(toyota_studio, "load_j2534_dll", return_value=ecu):
            th = threading.Thread(target=worker.run, daemon=True)
            th.start()
            while len(rows) < samples:
                msg = q.get(timeout=10)
                self.assertNotIn("error", msg, msg)
                if "rpm" in msg:
                    rows.append(msg)
            worker.running = False
            th.join(timeout=5)
        return ecu, rows

    def test_fast_mode_logs_tps_every_sample_and_ltft_coolant_in_turn(self):
        ecu, rows = self.run_worker(fast=True)
        for r in rows:
            self.assertEqual(r["rpm"], 800)
            self.assertEqual(r["tps_pct"], 6.7)                    # every sample, never empty
            self.assertEqual((r["speed_kmh"], r["load_pct"], r["fuel_sys"]), ("", "", ""))
            self.assertEqual((r["ltft_pct"], r["coolant_c"]), (-3.1, 88))
        loop = ecu.pid_log[2:]                                     # skip the two start-up reads (05, 07)
        cycles = [loop[i:i + 6] for i in range(0, 6 * len(rows), 6)][:len(rows)]
        for i, c in enumerate(cycles):
            self.assertEqual(c[:5], [0x0C, 0x06, 0x10, 0x0E, 0x11])
            self.assertEqual(c[5], 0x07 if i % 2 == 0 else 0x05)   # LTFT, coolant, LTFT, ...
        self.assertNotIn(0x0D, ecu.pid_log)
        self.assertNotIn(0x04, ecu.pid_log)

    def test_full_mode_still_reads_everything_each_sample(self):
        ecu, rows = self.run_worker(fast=False, samples=3)
        for r in rows:
            self.assertEqual((r["speed_kmh"], r["tps_pct"], r["coolant_c"], r["fuel_sys"]), (0, 6.7, 88, 2))
        loop = ecu.pid_log[2:12]
        self.assertEqual(loop, [0x0C, 0x06, 0x10, 0x0E, 0x0D, 0x04, 0x11, 0x05, 0x07, 0x03])


class PidEfDecodeTests(unittest.TestCase):
    def test_decode_e12_pid_ef_matches_captured_car_states(self):
        # ignition on, engine stopped: [00 00 02] -> all three outputs off
        self.assertEqual(
            act.decode_e12_pid_ef([0x00, 0x00, 0x02]),
            {"ac_clutch": False, "fuel_pump": False, "evap_vsv": False, "raw": [0x00, 0x00, 0x02]},
        )
        # fuel pump test / engine idling: [00 02 02]
        self.assertEqual(
            act.decode_e12_pid_ef([0x00, 0x02, 0x02]),
            {"ac_clutch": False, "fuel_pump": True, "evap_vsv": False, "raw": [0x00, 0x02, 0x02]},
        )
        # EVAP purge VSV test: [00 10 02]
        self.assertEqual(
            act.decode_e12_pid_ef([0x00, 0x10, 0x02]),
            {"ac_clutch": False, "fuel_pump": False, "evap_vsv": True, "raw": [0x00, 0x10, 0x02]},
        )
        # engine idling with the A/C on: [01 02 02]
        self.assertEqual(
            act.decode_e12_pid_ef([0x01, 0x02, 0x02]),
            {"ac_clutch": True, "fuel_pump": True, "evap_vsv": False, "raw": [0x01, 0x02, 0x02]},
        )
        self.assertEqual(act.format_e12_pid_ef([0x01, 0x02, 0x02]), "A/C Clutch: ON | Fuel Pump: ON | EVAP VSV: OFF")
        self.assertIsNone(act.decode_e12_pid_ef(None))
        self.assertIsNone(act.decode_e12_pid_ef([0x00]))
        self.assertEqual(act.format_e12_pid_ef([]), "")

    def test_run_e12_active_test_logs_decoded_pid_ef_and_invokes_watch_cb(self):
        ecu = E12Ecu()
        logs = []
        watch_events = []
        with mock.patch.object(act, "log_test_result"):
            res = act.run_e12_active_test(
                ecu, 1, by_key("T05_B02"), hold_s=1.0,
                status_cb=logs.append,
                sleep_fn=mock.Mock(),
                watch_cb=lambda pid, raw: watch_events.append((pid, list(raw))),
            )
        self.assertTrue(res["ok"])
        self.assertEqual(
            watch_events,
            [(0xEF, [0x00, 0x00, 0x02]), (0xEF, [0x00, 0x02, 0x02]), (0xEF, [0x00, 0x00, 0x02])],
        )
        self.assertTrue(any("Fuel Pump: ON" in line for line in logs))
        self.assertTrue(any("A/C Clutch: OFF | Fuel Pump: OFF | EVAP VSV: OFF" in line for line in logs))

    def test_other_watch_pids_are_not_decoded_as_ef(self):
        logs = []
        with mock.patch.object(act, "log_test_result"):
            act.run_e12_active_test(E12Ecu(), 1, by_key("T02_V66"), hold_s=1.0, status_cb=logs.append, sleep_fn=mock.Mock())
        self.assertTrue(any("PID 01 E6 during = [66]" in line for line in logs))
        self.assertFalse(any("Fuel Pump" in line for line in logs))


class KLineEngineEcuWithEf(KLineEngineEcu):
    """E12 engine ECU: answers the standard Mode 01 PIDs and Toyota PID 01 EF (header 68 6A F0)."""

    def __init__(self, ef_sequence=None):
        super().__init__()
        self.ef_sequence = list(ef_sequence or ([0x00, 0x02, 0x02], [0x01, 0x02, 0x02]))
        self.ef_reads = 0

    def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
        rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
        frame = self.sent[-1]
        if frame == [0x68, 0x6A, 0xF0, 0x01, 0xEF]:
            ef_bytes = self.ef_sequence[min(self.ef_reads, len(self.ef_sequence) - 1)]
            self.ef_reads += 1
            self.pid_log.append(0xEF)
            self.rx_queue = [(frame, 0x01), [0x48, 0x6B, 0x10, 0x41, 0xEF] + ef_bytes]
        return rc


class FastModePidEfRotationTests(unittest.TestCase):
    def _run_worker(self, ecu, fast, samples=6):
        import queue
        import threading
        import toyota_studio
        q = queue.Queue()
        worker = toyota_studio.TelemetryWorker(q, fast_mode=fast, protocol_pref="K-LINE")
        rows = []
        with mock.patch.object(toyota_studio, "find_mvci_dll", return_value=__file__), \
                mock.patch.object(toyota_studio, "load_j2534_dll", return_value=ecu):
            th = threading.Thread(target=worker.run, daemon=True)
            th.start()
            while len(rows) < samples:
                msg = q.get(timeout=10)
                self.assertNotIn("error", msg, msg)
                if "rpm" in msg:
                    rows.append(msg)
            worker.running = False
            th.join(timeout=5)
        return rows

    def test_fast_mode_rotates_ltft_coolant_and_ef_at_6_pids_per_cycle(self):
        ecu = KLineEngineEcuWithEf(ef_sequence=[[0x00, 0x02, 0x02], [0x01, 0x02, 0x02]])
        rows = self._run_worker(ecu, fast=True, samples=6)

        # start-up read gave [00 02 02]; the third cycle polls 0xEF and sees [01 02 02] (A/C on)
        self.assertEqual(rows[0]["pid_ef"], [0x00, 0x02, 0x02])
        self.assertEqual(rows[1]["pid_ef"], [0x00, 0x02, 0x02])
        self.assertEqual(rows[2]["pid_ef"], [0x01, 0x02, 0x02])
        self.assertEqual(rows[5]["pid_ef"], [0x01, 0x02, 0x02])
        for r in rows:
            self.assertEqual((r["rpm"], r["tps_pct"], r["ltft_pct"], r["coolant_c"]), (800, 6.7, -3.1, 88))

        # after the 3 start-up reads (05, 07, EF) every FAST cycle is exactly 6 requests
        self.assertEqual(ecu.pid_log[:3], [0x05, 0x07, 0xEF])
        loop = ecu.pid_log[3:]
        cycles = [loop[i:i + 6] for i in range(0, 6 * len(rows), 6)][:len(rows)]
        expected_slow = [0x07, 0x05, 0xEF, 0x07, 0x05, 0xEF]
        for i, c in enumerate(cycles):
            self.assertEqual(c[:5], [0x0C, 0x06, 0x10, 0x0E, 0x11])
            self.assertEqual(c[5], expected_slow[i])
        self.assertIn([0x68, 0x6A, 0xF0, 0x01, 0xEF], ecu.sent)

    def test_full_mode_rotates_coolant_ltft_and_ef_at_9_pids_per_cycle(self):
        ecu = KLineEngineEcuWithEf(ef_sequence=[[0x00, 0x02, 0x02], [0x00, 0x12, 0x02]])
        rows = self._run_worker(ecu, fast=False, samples=3)

        self.assertEqual(rows[0]["pid_ef"], [0x00, 0x02, 0x02])
        self.assertEqual(rows[1]["pid_ef"], [0x00, 0x02, 0x02])
        self.assertEqual(rows[2]["pid_ef"], [0x00, 0x12, 0x02])
        for r in rows:
            self.assertEqual((r["speed_kmh"], r["tps_pct"], r["coolant_c"], r["ltft_pct"], r["fuel_sys"]), (0, 6.7, 88, -3.1, 2))

        self.assertEqual(ecu.pid_log[:3], [0x05, 0x07, 0xEF])
        loop = ecu.pid_log[3:]
        cycles = [loop[i:i + 9] for i in range(0, 9 * len(rows), 9)][:len(rows)]
        expected_slow = [0x05, 0x07, 0xEF]
        for i, c in enumerate(cycles):
            self.assertEqual(c, [0x0C, 0x06, 0x10, 0x0E, 0x0D, 0x04, 0x11, expected_slow[i], 0x03])

    def test_ecu_without_pid_ef_keeps_the_old_cycles_and_reports_no_outputs(self):
        ecu = KLineEngineEcu()
        rows = self._run_worker(ecu, fast=True, samples=4)
        self.assertTrue(all(r["pid_ef"] is None for r in rows))
        self.assertEqual(ecu.sent.count([0x68, 0x6A, 0xF0, 0x01, 0xEF]), 1)       # asked once at connect only
        loop = ecu.pid_log[2:]
        self.assertEqual([loop[i * 6 + 5] for i in range(4)], [0x07, 0x05, 0x07, 0x05])


class ClearRxBufferIoctlTests(unittest.TestCase):
    def test_every_module_uses_the_j2534_clear_rx_buffer_id(self):
        import toyota_adapter, toyota_dtc, toyota_enhanced, toyota_logger, toyota_probe, toyota_studio
        # J2534-1 v04.04: CLEAR_TX_BUFFER = 0x07, CLEAR_RX_BUFFER = 0x08 (Techstream: Ioctl id=0x08)
        for mod in (act, toyota_adapter, toyota_dtc, toyota_enhanced, toyota_logger, toyota_probe, toyota_studio):
            with self.subTest(module=mod.__name__):
                self.assertEqual(mod.CLEAR_RX_BUFFER, 0x08)


class E12TestNamesTests(unittest.TestCase):
    """Names are Techstream's own for the same request id / mask (catalog.sqlite legacy definitions)."""

    def test_every_test_carries_the_techstream_name(self):
        named = {(x["id"], x.get("mask"), x.get("value")): x.get("name_key") for x in act.E12_ACTIVE_TESTS}
        self.assertEqual(named, {
            (0x05, 0x02, None): "act_e12_name_fuel_pump",          # Control the Fuel Pump / Speed
            (0x05, 0x10, None): "act_e12_name_evap_vsv",           # Activate the VSV for Evap Control
            (0x09, 0x01, None): "act_e12_name_idle_fc_prohibit",   # Control the Idle Fuel Cut Prohibit
            (0x09, 0x02, None): "act_e12_name_tc_te1",             # Connect the TC and TE1
            (0x04, 0x01, None): "act_e12_name_ac_cut",             # Control the A/C Cut Signal
            (0x01, None, 0x40): "act_e12_name_injection_volume",   # Control the Injection Volume
            (0x01, None, 0xFF): "act_e12_name_injection_volume",
            (0x02, None, 0x66): "act_e12_name_isc_step",           # Control the ISC Step Position
            (0x02, None, 0x5D): "act_e12_name_isc_step",
        })

    def test_names_exist_in_both_languages_and_keep_the_frame_code(self):
        import toyota_i18n as i18n
        import toyota_studio
        pump = act.E12_ACTIVE_TESTS[0]
        self.assertEqual(i18n.t("act_e12_name_fuel_pump", lang="en"), "Fuel pump")
        self.assertEqual(i18n.t("act_e12_name_fuel_pump", lang="el"), "Αντλία καυσίμου")
        for x in act.E12_ACTIVE_TESTS:
            for lang in ("en", "el"):
                self.assertNotEqual(i18n.t(x["name_key"], lang=lang), x["name_key"])
        text = toyota_studio.ToyotaStudioApp._e12_button_text(pump)
        self.assertTrue(text.endswith("\nTest 0x05 · bit 0x02"), text)
        self.assertTrue(toyota_studio.ToyotaStudioApp._e12_button_text(act.E12_ACTIVE_TESTS[5]).endswith("\nTest 0x01 = 0x40"))


class E12TestEngineStateTests(unittest.TestCase):
    def test_engine_state_per_test(self):
        state = {x["key"]: x["engine"] for x in act.E12_ACTIVE_TESTS}
        self.assertEqual(state, {
            "T05_B02": "off", "T05_B10": "off",                  # fuel pump, EVAP VSV: audible with engine stopped
            "T09_B01": "run", "T09_B02": "run", "T04_B01": "run_ac",
            "T01_V40": "run", "T01_VFF": "run",
            "T02_V66": "off", "T02_V5D": "off",                  # absolute ISC positions: stalled the engine at idle
        })
        guarded = {x["key"] for x in act.E12_ACTIVE_TESTS if x.get("engine_guard") == "stopped"}
        self.assertEqual(guarded, {"T02_V66", "T02_V5D"})

    def test_every_description_and_requirement_is_translated(self):
        import toyota_i18n as i18n
        keys = {x["desc_key"] for x in act.E12_ACTIVE_TESTS} | set(act.E12_ENGINE_REQ_KEYS.values())
        for key in keys:
            for lang in ("en", "el"):
                self.assertNotEqual(i18n.t(key, lang=lang), key, (key, lang))

    def test_confirmation_shows_description_and_requirement(self):
        import toyota_i18n as i18n
        for lang in ("en", "el"):
            txt = i18n.t("act_e12_confirm_value", lang=lang, label="L", desc="D", req="R")
            self.assertIn("D", txt)
            self.assertIn("R", txt)


class ProbeSetConfigAndRetryTests(unittest.TestCase):
    EXPECTED_9600 = [
        (0x01, 9600), (0x07, 40), (0x0A, 110), (0x0C, 8),
        (0x13, 300), (0x14, 35), (0x15, 50),
        (0x0E, 110), (0x0F, 20), (0x10, 20), (0x11, 50), (0x12, 330),
    ]
    EXPECTED_10400 = [
        (0x01, 10400), (0x07, 40), (0x0A, 100), (0x0C, 10),
        (0x13, 300), (0x14, 25), (0x15, 50),
        (0x0E, 105), (0x0F, 20), (0x10, 20), (0x11, 50), (0x12, 330),
    ]

    def _make_config_spy(self, fail_fast_init_attempts=0):
        import toyota_dtc as dtc
        import toyota_probe as probe

        class ConfigSpy(FakeJ2534):
            def __init__(self):
                super().__init__()
                self.configs = []
                self.ioctls = []
                self.fast_init_calls = []

            def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
                ch_ref._obj.value = 42
                return 0

            def PassThruStartMsgFilter(self, ch_id, ftype, mask, pat, fc, fid_ref):
                fid_ref._obj.value = 1
                return 0

            def PassThruIoctl(self, ch_id, ioctl_id, p_in=None, p_out=None):
                self.ioctls.append(ioctl_id)
                if ioctl_id == dtc.SET_CONFIG and p_in is not None:
                    cfg_list = p_in._obj
                    self.configs.append([
                        (cfg_list.ConfigPtr[i].Parameter, cfg_list.ConfigPtr[i].Value)
                        for i in range(cfg_list.NumOfParams)
                    ])
                    return 0
                if ioctl_id == probe.FAST_INIT and p_in is not None:
                    in_msg = p_in._obj
                    frame = list(in_msg.Data[:in_msg.DataSize])
                    self.fast_init_calls.append(frame)
                    if len(self.fast_init_calls) <= fail_fast_init_attempts:
                        return 9  # ERR_TIMEOUT
                    reply = [0x83, 0xF0, frame[1], 0xC1, 0xE9, 0x8F, 0xDE]
                    out_msg = p_out._obj
                    out_msg.DataSize = len(reply)
                    for idx, b in enumerate(reply):
                        out_msg.Data[idx] = b
                    return 0
                return 0

        return ConfigSpy()

    def test_set_config_sends_exact_12_techstream_params_for_9600_and_10400(self):
        import ctypes
        import toyota_dtc as dtc
        import toyota_probe as probe

        self.assertEqual(dtc.kline_config_params(9600), self.EXPECTED_9600)
        self.assertEqual(dtc.kline_config_params(10400), self.EXPECTED_10400)

        spy = self._make_config_spy()
        dtc._set_kline_baud(spy, ctypes.c_ulong(42), 9600)
        probe._set_baud(spy, ctypes.c_ulong(42), 10400)
        self.assertEqual(spy.configs, [self.EXPECTED_9600, self.EXPECTED_10400])

    def test_stop_kwp_comm_supports_tester_0xF0_and_defaults_to_0xF1(self):
        import ctypes
        import toyota_probe as probe

        spy = self._make_config_spy()
        with mock.patch.object(probe.time, "sleep"):
            probe._stop_kwp_comm(spy, ctypes.c_ulong(42), 0x32)
            probe._stop_kwp_comm(spy, ctypes.c_ulong(42), 0x32, tester_addr=0xF0)
        self.assertEqual(spy.sent, [[0x81, 0x32, 0xF1, 0x82], [0x81, 0x32, 0xF0, 0x82]])

    def test_open_enhanced_channel_clears_rx_and_retries_9600_fast_init(self):
        import ctypes
        import toyota_probe as probe

        cfg = {
            "proto_id": ISO9141, "init_mode": "FIVE_BAUD", "baud": 10400,
            "init_addr": 0x33, "efi_addr": 0x6A,
            "emps_proto_id": ISO14230, "emps_init_mode": "FAST_INIT",
            "emps_baud": 9600, "emps_addr": 0x32,
        }

        # 1st FAST_INIT times out (ret=9), 2nd succeeds after CLEAR_RX_BUFFER
        spy = self._make_config_spy(fail_fast_init_attempts=1)
        ch, addr, proto = probe.open_enhanced_channel(spy, ctypes.c_ulong(7), cfg, target="emps")
        self.assertIsNotNone(ch)
        self.assertEqual((ch.value, addr, proto), (42, 0x32, ISO14230))
        self.assertEqual(spy.configs, [self.EXPECTED_9600])
        self.assertEqual(spy.fast_init_calls, [[0x81, 0x32, 0xF0, 0x81], [0x81, 0x32, 0xF0, 0x81]])
        self.assertEqual(spy.ioctls, [
            probe.SET_CONFIG,
            probe.CLEAR_RX_BUFFER, probe.FAST_INIT,
            probe.CLEAR_RX_BUFFER, probe.FAST_INIT,
            probe.CLEAR_RX_BUFFER,
        ])
        self.assertEqual(spy.disconnected, [])

        # Both attempts time out -> channel disconnected cleanly and None returned
        spy_fail = self._make_config_spy(fail_fast_init_attempts=2)
        ch_fail, _, _ = probe.open_enhanced_channel(spy_fail, ctypes.c_ulong(7), cfg, target="emps")
        self.assertIsNone(ch_fail)
        self.assertEqual(len(spy_fail.fast_init_calls), 2)
        self.assertEqual(spy_fail.disconnected, [42])


class FastInitEcu(FakeJ2534):
    """KWP2000 ECU at 9600 baud reached by FAST_INIT (as EMPS 0x32 in the capture)."""

    def __init__(self, addr=0x32, fast_init_ok=True, accepts=("short",), dtc_reply=(0x53, 0x55, 0x71)):
        super().__init__()
        self.addr = addr
        self.fast_init_ok = fast_init_ok
        self.accepts = accepts
        self.dtc_reply = list(dtc_reply)
        self.ioctls = []
        self.fast_init_frames = []

    def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
        ch_ref._obj.value = 32
        return 0

    def PassThruIoctl(self, ch_id, ioctl_id, p_in=None, p_out=None):
        import toyota_dtc
        self.ioctls.append(ioctl_id)
        if ioctl_id == toyota_dtc.FAST_INIT and p_in is not None:
            msg = p_in._obj
            self.fast_init_frames.append(list(msg.Data[:msg.DataSize]))
            return 0 if self.fast_init_ok else 9
        return 0

    def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
        rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
        f = self.sent[-1]
        a = self.addr
        self.rx_queue = [(f, 0x01)]
        if f == [0x81, a, 0xF0, 0x14]:
            self.rx_queue.append([0x81, 0xF0, a, 0x54] if "short" in self.accepts else [0x83, 0xF0, a, 0x7F, 0x14, 0x12])
        elif f == [0x83, a, 0xF0, 0x14, 0xFF, 0x00] and "ff00" in self.accepts:
            self.rx_queue.append([0x83, 0xF0, a, 0x54, 0xFF, 0x00])
        elif f == [0x81, a, 0xF0, 0x13]:
            self.rx_queue.append([0x80 | len(self.dtc_reply), 0xF0, a] + self.dtc_reply)
        return rc


class FastInitDtcClearTests(unittest.TestCase):
    def setUp(self):
        import ctypes
        import toyota_dtc
        self.dtc = toyota_dtc
        self.dev = ctypes.c_ulong(7)

    def test_clear_uses_fast_init_and_stops_communication(self):
        ecu = FastInitEcu(accepts=("short",))
        self.assertTrue(self.dtc.clear_fastinit_ecu(ecu, self.dev, "EMPS", 0x32, baud=9600))
        self.assertEqual(ecu.fast_init_frames, [[0x81, 0x32, 0xF0, 0x81]])
        self.assertIn(0x08, ecu.ioctls)
        self.assertEqual(ecu.sent, [[0x81, 0x32, 0xF0, 0x14], [0x81, 0x32, 0xF0, 0x82]])
        self.assertEqual(ecu.disconnected, [32])

    def test_clear_falls_back_to_all_groups_request(self):
        ecu = FastInitEcu(accepts=("ff00",))
        self.assertTrue(self.dtc.clear_fastinit_ecu(ecu, self.dev, "EMPS", 0x32))
        self.assertEqual(ecu.sent, [
            [0x81, 0x32, 0xF0, 0x14],
            [0x83, 0x32, 0xF0, 0x14, 0xFF, 0x00],
            [0x81, 0x32, 0xF0, 0x82],
        ])

    def test_clear_reports_false_and_still_closes_when_nothing_is_acknowledged(self):
        ecu = FastInitEcu(accepts=())
        self.assertFalse(self.dtc.clear_fastinit_ecu(ecu, self.dev, "ABS", 0x32))
        self.assertEqual(ecu.sent[-1], [0x81, 0x32, 0xF0, 0x82])
        self.assertEqual(ecu.disconnected, [32])

    def test_no_request_is_sent_when_fast_init_fails(self):
        ecu = FastInitEcu(fast_init_ok=False)
        self.assertFalse(self.dtc.clear_fastinit_ecu(ecu, self.dev, "SRS", 0x32))
        self.assertEqual(ecu.sent, [])
        self.assertEqual(ecu.disconnected, [32])

    def test_scan_is_unchanged_by_the_shared_channel_helper(self):
        ecu = FastInitEcu()
        self.assertEqual(self.dtc.scan_fastinit_ecu(ecu, self.dev, "EMPS", 0x32), ["C1571"])
        self.assertEqual(ecu.fast_init_frames, [[0x81, 0x32, 0xF0, 0x81]])
        self.assertEqual(ecu.sent, [[0x81, 0x32, 0xF0, 0x13], [0x81, 0x32, 0xF0, 0x82]])
        self.assertEqual(ecu.disconnected, [32])

    def test_fast_init_channel_sends_techstream_12_param_timing_at_9600(self):
        import ctypes
        seen = []

        class Recorder(FastInitEcu):
            def PassThruIoctl(inner, ch_id, ioctl_id, p_in=None, p_out=None):
                if ioctl_id == self.dtc.SET_CONFIG:
                    lst = ctypes.cast(p_in, ctypes.POINTER(self.dtc.SCONFIG_LIST)).contents
                    seen.append([(lst.ConfigPtr[i].Parameter, lst.ConfigPtr[i].Value)
                                 for i in range(lst.NumOfParams)])
                return FastInitEcu.PassThruIoctl(inner, ch_id, ioctl_id, p_in, p_out)

        self.dtc.scan_fastinit_ecu(Recorder(), self.dev, "EMPS", 0x32)
        # techstream_e12.txt, SET_CONFIG before FAST_INIT 81 32 F0 81 (ret=0)
        self.assertEqual(seen, [[
            (0x01, 9600), (0x07, 40), (0x0A, 110), (0x0C, 8), (0x13, 300), (0x14, 35),
            (0x15, 50), (0x0E, 110), (0x0F, 20), (0x10, 20), (0x11, 50), (0x12, 330),
        ]])

    def test_10400_timing_matches_the_capture(self):
        self.assertEqual(self.dtc.kline_config_params(10400), [
            (0x01, 10400), (0x07, 40), (0x0A, 100), (0x0C, 10), (0x13, 300), (0x14, 25),
            (0x15, 50), (0x0E, 105), (0x0F, 20), (0x10, 20), (0x11, 50), (0x12, 330),
        ])

    def test_timed_out_fast_init_is_retried_once_with_rx_cleared(self):
        ecu = FastInitEcu(fast_init_ok=False)
        self.assertIsNone(self.dtc.scan_fastinit_ecu(ecu, self.dev, "ABS", 0x29))
        self.assertEqual(ecu.fast_init_frames, [[0x81, 0x29, 0xF0, 0x81]] * 2)
        fi = [i for i, x in enumerate(ecu.ioctls) if x == self.dtc.FAST_INIT]
        for i in fi:
            self.assertEqual(ecu.ioctls[i - 1], 0x08)
        self.assertEqual(ecu.disconnected, [32])

    def test_second_fast_init_attempt_can_succeed(self):
        class WakesLate(FastInitEcu):
            def PassThruIoctl(inner, ch_id, ioctl_id, p_in=None, p_out=None):
                rc = FastInitEcu.PassThruIoctl(inner, ch_id, ioctl_id, p_in, p_out)
                if ioctl_id == self.dtc.FAST_INIT:
                    return 9 if len(inner.fast_init_frames) == 1 else 0
                return rc

        ecu = WakesLate()
        self.assertEqual(self.dtc.scan_fastinit_ecu(ecu, self.dev, "EMPS", 0x32), ["C1571"])
        self.assertEqual(len(ecu.fast_init_frames), 2)

    def test_probe_set_baud_uses_the_same_timing(self):
        import ctypes
        import toyota_probe
        seen = []

        class R:
            def PassThruIoctl(self_, ch, ioctl_id, p_in, p_out):
                lst = ctypes.cast(p_in, ctypes.POINTER(toyota_probe.SCONFIG_LIST)).contents
                seen.append([(lst.ConfigPtr[i].Parameter, lst.ConfigPtr[i].Value) for i in range(lst.NumOfParams)])
                return 0

        toyota_probe._set_baud(R(), 1, 9600)
        self.assertEqual(seen, [self.dtc.kline_config_params(9600)])

    def test_cli_clear_reaches_the_fast_init_ecus(self):
        calls = []
        with mock.patch.object(self.dtc, "send_raw_command", return_value=None), \
                mock.patch.object(self.dtc, "clear_fastinit_ecu", side_effect=lambda *a, **k: calls.append(a[3]) or True), \
                mock.patch("builtins.print"):
            self.dtc.run_dtc_clear(FakeJ2534(), 1, dev_id=self.dev)
        self.assertEqual(calls, [0x32, 0x29, 0x58])

    def test_cli_main_passes_the_device_to_scan_and_clear(self):
        import inspect
        src = inspect.getsource(self.dtc.main)
        self.assertIn("run_dtc_clear(j2534, ch_id, dev_id=dev_id)", src)
        self.assertIn("run_dtc_scan(j2534, ch_id, dev_id=dev_id)", src)


if __name__ == "__main__":
    unittest.main()
