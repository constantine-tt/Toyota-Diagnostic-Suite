"""
GPRS.gr (Skytrack) API Client & Automatic GPS History Downloader
Supports:
  1. GPRS.gr Web Session API (POST /func/fn_connect.php & GET /func/fn_export.php)
  2. GPRS API V1 Specification (POST /server/api/login.php & /server/api/service.php)
  3. GPS-server.net REST API fallback (GET/POST /api/api.php?api=user&ver=1.0&key=...)

Converts telemetry directly into the exact CSV format expected by toyota_analyzer.py.
100% Python Standard Library (no pip dependencies required).
"""

import os
import sys
import csv
import json
import ssl
import uuid
import ipaddress
import urllib.request
import urllib.parse
import http.cookiejar
from datetime import datetime, timedelta
from toyota_app_log import get_logger

log = get_logger("gps")


def get_base_dir():
    """Επιστρέφει τον ριζικό φάκελο δεδομένων της εφαρμογής (όχι το προσωρινό _MEIPASS)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    grandparent = os.path.dirname(parent)
    if os.path.basename(here).lower() == "src" and os.path.basename(parent).lower() == "desktop":
        repo_data = os.path.join(grandparent, "data")
        if os.path.isdir(repo_data):
            return repo_data
        return grandparent
    if os.path.exists(r"C:\OBD"):
        return r"C:\OBD"
    return here


def get_config_path():
    base = get_base_dir()
    tpl_dir = os.path.join(base, "templates")
    os.makedirs(tpl_dir, exist_ok=True)
    return os.path.join(tpl_dir, "gps_api_config.json")


def _get_env_path():
    """Returns path to .env file (in data dir / next to executable)."""
    return os.path.join(get_base_dir(), ".env")


def _load_dotenv():
    """
    Minimal stdlib .env loader (no external packages needed).
    Reads KEY=VALUE lines; ignores comments (#) and blank lines.
    Returns a dict of the parsed values.
    """
    env_path = _get_env_path()
    candidates = [env_path]
    # Compatibility fallback for repo root .env when running from desktop/src
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    if os.path.basename(here).lower() == "src" and os.path.basename(parent).lower() == "desktop":
        root_env = os.path.join(os.path.dirname(parent), ".env")
        if root_env not in candidates:
            candidates.insert(0, root_env)

    result = {}
    for p in candidates:
        if not os.path.exists(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    result[key] = value
        except Exception:
            pass
    return result


def _save_dotenv(key_values: dict):
    """
    Writes (or updates) key=value pairs in the .env file.
    Preserves comments and unrelated keys that already exist.
    """
    env_path = _get_env_path()
    existing_lines = []
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                existing_lines = f.readlines()
        except Exception:
            pass

    written_keys = set()
    new_lines = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in key_values:
            new_lines.append(f"{key}={key_values[key]}\n")
            written_keys.add(key)
        else:
            new_lines.append(line)

    # Append any new keys not yet in the file
    for key, value in key_values.items():
        if key not in written_keys:
            new_lines.append(f"{key}={value}\n")

    # Atomic write: never truncate the live .env. A crash/power loss during the
    # write leaves the previous file intact instead of a half-written credentials file.
    tmp_path = env_path + ".tmp"
    try:
        parent = os.path.dirname(env_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, env_path)
        return True
    except Exception as e:
        log.warning(".env save failed (%s); existing file left untouched", e)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False


def load_gps_config():
    """
    Load GPS config with the following priority (highest wins):
      1. .env file (GPS_* keys)       ← secrets live here
      2. templates/gps_api_config.json ← non-secret preferences (base_url, object_name)
      3. Built-in defaults             ← fallback
    Credentials from .env are NEVER written back into the JSON config.
    """
    env = _load_dotenv()
    path = get_config_path()

    cfg = {
        "base_url": "https://gprs.gr",
        "username": "",
        "password": "",
        "api_token": "",
        "imei": "",
        "object_name": "",
    }

    # Layer 2: JSON config (non-secret prefs like base_url, object_name)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    cfg.update(data)
        except Exception:
            pass

    # Layer 1: .env overrides (highest priority, including secrets)
    if env.get("GPS_BASE_URL"):
        cfg["base_url"] = env["GPS_BASE_URL"]
    if env.get("GPS_USERNAME"):
        cfg["username"] = env["GPS_USERNAME"]
    if env.get("GPS_PASSWORD"):
        cfg["password"] = env["GPS_PASSWORD"]
    if env.get("GPS_API_TOKEN"):
        cfg["api_token"] = env["GPS_API_TOKEN"]
    if env.get("GPS_IMEI"):
        cfg["imei"] = env["GPS_IMEI"]
    if env.get("GPS_OBJECT_NAME"):
        cfg["object_name"] = env["GPS_OBJECT_NAME"]

    return cfg


def save_gps_config(cfg):
    """
    Persist GPS config.
    - Credentials (username, password, api_token, imei) → .env file
    - Non-secret preferences (base_url, object_name)    → JSON config
    Credentials are REMOVED from the JSON file on every save.
    """
    # Save credentials to .env
    _save_dotenv({
        "GPS_BASE_URL": cfg.get("base_url", "https://gprs.gr"),
        "GPS_USERNAME": cfg.get("username", ""),
        "GPS_PASSWORD": cfg.get("password", ""),
        "GPS_API_TOKEN": cfg.get("api_token", ""),
        "GPS_IMEI": cfg.get("imei", ""),
        "GPS_OBJECT_NAME": cfg.get("object_name", ""),
    })

    # Save only non-secret prefs to JSON (strip credentials)
    json_cfg = {
        "base_url": cfg.get("base_url", "https://gprs.gr"),
        "username": "",
        "password": "",
        "api_token": "",
        "imei": "",
        "object_name": cfg.get("object_name", ""),
    }
    path = get_config_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(json_cfg, f, indent=2, ensure_ascii=False)


def encode_multipart_formdata(fields):
    """Κωδικοποιεί λεξικό σε multipart/form-data για το GPRS API V1."""
    boundary = f"----GprsBoundary{uuid.uuid4().hex}"
    body = bytearray()
    for key, value in fields.items():
        if value is None:
            continue
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        body.extend(f"{value}\r\n".encode("utf-8"))
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    content_type = f"multipart/form-data; boundary={boundary}"
    return content_type, bytes(body)


def get_obd_log_time_window(obd_csv_path, margin_minutes=5):
    """
    Διαβάζει το πρώτο και το τελευταίο timestamp ενός OBD CSV log
    ώστε να ζητήσουμε από το gprs.gr ΑΚΡΙΒΩΣ την ίδια ώρα διαδρομής.
    """
    timestamps = []
    with open(obd_csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        sample = f.read(8192)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(f, dialect=dialect)
        for row in reader:
            ts_str = str(row.get("timestamp") or "").strip()
            if ts_str:
                clean_ts = ts_str.replace("Z", "").replace("T", " ")
                for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
                    try:
                        dt = datetime.strptime(clean_ts, fmt)
                        timestamps.append(dt)
                        break
                    except ValueError:
                        pass
                else:
                    try:
                        dt = datetime.fromisoformat(clean_ts)
                        timestamps.append(dt)
                    except Exception:
                        pass
    if not timestamps:
        now = datetime.now()
        return now - timedelta(hours=2), now
    start_dt = min(timestamps) - timedelta(minutes=margin_minutes)
    end_dt = max(timestamps) + timedelta(minutes=margin_minutes)
    return start_dt, end_dt


def get_preset_time_window(preset="today"):
    """
    Επιστρέφει (start_dt, end_dt) για τα γνωστά χρονικά πρότυπα:
      - 'today': Σήμερα (00:00:00 - 23:59:59)
      - 'yesterday': Χθες (00:00:00 - 23:59:59)
      - 'last7days': Τελευταίες 7 Ημέρες
      - 'this_month': Από 1η του τρέχοντος μήνα έως τώρα
    """
    now = datetime.now()
    if preset == "today":
        start_dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_dt = now.replace(hour=23, minute=59, second=59, microsecond=0)
    elif preset == "yesterday":
        yest = now - timedelta(days=1)
        start_dt = yest.replace(hour=0, minute=0, second=0, microsecond=0)
        end_dt = yest.replace(hour=23, minute=59, second=59, microsecond=0)
    elif preset == "last7days":
        start_dt = (now - timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0)
        end_dt = now.replace(second=59, microsecond=0)
    elif preset == "this_month":
        start_dt = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end_dt = now.replace(second=59, microsecond=0)
    else:
        start_dt = now - timedelta(hours=2)
        end_dt = now
    return start_dt, end_dt


def _is_local_host(host: str) -> bool:
    """Return True for loopback / private-network hosts that may safely use plain HTTP."""
    h = (host or "").strip().lower()
    if not h:
        return False
    if h == "localhost" or h.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def normalize_base_url(base_url: str, default: str = "https://gprs.gr") -> str:
    """Normalize a GPS platform base URL.

    Adds ``https://`` when no scheme is given, strips the trailing ``/`` and
    upgrades plain ``http://`` to ``https://`` for public hosts so credentials
    and API tokens are never sent unencrypted. Local/private hosts keep HTTP
    (useful for self-hosted servers on a LAN).
    """
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return default
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "http" and not _is_local_host(parsed.hostname or ""):
        url = "https://" + url[len("http://"):]
    return url


def mask_api_key(key: str) -> str:
    """Mask the middle characters of an API key with asterisks for UI display.

    Short keys are masked aggressively so the field never reveals most of a
    low-entropy token (e.g. ``123456`` -> ``1****6``).
    """
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 4:
        return "*" * len(k)
    if len(k) <= 8:
        return k[0] + "*" * (len(k) - 2) + k[-1]
    return k[:4] + "*" * (len(k) - 8) + k[-4:]


class GprsGrClient:
    def __init__(self, base_url="https://gprs.gr", username="", password="", api_token=""):
        self.base_url = normalize_base_url(base_url)
        self.host_label = urllib.parse.urlparse(self.base_url).netloc or self.base_url
        self.username = (username or "").strip()
        self.password = password or ""
        self.api_token = (api_token or "").strip()
        self.bearer_token = None
        self.is_web_logged_in = False
        self._last_web_error = None

        self.ctx = ssl.create_default_context()
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self.ctx),
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self.opener.addheaders = [
            ("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        ]

    # ─────────────────────────────────────────────────────────────────────────
    # METHOD 1: GPRS.GR PRODUCTION WEB SESSION (fn_connect.php / fn_export.php)
    # ─────────────────────────────────────────────────────────────────────────
    def login_web(self):
        """
        Εκτελεί login στην ενεργή πλατφόρμα gprs.gr μέσω του web endpoint:
        POST https://gprs.gr/func/fn_connect.php (cmd=login)
        """
        if self.is_web_logged_in:
            self._last_web_error = None
            return True
        if not self.username or not self.password:
            self._last_web_error = f"Missing username or password for {self.host_label} web login."
            return False

        url = f"{self.base_url}/func/fn_connect.php"
        login_params = {
            "cmd": "login",
            "username": self.username,
            "password": self.password,
            "remember_me": "true",
            "mobile": "false",
            "referer": "false"
        }
        data = urllib.parse.urlencode(login_params).encode("utf-8")
        req = urllib.request.Request(url, data=data)
        req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")

        try:
            with self.opener.open(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="ignore").strip()
                upper = raw.upper()
                if "LOGIN_TRACKING" in raw and "INCORRECT" not in upper and "ERROR" not in upper:
                    self.is_web_logged_in = True
                    self._last_web_error = None
                    return True
                if "INCORRECT" in upper:
                    self._last_web_error = f"Incorrect username or password for {self.host_label}."
                elif raw:
                    self._last_web_error = f"Unexpected web login response: {raw[:120]}"
                else:
                    self._last_web_error = f"Empty web login response from {self.host_label}."
        except Exception as e:
            self._last_web_error = f"Web login request failed: {e}"
            log.debug("GPS web login failed: %s", e)
        return False

    def fetch_objects_web(self):
        """Ανάκτηση λίστας οχημάτων μέσω func/fn_settings.objects.php."""
        if not self.login_web():
            return []

        url = f"{self.base_url}/func/fn_settings.objects.php"
        data = urllib.parse.urlencode({"cmd": "load_object_data"}).encode("utf-8")
        req = urllib.request.Request(url, data=data)
        req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")

        devices = []
        try:
            with self.opener.open(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="ignore").strip()
                if raw and raw.startswith("{"):
                    obj_dict = json.loads(raw)
                    for imei_str, info in obj_dict.items():
                        if isinstance(info, dict):
                            devices.append({
                                "name": str(info.get("name") or imei_str),
                                "imei": str(imei_str),
                                "active": str(info.get("active", "true"))
                            })
        except Exception:
            pass
        return devices

    def download_history_web_csv(self, target_imei, target_name, dtf, dtt, out_csv_path):
        """
        Κατεβάζει απευθείας το πλήρες CSV τηλεμετρίας από το επίσημο web endpoint εξαγωγής:
        GET https://gprs.gr/func/fn_export.php?format=history_csv&imei={imei}&name={name}&dtf={dtf}&dtt={dtt}
        """
        if not self.login_web():
            return None

        params = {
            "format": "history_csv",
            "imei": target_imei,
            "name": target_name or "",
            "dtf": dtf,
            "dtt": dtt
        }
        url = f"{self.base_url}/func/fn_export.php?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url)

        try:
            with self.opener.open(req, timeout=30) as resp:
                if resp.status == 200:
                    csv_bytes = resp.read()
                    text_sample = csv_bytes[:200].decode("utf-8", errors="ignore").strip()
                    lower_sample = text_sample.lower()
                    if "dt,lat,lng" in lower_sample or "dt,lat,lon" in lower_sample:
                        with open(out_csv_path, "wb") as f:
                            f.write(csv_bytes)
                        rows_count = max(0, len(csv_bytes.splitlines()) - 1)
                        self._last_web_error = None
                        return rows_count
                    if not csv_bytes:
                        self._last_web_error = (
                            f"{self.host_label} returned an empty export for IMEI '{target_imei}' "
                            "(check that the 15-digit IMEI belongs to this account)."
                        )
                    else:
                        self._last_web_error = f"Unexpected export response from {self.host_label}: {text_sample[:120]}"
                else:
                    self._last_web_error = f"Web export returned HTTP {resp.status}."
        except Exception as e:
            self._last_web_error = f"Web export request failed: {e}"
            log.debug("GPS web export failed: %s", e)
        return None

    # ─────────────────────────────────────────────────────────────────────────
    # METHOD 2: GPRS API V1 (login.php / service.php)
    # ─────────────────────────────────────────────────────────────────────────
    def login_v1(self):
        """
        Εκτελεί Login σύμφωνα με το GPRS API V1 Specification:
        POST https://<base_url>/server/api/login.php
        """
        if not self.username or not self.password:
            return None

        candidates = [
            f"{self.base_url}/server/api/login.php",
            f"{self.base_url}/api/login.php",
        ]
        last_err = None
        for url in candidates:
            try:
                fields = {
                    "cmd": "login",
                    "username": self.username,
                    "password": self.password
                }
                c_type, body = encode_multipart_formdata(fields)
                req = urllib.request.Request(url, data=body)
                req.add_header("Content-Type", c_type)

                with self.opener.open(req, timeout=15) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore").strip()
                    if "INCORRECT CREDENTIALS" in raw.upper():
                        raise RuntimeError("GPRS API V1: Εσφαλμένα στοιχεία εισόδου (INCORRECT CREDENTIALS).")
                    data = json.loads(raw)
                    token = data.get("token")
                    if token:
                        self.bearer_token = token
                        return token
            except Exception as e:
                last_err = e

        if last_err:
            raise last_err
        return None

    def call_service_v1(self, cmd, extra_fields=None):
        """
        Εκτελεί αίτημα στο service.php σύμφωνα με το GPRS API V1:
        POST https://<base_url>/server/api/service.php
        Authorization: Bearer <token>
        """
        token = self.bearer_token
        if not token:
            if self.username and self.password:
                try:
                    token = self.login_v1()
                except Exception:
                    token = None
            if not token:
                token = self.api_token

        if not token:
            raise ValueError("Λείπει το Token ή τα Username/Password του GPRS API.")

        candidates = [
            f"{self.base_url}/server/api/service.php",
            f"{self.base_url}/api/service.php",
        ]
        fields = {
            "cmd": cmd,
            "api": "v1",
            "mobile_access": "true"
        }
        if extra_fields:
            fields.update(extra_fields)

        c_type, body = encode_multipart_formdata(fields)
        last_err = None

        for url in candidates:
            try:
                req = urllib.request.Request(url, data=body)
                req.add_header("Content-Type", c_type)
                req.add_header("Authorization", f"Bearer {token}")

                with self.opener.open(req, timeout=20) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore").strip()
                    if "INCORRECT CREDENTIALS" in raw.upper():
                        raise RuntimeError("GPRS API: Μη έγκυρο ή ληγμένο token (INCORRECT CREDENTIALS).")

                    data = json.loads(raw)
                    return data
            except Exception as e:
                last_err = e

        if last_err:
            raise last_err
        return None

    # ─────────────────────────────────────────────────────────────────────────
    # METHOD 3: REST API & GPS-SERVER FALLBACK
    # ─────────────────────────────────────────────────────────────────────────
    def _api_request(self, cmd_str):
        """Κλήση του GPS-server REST API με το API Token (key)."""
        token = self.api_token or self.bearer_token
        if not token:
            raise ValueError("Λείπει το API Token του gprs.gr.")

        params = {
            "api": "user",
            "ver": "1.0",
            "key": token,
            "cmd": cmd_str
        }
        candidates = [
            f"{self.base_url}/api/api.php?{urllib.parse.urlencode(params)}",
            f"{self.base_url}/server/api/api.php?{urllib.parse.urlencode(params)}",
        ]
        last_err = None

        for url in candidates:
            try:
                req = urllib.request.Request(url)
                if self.username and self.password:
                    req.add_header("X-Username", self.username)
                if token:
                    req.add_header("Authorization", f"Bearer {token}")

                with self.opener.open(req, timeout=25) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore").strip()
                    if not raw or raw.lower() == "false":
                        return []
                    if raw.upper().startswith("ERROR"):
                        raise RuntimeError(f"GPRS.gr API απάντησε: {raw}")
                    stripped = raw.lstrip().lower()
                    if stripped.startswith(("<!--<", "<?", "<html", "<!doctype")):
                        raise RuntimeError("REST API endpoint returned PHP/HTML instead of JSON (disabled on server).")
                    data = json.loads(raw)
                    if isinstance(data, dict) and "error" in data:
                        raise RuntimeError(f"GPRS.gr API σφάλμα: {data['error']}")
                    return data
            except Exception as e:
                last_err = e

        if last_err:
            raise last_err
        return []

    # ─────────────────────────────────────────────────────────────────────────
    # PUBLIC HIGH-LEVEL INTERFACE
    # ─────────────────────────────────────────────────────────────────────────
    def fetch_objects(self):
        """Επιστρέφει τη λίστα συσκευών (Όνομα, IMEI) από τον λογαριασμό."""
        devices = []
        errors = []

        # 1. Πρώτη και κύρια επιλογή: Production Web Session
        try:
            web_devs = self.fetch_objects_web()
            if web_devs:
                devices.extend(web_devs)
            elif self.username and self.password and not self.is_web_logged_in:
                errors.append(self._last_web_error or "Web login failed (check username/password).")
        except Exception as e:
            log.debug("GPS web fetch_objects failed: %s", e)
            errors.append(f"Web: {e}")

        # 2. Προσπάθεια μέσω GPRS API V1 Service
        if not devices:
            try:
                v1_data = self.call_service_v1("load_user_maintenance_list")
                if isinstance(v1_data, dict) and v1_data.get("success"):
                    d_list = v1_data.get("data") or []
                    for grp in d_list:
                        if isinstance(grp, dict):
                            for sub_k in ("past_due", "upcoming", "open"):
                                for item in grp.get(sub_k, []):
                                    if isinstance(item, dict) and item.get("imei"):
                                        imei_val = str(item.get("imei"))
                                        name_val = str(item.get("object_name") or item.get("name") or imei_val)
                                        if not any(d["imei"] == imei_val for d in devices):
                                            devices.append({"name": name_val, "imei": imei_val, "active": "true"})
            except Exception as e:
                errors.append(f"V1: {e}")

        # 3. Fallback μέσω GPS-server.net REST USER_GET_OBJECTS
        if not devices:
            try:
                data = self._api_request("USER_GET_OBJECTS")
                if isinstance(data, dict):
                    for k in ("objects", "data", "items", "devices"):
                        if k in data and isinstance(data[k], (list, dict)):
                            data = data[k]
                            break

                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict):
                            devices.append({
                                "name": str(item.get("name", "")),
                                "imei": str(item.get("imei", "")),
                                "active": str(item.get("active", "true"))
                            })
                elif isinstance(data, dict):
                    for imei_key, item in data.items():
                        if isinstance(item, dict):
                            devices.append({
                                "name": str(item.get("name", imei_key)),
                                "imei": str(item.get("imei", imei_key)),
                                "active": str(item.get("active", "true"))
                            })
            except Exception as e:
                errors.append(f"REST: {e}")

        if not devices and errors:
            raise RuntimeError("GPRS.gr fetch_objects failed: " + " | ".join(errors))

        return devices

    def resolve_imei(self, preferred_imei="", preferred_name=""):
        """Βρίσκει αυτόματα το IMEI του οχήματος (βάσει ονόματος αντικειμένου) αν δεν έχει δοθεί."""
        if preferred_imei and preferred_imei.strip().isdigit() and len(preferred_imei.strip()) >= 10:
            return preferred_imei.strip()
        devices = self.fetch_objects()
        if not devices:
            raise RuntimeError("No GPS devices found in account and no IMEI specified.")
        p_name = (preferred_name or "").lower().strip()
        for d in devices:
            d_name = d.get("name", "").lower()
            if p_name and p_name in d_name:
                return d["imei"]
        return devices[0]["imei"]

    def download_history_to_csv(self, start_dt, end_dt, imei="", object_name="", out_csv_path=None):
        """
        Κατεβάζει το ιστορικό από το gprs.gr για το διάστημα [start_dt, end_dt]
        και το αποθηκεύει σε CSV συμβατό 100% με το toyota_analyzer.py.
        """
        target_imei = self.resolve_imei(imei, object_name)
        dtf = start_dt.strftime("%Y-%m-%d %H:%M:%S")
        dtt = end_dt.strftime("%Y-%m-%d %H:%M:%S")

        if not out_csv_path:
            base = get_base_dir()
            gps_dir = os.path.join(base, "gps")
            os.makedirs(gps_dir, exist_ok=True)
            safe_start = start_dt.strftime("%Y-%m-%d %H_%M_%S")
            safe_end = end_dt.strftime("%Y-%m-%d %H_%M_%S")
            out_csv_path = os.path.join(gps_dir, f"{object_name or 'gps_track'} {safe_start}-{safe_end}.csv")

        # 1. Πρώτη και ταχύτερη μέθοδος: Direct Web CSV Export (επιστρέφει ακριβώς το format της Teltonika)
        count = self.download_history_web_csv(target_imei, object_name, dtf, dtt, out_csv_path)
        if count is not None:
            return out_csv_path, count

        if self.is_web_logged_in:
            web_devs = self.fetch_objects_web()
            if web_devs and not any(d.get("imei") == target_imei for d in web_devs):
                avail = ", ".join(f"{d.get('name', '?')} ({d.get('imei', '?')})" for d in web_devs)
                raise RuntimeError(
                    f"IMEI '{target_imei}' was not found in your {self.host_label} account. "
                    f"Available devices: {avail}"
                )

        errors = []
        if self._last_web_error:
            errors.append(f"Web: {self._last_web_error}")

        # 2. Fallback: REST API OBJECT_GET_MESSAGES
        cmd = f"OBJECT_GET_MESSAGES,{target_imei},{dtf},{dtt}"
        raw_msgs = None
        try:
            raw_msgs = self._api_request(cmd)
        except Exception as e:
            errors.append(f"REST: {e}")
            raw_msgs = None

        # 3. Fallback: V1 Service object messages / JSON report (never HTML)
        if not raw_msgs:
            try:
                rep_data = self.call_service_v1("generate_user_report", {
                    "name": f"telemetry_{target_imei}",
                    "type": "general_merged",
                    "format": "json",
                    "imei": target_imei,
                    "dtf": dtf,
                    "dtt": dtt,
                    "condensed": "false",
                    "show_coordinates": "true"
                })
                if rep_data and isinstance(rep_data, dict) and rep_data.get("success"):
                    candidate = rep_data.get("data")
                    if isinstance(candidate, (list, dict)):
                        raw_msgs = candidate
                elif isinstance(rep_data, dict) and not rep_data.get("success"):
                    msg = rep_data.get("message") or rep_data.get("error") or "request unsuccessful"
                    errors.append(f"V1: {msg}")
            except Exception as e:
                errors.append(f"V1: {e}")

        if raw_msgs is None and errors:
            raise RuntimeError("Failed to download GPS history: " + " | ".join(errors))

        # Unwrap potential envelope objects
        if isinstance(raw_msgs, dict):
            for k in ("messages", "data", "result", "items"):
                if k in raw_msgs and isinstance(raw_msgs[k], (list, dict)):
                    raw_msgs = raw_msgs[k]
                    break

        msg_list = raw_msgs.values() if isinstance(raw_msgs, dict) else (raw_msgs or [])

        rows_written = 0
        with open(out_csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["dt", "lat", "lng", "altitude", "angle", "speed", "params"])

            for m in msg_list:
                if isinstance(m, (list, tuple)) and len(m) >= 6:
                    dt_val, lat, lng, alt, ang, spd = m[0], m[1], m[2], m[3], m[4], m[5]
                    p_raw = m[6] if len(m) > 6 else {}
                elif isinstance(m, dict):
                    dt_val = m.get("dt") or m.get("timestamp") or m.get("time") or m.get("fixtime")
                    lat = m.get("lat") if "lat" in m else m.get("latitude", 0)
                    lng = m.get("lng") if "lng" in m else m.get("lon", m.get("longitude", 0))
                    alt = m.get("altitude") if "altitude" in m else m.get("alt", 0)
                    ang = m.get("angle") if "angle" in m else m.get("course", m.get("heading", 0))
                    spd = m.get("speed") if "speed" in m else m.get("spd", 0)
                    p_raw = m.get("params", {})
                    if not p_raw:
                        skip_keys = {
                            "dt", "timestamp", "time", "fixtime", "lat", "latitude",
                            "lng", "lon", "longitude", "altitude", "alt", "angle",
                            "course", "heading", "speed", "spd", "params"
                        }
                        extras = {k: v for k, v in m.items() if k.lower() not in skip_keys}
                        if extras:
                            p_raw = extras
                else:
                    continue

                if isinstance(p_raw, dict):
                    params_str = ", ".join(f"{k}={v}" for k, v in p_raw.items())
                elif isinstance(p_raw, (list, tuple)):
                    params_str = ", ".join(str(x) for x in p_raw)
                else:
                    params_str = str(p_raw or "")

                writer.writerow([dt_val, lat, lng, alt, ang, spd, params_str])
                rows_written += 1

        return out_csv_path, rows_written
