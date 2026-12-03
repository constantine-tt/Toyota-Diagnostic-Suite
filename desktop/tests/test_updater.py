"""Update integrity: GitHub asset digest first, SHA256SUMS fallback, fail closed otherwise."""

import hashlib
import os
import tempfile
import unittest
from unittest import mock

import fake_j2534  # noqa: F401  (puts desktop/src on sys.path)

import toyota_updater as upd

NAME = "TDS_Setup.exe"
CONTENT = b"MZ" + b"\x00" * 4096 + b"toyota"
GOOD = hashlib.sha256(CONTENT).hexdigest()
BAD = "0" * 64


class VersionTests(unittest.TestCase):
    def test_version_ordering(self):
        self.assertTrue(upd.is_newer_version("v2.6.3", "2.6.2"))
        self.assertTrue(upd.is_newer_version("v2.10.0", "2.9.9"))
        self.assertFalse(upd.is_newer_version("v2.6.2", "2.6.2"))
        self.assertFalse(upd.is_newer_version("v2.6.1", "2.6.2"))


class ChecksumTextTests(unittest.TestCase):
    def test_sha256sums_manifest(self):
        text = f"{BAD}  Toyota.Diagnostic.Studio.exe\n{GOOD.upper()} *{NAME}\n# comment\n"
        self.assertEqual(upd._parse_sha256_text(text, NAME), GOOD)

    def test_single_bare_hash_sidecar(self):
        self.assertEqual(upd._parse_sha256_text(GOOD + "\n", NAME), GOOD)

    def test_missing_entry_and_ambiguous_bare_hashes(self):
        self.assertIsNone(upd._parse_sha256_text(f"{GOOD}  other.exe\n", NAME))
        self.assertIsNone(upd._parse_sha256_text(f"{GOOD}\n{BAD}\n", NAME))
        self.assertIsNone(upd._parse_sha256_text("", NAME))

    def test_asset_digest_field(self):
        self.assertEqual(upd._asset_digest_sha256({"digest": "sha256:" + GOOD.upper()}), GOOD)
        for bad in ("", None, "sha512:" + GOOD, "sha256:abc", GOOD):
            self.assertIsNone(upd._asset_digest_sha256({"digest": bad}))
        self.assertIsNone(upd._asset_digest_sha256({}))

    def test_checksum_asset_lookup(self):
        assets = [{"name": NAME}, {"name": "SHA256SUMS.txt"}]
        self.assertEqual(upd._find_checksum_asset(assets, NAME)["name"], "SHA256SUMS.txt")
        assets.append({"name": NAME + ".sha256"})
        self.assertEqual(upd._find_checksum_asset(assets, NAME)["name"], NAME + ".sha256")
        self.assertIsNone(upd._find_checksum_asset([{"name": NAME}], NAME))


class AssetNameTests(unittest.TestCase):
    ASSETS = [{"name": "toyo.exe"}, {"name": "Toyota.Diagnostic.Studio.exe"}, {"name": "TDS_Setup.exe"}]

    def test_setup_is_preferred_and_portable_is_fallback(self):
        self.assertEqual(upd.pick_release_asset(self.ASSETS)["name"], "TDS_Setup.exe")
        self.assertEqual(upd.pick_release_asset(self.ASSETS, prefer_setup=False)["name"], "Toyota.Diagnostic.Studio.exe")
        self.assertEqual(upd.pick_release_asset(self.ASSETS[:2])["name"], "Toyota.Diagnostic.Studio.exe")
        self.assertIsNone(upd.pick_release_asset([{"name": "toyo.exe"}, {"name": "SHA256SUMS.txt"}]))

    def test_checksum_line_with_spaces_matches_dotted_asset_name(self):
        text = f"{GOOD}  Toyota Diagnostic Studio.exe\n"
        self.assertEqual(upd._parse_sha256_text(text, "Toyota.Diagnostic.Studio.exe"), GOOD)


class VerifyDownloadedAssetTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".exe")
        with os.fdopen(fd, "wb") as f:
            f.write(CONTENT)
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))
        # Any network access in these tests is a bug
        net = mock.patch.object(upd.urllib.request, "build_opener", side_effect=AssertionError("network"))
        net.start()
        self.addCleanup(net.stop)

    def asset(self, **extra):
        return {"name": NAME, "size": len(CONTENT), **extra}

    def test_github_digest_match_needs_no_checksum_asset(self):
        ok, info = upd.verify_downloaded_asset({"assets": [], "body": ""}, self.asset(digest="sha256:" + GOOD), self.path)
        self.assertTrue(ok)
        self.assertEqual(info, GOOD)

    def test_github_digest_mismatch_fails(self):
        ok, msg = upd.verify_downloaded_asset({}, self.asset(digest="sha256:" + BAD), self.path)
        self.assertFalse(ok)
        self.assertIn("mismatch", msg)

    def test_digest_wins_over_release_notes(self):
        release = {"assets": [], "body": f"{GOOD}  {NAME}"}
        ok, _ = upd.verify_downloaded_asset(release, self.asset(digest="sha256:" + BAD), self.path)
        self.assertFalse(ok)

    def test_size_mismatch_fails_before_hashing(self):
        ok, msg = upd.verify_downloaded_asset({}, self.asset(size=len(CONTENT) + 1, digest="sha256:" + GOOD), self.path)
        self.assertFalse(ok)
        self.assertIn("size", msg)

    def test_fallback_to_release_notes_when_no_digest(self):
        release = {"assets": [], "body": f"notes\n```\n{GOOD}  {NAME}\n```\n"}
        self.assertTrue(upd.verify_downloaded_asset(release, self.asset(), self.path)[0])

    def test_fallback_to_sha256sums_asset(self):
        release = {"assets": [{"name": "SHA256SUMS.txt", "browser_download_url": "https://example.invalid/sums"}]}
        with mock.patch.object(upd, "fetch_expected_sha256", return_value=(GOOD, None)) as fetch:
            self.assertTrue(upd.verify_downloaded_asset(release, self.asset(digest=""), self.path)[0])
        fetch.assert_called_once()

    def test_fails_closed_without_any_checksum(self):
        ok, msg = upd.verify_downloaded_asset({"assets": [], "body": "no hashes here"}, self.asset(), self.path)
        self.assertFalse(ok)
        self.assertIn("No SHA-256", msg)

    def test_missing_file(self):
        self.assertFalse(upd.verify_downloaded_asset({}, self.asset(digest="sha256:" + GOOD), self.path + ".nope")[0])


