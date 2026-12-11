"""
Toyota Unified Diagnostic Adapter Manager (Xhorse Mini VCI & Comma Panda)
==========================================================================
Provides unified hardware management and device switching:
- Adapter Types:
    [1] Xhorse Mini VCI (J2534 PassThru via MVCI32.dll) - Supports K-Line & High-Speed CAN.
    [2] Comma Panda (Direct USB CAN / Openpilot hardware) - Supports High-Speed CAN.
- Driver Verification & 1-Click Installers:
    - Xhorse: Checks Windows Registry & DLL, executes INSTALL_XHORSE_DRIVER.bat.
    - Comma Panda: Checks USB device & Python panda package, runs 1-click pip/WinUSB setup.
- Hardware Abstraction: Uniform connect(), disconnect(), send(), recv() across protocols.
"""

import os
import sys
import json
import time
from collections import deque
import winreg
import ctypes
import subprocess
import threading
import importlib.util
from datetime import datetime
from typing import Dict, Optional, Tuple, Any
from toyota_app_log import get_logger

log = get_logger("adapter")

ADAPTER_XHORSE = "xhorse"
ADAPTER_PANDA = "panda"

ADAPTER_LABELS = {
    ADAPTER_XHORSE: "OBD",
    ADAPTER_PANDA: "OBD/CAN",
}


def adapter_type_from_label(label: str) -> str:
    """Resolve internal adapter key ('xhorse' or 'panda') from a display label."""
    txt = (label or "").strip().lower()
    if txt == ADAPTER_LABELS[ADAPTER_PANDA].lower() or "can" in txt or "panda" in txt:
        return ADAPTER_PANDA
    return ADAPTER_XHORSE

# J2534 Protocols
PROTOCOL_ISO9141 = 3
PROTOCOL_ISO14230 = 4
PROTOCOL_ISO15765 = 6
ISO9141 = PROTOCOL_ISO9141   # K-Line / KWP2000
ISO14230 = PROTOCOL_ISO14230
CAN_PROTOCOL = 5             # Raw CAN (ISO 11898)
ISO15765 = PROTOCOL_ISO15765 # CAN with Hardware ISO-TP framing (ISO 15765-2)

PASS_FILTER = 1
FLOW_CONTROL_FILTER = 3
IOCTL_GET_CONFIG = 0x01
IOCTL_SET_CONFIG = 0x02
IOCTL_READ_VBATT = 0x03
IOCTL_FIVE_BAUD_INIT = 0x04
IOCTL_FAST_INIT = 0x05
IOCTL_CLEAR_TX_BUFFER = 0x07
IOCTL_CLEAR_RX_BUFFER = 0x08
FIVE_BAUD_INIT = IOCTL_FIVE_BAUD_INIT
CLEAR_RX_BUFFER = IOCTL_CLEAR_RX_BUFFER

CFG_DATA_RATE = 0x01
CFG_P1_MAX = 0x07
CFG_P3_MIN = 0x0A
CFG_P4_MIN = 0x0C
CFG_W0 = 0x13
CFG_W1 = 0x14
CFG_W2 = 0x15
CFG_T1_MAX = 0x0E
CFG_T4_MAX = 0x12

# J2534 RxStatus indication/echo bits to filter out from received data frames
TX_MSG_TYPE = 0x00000001
START_OF_MESSAGE = 0x00000002
TX_INDICATION = 0x00000008
_SKIP_RX_STATUS = TX_MSG_TYPE | START_OF_MESSAGE | TX_INDICATION

# Standard Toyota CAN (Tx, Rx) ECU pairs for ISO 15765-2 Flow Control Filters
TOYOTA_ISO15765_PAIRS = [
    (0x7E0, 0x7E8),  # Engine & ECT
    (0x7E1, 0x7E9),  # Transmission
    (0x7E2, 0x7EA),  # Hybrid Control
    (0x750, 0x758),  # Main Body / Gateway
    (0x7B0, 0x7B8),  # ABS / VSC / TRC
    (0x7B1, 0x7B9),  # EPS / EMPS
    (0x7B3, 0x7BB),  # SRS Airbag
    (0x7C0, 0x7C8),  # Combination Meter
    (0x7C4, 0x7CC),  # Air Conditioning
]


def get_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


# ─────────────────────────────────────────────────────────────────────────────
# Έλεγχος & Εγκατάσταση Οδηγών (Driver Diagnostics & Installers)
# ─────────────────────────────────────────────────────────────────────────────

