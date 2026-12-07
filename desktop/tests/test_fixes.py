"""Regression tests for CAN ISO-TP, Mode 22 DID matching, customizations, analyzer, and studio CAN DTCs."""

import os
import tempfile
import threading
import unittest
from unittest import mock

from fake_j2534 import FakeJ2534

import toyota_analyzer
import toyota_can
import toyota_customize
import toyota_enhanced
import toyota_probe
import toyota_studio
import toyota_updater
from toyota_adapter import BaseAdapter, CAN_PROTOCOL, PandaAdapter


class FakeCanAdapter(BaseAdapter):
    def __init__(self, rx_frames=None):
        super().__init__("fake_can")
        self.active_protocol = CAN_PROTOCOL
        self.connected = True
        self.sent = []
        self.rx_frames = list(rx_frames or [])

    def connect(self, protocol_str="AUTO"):
        return True, "ok"

    def disconnect(self):
        self.connected = False

    def send(self, data, target_addr=0x7E0):
        self.sent.append((target_addr, bytes(data)))
        return True

    def recv_with_id(self, timeout_ms=200, rx_id=None):
        for i, (aid, payload) in enumerate(self.rx_frames):
            if rx_id is None or aid == rx_id:
                return self.rx_frames.pop(i)
        return None


class SoftwareIsoTpTests(unittest.TestCase):
    def test_panda_preserves_batched_frames_for_segmented_and_other_ecu_replies(self):
        ad = PandaAdapter()
        ad.connected = True
        ad.panda = mock.Mock()
        payload = bytes(range(20))
        ad.panda.can_recv.side_effect = [
            [(0x7E8, b"\x10\x14" + payload[:6], 0)],
            [(0x7B8, 0, b"other", 0), (0x7E8, b"\x21" + payload[6:13], 0),
             (0x7E8, b"\x22" + payload[13:], 0)],
        ]
        self.assertEqual(toyota_can.ToyotaCANClient(ad).recv_raw_isotp(0x7E8), payload)
        self.assertEqual(ad.recv_with_id(), (0x7B8, b"other"))
        self.assertEqual(ad.panda.can_recv.call_count, 2)

    def test_stray_consecutive_frame_before_first_frame_is_ignored(self):
        ad = FakeCanAdapter([
            (0x7E8, bytes([0x21, 0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF, 0x00])),
            (0x7E8, bytes([0x03, 0x62, 0xF1, 0x90, 0xAA, 0xAA, 0xAA, 0xAA])),
        ])
        client = toyota_can.ToyotaCANClient(ad)
        self.assertEqual(client.recv_raw_isotp(0x7E8, timeout_ms=200), bytes([0x62, 0xF1, 0x90]))

    def test_send_aborts_on_flow_control_overflow(self):
        ad = FakeCanAdapter([
            (0x7E8, bytes([0x32, 0x00, 0x00, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA])),
        ])
        client = toyota_can.ToyotaCANClient(ad)
        self.assertFalse(client.send_raw_isotp(0x7E0, bytes(range(12))))
        self.assertEqual(len(ad.sent), 1)  # Only FF sent, aborted on FC overflow

    def test_send_waits_for_cts_after_fc_wait(self):
        ad = FakeCanAdapter([
            (0x7E8, bytes([0x31, 0x00, 0x00, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA])),
            (0x7E8, bytes([0x30, 0x00, 0x00, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA])),
        ])
        client = toyota_can.ToyotaCANClient(ad)
        self.assertTrue(client.send_raw_isotp(0x7E0, bytes(range(10))))
        self.assertEqual(len(ad.sent), 2)  # FF + 1 CF


class CustomizeWriteTests(unittest.TestCase):
    class FakeCan:
        def __init__(self, payloads):
            self.payloads = list(payloads)

        def read_did(self, tx_id, did):
            return self.payloads.pop(0)

        def write_did(self, tx_id, did, payload):
            return True

    def test_write_fails_when_readback_mismatches(self):
        mgr = toyota_customize.CustomizeManager.__new__(toyota_customize.CustomizeManager)
        item = {
            "write_did": 0x1001,
            "current_bit_start": 7,
            "current_bit_end": 7,
            "write_bit_start": 7,
            "write_bit_end": 7,
            "merge_mode": 0,
        }
        client = self.FakeCan([b"\x00", b"\x00"])  # ECU reverted bit back to 0
        ok, _msg = mgr.write_item_value(client, 0x750, item, 1)
        self.assertFalse(ok)

    def test_write_verification_requires_a_matching_current_value(self):
        mgr = toyota_customize.CustomizeManager.__new__(toyota_customize.CustomizeManager)
        item = dict(write_did=4097, current_bit_start=7, current_bit_end=7,
                    write_bit_start=6, write_bit_end=6)
        for readback, expected in ((None, None), (b"", None), (b"\x03", True), (b"\x02", False)):
            with self.subTest(readback=readback):
                client = self.FakeCan([b"\x02", readback])
                ok, _ = mgr.write_item_value(client, 0x750, item, 1)
                self.assertIs(ok, expected)

    def test_write_handles_malformed_verify_payload_without_raising(self):
        mgr = toyota_customize.CustomizeManager.__new__(toyota_customize.CustomizeManager)
        item = {
            "write_did": 0x1001,
            "current_bit_start": 15,
            "current_bit_end": 15,
            "write_bit_start": 7,
            "write_bit_end": 7,
            "merge_mode": 0,
        }
        client = self.FakeCan([b"\x00\x00", b"\x01"])  # 1-byte verify payload too short for bit 15
        ok, _msg = mgr.write_item_value(client, 0x750, item, 1)
        self.assertFalse(ok)


class Mode22AndProbeTests(unittest.TestCase):
    def test_query_mode22_rejects_mismatched_did_lo(self):
        # Response is for DID 0xF101 while requesting 0xF190
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x62, 0xF1, 0x01, 0xAA]])
        with mock.patch.object(toyota_enhanced, "get_active_enhanced_config", return_value={"efi_addr": 0x10, "proto_id": 3}):
            self.assertIsNone(toyota_enhanced.query_mode22(j, 1, 0xF1, 0x90))

    def test_query_mode22_returns_payload_on_exact_did_match(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x62, 0xF1, 0x90, 0x4A, 0x54]])
        with mock.patch.object(toyota_enhanced, "get_active_enhanced_config", return_value={"efi_addr": 0x10, "proto_id": 3}):
            self.assertEqual(toyota_enhanced.query_mode22(j, 1, 0xF1, 0x90), [0x4A, 0x54])

    def test_probe_rejects_negative_response_containing_0x62_byte(self):
        # 7F 22 62 must NOT count as Mode 22 supported
        self.assertIsNone(toyota_probe.match_kline_response([0x48, 0x6B, 0x40, 0x7F, 0x22, 0x62], 0x62, [0x0C, 0x01]))


