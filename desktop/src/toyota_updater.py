"""
GitHub Releases Auto-Updater for Toyota Diagnostic Suite Pro.
Supports both public and private GitHub repositories (via GITHUB_TOKEN / .env).
"""

import os
import sys
import json
import time
import hashlib
import re
import tempfile
import subprocess
import urllib.request
import urllib.error
from typing import Dict, Any, List, Optional, Tuple, Callable

import toyota_gps_api

GITHUB_REPO = "constantine-tt/Toyota-Diagnostic-Suite"
RELEASES_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def get_github_token() -> str:
    """Return GitHub PAT from environment or local .env (never hardcoded)."""
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    env = toyota_gps_api._load_dotenv()
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = env.get(env_key, "").strip()
        if val:
            return val
    return ""


def save_github_token(token: str):
    """Persist optional GitHub PAT locally in .env."""
    toyota_gps_api._save_dotenv({"GITHUB_TOKEN": (token or "").strip()})


def parse_version(tag: str) -> Tuple[int, ...]:
    """Parse version tag like 'v2.5.3' into integer tuple (2, 5, 3)."""
    clean = (tag or "").strip().lstrip("vV")
    parts = []
    for seg in clean.split("."):
        digits = ""
        for ch in seg:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits:
            parts.append(int(digits))
    return tuple(parts) if parts else (0,)


def is_newer_version(latest_tag: str, current_version: str) -> bool:
    """Return True if latest_tag represents a strictly newer version than current_version."""
    return parse_version(latest_tag) > parse_version(current_version)


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization header when GitHub API redirects asset downloads to S3/Azure CDN."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and "Authorization" in new_req.headers:
            if not newurl.startswith("https://api.github.com/") and not newurl.startswith("https://github.com/"):
                new_req.remove_header("Authorization")
        return new_req