def check_xhorse_driver() -> Tuple[bool, str, str]:
    """
    Ελέγχει αν ο driver Xhorse MVCI32.dll είναι εγκατεστημένος και δηλωμένος στο μητρώο.
    Επιστρέφει: (is_ok: bool, dll_path: str, message: str)
    """
    reg_paths = [
        r"SOFTWARE\WOW6432Node\PassThruSupport.04.04",
        r"SOFTWARE\PassThruSupport.04.04",
    ]
    found_dll = None
    for base_path in reg_paths:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as key:
                i = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(key, i)
                        i += 1
                        if any(x in subkey_name.upper() for x in ["XHORSE", "MVCI", "TOYOTA"]):
                            with winreg.OpenKey(key, subkey_name) as subkey:
                                dll_path, _ = winreg.QueryValueEx(subkey, "FunctionLibrary")
                                if dll_path and os.path.isfile(dll_path):
                                    found_dll = dll_path
                                    break
                    except OSError:
                        break
            if found_dll:
                break
        except OSError:
            continue

    if not found_dll:
        bundle_dir = getattr(sys, "_MEIPASS", "")
        fallbacks = [
            r"C:\Program Files (x86)\XHorse Electronics\MVCI Driver for TOYOTA TIS\MVCI32.dll",
            os.path.join(bundle_dir, "xhorse_driver", "MVCI32.dll") if bundle_dir else None,
            os.path.join(get_base_dir(), "xhorse_driver", "MVCI32.dll"),
            r"C:\OBD\xhorse_driver\MVCI32.dll",
        ]
        for f in fallbacks:
            if f and os.path.isfile(f):
                found_dll = f
                break

    if found_dll:
        return True, found_dll, f"Ο οδηγός Xhorse J2534 είναι εγκατεστημένος ({os.path.basename(found_dll)})."
    return False, "", "Ο οδηγός Xhorse Mini VCI δεν βρέθηκε. Απαιτείται εγκατάσταση driver."


def get_cable_info_path() -> str:
    """Resolve path for templates/cable_info.json alongside vehicles_registry.json."""
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.join(os.path.dirname(sys.executable), "templates"))
    parent = os.path.dirname(here)
    grandparent = os.path.dirname(parent)
    if os.path.basename(here).lower() == "src" and os.path.basename(parent).lower() == "desktop":
        candidates.append(os.path.join(grandparent, "data", "templates"))
        candidates.append(os.path.join(parent, "templates"))
    candidates.extend([
        r"C:\ToyotaDiagnosticStudio\templates",
        r"C:\OBD\templates",
        os.path.join(here, "templates"),
    ])
    for tdir in candidates:
        fp = os.path.join(tdir, "cable_info.json")
        if os.path.isfile(fp):
            return fp
    tdir = candidates[0] if candidates else os.path.join(here, "templates")
    os.makedirs(tdir, exist_ok=True)
    return os.path.join(tdir, "cable_info.json")


def load_cable_info() -> Optional[Dict[str, Any]]:
    """Load saved J2534 cable hardware & protocol info if present."""
    fp = get_cable_info_path()
    if os.path.isfile(fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("protocols"):
                return data
        except Exception:
            pass
    return None


def save_cable_info(info: Dict[str, Any]) -> str:
    """Persist J2534 cable hardware & protocol info to templates/cable_info.json."""
    fp = get_cable_info_path()
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    return fp


def _inspect_j2534_registry() -> Tuple[str, str, str]:
    """Return (device_name, dll_path, reg_scopes_label) from PassThruSupport.04.04."""
    reg_paths = [
        ("32-bit", r"SOFTWARE\WOW6432Node\PassThruSupport.04.04"),
        ("64-bit", r"SOFTWARE\PassThruSupport.04.04"),
    ]
    found_name = ""
    found_dll = ""
    scopes = []
    for scope_lbl, base_path in reg_paths:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as key:
                i = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(key, i)
                        i += 1
                        if any(x in subkey_name.upper() for x in ("XHORSE", "MVCI", "TOYOTA")):
                            with winreg.OpenKey(key, subkey_name) as subkey:
                                try:
                                    name_val, _ = winreg.QueryValueEx(subkey, "Name")
                                except OSError:
                                    name_val = subkey_name
                                try:
                                    dll_val, _ = winreg.QueryValueEx(subkey, "FunctionLibrary")
                                except OSError:
                                    dll_val = ""
                                if not found_name:
                                    found_name = str(name_val or subkey_name)
                                if not found_dll and dll_val and os.path.isfile(dll_val):
                                    found_dll = dll_val
                                if scope_lbl not in scopes:
                                    scopes.append(scope_lbl)
                    except OSError:
                        break
        except OSError:
            continue
    scope_txt = " & ".join(scopes) if scopes else "Not registered"
    return found_name or "XHorse - MVCI", found_dll, scope_txt


def _detect_ftdi_serial_port() -> str:
    """Detect active FTDI/VCP USB serial port from Windows Registry."""
    ports = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    dev_name, port_name, _ = winreg.EnumValue(key, i)
                    i += 1
                    if "VCP" in str(dev_name).upper() or "FTDI" in str(dev_name).upper():
                        ports.append(f"USB Serial Port ({port_name}) (OK)")
                except OSError:
                    break
    except OSError:
        pass
    if ports:
        return ", ".join(ports)

    try:
        cmd = (
            'powershell -NoProfile -Command "Get-PnpDevice -Class Ports -PresentOnly -ErrorAction SilentlyContinue '
            '| Where-Object { $_.InstanceId -like \'*VID_0403*\' -or $_.FriendlyName -like \'*USB Serial Port*\' } '
            '| ForEach-Object { $_.FriendlyName + \' (\' + $_.Status + \')\' }"'
        )
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=4)
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if lines:
            return ", ".join(lines)
    except Exception:
        pass
    return "Not detected"