class AnalyzerTests(unittest.TestCase):
    def test_engine_off_resting_voltage_is_not_flagged_as_sag(self):
        records = [
            {"timestamp": "2026-11-28 10:00:00.000", "ecu_volt": 12.4, "rpm": 0, "gps_volt": None, "v_harness_drop": None},
            {"timestamp": "2026-11-28 10:00:01.000", "ecu_volt": 14.1, "rpm": 800, "gps_volt": None, "v_harness_drop": None},
        ]
        elec = toyota_analyzer.analyze_electrical(records)
        self.assertEqual(elec["sag_count"], 0)

    def test_running_voltage_drop_is_flagged_as_sag(self):
        records = [
            {"timestamp": "2026-11-28 10:00:00.000", "ecu_volt": 11.8, "rpm": 650, "gps_volt": None, "v_harness_drop": None},
        ]
        elec = toyota_analyzer.analyze_electrical(records)
        self.assertEqual(elec["sag_count"], 1)

    def test_parse_timestamp_dotted_european_format(self):
        dt = toyota_analyzer.parse_timestamp("28.11.2026 14:05:09")
        self.assertIsNotNone(dt)
        self.assertEqual((dt.year, dt.month, dt.day), (2026, 11, 28))

    def test_html_report_escapes_vehicle_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "logs")
            os.makedirs(log_dir)
            csv_path = os.path.join(log_dir, "test_run.csv")
            records = [{
                "idx": 0, "timestamp": "2026-11-28 10:00:00.000", "epoch": 1.0,
                "ecu_volt": 14.1, "rpm": 800, "speed_kmh": 0, "load_pct": 20.0,
                "tps_pct": 12.0, "coolant_c": 88, "stft_pct": 1.0, "ltft_pct": 0.5,
                "total_trim": 1.5, "maf_gs": 2.2, "ign_adv": 10.0, "fuel_sys": 2,
            }]
            elec = toyota_analyzer.analyze_electrical(records)
            fuel = toyota_analyzer.analyze_fuel_and_timing(records)
            with mock.patch.object(toyota_analyzer, "_resolve_analyzer_data_dir", return_value=tmp):
                out_html = toyota_analyzer.generate_html_report(
                    csv_path, records, elec, fuel, vehicle_name='<script>alert(1)</script>', lang="en"
                )
            with open(out_html, encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("<script>alert(1)</script>", content)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", content)


class StudioCanDtcAndUpdaterTests(unittest.TestCase):
    def test_scan_can_dtcs_parses_obd_and_uds(self):
        ad = FakeCanAdapter([
            (0x7E8, bytes([0x04, 0x43, 0x01, 0x01, 0x71, 0xAA, 0xAA, 0xAA])),  # Engine P0171
            (0x7E8, bytes([0x02, 0x47, 0x00, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA])),
            (0x7E8, bytes([0x03, 0x59, 0x02, 0xFF, 0xAA, 0xAA, 0xAA, 0xAA])),
            (0x7B9, bytes([0x07, 0x59, 0x02, 0xFF, 0x55, 0x71, 0x00, 0x2F])),  # EMPS C1571
        ])
        client = toyota_can.ToyotaCANClient(ad)
        app_stub = toyota_studio.ToyotaStudioApp.__new__(toyota_studio.ToyotaStudioApp)
        res = app_stub._scan_can_dtcs(client)
        self.assertEqual(res["EFI"], ["P0171"])
        self.assertEqual(res["EMPS"], ["C1571"])
        self.assertIsNone(res["ABS"])

    def test_can_obd_count_controls_confirmed_and_pending_codes(self):
        app = toyota_studio.ToyotaStudioApp.__new__(toyota_studio.ToyotaStudioApp)
        for service in (3, 7):
            for body, expected in (("00", []), ("02 01 71 03 00 04 20", ["P0171", "P0300"]),
                                   ("02 01 71", None), ("", None)):
                with self.subTest(service=service, body=body):
                    client = mock.Mock()
                    client.send_raw_isotp.side_effect = lambda addr, data: data == bytes([service])
                    client.recv_raw_isotp.return_value = bytes([service + 0x40]) + bytes.fromhex(body)
                    self.assertEqual(app._scan_can_dtcs(client)["EFI"], expected)

    def test_clear_tracks_matching_ack_rejection_pending_and_silence(self):
        app = toyota_studio.ToyotaStudioApp.__new__(toyota_studio.ToyotaStudioApp)
        client = mock.Mock()
        client.recv_raw_isotp.side_effect = [b"\x44", None, b"\x7f\x14\x22", b"\x7f\x14\x78",
                                             b"\x54", b"\x44", None]
        results = {"IMMOBILISER": "skipped"}
        app._clear_can_dtcs(client, results)
        self.assertEqual(results, {"ENGINE": "ack", "EMPS": "rejected", "ABS": "ack",
                                   "SRS": "unconfirmed", "IMMOBILISER": "skipped"})

    def test_failed_clear_keeps_scan_results_and_warns(self):
        app = mock.Mock()
        with mock.patch.object(toyota_studio.messagebox, "showwarning") as warn:
            toyota_studio.ToyotaStudioApp.finish_dtc_clear(app, {"ENGINE": "unconfirmed"})
        warn.assert_called_once()
        self.assertIn("0/1", warn.call_args.args[1])
        self.assertEqual(app.tree_dtc.mock_calls, [])
        self.assertEqual(app.ecu_cards.mock_calls, [])

    def test_desktop_kline_clear_reports_fastinit_results_after_reconnect_error(self):
        app = mock.Mock()
        app._check_diag_busy.return_value = False
        worker = app.worker
        worker.lock = threading.Lock()
        worker.can_client = None
        worker.running = True
        worker.paused = False
        worker._external_dev_users = 0
        worker._connect_kline_channel.side_effect = OSError("disconnected")

        def fast_clear(drv, dev, ecu, addr, **kwargs):
            if ecu == "ABS":
                kwargs["on_rejection"](0x22)
            return ecu == "EMPS"

        with mock.patch.object(toyota_studio.messagebox, "askyesno", return_value=True), \
                mock.patch.object(toyota_studio.threading, "Thread") as thread, \
                mock.patch.object(toyota_studio, "send_raw_command", return_value=None), \
                mock.patch.object(toyota_studio, "clear_fastinit_ecu", side_effect=fast_clear), \
                mock.patch.object(toyota_studio.time, "sleep"), \
                mock.patch.object(toyota_studio.log, "exception"):
            toyota_studio.ToyotaStudioApp.on_run_dtc_clear(app)
            thread.call_args.kwargs["target"]()
        app.call_in_main.assert_called_once_with(app.finish_dtc_clear, {
            "ENGINE": "unconfirmed", "EMPS": "ack", "ABS": "rejected",
            "SRS": "unconfirmed", "IMMOBILISER": "unconfirmed",
        })
        self.assertFalse(worker.paused)
        self.assertEqual(worker._external_dev_users, 0)

    def test_self_update_batch_has_bounded_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl = os.path.join(tmp, "Toyota.Diagnostic.Studio.exe")
            with open(dl, "wb") as f:
                f.write(b"MZ")
            with mock.patch.object(toyota_updater.sys, "frozen", True, create=True), \
                    mock.patch.object(toyota_updater.tempfile, "gettempdir", return_value=tmp), \
                    mock.patch.object(toyota_updater.subprocess, "Popen") as popen:
                ok, mode = toyota_updater.launch_downloaded_update(dl, os.path.join(tmp, "cur.exe"))
            self.assertTrue(ok)
            self.assertEqual(mode, "portable")
            popen.assert_called_once()
            with open(os.path.join(tmp, "toyota_self_update.bat"), encoding="utf-8") as f:
                bat = f.read()
            self.assertIn("geq 15 goto FAIL", bat)


class StudioLogFixRegressionTests(unittest.TestCase):
    def test_connect_kline_resets_device_on_ret_7_and_20(self):
        import ctypes
        from fake_j2534 import FakeJ2534

        class WedgeFake(FakeJ2534):
            def __init__(self):
                super().__init__()
                self.connect_calls = 0
                self.opens = 0
                self.closes = []

            def PassThruOpen(self, _name, dev_ref):
                self.opens += 1
                dev_ref._obj.value = 100 + self.opens
                return 0

            def PassThruClose(self, dev_id):
                self.closes.append(dev_id.value)
                return 0

            def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
                self.connect_calls += 1
                if self.connect_calls == 1:
                    return 20  # ERR_CHANNEL_IN_USE on initial handle
                if dev_id.value == 101 and self.connect_calls <= 3:
                    return 7   # ERR_FAILED on first reset handle until attempt 2 resets again
                ch_ref._obj.value = 55
                return 0

            def PassThruIoctl(self, ch_id, ioctl_id, *args):
                if ioctl_id == toyota_studio.FIVE_BAUD_INIT:
                    out = ctypes.cast(args[1], ctypes.POINTER(toyota_studio.SBYTE_ARRAY)).contents
                    out.BytePtr[0], out.BytePtr[1] = 0x08, 0x08
                    return 0
                return 0

        fake = WedgeFake()
        worker = toyota_studio.TelemetryWorker(data_queue=mock.Mock())
        worker.dev_id = ctypes.c_ulong(1)
        self.assertGreaterEqual(worker.KLINE_INIT_IDLE_S, 5.5)

        with mock.patch.object(toyota_studio.time, "sleep"):
            ch, err = worker._connect_kline_channel(fake, worker.dev_id, attempts=2)

        self.assertIsNone(err)
        self.assertEqual(ch.value, 55)
        self.assertEqual(fake.closes, [1, 101])
        self.assertEqual(fake.opens, 2)
        self.assertEqual(worker.dev_id.value, 102)

    def test_open_studio_enhanced_session_reuses_live_iso9141_0x33_without_disconnect(self):
        import ctypes
        from fake_j2534 import FakeJ2534

        class CloseTrackingFake(FakeJ2534):
            def __init__(self):
                super().__init__()
                self.closed = []

            def PassThruClose(self, dev_id):
                self.closed.append(dev_id.value)
                return 0

        fake = CloseTrackingFake()
        worker = toyota_studio.TelemetryWorker(data_queue=mock.Mock())
        worker.j2534 = fake
        worker.dev_id = ctypes.c_ulong(1)
        worker.ch_id = ctypes.c_ulong(42)

        cfg = {
            "proto_id": toyota_studio.ISO9141,
            "init_addr": 0x33,
            "efi_addr": 0x10,
            "emps_addr": 0x40,
            "emps_proto_id": toyota_studio.ISO9141,
            "emps_init_mode": "FIVE_BAUD",
            "baud": 10400,
        }
        with mock.patch.object(toyota_studio, "get_active_enhanced_config", return_value=cfg):
            with toyota_studio.open_studio_enhanced_session(worker, target="efi") as (drv, ch, addr, proto):
                self.assertIs(drv, fake)
                self.assertEqual(ch.value, 42)
                self.assertEqual(addr, 0x6A)
                self.assertEqual(proto, toyota_studio.ISO9141)
                self.assertTrue(worker.paused)
                self.assertFalse(worker.lock.locked())
                self.assertEqual(worker._external_dev_users, 1)
                # Calling stop() mid-session must not close handles underneath active test/scan
                worker.stop()
                self.assertEqual(fake.closed, [])
                self.assertIsNotNone(worker.dev_id)

        self.assertEqual(worker._external_dev_users, 0)
        self.assertEqual(fake.disconnected, [42])
        self.assertEqual(fake.closed, [1])
        self.assertIsNone(worker.dev_id)
        self.assertFalse(worker.paused)

    def test_diag_ready_rejects_zero_dev_id_during_reconnecting(self):
        import ctypes
        app_stub = toyota_studio.ToyotaStudioApp.__new__(toyota_studio.ToyotaStudioApp)
        app_stub._diag_busy = False
        worker = toyota_studio.TelemetryWorker(data_queue=mock.Mock())
        worker.dev_id = ctypes.c_ulong(0)
        worker.j2534 = object()
        worker.is_alive = lambda: True
        app_stub.worker = worker
        with mock.patch.object(toyota_studio.messagebox, "showinfo") as info_box:
            self.assertFalse(app_stub._check_diag_ready())
            info_box.assert_called_once()

    def test_decode_obd_bitmap_and_mode01_mode30_scan(self):
        import ctypes
        import toyota_enhanced
        from fake_j2534 import FakeJ2534

        # 0xA0 bitmap with bits for 0xA1 (0x80...) and 0xC0 (...0x01)
        self.assertEqual(toyota_enhanced.decode_obd_bitmap(0xA0, [0x80, 0x00, 0x00, 0x01]), [0xA1, 0xC0])

        class ScanFake(FakeJ2534):
            def __init__(self):
                super().__init__()
                self._rx = []
                self.written_reqs = []

            def PassThruWriteMsgs(self, ch_id, msg_ptr, num_ptr, timeout_ms):
                msg = msg_ptr._obj
                req = list(msg.Data[: msg.DataSize])
                self.written_reqs.append(req)
                # TX echo + ECU reply
                if req == [0x68, 0x6A, 0xF1, 0x01, 0xA0]:
                    self._rx = [(0x00, [0x48, 0x6B, 0x10, 0x41, 0xA0, 0x80, 0x00, 0x00, 0x00])]
                elif req == [0x68, 0x6A, 0xF1, 0x01, 0xA1]:
                    self._rx = [(0x00, [0x48, 0x6B, 0x10, 0x41, 0xA1, 0x12, 0x34])]
                elif req == [0x68, 0x6A, 0xF1, 0x30, 0x00]:
                    self._rx = [
                        (0x02, [0x48]),
                        (0x00, [0x48, 0x6B, 0x10, 0x70]),
                    ]
                else:
                    self._rx = []
                return 0

            def PassThruReadMsgs(self, ch_id, msg_ptr, num_ptr, timeout_ms):
                if not self._rx:
                    num_ptr._obj.value = 0
                    return 0x10
                st, frame = self._rx.pop(0)
                msg = msg_ptr._obj
                msg.RxStatus = st
                msg.DataSize = len(frame)
                for i, b in enumerate(frame):
                    msg.Data[i] = b
                num_ptr._obj.value = 1
                return 0

        fake = ScanFake()
        lines = []
        with mock.patch.object(toyota_enhanced.time, "sleep"):
            res = toyota_enhanced.scan_mode01_extended_and_mode30(
                fake,
                ctypes.c_ulong(1),
                ecu_addr=0x6A,
                protocol_id=toyota_enhanced.ISO9141,
                pid_start=0xA0,
                pid_end=0xA2,
                progress_cb=lines.append,
            )
        self.assertEqual(res["bitmaps"][0xA0], [0xA1])
        self.assertEqual(res["mode01"][0xA1], [0x12, 0x34])
        # Unadvertised PID 0xA2 was skipped because bitmap 0xA0 only advertised 0xA1
        self.assertNotIn([0x68, 0x6A, 0xF1, 0x01, 0xA2], fake.written_reqs)
        self.assertTrue(any("[FOUND] Mode 01 PID 0xA1" in ln for ln in lines))
        self.assertTrue(res["mode30"]["supported"])
        self.assertEqual(res["mode30"]["raw"], [0x48, 0x6B, 0x10, 0x70])

    def test_probe_respects_stop_fn_early_cancellation(self):
        import ctypes
        import toyota_probe
        from fake_j2534 import FakeJ2534

        fake = FakeJ2534()
        calls = {"n": 0}

        def _stop():
            calls["n"] += 1
            return calls["n"] >= 2

        with mock.patch.object(toyota_probe.time, "sleep"):
            res = toyota_probe.probe_vehicle_capabilities(fake, ctypes.c_ulong(1), wait_silence_sec=5.5, stop_fn=_stop)
        self.assertIsNone(res["enhanced_protocol"])

    def test_actuator_cmd_accepts_bare_0x70_ack_without_repeating_test_id(self):
        import toyota_active_tests
        from fake_j2534 import FakeJ2534

        j_bare = FakeJ2534([[0x48, 0x6B, 0x10, 0x70]])
        with mock.patch.object(toyota_active_tests, "log_test_result"):
            self.assertTrue(toyota_active_tests.send_actuator_cmd(j_bare, 1, 0x6A, 0x08, 0x01))

    def test_dtc_scan_captures_mode07_pending_and_returns_none_on_no_reply(self):
        import ctypes
        import toyota_dtc
        from fake_j2534 import FakeJ2534

        class DtcFake(FakeJ2534):
            def __init__(self):
                super().__init__()
                self._rx = []

            def PassThruWriteMsgs(self, ch_id, msg_ptr, num_ptr, timeout_ms):
                msg = msg_ptr._obj
                req = list(msg.Data[: msg.DataSize])
                if req == [0x68, 0x6A, 0xF1, 0x07]:
                    self._rx = [(0x00, [0x48, 0x6B, 0x10, 0x47, 0x01, 0x71, 0x00, 0x00])]
                else:
                    self._rx = []
                return 0

            def PassThruReadMsgs(self, ch_id, msg_ptr, num_ptr, timeout_ms):
                if not self._rx:
                    num_ptr._obj.value = 0
                    return 0x10
                st, frame = self._rx.pop(0)
                msg = msg_ptr._obj
                msg.RxStatus = st
                msg.DataSize = len(frame)
                for i, b in enumerate(frame):
                    msg.Data[i] = b
                num_ptr._obj.value = 1
                return 0

        fake = DtcFake()
        self.assertEqual(toyota_dtc.ECU_TARGETS[0][1][0], 0x6A)
        self.assertEqual(toyota_dtc.scan_single_ecu(fake, ctypes.c_ulong(1), "EFI", [0x6A, 0xEA]), ["P0171"])
        self.assertIsNone(toyota_dtc.scan_single_ecu(fake, ctypes.c_ulong(1), "EMPS", [0x40, 0x29]))

    def test_smart_voltage_reader_skips_kline_mode21_on_can_and_zero_handle(self):
        import ctypes
        import toyota_logger
        from fake_j2534 import FakeJ2534

        fake = FakeJ2534()
        self.assertEqual(toyota_logger.read_vbatt(fake, ctypes.c_ulong(0), ctypes.c_ulong(0)), "")

        with mock.patch.object(toyota_logger, "query_mode21_volt") as m21:
            vr = toyota_logger.SmartVoltageReader(
                fake, ctypes.c_ulong(1), ctypes.c_ulong(2),
                read_m01_fn=lambda pid: [0x37, 0x14] if pid == 0x42 else None,
                is_can=True,
            )
            self.assertEqual(vr.read(rpm=800), 14.1)
            m21.assert_not_called()

    def test_vehicle_registry_preserves_capabilities_and_infers_swapped_cc(self):
        import toyota_vehicles

        with tempfile.TemporaryDirectory() as tmp:
            reg = toyota_vehicles.VehicleRegistry(os.path.join(tmp, "veh.json"))
            vid = reg.add_or_update({"id": "v1", "name": "bluewolf", "engine": "4ZZ-FE / 1ZZ 1.8L"})
            reg.set_active(vid)
            reg.save_capabilities({"enhanced_protocol": "ISO9141", "mode30_supported": True})
            reg.add_or_update({"id": "v1", "name": "bluewolf v2", "engine": "4ZZ-FE / 1ZZ 1.8L"})
            self.assertTrue(reg.get_capabilities()["mode30_supported"])

        self.assertEqual(toyota_vehicles.infer_engine_cc_from_text("4ZZ-FE / 1ZZ 1.8L"), 1794)
        self.assertEqual(toyota_vehicles.infer_engine_cc_from_text("4ZZ-FE 1.8L swap"), 1800)

    def test_kwp13_decodes_emps_c1571_without_count_byte(self):
        import toyota_dtc
        # Real log EMPS 0x32: 83 F0 32 53 55 71 -> payload [0x55, 0x71] = C1571
        self.assertEqual(toyota_dtc.parse_kwp13_dtcs([0x55, 0x71]), ["C1571"])
        # Classic count byte KWP 0x13: [0x01, 0x55, 0x71] = C1571
        self.assertEqual(toyota_dtc.parse_kwp13_dtcs([0x01, 0x55, 0x71]), ["C1571"])

    def test_mode30_bitmap_decoding_matches_e12(self):
        import ctypes
        import toyota_active_tests
        import toyota_enhanced
        from fake_j2534 import FakeJ2534

        bitmap = [0xDC, 0x82, 0x00, 0x00]
        self.assertEqual(
            toyota_enhanced.decode_mode30_bitmap(bitmap),
            [0x01, 0x02, 0x04, 0x05, 0x06, 0x09, 0x0F],
        )

        fake = FakeJ2534([
            [0x48, 0x6B, 0x10, 0x70, 0x00, 0xDC, 0x82, 0x00, 0x00],
            [0x48, 0x6B, 0x10, 0x70],
        ])
        ids = toyota_active_tests.query_supported_active_tests(fake, ctypes.c_ulong(1))
        self.assertEqual(ids, [0x01, 0x02, 0x04, 0x05, 0x06, 0x09, 0x0F])
        self.assertEqual(fake.sent[0], [0x68, 0x6A, 0xF0, 0x30, 0x00])
        self.assertTrue(toyota_active_tests.stop_all_active_tests(fake, ctypes.c_ulong(1)))
        self.assertEqual(fake.sent[1], [0x68, 0x6A, 0xF0, 0x30])

    def test_scan_fastinit_ecu_reads_emps_0x32_and_srs_0x58(self):
        import ctypes
        import toyota_dtc
        from fake_j2534 import FakeJ2534

        class FastInitFake(FakeJ2534):
            def __init__(self):
                super().__init__()
                self.baud = None
                self.filters = 0
                self._rx = []

            def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
                self.baud = baud
                ch_ref._obj.value = 77
                return 0

            def PassThruStartMsgFilter(self, ch_id, ftype, mask, pat, fc, fid_ref):
                self.filters += 1
                fid_ref._obj.value = self.filters
                return 0

            def PassThruIoctl(self, ch_id, ioctl_id, *args):
                if ioctl_id == toyota_dtc.SET_CONFIG:
                    lst = ctypes.cast(args[0], ctypes.POINTER(toyota_dtc.SCONFIG_LIST)).contents
                    cfg = lst.ConfigPtr[0]
                    if cfg.Parameter == toyota_dtc.DATA_RATE:
                        self.baud = cfg.Value
                    return 0
                if ioctl_id == toyota_dtc.FAST_INIT:
                    msg = ctypes.cast(args[0], ctypes.POINTER(toyota_dtc.PASSTHRU_MSG)).contents
                    self.fast_init_req = list(msg.Data[: msg.DataSize])
                    return 0 if self.baud == 9600 else 9
                return 0

            def PassThruWriteMsgs(self, ch_id, msg_ptr, num_ptr, timeout_ms):
                msg = msg_ptr._obj
                req = list(msg.Data[: msg.DataSize])
                if req == [0x81, 0x32, 0xF0, 0x13]:
                    self._rx = [
                        (0x02, [0x83]),
                        (0x00, [0x83, 0xF0, 0x32, 0x53, 0x55, 0x71]),
                    ]
                elif req == [0x82, 0x58, 0xF0, 0x21, 0xE1]:
                    self._rx = [(0x00, [0x84, 0xF0, 0x58, 0x61, 0xE1, 0x00, 0x00])]
                else:
                    self._rx = []
                return 0

            def PassThruReadMsgs(self, ch_id, msg_ptr, num_ptr, timeout_ms):
                if not self._rx:
                    num_ptr._obj.value = 0
                    return 0x10
                st, frame = self._rx.pop(0)
                msg = msg_ptr._obj
                msg.RxStatus = st
                msg.DataSize = len(frame)
                for i, b in enumerate(frame):
                    msg.Data[i] = b
                num_ptr._obj.value = 1
                return 0

        fake = FastInitFake()
        emps = toyota_dtc.scan_fastinit_ecu(fake, ctypes.c_ulong(1), "EMPS", 0x32, baud=9600)
        self.assertEqual(emps, ["C1571"])
        self.assertEqual(fake.filters, 3)

        srs = toyota_dtc.scan_fastinit_ecu(fake, ctypes.c_ulong(1), "SRS", 0x58, baud=9600)
        self.assertEqual(srs, [])

    def test_e12_mode30_frame_builder_and_execution_with_always_stop(self):
        import ctypes
        import toyota_active_tests as tat

        sent_frames = []

        def fake_send_mode30_raw(j2534, channel_id, cmd, expected_sub=None, **kwargs):
            sent_frames.append((list(cmd), expected_sub))
            if cmd == [0x68, 0x6A, 0xF0, 0x30, 0x00]:
                # 48 6B 10 70 00 DC 82 00 00 -> send_mode30_raw(..., [0x00]) strips 70 00
                return [0xDC, 0x82, 0x00, 0x00]
            if cmd == [0x68, 0x6A, 0xF0, 0x30]:
                return []
            if len(cmd) >= 5 and cmd[3] == 0x30:
                return [cmd[4]]
            return None

        with mock.patch.object(tat, "send_mode30_raw", side_effect=fake_send_mode30_raw):
            ch = ctypes.c_ulong(1)

            supported = tat.query_supported_active_tests(None, ch)
            self.assertEqual(supported, [0x01, 0x02, 0x04, 0x05, 0x06, 0x09, 0x0F])

            sent_frames.clear()
            ok = tat.run_e12_mode30_test(None, ch, test_id=0x05, mode="mask_val", mask=0x02, state=True)
            self.assertTrue(ok)
            self.assertEqual(
                sent_frames,
                [
                    ([0x68, 0x6A, 0xF0, 0x30, 0x05, 0x02, 0x02], [0x05]),
                    ([0x68, 0x6A, 0xF0, 0x30], None),
                ],
            )

            sent_frames.clear()
            ok_byte = tat.run_e12_mode30_test(None, ch, test_id=0x02, mode="byte", value=0x66)
            self.assertTrue(ok_byte)
            self.assertEqual(
                sent_frames,
                [
                    ([0x68, 0x6A, 0xF0, 0x30, 0x02, 0x66], [0x02]),
                    ([0x68, 0x6A, 0xF0, 0x30], None),
                ],
            )

    def test_throttled_log_filter_suppresses_bursts_and_reports_count(self):
        import toyota_app_log as tal

        flt = tal.ThrottledLogFilter(min_interval_sec=10.0)
        emit1, sup1 = flt.should_emit("ioctl_08_ok")
        emit2, sup2 = flt.should_emit("ioctl_08_ok")
        emit3, sup3 = flt.should_emit("ioctl_08_ok")

        self.assertTrue(emit1)
        self.assertEqual(sup1, 0)
        self.assertFalse(emit2)
        self.assertFalse(emit3)

        flt._last_seen["ioctl_08_ok"] -= 11.0
        emit4, sup4 = flt.should_emit("ioctl_08_ok")
        self.assertTrue(emit4)
        self.assertEqual(sup4, 2)

    def test_updater_handles_offline_gracefully(self):
        import toyota_updater as tu

        with mock.patch("urllib.request.urlopen", side_effect=OSError("Network unreachable")):
            res = tu.fetch_latest_release_info(
                "https://api.github.com/repos/example/repo/releases/latest",
                "1.0.0",
                timeout_sec=1.0,
            )
        self.assertFalse(res["update_available"])
        self.assertIsNotNone(res["offline_or_error"])

    def test_connect_iso14230_channel_applies_9600_config(self):
        import ctypes
        import toyota_adapter as ta
        from fake_j2534 import FakeJ2534

        class Iso14230Fake(FakeJ2534):
            def __init__(self):
                super().__init__()
                self.connected_args = None
                self.cfg_params = {}

            def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
                self.connected_args = (dev_id.value, proto, flags, baud)
                ch_ref._obj.value = 32
                return 0

            def PassThruIoctl(self, ch_id, ioctl_id, *args):
                if ioctl_id == ta.IOCTL_SET_CONFIG:
                    lst = ctypes.cast(args[0], ctypes.POINTER(ta.SCONFIG_LIST)).contents
                    for i in range(lst.NumOfParams):
                        p = lst.ConfigPtr[i]
                        self.cfg_params[p.Parameter] = p.Value
                return 0

        fake = Iso14230Fake()
        ch, rc = ta.connect_iso14230_channel(fake, ctypes.c_ulong(9), baud=9600, flags=0x1000)
        self.assertEqual(rc, 0)
        self.assertEqual(ch.value, 32)
        self.assertEqual(fake.connected_args, (9, 4, 0x1000, 9600))
        self.assertEqual(fake.cfg_params.get(ta.CFG_DATA_RATE), 9600)
        self.assertEqual(fake.cfg_params.get(ta.CFG_P3_MIN), 110)

    def test_app_prefs_persist_always_log_and_always_debug(self):
        import toyota_i18n

        with tempfile.TemporaryDirectory() as tmp:
            prof = os.path.join(tmp, "vehicle_profile.json")
            with mock.patch.object(toyota_i18n, "_candidate_profile_paths", return_value=[prof]):
                self.assertFalse(toyota_i18n.get_app_pref("always_log_when_connected", False))
                self.assertFalse(toyota_i18n.get_app_pref("always_debug", False))

                toyota_i18n.set_app_pref("always_log_when_connected", True)
                toyota_i18n.set_app_pref("always_debug", True)

                self.assertTrue(toyota_i18n.get_app_pref("always_log_when_connected", False))
                self.assertTrue(toyota_i18n.get_app_pref("always_debug", False))

                toyota_i18n.set_app_pref("always_debug", False)
                self.assertTrue(toyota_i18n.get_app_pref("always_log_when_connected", False))
                self.assertFalse(toyota_i18n.get_app_pref("always_debug", True))

    def test_i18n_contains_new_ui_keys(self):
        import toyota_i18n

        for lang in ("en", "el"):
            d = toyota_i18n.TRANSLATIONS[lang]
            self.assertEqual(d["gps_lbl_token"], "API Key:")
            self.assertEqual(d["gps_dlg_token_lbl"], "API Key:")
            self.assertEqual(d["cable_conn_ok"], "🟢 Connected")
            self.assertEqual(d["cable_conn_no"], "🔴 Not connected")
            self.assertEqual(d["chk_always_log"], "Always log when connected")
            self.assertEqual(d["scan_chk_always_debug"], "Always debug")

    def test_vehicle_manager_rename_updates_registry_in_place(self):
        import toyota_gui_extensions as tge
        import toyota_vehicles as tv

        with tempfile.TemporaryDirectory() as tmp:
            reg_path = os.path.join(tmp, "vehicles.json")
            reg = tv.VehicleRegistry(filepath=reg_path)
            vid = reg.add_or_update({
                "id": "veh_1",
                "name": "bluewolf",
                "model": "COROLLA",
                "protocol": "K-LINE",
                "adapter_preference": "xhorse",
            })
            reg.set_active(vid)
            orig = dict(reg.get_active())

            dlg = tge.VehicleManagerDialog.__new__(tge.VehicleManagerDialog)
            dlg.registry = reg
            dlg.current_vid = vid
            dlg._loaded_name = orig["name"]
            dlg.on_vehicle_changed = mock.Mock()
            dlg._refresh_listbox_only = mock.Mock()
            dlg.load_vehicle_into_form = mock.Mock()
            dlg.refresh_list = mock.Mock()

            fake_entry = mock.Mock()
            fake_entry.get.return_value = "My Renamed Corolla"
            dlg.ent_name = fake_entry

            fake_btn = mock.Mock()
            fake_btn.winfo_ismapped.return_value = True
            dlg.btn_save_name = fake_btn

            dlg.on_save_vehicle_name()

            self.assertEqual(reg.get_active()["name"], "My Renamed Corolla")
            self.assertEqual(reg.get_active()["protocol"], orig["protocol"])
            self.assertEqual(dlg._loaded_name, "My Renamed Corolla")
            fake_btn.pack_forget.assert_called_once()
            dlg._refresh_listbox_only.assert_called_once_with(select_vid=vid)
            dlg.refresh_list.assert_not_called()
            dlg.load_vehicle_into_form.assert_not_called()
            dlg.on_vehicle_changed.assert_called_once()

    def test_on_scan_cable_checks_connection_before_passthru(self):
        import toyota_i18n
        import toyota_studio as ts

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app.tk = mock.Mock()
        app.worker = None
        app.selected_adapter_type = ts.ADAPTER_XHORSE
        app.connection_state = "DISCONNECTED"
        app.lbl_status_msg = mock.Mock()
        app.lbl_xh_status = mock.Mock()
        app.lbl_xh_conn = mock.Mock()
        app.call_in_main = lambda fn: fn()

        # 1. Missing VCP/FTDI Registry entry -> user cancels prompt -> no PassThru & no Panda PowerShell
        with mock.patch.object(toyota_i18n, "get_language", return_value="en"), \
             mock.patch.object(ts, "get_language", return_value="en"), \
             mock.patch.object(ts, "check_xhorse_driver", return_value=(True, "MVCI32.dll", "OK")), \
             mock.patch.object(ts, "is_xhorse_cable_connected", return_value=False), \
             mock.patch.object(ts, "check_panda_driver") as mock_panda, \
             mock.patch.object(ts, "scan_xhorse_cable") as mock_scan, \
             mock.patch.object(ts.messagebox, "askyesno", return_value=False) as mock_ask:
            app.on_scan_cable()

        mock_panda.assert_not_called()
        mock_scan.assert_not_called()
        mock_ask.assert_called_once()

        # 2. User confirms cable is actually plugged in despite no Registry match -> scan runs
        done_ev = mock.Mock()
        orig_thread = ts.threading.Thread

        def inline_thread(target, daemon=True):
            target()
            done_ev()
            return mock.Mock()

        app.btn_scan_cable = mock.Mock()
        app.btn_scan_cable.winfo_exists.return_value = True
        with mock.patch.object(toyota_i18n, "get_language", return_value="en"), \
             mock.patch.object(ts, "get_language", return_value="en"), \
             mock.patch.object(ts, "check_xhorse_driver", return_value=(True, "MVCI32.dll", "OK")), \
             mock.patch.object(ts, "is_xhorse_cable_connected", return_value=False), \
             mock.patch.object(ts, "scan_xhorse_cable", return_value={"live_ok": False, "error": "fail"}) as mock_scan2, \
             mock.patch.object(ts.messagebox, "askyesno", return_value=True), \
             mock.patch.object(ts.messagebox, "showwarning"), \
             mock.patch.object(ts.threading, "Thread", side_effect=inline_thread):
            app.on_scan_cable()

        mock_scan2.assert_called_once()
        done_ev.assert_called_once()

    def test_always_log_when_connected_works_for_can_and_kline_modes(self):
        import queue
        import toyota_studio as ts

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app.tk = mock.Mock()
        app._probe_hint_pending = False
        app.data_queue = queue.Queue()
        app.always_log_var = mock.Mock()
        app.always_log_var.get.return_value = True
        app.worker = mock.Mock()
        app.worker.is_alive.return_value = True
        app.worker.is_logging = False
        app.lbl_status_msg = mock.Mock()
        app.update_connection_ui = mock.Mock(side_effect=lambda m: setattr(app, "connection_state", m))
        app._start_logging_session = mock.Mock()
        app.draw_oscilloscopes = mock.Mock()
        app.after = mock.Mock()

        for mode, should_start in [
            ("RECONNECTING", False),
            ("PROBING", False),
            ("J2534 CAN", True),
            ("PANDA CAN", True),
            ("HARDWARE", True),
        ]:
            app._start_logging_session.reset_mock()
            app.data_queue.put({"status": "CONNECTED", "mode": mode})
            app.poll_telemetry()
            if should_start:
                app._start_logging_session.assert_called_once(),
            else:
                app._start_logging_session.assert_not_called()

    def test_install_panda_driver_does_not_relaunch_frozen_exe(self):
        import sys
        import toyota_adapter as ta

        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch("subprocess.run") as mock_run:
            ok, msg = ta.install_panda_driver()

        self.assertFalse(ok)
        self.assertIn("EXE", msg)
        mock_run.assert_not_called()

    def test_uninstaller_preserves_unrelated_files_using_manifest_and_legacy_allowlist(self):
        import importlib.util
        import json

        uninst_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "installer", "uninstaller.py")
        )
        spec = importlib.util.spec_from_file_location("tds_uninstaller_test", uninst_path)
        uninst = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(uninst)

        with tempfile.TemporaryDirectory() as tmp:
            # Simulate installing into a shared folder like Documents with unrelated user files
            user_doc = os.path.join(tmp, "important_tax_doc.pdf")
            user_sub = os.path.join(tmp, "Personal Photos")
            os.makedirs(user_sub, exist_ok=True)
            user_photo = os.path.join(user_sub, "trip.jpg")
            for p in (user_doc, user_photo):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("keep me")

            # Suite files + manifest
            os.makedirs(os.path.join(tmp, "xhorse_driver"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "reports"), exist_ok=True)
            suite_exe = os.path.join(tmp, "Toyota Diagnostic Studio.exe")
            drv_dll = os.path.join(tmp, "xhorse_driver", "MVCI32.dll")
            log_csv = os.path.join(tmp, "logs", "drive.csv")
            rep_html = os.path.join(tmp, "reports", "out.html")
            for p in (suite_exe, drv_dll, log_csv, rep_html):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("suite")

            manifest = {
                "version": 1,
                "files": [
                    "Toyota Diagnostic Studio.exe",
                    "xhorse_driver/MVCI32.dll",
                    "install_manifest.json",
                ],
                "dirs": ["logs", "reports", "xhorse_driver"],
            }
            with open(os.path.join(tmp, "install_manifest.json"), "w", encoding="utf-8") as mf:
                json.dump(manifest, mf)

            with mock.patch.object(uninst, "get_desktop_dir", return_value=tmp), \
                 mock.patch.object(uninst, "get_start_menu_dir", return_value=tmp), \
                 mock.patch.object(uninst, "remove_registry_keys"):
                uninst.perform_uninstall(tmp, keep_logs=False, _spawn_cleanup=False)

            self.assertFalse(os.path.exists(suite_exe))
            self.assertFalse(os.path.exists(drv_dll))
            self.assertFalse(os.path.exists(os.path.join(tmp, "logs")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "reports")))
            # Unrelated user files & folder MUST stay intact!
            self.assertTrue(os.path.isfile(user_doc))
            self.assertTrue(os.path.isfile(user_photo))
            self.assertTrue(os.path.isdir(tmp))

    def test_i18n_scanner_info_mentions_mode_01_21_22(self):
        import toyota_i18n

        for lang in ("en", "el"):
            d = toyota_i18n.TRANSLATIONS[lang]
            body = d["scan_info_body"]
            self.assertIn("Mode 01", body)
            self.assertIn("Mode 21", body)
            self.assertIn("Mode 22", body)

    def test_catalog_reload_resolves_after_late_creation(self):
        import sqlite3
        import toyota_catalog as tc

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "catalog.sqlite")
            orig_inst = tc._catalog_instance
            try:
                tc._catalog_instance = None
                with mock.patch.object(tc, "find_catalog_db", return_value=None):
                    cat = tc.get_catalog()
                    self.assertFalse(cat.is_open())

                # Simulate catalog.sqlite appearing later on disk
                conn = sqlite3.connect(db_path)
                conn.execute("CREATE TABLE IF NOT EXISTS vehicles (name TEXT, region TEXT)")
                conn.commit()
                conn.close()

                with mock.patch.object(tc, "find_catalog_db", return_value=db_path):
                    cat2 = tc.get_catalog()
                    self.assertIs(cat2, cat)
                    self.assertTrue(cat2.is_open())
            finally:
                if tc._catalog_instance is not None:
                    tc._catalog_instance.close()
                tc._catalog_instance = orig_inst

    def test_on_catalog_downloaded_reloads_and_refreshes_status(self):
        import toyota_studio as ts

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app.tk = mock.Mock()
        app.tab_customize = mock.Mock()
        app.refresh_driver_status = mock.Mock()
        app.lbl_status_msg = mock.Mock()

        fake_cat = mock.Mock()
        with mock.patch.object(ts.toyota_catalog, "get_catalog", return_value=fake_cat):
            app.on_catalog_downloaded()

        fake_cat.reload.assert_called_once()
        app.tab_customize.reload_items.assert_called_once()
        app.refresh_driver_status.assert_called_once()

    def test_active_tests_worker_blocks_while_reconnecting(self):
        import toyota_i18n
        import toyota_studio as ts

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app.tk = mock.Mock()
        app.worker = mock.Mock()
        app.worker.is_alive.return_value = True
        app.connection_state = "RECONNECTING"

        with mock.patch.object(toyota_i18n, "get_language", return_value="en"), \
             mock.patch.object(ts, "get_language", return_value="en"), \
             mock.patch.object(ts.messagebox, "showwarning") as mock_warn:
            res = app._active_tests_worker()

        self.assertIsNone(res)
        mock_warn.assert_called_once()

    def test_gps_login_dialog_requires_password_or_api_key(self):
        import toyota_i18n
        import toyota_studio as ts

        dlg = ts.GpsLoginDialog.__new__(ts.GpsLoginDialog)
        dlg.tk = mock.Mock()
        dlg.destroy = mock.Mock()
        dlg._raw_token = ""
        dlg._masked_token = ""
        dlg.ent_url = mock.Mock(get=mock.Mock(return_value="https://gprs.gr"))
        dlg.ent_user = mock.Mock(get=mock.Mock(return_value="user@example.com"))
        dlg.ent_pass = mock.Mock(get=mock.Mock(return_value=""))
        dlg.ent_token = mock.Mock(get=mock.Mock(return_value=""))
        dlg.ent_imei = mock.Mock(get=mock.Mock(return_value="123456789012345"))

        with mock.patch.object(toyota_i18n, "get_language", return_value="en"), \
             mock.patch.object(ts.messagebox, "showwarning") as mock_warn, \
             mock.patch.object(ts.toyota_gps_api, "save_gps_config") as mock_save:
            dlg._on_ok()

        mock_warn.assert_called_once()
        mock_save.assert_not_called()
        dlg.destroy.assert_not_called()

    def test_open_studio_enhanced_session_passes_0xf0_for_emps_9600(self):
        import ctypes
        import toyota_studio as ts

        fake_drv = mock.Mock()
        fake_enh_ch = ctypes.c_ulong(42)
        worker = mock.Mock()
        worker.running = True
        worker.paused = False
        worker.ch_id = None
        worker.dev_id = ctypes.c_ulong(7)
        worker.j2534 = fake_drv
        worker._external_dev_users = 0
        worker.lock = mock.MagicMock()
        worker._connect_kline_channel.return_value = (None, "")

        cfg = {
            "emps_baud": 9600,
            "emps_addr": 0x29,
            "efi_addr": 0x10,
            "proto_id": ts.ISO14230,
            "init_addr": 0x00,
        }
        with mock.patch.object(ts, "get_active_enhanced_config", return_value=cfg), \
             mock.patch.object(ts, "open_enhanced_channel", return_value=(fake_enh_ch, 0x29, ts.ISO14230)), \
             mock.patch.object(ts, "_stop_kwp_comm") as mock_stop:
            with ts.open_studio_enhanced_session(worker, target="emps"):
                pass

        mock_stop.assert_called_once_with(fake_drv, fake_enh_ch, 0x29, tester_addr=0xF0)

    def test_uninstaller_legacy_preserves_vehicle_profiles_and_gps_tracks(self):
        import importlib.util

        uninst_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "installer", "uninstaller.py")
        )
        spec = importlib.util.spec_from_file_location("tds_uninstaller_legacy_test", uninst_path)
        uninst = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(uninst)

        with tempfile.TemporaryDirectory() as tmp:
            # Legacy install (no install_manifest.json)
            os.makedirs(os.path.join(tmp, "templates"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "gps"), exist_ok=True)
            os.makedirs(os.path.join(tmp, "xhorse_driver"), exist_ok=True)
            profile = os.path.join(tmp, "templates", "vehicle_profile.json")
            registry = os.path.join(tmp, "templates", "vehicles_registry.json")
            track = os.path.join(tmp, "gps", "trip_2026.csv")
            drv = os.path.join(tmp, "xhorse_driver", "MVCI32.dll")
            for p in (profile, registry, track, drv):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("data")

            with mock.patch.object(uninst, "get_desktop_dir", return_value=tmp), \
                 mock.patch.object(uninst, "get_start_menu_dir", return_value=tmp), \
                 mock.patch.object(uninst, "remove_registry_keys"):
                uninst.perform_uninstall(tmp, keep_logs=False, _spawn_cleanup=False)

            # User data must survive even a legacy uninstall without a manifest.
            self.assertTrue(os.path.isfile(profile))
            self.assertTrue(os.path.isfile(registry))
            self.assertTrue(os.path.isfile(track))
            # Pure suite code is removed.
            self.assertFalse(os.path.exists(os.path.join(tmp, "xhorse_driver")))

    def test_gps_token_resolution_never_persists_asterisks(self):
        import toyota_studio as ts

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app.ent_gps_token = mock.Mock()
        app._gps_raw_token = "REALKEY123"
        app._gps_masked_token = "REAL****23"

        app.ent_gps_token.get.return_value = "REAL****23"
        self.assertEqual(app._resolve_gps_token_entry(), "REALKEY123")

        app.ent_gps_token.get.return_value = "REAL****23-edited"
        self.assertEqual(app._resolve_gps_token_entry(), "REALKEY123")

        app.ent_gps_token.get.return_value = "NEWKEY456"
        self.assertEqual(app._resolve_gps_token_entry(), "NEWKEY456")

    def test_probe_panda_async_handles_probe_exception(self):
        import toyota_studio as ts

        class _ImmediateThread:
            def __init__(self, target=None, daemon=None):
                self._target = target

            def start(self):
                self._target()

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app._panda_probe_inflight = False
        applied = []
        app._apply_panda_status_ui = lambda r: applied.append(r)
        app.call_in_main = lambda fn: fn()

        with mock.patch.object(ts.threading, "Thread", _ImmediateThread), \
             mock.patch.object(ts, "check_panda_driver", side_effect=RuntimeError("boom")):
            app._probe_panda_async()

        self.assertEqual(len(applied), 1)
        self.assertFalse(applied[0][0])
        self.assertFalse(applied[0][1])
        self.assertEqual(applied[0][3], "boom")
        self.assertFalse(app._panda_probe_inflight)

    def test_catalog_verification_runs_async_and_only_reloads_when_valid(self):
        import toyota_studio as ts

        class _ImmediateThread:
            def __init__(self, target=None, daemon=None):
                self._target = target

            def start(self):
                self._target()

        app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
        app.call_in_main = lambda fn: fn()
        results = []

        with mock.patch.object(ts.threading, "Thread", _ImmediateThread), \
             mock.patch.object(ts.toyota_catalog, "verify_catalog_sha256", return_value=True):
            app._verify_catalog_async("catalog.sqlite", results.append)
        self.assertEqual(results, [True])

        app.on_catalog_downloaded = mock.Mock()
        with mock.patch.object(ts.messagebox, "showinfo"):
            app._on_catalog_checked("catalog.sqlite", 1.0, False)
        app.on_catalog_downloaded.assert_not_called()

        with mock.patch.object(ts.messagebox, "showinfo"):
            app._on_catalog_checked("catalog.sqlite", 1.0, True)
        app.on_catalog_downloaded.assert_called_once()

    def test_find_catalog_db_does_not_scan_current_working_directory(self):
        import toyota_catalog as tc

        with tempfile.TemporaryDirectory() as tmp:
            cwd_dir = os.path.join(tmp, "cwd")
            cwd_cat = os.path.join(cwd_dir, "catalog", "catalog.sqlite")
            os.makedirs(os.path.dirname(cwd_cat), exist_ok=True)
            with open(cwd_cat, "wb") as f:
                f.write(b"\0" * 16)

            real_isfile = os.path.isfile
            real_getsize = os.path.getsize
            cwd_abs = os.path.abspath(cwd_cat)

            def fake_isfile(p):
                if os.path.abspath(str(p)) == cwd_abs:
                    return True
                return real_isfile(p)

            def fake_getsize(p):
                if os.path.abspath(str(p)) == cwd_abs:
                    return 2_000_000
                return real_getsize(p)

            with mock.patch.object(tc, "get_base_dir", return_value=os.path.join(tmp, "install", "app")), \
                 mock.patch.object(tc.os, "getcwd", return_value=cwd_dir), \
                 mock.patch.object(tc.os.path, "isfile", side_effect=fake_isfile), \
                 mock.patch.object(tc.os.path, "getsize", side_effect=fake_getsize):
                self.assertIsNone(tc.find_catalog_db())

    def test_start_logging_session_resumes_previous_file_after_reconnect(self):
        import toyota_studio as ts

        with tempfile.TemporaryDirectory() as tmp:
            existing = os.path.join(tmp, "corolla_FAST_20261203_120000.csv")
            with open(existing, "w", encoding="utf-8") as f:
                f.write("header\n")

            app = ts.ToyotaStudioApp.__new__(ts.ToyotaStudioApp)
            app.worker = mock.Mock()
            app.worker.is_alive.return_value = True
            app.worker.is_logging = False
            app.fast_var = mock.Mock()
            app.fast_var.get.return_value = True
            app.get_vehicle_slug = mock.Mock(return_value="corolla")
            app.active_log_name = existing
            app._sync_logging_controls = mock.Mock()
            app.lbl_log_state = mock.Mock()

            with mock.patch.object(ts, "get_data_subdir", return_value=tmp):
                app._start_logging_session(resume=True)

            app.worker.start_logging.assert_called_once_with(existing, append=True)


if __name__ == "__main__":
    unittest.main()
