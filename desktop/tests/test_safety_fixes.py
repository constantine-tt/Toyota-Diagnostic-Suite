"""Regression tests for the 2026-12-11 review fixes.

Covers: actuator OFF restore on interruption, corrupt-registry quarantine and
atomic saves, CAN ``7F xx 78`` response-pending handling, the J2534 no-checksum
connect flag, and CSV encoding/delimiter robustness in the analyzer.
"""

import glob
import inspect
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SRC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import toyota_active_tests as act
import toyota_analyzer as analyzer
import toyota_can
import toyota_dtc
import toyota_gps_api
import toyota_probe
import toyota_studio
import toyota_vehicles
from toyota_adapter import PandaAdapter, connect_iso14230_channel

ISO14230 = 4


class TestLegacyActiveTestRestore(unittest.TestCase):
    """Every generic actuator test must send the OFF/restore frame even when interrupted."""

    def _run_interrupted(self, func, *args, **kwargs):
        calls = []

        def fake_send(j2534, channel_id, addr, test_id, control, **kw):
            calls.append((test_id, control, kw.get("extra_param")))
            return True

        with mock.patch.object(act, "send_actuator_cmd", side_effect=fake_send), \
             mock.patch.object(act.time, "sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                func(object(), 1, *args, ecu_addr=0x10, protocol_id=ISO14230, **kwargs)
        return calls

    def test_fuel_pump_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_fuel_pump, duration_sec=2)
        self.assertEqual(calls[-1], (0x02, 0x00, None))

    def test_cylinder_cut_restore_after_interrupt(self):
        calls = self._run_interrupted(act.test_cylinder_cut, cyl_num=2, duration_sec=2)
        self.assertEqual(calls[-1], (0x0A, 2, 0x00))

    def test_vvti_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_vvti_actuator, duration_sec=2)
        self.assertEqual(calls[-1], (0x05, 0x00, None))

    def test_cooling_fan_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_cooling_fan, duration_sec=2)
        self.assertEqual(calls[-1], (0x08, 0x00, None))

    def test_ac_clutch_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_ac_clutch, clicks=2)
        self.assertEqual(calls[-1], (0x03, 0x00, None))

    def test_mil_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_check_engine_light, flashes=2)
        self.assertEqual(calls[-1], (0x01, 0x00, None))

    def test_purge_vsv_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_purge_vsv)
        self.assertEqual(calls[-1], (0x04, 0x00, None))

    def test_emps_lamp_off_after_interrupt(self):
        calls = self._run_interrupted(act.test_emps_warning, duration_sec=2)
        self.assertEqual(calls[-1], (0x01, 0x00, None))


class TestVehicleRegistryDurability(unittest.TestCase):
    def test_corrupt_registry_is_quarantined_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vehicles_registry.json")
            bad = '{"vehicles": ['
            with open(path, "w", encoding="utf-8") as f:
                f.write(bad)

            reg = toyota_vehicles.VehicleRegistry(path)

            self.assertEqual(reg.get_all(), [])
            self.assertFalse(os.path.exists(path), "corrupt file must not be rewritten in place")
            backups = glob.glob(path + ".corrupt-*")
            self.assertEqual(len(backups), 1)
            with open(backups[0], "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), bad)

    def test_save_is_atomic_and_leaves_no_tmp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vehicles_registry.json")
            reg = toyota_vehicles.VehicleRegistry(path)
            reg.add_or_update({"id": "v1", "name": "Corolla"})

            self.assertFalse(os.path.exists(path + ".tmp"))
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["vehicles"][0]["name"], "Corolla")


class FakeIsoTpAdapter:
    """Minimal adapter for the software ISO-TP path (no J2534 DLL)."""

    active_protocol = 0

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def send(self, data, target_addr=0):
        self.sent.append(bytes(data))
        return True

    def recv(self, timeout_ms=200, rx_id=None):
        if not self.replies:
            return None
        return self.replies.pop(0)


class TestCanResponsePending(unittest.TestCase):
    def test_read_did_skips_7f_78(self):
        adapter = FakeIsoTpAdapter([
            bytes([0x03, 0x7F, 0x22, 0x78]),
            bytes([0x07, 0x62, 0xF1, 0x90, 0x41, 0x42, 0x43, 0x44]),
        ])
        client = toyota_can.ToyotaCANClient(adapter)
        self.assertEqual(client.read_did(0x7E0, 0xF190, timeout_ms=100), b"ABCD")

    def test_write_did_skips_7f_78(self):
        adapter = FakeIsoTpAdapter([
            bytes([0x03, 0x7F, 0x2E, 0x78]),
            bytes([0x03, 0x6E, 0xF1, 0x90]),
        ])
        client = toyota_can.ToyotaCANClient(adapter)
        self.assertTrue(client.write_did(0x750, 0xF190, b"\x01", timeout_ms=100))

    def test_other_negative_response_fails_fast(self):
        adapter = FakeIsoTpAdapter([bytes([0x03, 0x7F, 0x22, 0x31])])
        client = toyota_can.ToyotaCANClient(adapter)
        self.assertIsNone(client.read_did(0x7E0, 0xF190, timeout_ms=100))