def _has_xhorse_j2534_registration() -> bool:
    """Return True if the Xhorse/MVCI J2534 driver is registered in Windows."""
    for base_path in (
        r"SOFTWARE\WOW6432Node\PassThruSupport.04.04",
        r"SOFTWARE\PassThruSupport.04.04",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as key:
                i = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(key, i)
                        i += 1
                        if any(x in subkey_name.upper() for x in ("XHORSE", "MVCI", "TOYOTA")):
                            return True
                    except OSError:
                        break
        except OSError:
            continue
    return False


def is_xhorse_cable_connected() -> bool:
    """Return True when the Xhorse J2534 driver is registered AND an FTDI/VCP port is present.

    Checking only ``SERIALCOMM`` produced false positives for any FTDI device
    (Arduino clones, USB-serial adapters). Requiring the J2534 registration as
    well keeps the indicator meaningful; when the driver is missing the app
    cannot use the cable anyway.
    """
    if not _has_xhorse_j2534_registration():
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    dev_name, _port_name, _ = winreg.EnumValue(key, i)
                    i += 1
                    if "VCP" in str(dev_name).upper() or "FTDI" in str(dev_name).upper():
                        return True
                except OSError:
                    break
    except OSError:
        pass
    return False


J2534_PROTOCOL_MATRIX = [
    (3,   "ISO 9141-2 (K-Line)",      10400,  "10.4 kbps", "kline"),
    (4,   "ISO 14230 (KWP2000)",      10400,  "10.4 kbps", "kwp"),
    (5,   "CAN (Raw ISO 11898)",      500000, "500 kbps",  "can_raw"),
    (6,   "ISO 15765 (CAN ISO-TP)",   500000, "500 kbps",  "iso15765"),
    (1,   "J1850 VPW",                10400,  "10.4 kbps", "j1850_vpw"),
    (2,   "J1850 PWM",                41600,  "41.6 kbps", "j1850_pwm"),
    (7,   "SCI Engine (A)",           7812,   "7.8 kbps",  "sci"),
    (8,   "SCI Trans (B)",            7812,   "7.8 kbps",  "sci"),
]


def scan_xhorse_cable() -> Dict[str, Any]:
    """
    Live-probe the connected Xhorse Mini VCI (J2534) cable:
    - Registry identity (32-bit/64-bit PassThruSupport.04.04) & USB Serial Port
    - PassThruOpen + PassThruReadVersion (Firmware, DLL, API)
    - READ_VBATT Pin 16 voltage
    - Live PassThruConnect protocol matrix (IDs 1..8)
    Saves results to cable_info.json on success.
    """
    from toyota_logger import load_j2534_dll, READ_VBATT

    dev_name, reg_dll, reg_scopes = _inspect_j2534_registry()
    ok_drv, drv_dll, drv_msg = check_xhorse_driver()
    dll_path = reg_dll or drv_dll
    usb_port = _detect_ftdi_serial_port()

    info: Dict[str, Any] = {
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        "live_ok": False,
        "device_name": dev_name,
        "registry_scopes": reg_scopes,
        "dll_path": dll_path,
        "usb_port": usb_port,
        "firmware_version": "",
        "dll_version": "",
        "api_version": "",
        "vbatt_mv": None,
        "vbatt_v": None,
        "protocols": [],
        "error": "",
    }

    if not ok_drv or not dll_path or not os.path.isfile(dll_path):
        info["error"] = drv_msg or "MVCI32.dll not found."
        return info

    try:
        j2534 = load_j2534_dll(dll_path)
        if not j2534:
            info["error"] = "Failed to load MVCI32.dll."
            log.error("Cable scan failed: %s", info["error"])
            return info
    except Exception as e:
        info["error"] = f"DLL load error: {e}"
        log.exception("Cable scan DLL load exception")
        return info

    dev_id = ctypes.c_ulong(0)
    open_ret = j2534.PassThruOpen(None, ctypes.byref(dev_id))
    if open_ret != 0:
        info["error"] = f"PassThruOpen failed (ret={open_ret}). Plug the cable into USB."
        log.warning("Cable scan: %s", info["error"])
        return info

    try:
        fw_buf = ctypes.create_string_buffer(256)
        dll_buf = ctypes.create_string_buffer(256)
        api_buf = ctypes.create_string_buffer(256)
        if j2534.PassThruReadVersion(dev_id, fw_buf, dll_buf, api_buf) == 0:
            info["firmware_version"] = fw_buf.value.decode("ascii", errors="replace").strip()
            info["dll_version"] = dll_buf.value.decode("ascii", errors="replace").strip()
            info["api_version"] = api_buf.value.decode("ascii", errors="replace").strip()

        mv = ctypes.c_ulong(0)
        if j2534.PassThruIoctl(dev_id, READ_VBATT, None, ctypes.byref(mv)) == 0:
            info["vbatt_mv"] = int(mv.value)
            info["vbatt_v"] = round(mv.value / 1000.0, 2)

        proto_results = []
        for pid, pname, baud, speed_lbl, usage_key in J2534_PROTOCOL_MATRIX:
            ch_id = ctypes.c_ulong(0)
            c_ret = j2534.PassThruConnect(dev_id, pid, 0, baud, ctypes.byref(ch_id))
            supported = (c_ret == 0)
            if supported:
                try:
                    j2534.PassThruDisconnect(ch_id)
                except Exception:
                    pass
            proto_results.append({
                "id": pid,
                "name": pname,
                "baud": baud,
                "speed": speed_lbl,
                "supported": supported,
                "ret": int(c_ret),
                "usage_key": usage_key,
            })

        info["protocols"] = proto_results
        info["live_ok"] = True
        save_cable_info(info)
        log.info(
            "Cable scan OK: dev=%s port=%s fw=%s dll=%s vbatt=%sV supported=%s",
            info["device_name"],
            info["usb_port"],
            info["firmware_version"],
            info["dll_version"],
            info["vbatt_v"],
            [p["id"] for p in proto_results if p["supported"]],
        )
    finally:
        try:
            j2534.PassThruClose(dev_id)
        except Exception:
            pass

    return info


def install_xhorse_driver() -> Tuple[bool, str]:
    """
    Εκτελεί το INSTALL_XHORSE_DRIVER.bat με δικαιώματα διαχειριστή.
    """
    bundle_dir = getattr(sys, "_MEIPASS", "")
    candidates = [
        os.path.join(bundle_dir, "xhorse_driver", "INSTALL_XHORSE_DRIVER.bat") if bundle_dir else None,
        os.path.join(get_base_dir(), "xhorse_driver", "INSTALL_XHORSE_DRIVER.bat"),
        r"C:\OBD\xhorse_driver\INSTALL_XHORSE_DRIVER.bat",
    ]
    bat_path = next((c for c in candidates if c and os.path.isfile(c)), candidates[1])

    if not os.path.isfile(bat_path):
        return False, f"Το αρχείο εγκατάστασης δεν βρέθηκε: {bat_path}"

    try:
        # Εκτέλεση μέσω PowerShell Start-Process με -Verb RunAs για UAC Elevation
        ps_cmd = f'Start-Process -FilePath "{bat_path}" -Verb RunAs -Wait'
        res = subprocess.run(["powershell", "-Command", ps_cmd], check=False)
        time.sleep(2)

        # Επανέλεγχος
        ok, path, msg = check_xhorse_driver()
        if ok:
            return True, f"Η εγκατάσταση του driver Xhorse ολοκληρώθηκε επιτυχώς! ({path})"
        return False, "Η εγκατάσταση ολοκληρώθηκε, αλλά το DLL δεν εντοπίστηκε. Ελέγξτε τις ρυθμίσεις UAC."
    except Exception as e:
        return False, f"Σφάλμα κατά την εκτέλεση του installer: {e}"


def check_panda_driver(probe_usb: bool = True) -> Tuple[bool, bool, bool, str]:
    """
    Ελέγχει αν το Comma Panda υποστηρίζεται στο σύστημα:
    Επιστρέφει: (ready: bool, package_ok: bool, device_plugged: bool, message: str)
    """
    # 1. Έλεγχος Python package
    package_ok = importlib.util.find_spec("panda") is not None

    # 2. Έλεγχος USB Device παρουσίας (VID 0x381a ή 0xbbaa)
    device_plugged = False
    if probe_usb:
        try:
            cmd = 'powershell "Get-PnpDevice | Where-Object { $_.InstanceId -like \'*VID_381A*\' -or $_.InstanceId -like \'*VID_BBAA*\' } | Select-Object -ExpandProperty Status"'
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=5)
            if "OK" in res.stdout or "Error" in res.stdout or "Degraded" in res.stdout:
                device_plugged = True
        except Exception:
            pass

    if package_ok and device_plugged:
        return True, True, True, "Το Comma Panda είναι συνδεδεμένο και έτοιμο."
    elif package_ok and not device_plugged:
        return False, True, False, "Η βιβλιοθήκη Panda είναι εγκατεστημένη, αλλά η συσκευή USB δεν εντοπίστηκε."
    elif not package_ok and device_plugged:
        return False, False, True, "Η συσκευή Panda είναι συνδεδεμένη, αλλά λείπει η βιβλιοθήκη Python panda."
    else:
        return False, False, False, "Το Comma Panda δεν είναι εγκατεστημένο ούτε συνδεδεμένο."