def _build_headers(token: str = "", accept: str = "application/vnd.github+json") -> Dict[str, str]:
    headers = {
        "Accept": accept,
        "User-Agent": "ToyotaDiagnosticSuite-Updater",
    }
    tok = (token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def fetch_release(tag: str = "", token: str = "", timeout: float = 12.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Query GitHub Releases API for the latest release (tag="") or a specific tag.
    Returns (release_dict, error_message).
    """
    tok = (token or get_github_token()).strip()
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/{tag}" if tag else RELEASES_LATEST_URL
    req = urllib.request.Request(url, headers=_build_headers(tok))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assets = []
        for a in data.get("assets", []) or []:
            assets.append({
                "name": a.get("name", ""),
                "size": int(a.get("size") or 0),
                "url": a.get("url", ""),
                "browser_download_url": a.get("browser_download_url", ""),
                "digest": a.get("digest", "") or "",
            })
        return {
            "tag_name": data.get("tag_name", ""),
            "version": (data.get("tag_name", "") or "").lstrip("vV"),
            "name": data.get("name", "") or data.get("tag_name", ""),
            "body": data.get("body", "") or "",
            "published_at": data.get("published_at", ""),
            "html_url": data.get("html_url", ""),
            "assets": assets,
        }, None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            if not tok:
                return None, "PRIVATE_AUTH_REQUIRED"
            return None, "Release not found (404). Check token 'repo' permissions or published releases."
        if e.code in (401, 403):
            return None, f"GitHub authentication/rate error ({e.code}). Verify your GitHub token."
        return None, f"GitHub HTTP {e.code}: {e.reason}"
    except Exception as e:
        return None, f"Network error: {e}"


def fetch_latest_release(token: str = "", timeout: float = 12.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Fetch the latest non-prerelease GitHub Release."""
    return fetch_release(tag="", token=token, timeout=timeout)


def fetch_latest_release_info(release_url: str, current_version: str, timeout_sec: float = 4.0) -> Dict[str, Any]:
    """
    Ελέγχει την τελευταία έκδοση με αυστηρό timeout.
    Επιστρέφει dict με keys: update_available (bool), latest_version (str|None),
    url (str|None), offline_or_error (str|None).
    """
    if not release_url:
        return {
            "update_available": False,
            "latest_version": None,
            "url": None,
            "offline_or_error": "no_release_url",
        }
    try:
        req = urllib.request.Request(
            release_url,
            headers={"User-Agent": f"ToyotaDiagnosticSuite/{current_version}"},
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
        tag = str(data.get("tag_name") or data.get("version") or "").lstrip("vV").strip()
        html_url = data.get("html_url") or release_url
        cur_clean = str(current_version).lstrip("vV").strip()
        return {
            "update_available": bool(tag and parse_version(tag) > parse_version(cur_clean)),
            "latest_version": tag or None,
            "url": html_url,
            "offline_or_error": None,
        }
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return {
            "update_available": False,
            "latest_version": None,
            "url": None,
            "offline_or_error": str(exc),
        }


SETUP_ASSET = "tds_setup.exe"
PORTABLE_ASSET = "toyota.diagnostic.studio.exe"


def _norm_asset_name(name: str) -> str:
    """GitHub publishes release assets with spaces replaced by dots; compare names in that form."""
    return os.path.basename((name or "").strip()).lower().replace(" ", ".")


def pick_release_asset(assets: List[Dict[str, Any]], prefer_setup: bool = True) -> Optional[Dict[str, Any]]:
    """Select best downloadable binary asset (Setup installer preferred, portable EXE fallback)."""
    by_lower = {_norm_asset_name(a.get("name", "")): a for a in assets}
    order = (SETUP_ASSET, PORTABLE_ASSET) if prefer_setup else (PORTABLE_ASSET, SETUP_ASSET)
    for key in order:
        if key in by_lower:
            return by_lower[key]
    for a in assets:
        if a.get("name", "").lower().endswith(".exe") and "toyo.exe" not in a.get("name", "").lower():
            return a
    return None


def download_asset(
    asset: Dict[str, Any],
    dest_path: str,
    token: str = "",
    progress_cb: Optional[Callable[[int, int, float], None]] = None,
    cancel_event=None,
    anonymous: bool = False,
) -> Tuple[bool, Optional[str]]:
    """Download a GitHub Release asset. `anonymous=True` never sends a token (public downloads)."""
    tok = "" if anonymous else (token or get_github_token()).strip()
    target_url = asset.get("url") if tok and asset.get("url") else (asset.get("browser_download_url") or asset.get("url"))
    if not target_url:
        return False, "Missing asset download URL."

    accept = "application/octet-stream" if "api.github.com" in target_url else "*/*"
    opener = urllib.request.build_opener(_StripAuthRedirectHandler())
    req = urllib.request.Request(target_url, headers=_build_headers(tok, accept=accept))

    tmp_path = dest_path + ".part"
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    expected_size = int(asset.get("size") or 0)

    try:
        with opener.open(req, timeout=30.0) as resp:
            total = int(resp.headers.get("Content-Length") or expected_size or 0)
            done = 0
            t0 = time.monotonic()
            with open(tmp_path, "wb") as out_f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("CANCELLED")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    done += len(chunk)
                    elapsed = max(0.05, time.monotonic() - t0)
                    speed_mbs = (done / (1024 * 1024)) / elapsed
                    if progress_cb:
                        progress_cb(done, total, speed_mbs)
        if os.path.exists(dest_path):
            os.remove(dest_path)
        os.replace(tmp_path, dest_path)
        return True, None
    except Exception as e:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        if str(e) == "CANCELLED":
            return False, "Download cancelled."
        return False, str(e)


def _find_checksum_asset(assets: List[Dict[str, Any]], asset_name: str) -> Optional[Dict[str, Any]]:
    """Locate a matching .sha256 sidecar or SHA256SUMS manifest asset in release assets."""
    if not assets or not asset_name:
        return None
    by_lower = {a.get("name", "").lower(): a for a in assets if a.get("name")}
    target_low = asset_name.lower()
    for candidate in (
        f"{target_low}.sha256",
        f"{target_low}.sha256sum",
        "sha256sums.txt",
        "sha256sums",
        "checksums.txt",
        "checksums.sha256",
    ):
        if candidate in by_lower:
            return by_lower[candidate]
    return None


def sha256_file(path: str) -> str:
    """Compute lowercase SHA-256 hex digest of a local file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _parse_sha256_text(text: str, asset_name: str) -> Optional[str]:
    """Extract expected 64-hex SHA-256 for asset_name from a .sha256 or SHA256SUMS body."""
    target_base = _norm_asset_name(asset_name)
    hashes_only = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+[*]?(.+)$", line)
        if m:
            digest = m.group(1).lower()
            listed_name = _norm_asset_name(m.group(2).strip().strip("\"'"))
            if listed_name == target_base:
                return digest
            continue
        m_bare = re.fullmatch(r"[0-9a-fA-F]{64}", line)
        if m_bare:
            hashes_only.append(line.lower())
    if len(hashes_only) == 1:
        return hashes_only[0]
    return None


def _asset_digest_sha256(asset: Dict[str, Any]) -> Optional[str]:
    """Return the SHA-256 hex GitHub computed for a release asset (`digest: "sha256:<hex>"`), if present."""
    digest = str((asset or {}).get("digest") or "").strip().lower()
    if digest.startswith("sha256:"):
        hex_part = digest[len("sha256:"):]
        if re.fullmatch(r"[0-9a-f]{64}", hex_part):
            return hex_part
    return None


def fetch_expected_sha256(
    release: Dict[str, Any],
    asset_name: str,
    token: str = "",
    timeout: float = 12.0,
) -> Tuple[Optional[str], Optional[str]]:
    """Fetch and parse expected SHA-256 for asset_name from release checksum assets or release notes."""
    rel = release or {}
    assets = rel.get("assets", []) or []
    cs_asset = _find_checksum_asset(assets, asset_name)
    if cs_asset:
        tok = (token or get_github_token()).strip()
        target_url = (
            cs_asset.get("url")
            if tok and cs_asset.get("url")
            else (cs_asset.get("browser_download_url") or cs_asset.get("url"))
        )
        if not target_url:
            return None, f"Checksum asset '{cs_asset.get('name', '')}' has no download URL."
        accept = "application/octet-stream" if "api.github.com" in target_url else "*/*"
        opener = urllib.request.build_opener(_StripAuthRedirectHandler())
        req = urllib.request.Request(target_url, headers=_build_headers(tok, accept=accept))
        try:
            with opener.open(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except Exception as e:
            return None, f"Failed to fetch SHA-256 checksum ({e})."
        parsed = _parse_sha256_text(text, asset_name)
        if not parsed:
            return None, f"No SHA-256 entry for {asset_name} in {cs_asset.get('name', 'checksum asset')}."
        return parsed, None

    # Fallback: explicit `<sha256> <asset_name>` line in release body if published there
    parsed_body = _parse_sha256_text(rel.get("body", "") or "", asset_name)
    if parsed_body:
        return parsed_body, None
    return None, f"No SHA-256 checksum published for {asset_name}."


def verify_downloaded_asset(
    release: Optional[Dict[str, Any]],
    asset: Dict[str, Any],
    file_path: str,
    token: str = "",
    timeout: float = 12.0,
) -> Tuple[bool, Optional[str]]:
    """Verify downloaded file size (if present) and SHA-256 digest against release metadata."""
    if not file_path or not os.path.isfile(file_path):
        return False, "Downloaded file not found for verification."
    expected_size = int(asset.get("size") or 0)
    actual_size = os.path.getsize(file_path)
    if expected_size > 0 and actual_size != expected_size:
        return False, f"Downloaded file size mismatch (expected {expected_size} B, got {actual_size} B)."

    asset_name = asset.get("name") or os.path.basename(file_path)
    # Primary source: the digest GitHub computes for every uploaded release asset.
    # Fallback: SHA256SUMS.txt / .sha256 sidecar / release notes (older releases, non-GitHub mirrors).
    expected_sha = _asset_digest_sha256(asset)
    if not expected_sha:
        expected_sha, err = fetch_expected_sha256(release or {}, asset_name, token=token, timeout=timeout)
        if not expected_sha:
            return False, err or f"SHA-256 verification unavailable for {asset_name}."

    actual_sha = sha256_file(file_path)
    if actual_sha != expected_sha.lower():
        return False, f"SHA-256 mismatch for {asset_name} (expected {expected_sha[:12]}..., got {actual_sha[:12]}...)."
    return True, actual_sha


def launch_downloaded_update(downloaded_path: str, current_exe_path: str = "") -> Tuple[bool, str]:
    """
    Execute the downloaded update:
      - Setup EXE: launches via os.startfile (proper UAC ShellExecute) so caller can exit.
      - Standalone EXE: writes a temporary batch helper to replace current_exe_path and relaunch.
    """
    if not downloaded_path or not os.path.exists(downloaded_path):
        return False, "Downloaded file not found."

    name_low = os.path.basename(downloaded_path).lower()
    if "setup" in name_low or not getattr(sys, "frozen", False):
        try:
            os.startfile(downloaded_path)
            return True, "setup"
        except Exception as e:
            return False, str(e)

    target_exe = current_exe_path or sys.executable
    bat_path = os.path.join(tempfile.gettempdir(), "toyota_self_update.bat")
    bat_code = f"""@echo off
chcp 65001 >nul
timeout /t 2 /nobreak >nul
set /a tries=0
:RETRY
move /y "{downloaded_path}" "{target_exe}" >nul 2>&1
if errorlevel 1 (
    set /a tries+=1
    if %tries% geq 15 goto FAIL
    timeout /t 1 /nobreak >nul
    goto :RETRY
)
start "" "{target_exe}"
:FAIL
del "%~f0"
"""
    try:
        with open(bat_path, "w", encoding="utf-8") as bf:
            bf.write(bat_code)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(["cmd.exe", "/c", bat_path], creationflags=flags)
        return True, "portable"
    except Exception as e:
        return False, str(e)
