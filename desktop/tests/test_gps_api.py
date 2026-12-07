import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime
from io import BytesIO

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import toyota_gps_api  # noqa: E402


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200):
        self._buf = BytesIO(body)
        self.status = status

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    def open(self, req, timeout=15):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.calls.append(url)
        return self._handler(url, req)


class GprsGrClientTests(unittest.TestCase):
    def setUp(self):
        self.s_dt = datetime(2026, 12, 3, 0, 0, 0)
        self.e_dt = datetime(2026, 12, 3, 23, 59, 59)

    def test_web_csv_download_succeeds(self):
        def handler(url, _req):
            if "/func/fn_connect.php" in url:
                return _FakeResp(b"LOGIN_TRACKING")
            if "/func/fn_export.php" in url:
                return _FakeResp(
                    b"dt,lat,lng,altitude,angle,speed,params\r\n"
                    b"2026-12-03 10:00:00,40.61,22.96,20,90,45,\"ext_volt=14100\"\r\n"
                )
            raise AssertionError(f"Unexpected URL: {url}")

        client = toyota_gps_api.GprsGrClient("https://gprs.gr", "u", "p", "tok")
        client.opener = _FakeOpener(handler)

        with tempfile.TemporaryDirectory() as tmp:
            out_csv = os.path.join(tmp, "out.csv")
            path, rows = client.download_history_to_csv(
                self.s_dt, self.e_dt, imei="123456789012345", out_csv_path=out_csv
            )
            self.assertEqual(path, out_csv)
            self.assertEqual(rows, 1)
            self.assertTrue(os.path.isfile(out_csv))

    def test_web_csv_header_only_returns_zero_rows(self):
        def handler(url, _req):
            if "/func/fn_connect.php" in url:
                return _FakeResp(b"LOGIN_TRACKING")
            if "/func/fn_export.php" in url:
                return _FakeResp(b"dt,lat,lng,altitude,angle,speed,params\r\n")
            raise AssertionError(f"Unexpected URL: {url}")

        client = toyota_gps_api.GprsGrClient("https://gprs.gr", "u", "p")
        client.opener = _FakeOpener(handler)

        with tempfile.TemporaryDirectory() as tmp:
            out_csv = os.path.join(tmp, "empty.csv")
            _path, rows = client.download_history_to_csv(
                self.s_dt, self.e_dt, imei="123456789012345", out_csv_path=out_csv
            )
            self.assertEqual(rows, 0)

    def test_unknown_imei_reports_account_devices_without_hitting_rest(self):
        def handler(url, _req):
            if "/func/fn_connect.php" in url:
                return _FakeResp(b"LOGIN_TRACKING")
            if "/func/fn_export.php" in url:
                return _FakeResp(b"")
            if "/func/fn_settings.objects.php" in url:
                return _FakeResp(b'{"111222333444555": {"name": "blue_wolf", "active": "true"}}')
            raise AssertionError(f"Should not hit fallback URL: {url}")

        client = toyota_gps_api.GprsGrClient("https://gprs.gr", "u", "p", "tok")
        opener = _FakeOpener(handler)
        client.opener = opener

        with tempfile.TemporaryDirectory() as tmp:
            out_csv = os.path.join(tmp, "missing.csv")
            with self.assertRaises(RuntimeError) as ctx:
                client.download_history_to_csv(
                    self.s_dt, self.e_dt, imei="35625692260415", out_csv_path=out_csv
                )
            msg = str(ctx.exception)
            self.assertIn("35625692260415", msg)
            self.assertIn("blue_wolf (111222333444555)", msg)
            self.assertFalse(any("/api/" in u for u in opener.calls))

    def test_failed_web_login_and_php_rest_endpoint_report_clear_causes(self):
        def handler(url, _req):
            if "/func/fn_connect.php" in url:
                return _FakeResp(b"ERROR_INCORRECT")
            if "/api/api.php" in url:
                return _FakeResp(b"<!--< ? include ('../init.php');")
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        client = toyota_gps_api.GprsGrClient("https://gprs.gr", "u", "wrong", "tok")
        client.opener = _FakeOpener(handler)

        with tempfile.TemporaryDirectory() as tmp:
            out_csv = os.path.join(tmp, "fail.csv")
            with self.assertRaises(RuntimeError) as ctx:
                client.download_history_to_csv(
                    self.s_dt, self.e_dt, imei="123456789012345", out_csv_path=out_csv
                )
            msg = str(ctx.exception)
            self.assertIn("Web: Incorrect username or password for gprs.gr.", msg)
            self.assertIn("404", msg)

    def test_custom_platform_base_url_is_normalized_and_used(self):
        client = toyota_gps_api.GprsGrClient("gps.example.org/", "u", "p")
        self.assertEqual(client.base_url, "https://gps.example.org")
        self.assertEqual(client.host_label, "gps.example.org")
        self.assertEqual(toyota_gps_api.normalize_base_url(""), "https://gprs.gr")
        self.assertEqual(toyota_gps_api.normalize_base_url("http://192.168.1.10:8082/"), "http://192.168.1.10:8082")

    def test_public_http_base_url_is_upgraded_to_https(self):
        self.assertEqual(
            toyota_gps_api.normalize_base_url("http://gps.example.org/"),
            "https://gps.example.org",
        )
        self.assertEqual(
            toyota_gps_api.normalize_base_url("gps.example.org"),
            "https://gps.example.org",
        )
        # Loopback and LAN hosts may keep plain HTTP.
        self.assertEqual(toyota_gps_api.normalize_base_url("http://localhost:8080"), "http://localhost:8080")
        self.assertEqual(toyota_gps_api.normalize_base_url("http://10.0.0.5"), "http://10.0.0.5")

    def test_mask_api_key_masks_middle_digits(self):
        self.assertEqual(toyota_gps_api.mask_api_key(""), "")
        self.assertEqual(toyota_gps_api.mask_api_key("   "), "")
        self.assertEqual(toyota_gps_api.mask_api_key("1234"), "****")
        self.assertEqual(toyota_gps_api.mask_api_key("123456"), "1****6")
        self.assertEqual(toyota_gps_api.mask_api_key("12345678"), "1******8")
        masked = toyota_gps_api.mask_api_key("933B9CA9F9D3A5DEC61FAB65072F28B5")
        self.assertEqual(masked, "933B************************28B5")
        self.assertEqual(len(masked), 32)


if __name__ == "__main__":
    unittest.main()