class FetchReleaseTests(unittest.TestCase):
    def test_digest_is_kept_from_api_response(self):
        import io, json
        payload = {
            "tag_name": "v2.6.3",
            "assets": [{"name": NAME, "size": 5, "url": "u", "browser_download_url": "b", "digest": "sha256:" + GOOD}],
        }
        resp = io.BytesIO(json.dumps(payload).encode())
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda s, *a: False
        with mock.patch.object(upd.urllib.request, "urlopen", return_value=resp):
            rel, err = upd.fetch_release(token="x")
        self.assertIsNone(err)
        self.assertEqual(rel["assets"][0]["digest"], "sha256:" + GOOD)
        self.assertEqual(upd._asset_digest_sha256(rel["assets"][0]), GOOD)


class CatalogDownloadTests(unittest.TestCase):
    def test_catalog_download_is_anonymous_and_skips_the_api(self):
        import toyota_catalog
        seen = {}

        def fake_download(asset, dest, **kwargs):
            seen.update(asset=asset, kwargs=kwargs)
            return False, "stop"

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(upd, "download_asset", side_effect=fake_download), \
                mock.patch.object(upd, "fetch_release", side_effect=AssertionError("API call")), \
                mock.patch.object(upd, "get_github_token", side_effect=AssertionError("token read")):
            ok, msg = toyota_catalog.download_catalog(dest_path=os.path.join(tmp, "catalog.sqlite"))
        self.assertEqual((ok, msg), (False, "stop"))
        self.assertTrue(seen["kwargs"]["anonymous"])
        self.assertNotIn("token", seen["kwargs"])
        self.assertEqual(
            seen["asset"]["browser_download_url"],
            "https://media.githubusercontent.com/media/kaikozlov/toyota-diagnostics/main/catalog/catalog.sqlite",
        )

    def test_anonymous_download_sends_no_authorization(self):
        captured = {}

        class Opener:
            def open(self, req, timeout=None):
                captured["headers"] = dict(req.header_items())
                raise OSError("stop")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_should_not_be_sent"}), \
                mock.patch.object(upd.urllib.request, "build_opener", return_value=Opener()):
            ok, _ = upd.download_asset(
                {"browser_download_url": "https://example.invalid/x", "url": "https://api.github.com/x"},
                os.path.join(tmp, "x.zip"), anonymous=True,
            )
        self.assertFalse(ok)
        self.assertNotIn("Authorization", captured["headers"])

    def test_download_catalog_skips_when_valid_catalog_exists(self):
        import hashlib
        import toyota_catalog
        payload = b"SQLite format 3\x00" + b"\x00" * (1_100_000)
        digest = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            cat_path = os.path.join(tmp, "catalog.sqlite")
            with open(cat_path, "wb") as f:
                f.write(payload)
            with mock.patch.object(toyota_catalog, "CATALOG_SHA256", digest), \
                    mock.patch.object(toyota_catalog, "find_catalog_db", return_value=cat_path), \
                    mock.patch.object(toyota_catalog, "get_default_catalog_path", return_value=cat_path), \
                    mock.patch.object(upd, "download_asset", side_effect=AssertionError("Should not download")):
                ok, msg = toyota_catalog.download_catalog()
            self.assertTrue(ok)
            self.assertIn(cat_path, msg)

    def test_download_catalog_redownloads_when_existing_hash_mismatches(self):
        import toyota_catalog

        with tempfile.TemporaryDirectory() as tmp:
            cat_path = os.path.join(tmp, "catalog.sqlite")
            with open(cat_path, "wb") as f:
                f.write(b"corrupt" * 200_000)
            with mock.patch.object(toyota_catalog, "find_catalog_db", return_value=cat_path), \
                    mock.patch.object(toyota_catalog, "get_default_catalog_path", return_value=cat_path), \
                    mock.patch.object(upd, "download_asset", return_value=(False, "stopped")) as dl_mock:
                ok, msg = toyota_catalog.download_catalog()
            self.assertEqual((ok, msg), (False, "stopped"))
            self.assertEqual(dl_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