def install_panda_driver() -> Tuple[bool, str]:
    """
    Εγκαθιστά τη βιβλιοθήκη panda & libusb μέσω pip για Python.
    Στο πακεταρισμένο EXE δεν εκτελεί sys.executable (θα άνοιγε 2ο παράθυρο).
    """
    if getattr(sys, "frozen", False):
        return False, (
            "Η αυτόματη εγκατάσταση pip δεν υποστηρίζεται μέσα από το πακεταρισμένο EXE.\n\n"
            "Για Comma Panda, εγκαταστήστε το WinUSB driver (μέσω Zadig) ή τρέξτε από Python περιβάλλον:\n"
            "pip install panda libusb"
        )
    try:
        cmd = [sys.executable, "-m", "pip", "install", "panda", "libusb"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode == 0:
            return True, "Η βιβλιοθήκη Comma Panda εγκαταστάθηκε επιτυχώς!"
        return False, f"Σφάλμα pip install: {res.stderr[:300]}"
    except Exception as e:
        return False, f"Σφάλμα εγκατάστασης Panda: {e}"


# ─────────────────────────────────────────────────────────────────────────────
# J2534 PassThru Structures & Low-Level API (MVCI32.dll)
# ─────────────────────────────────────────────────────────────────────────────

class SBYTE_ARRAY(ctypes.Structure):
    _fields_ = [
        ("NumOfBytes", ctypes.c_ulong),
        ("BytePtr", ctypes.POINTER(ctypes.c_ubyte)),
    ]

class PASSTHRU_MSG(ctypes.Structure):
    _fields_ = [
        ("ProtocolID", ctypes.c_ulong),
        ("RxStatus", ctypes.c_ulong),
        ("TxFlags", ctypes.c_ulong),
        ("Timestamp", ctypes.c_ulong),
        ("DataSize", ctypes.c_ulong),
        ("ExtraDataIndex", ctypes.c_ulong),
        ("Data", ctypes.c_ubyte * 4128),
    ]


class SCONFIG(ctypes.Structure):
    _fields_ = [
        ("Parameter", ctypes.c_ulong),
        ("Value", ctypes.c_ulong),
    ]


class SCONFIG_LIST(ctypes.Structure):
    _fields_ = [
        ("NumOfParams", ctypes.c_ulong),
        ("ConfigPtr", ctypes.POINTER(SCONFIG)),
    ]


def connect_iso14230_channel(j2534, dev_id, baud=9600, flags=0x0200):
    """Ανοίγει κανάλι ISO14230 (proto=4) και εφαρμόζει βασικά K-Line timings."""
    ch = ctypes.c_ulong()
    rc = j2534.PassThruConnect(dev_id, PROTOCOL_ISO14230, flags, baud, ctypes.byref(ch))
    if rc != 0 and flags != 0:
        rc = j2534.PassThruConnect(dev_id, PROTOCOL_ISO14230, 0, baud, ctypes.byref(ch))
    if rc != 0:
        return None, rc

    configs = [
        (CFG_DATA_RATE, baud),
        (CFG_P1_MAX, 40),
        (CFG_P3_MIN, 110 if baud == 9600 else 100),
        (CFG_P4_MIN, 8 if baud == 9600 else 10),
    ]
    arr = (SCONFIG * len(configs))(*[SCONFIG(p, v) for p, v in configs])
    cfg_list = SCONFIG_LIST(len(configs), arr)
    ret = j2534.PassThruIoctl(ch, IOCTL_SET_CONFIG, ctypes.byref(cfg_list), None)
    if ret != 0:
        log.warning("ISO14230 SET_CONFIG failed ret=%s (baud=%d)", ret, baud)
    return ch, 0


class BaseAdapter:
    """Βασική κλάση προσαρμογέα διάγνωσης."""

    def __init__(self, adapter_type: str):
        self.adapter_type = adapter_type
        self.connected = False
        self.active_protocol = None

    def connect(self, protocol_str: str = "AUTO") -> Tuple[bool, str]:
        raise NotImplementedError

    def disconnect(self):
        raise NotImplementedError

    def send(self, data: bytes, target_addr: int = 0x7E0) -> bool:
        raise NotImplementedError

    def recv(self, timeout_ms: int = 200, rx_id: Optional[int] = None) -> Optional[bytes]:
        res = self.recv_with_id(timeout_ms=timeout_ms, rx_id=rx_id)
        return res[1] if res else None

    def recv_with_id(self, timeout_ms: int = 200, rx_id: Optional[int] = None) -> Optional[Tuple[int, bytes]]:
        raise NotImplementedError


class J2534Adapter(BaseAdapter):
    """Προσαρμογέας J2534 PassThru (Xhorse Mini VCI, Tactrix OpenPort κ.λπ.)."""

    def __init__(self, dll_path: Optional[str] = None):
        super().__init__(ADAPTER_XHORSE)
        self.dll_path = dll_path or check_xhorse_driver()[1]
        self.j2534 = None
        self.dev_id = ctypes.c_ulong(0)
        self.ch_id = ctypes.c_ulong(0)
        self.lock = threading.Lock()

    def _load_dll(self):
        if not self.j2534 and self.dll_path and os.path.isfile(self.dll_path):
            dll_dir = os.path.dirname(os.path.abspath(self.dll_path))
            if dll_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = dll_dir + ";" + os.environ.get("PATH", "")
            try:
                os.add_dll_directory(dll_dir)
            except Exception:
                pass
            try:
                ctypes.windll.kernel32.SetDllDirectoryW(dll_dir)
            except Exception:
                pass
            for ftd in [
                os.path.join(dll_dir, "ftd2xx.dll"),
                r"C:\Program Files (x86)\XHorse Electronics\MVCI Driver for TOYOTA TIS\ftd2xx.dll",
                r"C:\OBD\xhorse_driver\ftd2xx.dll",
            ]:
                if os.path.isfile(ftd):
                    try:
                        ctypes.WinDLL(ftd)
                        break
                    except Exception:
                        pass
            self.j2534 = ctypes.WinDLL(self.dll_path)

    def connect(self, protocol_str: str = "AUTO", require_ecu_reply: bool = False) -> Tuple[bool, str]:
        """`require_ecu_reply` makes an explicit CAN request also wait for a real 0x7E8 answer."""
        if self.connected:
            self.disconnect()
        with self.lock:
            self._load_dll()
            if not self.j2534:
                return False, "Αδυναμία φόρτωσης του MVCI32.dll."

            # PassThruOpen
            ret = self.j2534.PassThruOpen(None, ctypes.byref(self.dev_id))
            if ret != 0:
                return False, f"PassThruOpen απέτυχε (Κωδικός: {ret}). Ελέγξτε τη σύνδεση USB."

            proto_upper = protocol_str.upper()
            if proto_upper in ("CAN", "ISO15765"):
                protocols_to_try = [ISO15765] if require_ecu_reply else [ISO15765, CAN_PROTOCOL]
            elif proto_upper in ("K-LINE", "KLINE", "ISO9141", "KWP2000"):
                protocols_to_try = [ISO9141]
            else:  # AUTO
                protocols_to_try = [ISO15765, ISO9141]

            last_err = ""
            for proto in protocols_to_try:
                baud = 500000 if proto in (ISO15765, CAN_PROTOCOL) else 10400
                flags = 0
                ret = self.j2534.PassThruConnect(self.dev_id, proto, flags, baud, ctypes.byref(self.ch_id))
                if ret == 0:
                    self._setup_filters(proto)

                    # In AUTO mode, verify live CAN ECU traffic (0x7E0 -> 0x7E8) before locking ISO15765
                    if proto == ISO15765 and (require_ecu_reply or proto_upper not in ("CAN", "ISO15765")):
                        if not self._can_ping_locked(timeout_ms=250):
                            log.info("ISO15765 opened but no 0x7E8 reply to Mode 01 00")
                            self.j2534.PassThruDisconnect(self.ch_id)
                            self.ch_id = ctypes.c_ulong(0)
                            last_err = "Δεν υπήρξε απόκριση CAN ECU (0x7E8)."
                            continue

                    # ISO 9141-2 / K-Line requires 5-Baud Init (0x33) before ECUs respond
                    if proto == ISO9141:
                        in_b = (ctypes.c_ubyte * 1)(0x33)
                        out_b = (ctypes.c_ubyte * 2)()
                        in_arr = SBYTE_ARRAY(1, in_b)
                        out_arr = SBYTE_ARRAY(2, out_b)
                        init_ret = self.j2534.PassThruIoctl(
                            self.ch_id, FIVE_BAUD_INIT, ctypes.byref(in_arr), ctypes.byref(out_arr)
                        )
                        if init_ret != 0:
                            self.j2534.PassThruDisconnect(self.ch_id)
                            self.ch_id = ctypes.c_ulong(0)
                            last_err = f"5-Baud Init απέτυχε για K-Line (Κωδικός: {init_ret})"
                            continue
                        self.j2534.PassThruIoctl(self.ch_id, CLEAR_RX_BUFFER, None, None)

                    self.active_protocol = proto
                    self.connected = True
                    proto_name = "CAN (ISO 15765)" if proto == ISO15765 else ("Raw CAN" if proto == CAN_PROTOCOL else "K-Line (ISO 9141-2)")
                    return True, f"Σύνδεση επιτυχής μέσω J2534 ({proto_name} @ {baud} bps)."
                else:
                    last_err = f"PassThruConnect απέτυχε για πρωτόκολλο {proto} (Κωδικός: {ret})"

            self.j2534.PassThruClose(self.dev_id)
            self.dev_id = ctypes.c_ulong(0)
            return False, last_err or "Αδυναμία σύνδεσης με το όχημα."

    def _setup_filters(self, proto: int):
        if proto == ISO15765:
            # J2534-1 requires FLOW_CONTROL_FILTER (3) with explicit 4-byte Tx/Rx CAN IDs on ISO15765 channels
            for tx_id, rx_id in TOYOTA_ISO15765_PAIRS:
                mask_msg = PASSTHRU_MSG(ProtocolID=ISO15765, DataSize=4)
                pattern_msg = PASSTHRU_MSG(ProtocolID=ISO15765, DataSize=4)
                fc_msg = PASSTHRU_MSG(ProtocolID=ISO15765, DataSize=4)

                # Standard 11-bit exact CAN ID match mask (0x000007FF)
                mask_msg.Data[0], mask_msg.Data[1], mask_msg.Data[2], mask_msg.Data[3] = 0x00, 0x00, 0x07, 0xFF
                for idx, can_id in ((0, rx_id),):
                    pattern_msg.Data[0] = (can_id >> 24) & 0xFF
                    pattern_msg.Data[1] = (can_id >> 16) & 0xFF
                    pattern_msg.Data[2] = (can_id >> 8) & 0xFF
                    pattern_msg.Data[3] = can_id & 0xFF

                fc_msg.Data[0] = (tx_id >> 24) & 0xFF
                fc_msg.Data[1] = (tx_id >> 16) & 0xFF
                fc_msg.Data[2] = (tx_id >> 8) & 0xFF
                fc_msg.Data[3] = tx_id & 0xFF

                filter_id = ctypes.c_ulong(0)
                ret = self.j2534.PassThruStartMsgFilter(
                    self.ch_id, FLOW_CONTROL_FILTER,
                    ctypes.byref(mask_msg), ctypes.byref(pattern_msg),
                    ctypes.byref(fc_msg), ctypes.byref(filter_id)
                )
                if ret != 0:
                    log.warning("CAN flow-control StartMsgFilter failed ret=%s", ret)
            return

        mask_msg = PASSTHRU_MSG(ProtocolID=proto)
        pattern_msg = PASSTHRU_MSG(ProtocolID=proto)
        filter_id = ctypes.c_ulong(0)

        if proto == CAN_PROTOCOL:
            mask_msg.DataSize = 4
            ctypes.memset(mask_msg.Data, 0x00, 4)
            pattern_msg.DataSize = 4
            ctypes.memset(pattern_msg.Data, 0x00, 4)
        else:
            # K-Line Pass all
            mask_msg.DataSize = 1
            mask_msg.Data[0] = 0x00
            pattern_msg.DataSize = 1
            pattern_msg.Data[0] = 0x00

        ret = self.j2534.PassThruStartMsgFilter(
            self.ch_id, PASS_FILTER,
            ctypes.byref(mask_msg), ctypes.byref(pattern_msg),
            None, ctypes.byref(filter_id)
        )
        if ret != 0:
            log.warning("Pass-all StartMsgFilter failed ret=%s", ret)

    def disconnect(self):
        with self.lock:
            if self.j2534:
                try:
                    if self.ch_id.value:
                        self.j2534.PassThruDisconnect(self.ch_id)
                    if self.dev_id.value:
                        self.j2534.PassThruClose(self.dev_id)
                except Exception:
                    pass
            self.ch_id = ctypes.c_ulong(0)
            self.dev_id = ctypes.c_ulong(0)
            self.connected = False
            self.active_protocol = None

    def send(self, data: bytes, target_addr: int = 0x7E0) -> bool:
        if not self.connected or not self.j2534:
            return False
        with self.lock:
            msg = PASSTHRU_MSG()
            msg.ProtocolID = self.active_protocol
            msg.TxFlags = 0

            if self.active_protocol in (ISO15765, CAN_PROTOCOL):
                # 4-byte CAN ID header (standard 11-bit: 0x00, 0x00, id_hi, id_lo)
                msg.Data[0] = (target_addr >> 24) & 0xFF
                msg.Data[1] = (target_addr >> 16) & 0xFF
                msg.Data[2] = (target_addr >> 8) & 0xFF
                msg.Data[3] = target_addr & 0xFF
                for i, b in enumerate(data):
                    msg.Data[4 + i] = b
                msg.DataSize = 4 + len(data)
            else:
                for i, b in enumerate(data):
                    msg.Data[i] = b
                msg.DataSize = len(data)

            num_msgs = ctypes.c_ulong(1)
            ret = self.j2534.PassThruWriteMsgs(self.ch_id, ctypes.byref(msg), ctypes.byref(num_msgs), 500)
            return ret == 0

    def _can_ping_locked(self, timeout_ms: int = 250) -> bool:
        """Send an OBD-II Mode 01 00 ping to 0x7E0 and wait for a real 0x7E8 payload (caller holds self.lock)."""
        try:
            self.j2534.PassThruIoctl(self.ch_id, CLEAR_RX_BUFFER, None, None)
        except Exception:
            pass

        msg = PASSTHRU_MSG()
        msg.ProtocolID = ISO15765
        msg.TxFlags = 0
        ping = (0x00, 0x00, 0x07, 0xE0, 0x01, 0x00)
        for i, b in enumerate(ping):
            msg.Data[i] = b
        msg.DataSize = len(ping)

        num_msgs = ctypes.c_ulong(1)
        if self.j2534.PassThruWriteMsgs(self.ch_id, ctypes.byref(msg), ctypes.byref(num_msgs), 300) != 0:
            return False

        deadline = time.time() + (timeout_ms / 1000.0)
        while True:
            remaining_ms = max(1, int((deadline - time.time()) * 1000))
            rx_msg = PASSTHRU_MSG()
            rx_num = ctypes.c_ulong(1)
            ret = self.j2534.PassThruReadMsgs(
                self.ch_id, ctypes.byref(rx_msg), ctypes.byref(rx_num), min(remaining_ms, 100)
            )
            if ret == 0 and rx_num.value > 0:
                if rx_msg.RxStatus & _SKIP_RX_STATUS:
                    if time.time() >= deadline:
                        return False
                    continue
                raw = bytes(rx_msg.Data[:rx_msg.DataSize])
                if len(raw) <= 4:
                    if time.time() >= deadline:
                        return False
                    continue
                frame_id = int.from_bytes(raw[:4], "big")
                if frame_id == 0x7E8:
                    return True
            if time.time() >= deadline:
                return False

    def recv(self, timeout_ms: int = 200, rx_id: Optional[int] = None) -> Optional[bytes]:
        res = self.recv_with_id(timeout_ms=timeout_ms, rx_id=rx_id)
        return res[1] if res else None

    def recv_with_id(self, timeout_ms: int = 200, rx_id: Optional[int] = None) -> Optional[Tuple[int, bytes]]:
        if not self.connected or not self.j2534:
            return None
        with self.lock:
            deadline = time.time() + (timeout_ms / 1000.0)
            while True:
                remaining_ms = max(1, int((deadline - time.time()) * 1000))
                rx_msg = PASSTHRU_MSG()
                num_msgs = ctypes.c_ulong(1)
                ret = self.j2534.PassThruReadMsgs(
                    self.ch_id, ctypes.byref(rx_msg), ctypes.byref(num_msgs), min(remaining_ms, 100)
                )
                if ret == 0 and num_msgs.value > 0:
                    if rx_msg.RxStatus & _SKIP_RX_STATUS:
                        if time.time() >= deadline:
                            return None
                        continue
                    raw = bytes(rx_msg.Data[:rx_msg.DataSize])
                    if self.active_protocol in (ISO15765, CAN_PROTOCOL):
                        if len(raw) <= 4:
                            if time.time() >= deadline:
                                return None
                            continue
                        frame_id = int.from_bytes(raw[:4], "big")
                        payload = raw[4:]
                        if rx_id is not None and frame_id != rx_id:
                            if time.time() >= deadline:
                                return None
                            continue
                        return frame_id, payload
                    return 0, raw
                if time.time() >= deadline:
                    return None


class PandaAdapter(BaseAdapter):
    """Προσαρμογέας Comma Panda (Direct USB)."""

    def __init__(self):
        super().__init__(ADAPTER_PANDA)
        self.panda = None
        self.lock = threading.Lock()
        self._rx_frames = deque(maxlen=4096)
        # Last USB/API failure, surfaced to the worker so a dead Panda does not
        # look like "no CAN traffic".
        self._last_error = ""

    def last_error(self) -> str:
        """Return (and keep) the most recent Panda USB/API error, if any."""
        return self._last_error or ""

    def connect(self, protocol_str: str = "AUTO") -> Tuple[bool, str]:
        with self.lock:
            try:
                from panda import Panda
                self.panda = Panda()
                self._rx_frames.clear()
                # Set safety to ELM327 / diagnostic mode
                try:
                    self.panda.set_safety_mode(Panda.SAFETY_ALLOUTPUT)
                except Exception:
                    try:
                        self.panda.set_safety_mode(Panda.SAFETY_ELM327)
                    except Exception:
                        pass
                self.connected = True
                self.active_protocol = CAN_PROTOCOL
                self._last_error = ""
                return True, "Σύνδεση επιτυχής με Comma Panda (USB High-Speed CAN)."
            except ImportError:
                self._last_error = "Η βιβλιοθήκη Python 'panda' δεν είναι εγκατεστημένη."
                return False, self._last_error
            except Exception as e:
                self._last_error = f"Αδυναμία σύνδεσης με Panda: {e}"
                return False, self._last_error

    def disconnect(self):
        with self.lock:
            if self.panda:
                try:
                    self.panda.close()
                except Exception:
                    pass
                self.panda = None
            self._rx_frames.clear()
            self.connected = False

    def send(self, data: bytes, target_addr: int = 0x7E0) -> bool:
        if not self.connected or not self.panda:
            return False
        with self.lock:
            try:
                # A new ISO-TP request supersedes buffered replies from that ECU.
                # Flow control and consecutive frames continue the current exchange.
                if data and data[0] >> 4 in (0, 1) and self._rx_frames:
                    if target_addr == 0x7DF:
                        self._rx_frames.clear()
                    else:
                        self._rx_frames = deque(
                            (frame for frame in self._rx_frames if frame[0] != target_addr + 8),
                            maxlen=self._rx_frames.maxlen,
                        )
                self.panda.can_send(target_addr, data, 0)
                self._last_error = ""
                return True
            except Exception as e:
                self._last_error = f"Panda TX failed: {e}"
                log.warning("Panda TX failed: %s", e)
                return False

    def recv(self, timeout_ms: int = 200, rx_id: Optional[int] = None) -> Optional[bytes]:
        res = self.recv_with_id(timeout_ms=timeout_ms, rx_id=rx_id)
        return res[1] if res else None

    def recv_with_id(self, timeout_ms: int = 200, rx_id: Optional[int] = None) -> Optional[Tuple[int, bytes]]:
        if not self.connected or not self.panda:
            return None
        with self.lock:
            try:
                deadline = time.monotonic() + (timeout_ms / 1000.0)
                while True:
                    for i, (addr, data) in enumerate(self._rx_frames):
                        if addr == rx_id or (rx_id is None and 0x758 <= addr <= 0x7EF):
                            del self._rx_frames[i]
                            return addr, data
                    if time.monotonic() >= deadline:
                        return None
                    frames = self.panda.can_recv()
                    if frames:
                        self._last_error = ""
                    for f in frames:
                        if len(f) == 4:
                            addr, _, dat, bus = f
                        elif len(f) == 3:
                            addr, dat, bus = f
                        else:
                            continue
                        if bus != 0 or not dat:
                            continue
                        if addr == rx_id or 0x758 <= addr <= 0x7EF:
                            self._rx_frames.append((addr, bytes(dat)))
                    if not frames:
                        time.sleep(0.005)
            except Exception as e:
                self._last_error = f"Panda RX failed: {e}"
                log.warning("Panda RX failed: %s", e)
            return None


def get_adapter(adapter_type: str = ADAPTER_XHORSE) -> BaseAdapter:
    """Factory συνάρτηση δημιουργίας προσαρμογέα."""
    if adapter_type == ADAPTER_PANDA:
        return PandaAdapter()
    return J2534Adapter()