class TestJ2534NoChecksumFlag(unittest.TestCase):
    def test_flag_is_iso9141_no_checksum(self):
        self.assertEqual(toyota_dtc.ISO14230_NO_CHECKSUM, 0x0200)
        self.assertEqual(toyota_probe.ISO14230_NO_CHECKSUM, 0x0200)

    def test_adapter_default_flag(self):
        param = inspect.signature(connect_iso14230_channel).parameters["flags"]
        self.assertEqual(param.default, 0x0200)


class TestCsvRobustness(unittest.TestCase):
    def _write(self, tmp, text, encoding="utf-8", name="log.csv"):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding=encoding, newline="") as f:
            f.write(text)
        return path

    def test_utf8_bom_header_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(
                tmp,
                "timestamp,ecu_volt,rpm\n2026-12-11 10:00:00,14.1,800\n",
                encoding="utf-8-sig",
            )
            records = analyzer.load_obd_csv(path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["ecu_volt"], 14.1)
            self.assertEqual(records[0]["rpm"], 800.0)
            self.assertIsNotNone(records[0]["dt"])

    def test_semicolon_and_decimal_comma(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(
                tmp,
                "timestamp;ecu_volt;rpm\n2026-12-11 10:00:00;14,1;800\n",
            )
            records = analyzer.load_obd_csv(path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["ecu_volt"], 14.1)
            self.assertEqual(records[0]["rpm"], 800.0)

    def test_utf16_export_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(
                tmp,
                "timestamp,ecu_volt,rpm\n2026-12-11 10:00:00,14.2,900\n",
                encoding="utf-16",
            )
            records = analyzer.load_obd_csv(path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["ecu_volt"], 14.2)

    def test_unrelated_columns_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "lat,lng,speed\n37.9,23.7,60\n")
            self.assertEqual(analyzer.load_obd_csv(path), [])

    def test_all_zero_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(
                tmp,
                "timestamp,ecu_volt,rpm\n2026-12-11 10:00:00,0,0\n2026-12-11 10:00:01,0,0\n",
            )
            self.assertEqual(analyzer.load_obd_csv(path), [])

    def test_short_row_timestamp_is_string_not_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "ecu_volt,rpm,timestamp\n14.1,800\n")
            records = analyzer.load_obd_csv(path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["timestamp"], "")
            # The report renderer slices this value; it must not raise TypeError.
            self.assertEqual(len(records[0]["timestamp"]) >= 19, False)

    def test_parse_float_rejects_inf_and_handles_comma(self):
        self.assertEqual(analyzer.parse_float("14,1"), 14.1)
        self.assertEqual(analyzer.parse_float("inf"), 0.0)
        self.assertEqual(analyzer.parse_float(float("nan")), 0.0)


class TestAddressOwnershipDedup(unittest.TestCase):
    """0x29 is a candidate for both EMPS and ABS; a responding address must be claimed once."""

    def test_claimed_address_is_not_rescanned(self):
        def fake_send(j2534, channel_id, cmd, expected, **kwargs):
            addr = cmd[1] if len(cmd) > 1 else 0
            if addr == 0x29 and len(cmd) > 3 and cmd[3] == 0x13:
                return bytearray([0x53, 0x01, 0x01, 0x71])  # one KWP 0x13 DTC
            return None

        with mock.patch.object(toyota_dtc, "send_raw_command", side_effect=fake_send):
            claimed = set()
            emps = toyota_dtc.scan_single_ecu(object(), 1, "EMPS", [0x32, 0x40, 0x29], claimed_addrs=claimed)
            abs_codes = toyota_dtc.scan_single_ecu(object(), 1, "ABS", [0x29, 0x28], claimed_addrs=claimed)

        self.assertIn(0x29, claimed)
        self.assertIsNotNone(emps)
        self.assertIsNone(abs_codes, "0x29 was already claimed by EMPS; ABS must not report it twice")


class TestSetConfigReturnChecks(unittest.TestCase):
    def test_kline_baud_returns_error(self):
        class FakeJ:
            def PassThruIoctl(self, *args):
                return 7
        self.assertEqual(toyota_dtc._set_kline_baud(FakeJ(), 1, 9600), 7)

    def test_probe_baud_returns_error(self):
        class FakeJ:
            def PassThruIoctl(self, *args):
                return 6
        self.assertEqual(toyota_probe._set_baud(FakeJ(), 1, 9600), 6)


class TestPandaErrorPropagation(unittest.TestCase):
    def _adapter(self):
        adapter = PandaAdapter()
        adapter.connected = True
        adapter.panda = mock.Mock()
        return adapter

    def test_send_failure_records_last_error(self):
        adapter = self._adapter()
        adapter.panda.can_send.side_effect = OSError("USB unplugged")
        self.assertFalse(adapter.send(b"\x01", target_addr=0x7E0))
        self.assertIn("USB unplugged", adapter.last_error())

    def test_recv_failure_records_last_error(self):
        adapter = self._adapter()
        adapter.panda.can_recv.side_effect = OSError("USB gone")
        self.assertIsNone(adapter.recv_with_id(timeout_ms=10, rx_id=0x7E8))
        self.assertIn("USB gone", adapter.last_error())


class TestDiagBusyRecovery(unittest.TestCase):
    def test_stale_flag_cleared_when_worker_is_gone(self):
        fake = mock.Mock()
        fake._diag_busy = True
        fake.worker = None
        self.assertFalse(toyota_studio.ToyotaStudioApp._check_diag_busy(fake))
        self.assertFalse(fake._diag_busy)

    def test_stale_flag_cleared_when_worker_is_dead(self):
        fake = mock.Mock()
        fake._diag_busy = True
        fake.worker.is_alive.return_value = False
        self.assertFalse(toyota_studio.ToyotaStudioApp._check_diag_busy(fake))
        self.assertFalse(fake._diag_busy)

    def test_release_helper_clears_flag(self):
        fake = mock.Mock()
        fake._diag_busy = True
        toyota_studio.ToyotaStudioApp._release_diag_busy(fake)
        self.assertFalse(fake._diag_busy)

    def test_stop_worker_quietly_never_raises(self):
        worker = mock.Mock()
        worker.stop.side_effect = OSError("wedged J2534 handle")
        toyota_studio.ToyotaStudioApp._stop_worker_quietly(worker)  # must not raise


class TestEnvAtomicWrite(unittest.TestCase):
    def test_save_preserves_comments_and_leaves_no_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.path.join(tmp, ".env")
            with open(env, "w", encoding="utf-8") as f:
                f.write("# header\nGPS_USERNAME=old\nOTHER=keep\n")
            with mock.patch.object(toyota_gps_api, "_get_env_path", return_value=env):
                self.assertTrue(toyota_gps_api._save_dotenv({"GPS_USERNAME": "new", "GPS_PASSWORD": "secret"}))

            self.assertFalse(os.path.exists(env + ".tmp"))
            with open(env, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("# header", content)
            self.assertIn("GPS_USERNAME=new", content)
            self.assertIn("OTHER=keep", content)
            self.assertIn("GPS_PASSWORD=secret", content)

    def test_failed_replace_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.path.join(tmp, ".env")
            with open(env, "w", encoding="utf-8") as f:
                f.write("GPS_USERNAME=old\n")
            with mock.patch.object(toyota_gps_api, "_get_env_path", return_value=env), \
                 mock.patch.object(toyota_gps_api.os, "replace", side_effect=OSError("boom")):
                self.assertFalse(toyota_gps_api._save_dotenv({"GPS_USERNAME": "new"}))

            self.assertFalse(os.path.exists(env + ".tmp"))
            with open(env, "r", encoding="utf-8") as f:
                self.assertIn("GPS_USERNAME=old", f.read())


class TestSilentInstallManifest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..", "..", "installer", "installer.py")
        spec = importlib.util.spec_from_file_location("tds_installer_manifest_test", path)
        cls.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.installer)

    def test_manifest_lists_installed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.installer.write_install_manifest(
                tmp, ["Toyota Diagnostic Studio.exe", "xhorse_driver/MVCI32.dll"], ["logs", "templates"]
            )
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertIn("install_manifest.json", data["files"])
            self.assertIn("Toyota Diagnostic Studio.exe", data["files"])
            self.assertIn("xhorse_driver/MVCI32.dll", data["files"])
            self.assertEqual(data["dirs"], ["logs", "templates"])


if __name__ == "__main__":
    unittest.main()
