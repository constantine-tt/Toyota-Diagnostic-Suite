"""
Toyota Enhanced Diagnostic Scanner & Logger - Mode 21 / Mode 22
Toyota VVT-i (ISO 9141-2 K-Line)

Αρχιτεκτονική:
  - Mode 21 (SID 0x21): Toyota proprietary single-byte PIDs → ECU 0xEA (EFI)
  - Mode 22 (SID 0x22): ISO 14229 UDS ReadDataByIdentifier 2-byte DIDs → ECU 0xEA / 0x40 (EMPS)
  - Αυτόματη ανακάλυψη PIDs με brute-force scan
  - Καταγραφή σε CSV με timestamp

Request format (ISO 9141-2 K-Line header 0x68 / 0x6A / 0xF1):
  Mode 21:  [0x68, 0x6A, 0xF1, 0x21, PID]
  Mode 22:  [0x68, 0x6A, 0xF1, 0x22, DID_HI, DID_LO]
  EMPS M22: [0x68, 0x40, 0xF1, 0x22, DID_HI, DID_LO]  (address 0x40 = EMPS ECU)

Response markers:
  Mode 21:  0x61, PID, DATA...
  Mode 22:  0x62, DID_HI, DID_LO, DATA...

Γνωστά Toyota Mode 21 PIDs για Toyota VVT-i (ISO K-Line, TSE verified):
  Από ανάλυση TSE, community reverse engineering & Toyota TNGD documentation
"""

import ctypes
import winreg
import time
import csv
import json
import re
import os
import sys
from datetime import datetime
from toyota_logger import (
    extract_kline_payload, match_kline_response, kline_nrc,
    KLINE_SKIP_RX_STATUS, KLINE_MAX_READS,
)
from toyota_probe import get_active_enhanced_config, build_kline_header, open_enhanced_channel

# ───────────────────────────────── J2534 Constants ──────────────────────────
ISO9141    = 3
PASS_FILTER = 1
FIVE_BAUD_INIT = 0x04
# J2534-1 v04.04: 0x07 is CLEAR_TX_BUFFER, 0x08 is CLEAR_RX_BUFFER (Techstream calls 0x08 before every request)
CLEAR_RX_BUFFER = 0x08

# ─────────────────────────── ECU Target Addresses ───────────────────────────
ECU_EFI   = 0xEA   # Engine ECU (Denso VVT-i) - confirmed from TSE binary
ECU_EMPS  = 0x40   # Electric Power Steering ECU - primary address from TSE
ECU_EMPS_ALT = 0x29 # Alternate EMPS address on select pre-facelift E12 chassis

# ─────────────────────── Mode 21 Toyota Enhanced PID Table ──────────────────
# Format: PID -> (name, unit, formula_desc, bytes_expected, decode_fn)
# Sources: Toyota TSE binary analysis, TNGD documentation, community RE,
#          Techstream Data Monitor labels (confirmed from TSE string table)

def _signed(val, bits=16):
    if val >= (1 << (bits - 1)):
        val -= (1 << bits)
    return val

MODE21_PIDS = {
    # ── VVT-i (OFFSET-BINARY: d[0] - 128) ──────────────────────────────────
    0x01: ("VVT Actual Advance",   "°CA",   "(A-128)/2",                 1,
           lambda d: round((d[0] - 128) / 2.0, 1)),
    0x02: ("VVT Target Advance",   "°CA",   "(A-128)/2",                 1,
           lambda d: round((d[0] - 128) / 2.0, 1)),
    0x03: ("VVT OCV Duty Cycle",   "%",     "A*100/255",                 1,
           lambda d: round(d[0] * 100.0 / 255.0, 1)),

    # ── Knock Sensor / Ignition ────────────────────────────────────────────
    0x08: ("Knock Retard Cyl1",    "°CA",   "A/2",                       1,
           lambda d: round(d[0] / 2.0, 1)),
    0x09: ("Knock Retard Cyl2",    "°CA",   "A/2",                       1,
           lambda d: round(d[0] / 2.0, 1)),
    0x0A: ("Knock Retard Cyl3",    "°CA",   "A/2",                       1,
           lambda d: round(d[0] / 2.0, 1)),
    0x0B: ("Knock Retard Cyl4",    "°CA",   "A/2",                       1,
           lambda d: round(d[0] / 2.0, 1)),
    0x0C: ("Total Knock Retard",   "°CA",   "A/2",                       1,
           lambda d: round(d[0] / 2.0, 1)),

    # ── Fuel / Injectors ──────────────────────────────────────────────────
    0x10: ("Injector PW Cyl1",     "ms",    "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    0x11: ("Injector PW Cyl2",     "ms",    "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    0x12: ("Injector PW Cyl3",     "ms",    "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    0x13: ("Injector PW Cyl4",     "ms",    "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    0x14: ("Injector PW Average",  "ms",    "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    0x1C: ("ISC Target RPM",       "RPM",   "A*10",                      1,
           lambda d: d[0] * 10),

    # ── A/F Ratio & Lambda ─────────────────────────────────────────────────
    0x20: ("Target A/F Ratio",     "λ",     "(A*256+B)*2/65536",         2,
           lambda d: round(((d[0] * 256) + d[1]) * 2.0 / 65536.0, 4) if len(d) >= 2 else None),
    0x21: ("A/F Sensor Output",    "V",     "(A*256+B)/10000",           2,
           lambda d: round(((d[0] * 256) + d[1]) / 10000.0, 4) if len(d) >= 2 else None),
    0x22: ("A/F Correction #1",    "%",     "(A-128)*100/128",           1,
           lambda d: round(((d[0] - 128) * 100.0) / 128.0, 1)),
    0x23: ("A/F Learning #1",      "%",     "(A-128)*100/128",           1,
           lambda d: round(((d[0] - 128) * 100.0) / 128.0, 1)),
    0x24: ("Sub O2 Sensor V",      "V",     "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 3) if len(d) >= 2 else None),
    0x25: ("A/F Sensor Status",    "flag",  "bitfield A",                1,
           lambda d: d[0]),
    0x28: ("Fuel Cut Flag",        "bool",  "A: 0=Normal, 1=FuelCut",   1,
           lambda d: d[0]),

    # ── Throttle / ETCS ───────────────────────────────────────────────────
    0x30: ("ETCS Target Throttle", "%",     "A*100/255",                 1,
           lambda d: round(d[0] * 100.0 / 255.0, 1)),
    0x31: ("ETCS Motor Duty",      "%",     "(A-128)*100/128",           1,
           lambda d: round(((d[0] - 128) * 100.0) / 128.0, 1)),
    0x32: ("ETCS Sensor Main V",   "V",     "(A*256+B)/10000",           2,
           lambda d: round(((d[0] * 256) + d[1]) / 10000.0, 4) if len(d) >= 2 else None),
    0x33: ("ETCS Sensor Sub V",    "V",     "(A*256+B)/10000",           2,
           lambda d: round(((d[0] * 256) + d[1]) / 10000.0, 4) if len(d) >= 2 else None),

    # ── Ignition / Timing ─────────────────────────────────────────────────
    0x40: ("Ignition Timing",      "°BTDC", "A/2 - 64",                  1,
           lambda d: round(d[0] / 2.0 - 64.0, 1)),
    0x41: ("Base Ignition Timing", "°BTDC", "A/2 - 64",                  1,
           lambda d: round(d[0] / 2.0 - 64.0, 1)),
    0x42: ("Idle Up VSV",          "bool",  "0=OFF, 1=ON",               1,
           lambda d: d[0]),

    # ── Coolant / Sensor ──────────────────────────────────────────────────
    0x50: ("Coolant Temp Raw",     "°C",    "A-40",                      1,
           lambda d: d[0] - 40),
    0x51: ("Intake Air Temp Raw",  "°C",    "A-40",                      1,
           lambda d: d[0] - 40),
    0x52: ("MAF Sensor Voltage",   "V",     "(A*256+B)/10000",           2,
           lambda d: round(((d[0] * 256) + d[1]) / 10000.0, 4) if len(d) >= 2 else None),

    # ── Miscellaneous ─────────────────────────────────────────────────────
    0x60: ("Battery Voltage",      "V",     "(A*256+B)/1000",            2,
           lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    0x61: ("Alternator Duty",      "%",     "A*100/255",                 1,
           lambda d: round(d[0] * 100.0 / 255.0, 1)),
    0x62: ("AC Clutch",            "bool",  "0=OFF, 1=ON",               1,
           lambda d: d[0]),
    0x63: ("Radiator Fan",         "bool",  "0=OFF, 1=ON",               1,
           lambda d: d[0]),
}

# ─────────────────────── Mode 22 Toyota UDS DID Table ───────────────────────
# Toyota Mode 22 (ISO 14229) DIDs for EMPS and Engine ECU
# EMPS DIDs derived from TSE binary (chassis 0x5D78 / ECU 0x40)

MODE22_DIDS = {
    # ── EMPS (EPS ECU address 0x40) ───────────────────────────────────────
    (0x40, 0x0A, 0x01): ("EMPS Torque Sensor",    "Nm",   "(A*256+B-32768)/10", 2,
                          lambda d: round(((d[0] * 256) + d[1] - 32768) / 10.0, 1) if len(d) >= 2 else None),
    (0x40, 0x0A, 0x02): ("EMPS Motor Current",    "A",    "(A*256+B-32768)/100", 2,
                          lambda d: round(((d[0] * 256) + d[1] - 32768) / 100.0, 2) if len(d) >= 2 else None),
    (0x40, 0x0A, 0x03): ("EMPS Assist Torque",    "Nm",   "(A*256+B-32768)/10", 2,
                          lambda d: round(((d[0] * 256) + d[1] - 32768) / 10.0, 1) if len(d) >= 2 else None),
    (0x40, 0x0A, 0x04): ("EMPS Column Angle",     "°",    "(A*256+B-32768)/10", 2,
                          lambda d: round(((d[0] * 256) + d[1] - 32768) / 10.0, 1) if len(d) >= 2 else None),
    (0x40, 0x0C, 0x01): ("EMPS Battery Voltage",  "V",    "(A*256+B)/1000",    2,
                          lambda d: round(((d[0] * 256) + d[1]) / 1000.0, 2) if len(d) >= 2 else None),
    (0x40, 0x0C, 0x02): ("EMPS Motor Temp",       "°C",   "A-40",              1,
                          lambda d: d[0] - 40 if d else None),
    # ── EFI Extended (ECU 0xEA) ───────────────────────────────────────────
    (0xEA, 0xF1, 0x90): ("VIN",                   "str",  "ASCII",             17,
                          lambda d: ''.join(chr(b) if 32 <= b < 127 else '.' for b in d)),
    (0xEA, 0xF1, 0x01): ("Calibration ID",        "str",  "ASCII",             4,
                          lambda d: ''.join(chr(b) if 32 <= b < 127 else '.' for b in d)),
}


class PASSTHRU_MSG(ctypes.Structure):
    _fields_ = [
        ("ProtocolID",    ctypes.c_ulong),
        ("RxStatus",      ctypes.c_ulong),
        ("TxFlags",       ctypes.c_ulong),
        ("Timestamp",     ctypes.c_ulong),
        ("DataSize",      ctypes.c_ulong),
        ("ExtraDataIndex", ctypes.c_ulong),
        ("Data",          ctypes.c_ubyte * 4128),
    ]


class SBYTE_ARRAY(ctypes.Structure):
    _fields_ = [
        ("NumOfBytes", ctypes.c_ulong),
        ("BytePtr",    ctypes.POINTER(ctypes.c_ubyte)),
    ]


def find_mvci_dll():
    for base_path in [r"SOFTWARE\WOW6432Node\PassThruSupport.04.04",
                      r"SOFTWARE\PassThruSupport.04.04"]:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as key:
                i = 0
                while True:
                    name = winreg.EnumKey(key, i); i += 1
                    if "XHORSE" in name.upper() or "MVCI" in name.upper():
                        with winreg.OpenKey(key, name) as sk:
                            dll, _ = winreg.QueryValueEx(sk, "FunctionLibrary")
                            if dll and os.path.exists(dll):
                                return dll
        except OSError:
            continue
    fallbacks = [
        r"C:\Program Files (x86)\XHorse Electronics\MVCI Driver for TOYOTA TIS\MVCI32.dll",
        r"C:\OBD\xhorse_driver\MVCI32.dll",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "xhorse_driver", "MVCI32.dll"),
        os.path.join(os.path.dirname(sys.executable), "xhorse_driver", "MVCI32.dll") if getattr(sys, "frozen", False) else None
    ]
    for fb in fallbacks:
        if fb and os.path.exists(fb):
            return fb
    return None


def raw_query(j2534, ch_id, request_bytes, response_sid, response_extra=None,
              retries=4, timeout_ms=350, protocol_id=ISO9141):
    """
    Generic K-Line query. Sends request_bytes, filters for response starting
    with response_sid (and optionally response_extra byte after sid).
    Returns the data bytes AFTER the response header, or None.
    """
    tx = PASSTHRU_MSG()
    tx.ProtocolID = protocol_id
    tx.DataSize = len(request_bytes)
    for i, b in enumerate(request_bytes):
        tx.Data[i] = b

    num = ctypes.c_ulong(1)
    if j2534.PassThruWriteMsgs(ch_id, ctypes.byref(tx), ctypes.byref(num),
                                ctypes.c_ulong(300)) != 0:
        return None

    req_payload = extract_kline_payload(request_bytes)
    req_sid = req_payload[0] if req_payload else (response_sid - 0x40 if response_sid >= 0x40 else None)

    for _ in range(max(retries, KLINE_MAX_READS)):
        rx = PASSTHRU_MSG()
        rx_n = ctypes.c_ulong(1)
        stat = j2534.PassThruReadMsgs(ch_id, ctypes.byref(rx), ctypes.byref(rx_n),
                                       ctypes.c_ulong(timeout_ms))
        if stat != 0 or rx_n.value == 0:
            break
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        data = list(rx.Data[:rx.DataSize])
        if data[:len(request_bytes)] == list(request_bytes):
            continue
        matched = match_kline_response(data, response_sid, response_extra)
        if matched is not None:
            return matched
        if req_sid is not None:
            nrc = kline_nrc(data, req_sid)
            if nrc == 0x78:
                continue
            if nrc is not None:
                return None
    return None


def query_mode21(j2534, ch_id, pid, ecu_addr=None, protocol_id=None):
    """Toyota Mode 21 enhanced PID request (uses stored protocol/address with 0x6A ISO9141 fallback)."""
    cfg = get_active_enhanced_config()
    ecu_addr = cfg["efi_addr"] if ecu_addr is None else ecu_addr
    protocol_id = cfg["proto_id"] if protocol_id is None else protocol_id

    req = build_kline_header(protocol_id, ecu_addr, 2) + [0x21, pid]
    res = raw_query(j2534, ch_id, req, response_sid=0x61, response_extra=pid,
                    retries=2, timeout_ms=200, protocol_id=protocol_id)
    if res is None and protocol_id == ISO9141 and ecu_addr != 0x6A:
        req_std = [0x68, 0x6A, 0xF1, 0x21, pid]
        res = raw_query(j2534, ch_id, req_std, response_sid=0x61, response_extra=pid,
                        retries=2, timeout_ms=200, protocol_id=ISO9141)
    return res


def query_mode22(j2534, ch_id, did_hi, did_lo, ecu_addr=None, retries=2, timeout_ms=200, protocol_id=None):
    """UDS Mode 22 ReadDataByIdentifier using stored protocol/address."""
    cfg = get_active_enhanced_config()
    ecu_addr = cfg["efi_addr"] if ecu_addr is None else ecu_addr
    protocol_id = cfg["proto_id"] if protocol_id is None else protocol_id

    req = build_kline_header(protocol_id, ecu_addr, 3) + [0x22, did_hi, did_lo]
    return raw_query(j2534, ch_id, req, response_sid=0x62, response_extra=[did_hi, did_lo],
                     retries=retries, timeout_ms=timeout_ms, protocol_id=protocol_id)


# ──────────────────────────── PID Discovery Scanner ─────────────────────────

def scan_mode21_pids(j2534, ch_id, ecu_addr=None, pid_range=range(0x00, 0x80), protocol_id=None):
    """
    Brute-force scan of Mode 21 PIDs. Returns dict of pid -> raw_response_bytes.
    Takes ~90 seconds for full 0x00-0x7F range.
    """
    cfg = get_active_enhanced_config()
    ecu_addr = cfg["efi_addr"] if ecu_addr is None else ecu_addr
    protocol_id = cfg["proto_id"] if protocol_id is None else protocol_id

    found = {}
    total = len(list(pid_range))
    print(f"\n[SCAN] Brute-force Mode 21 (SID 0x21) PIDs {list(pid_range)[0]:02X}-{list(pid_range)[-1]:02X} "
          f"on ECU 0x{ecu_addr:02X}...")
    print(f"[SCAN] Αναμενόμενος χρόνος: ~{total * 0.65:.0f} δευτερόλεπτα\n")

    for pid in pid_range:
        result = query_mode21(j2534, ch_id, pid, ecu_addr=ecu_addr, protocol_id=protocol_id)
        if result is not None and len(result) > 0:
            known = MODE21_PIDS.get(pid)
            label = known[0] if known else "UNKNOWN"
            raw_hex = ' '.join(f'{b:02X}' for b in result[:8])
            print(f"  [FOUND] PID 0x{pid:02X} ({label:30s}) -> [{raw_hex}]")
            found[pid] = result
        time.sleep(0.05)  # 50ms inter-query gap to avoid ECU buffer overflow

    print(f"\n[SCAN] Ολοκληρώθηκε. Βρέθηκαν {len(found)} PIDs.\n")
    return found


def scan_mode22_dids(j2534, ch_id, ecu_addr=None,
                     did_hi_range=(0x0A, 0x0C, 0x0E, 0xF1),
                     did_lo_range=range(0x00, 0x20),
                     protocol_id=None):
    """
    Brute-force scan of Mode 22 DIDs for specified high bytes.
    """
    cfg = get_active_enhanced_config()
    ecu_addr = cfg["efi_addr"] if ecu_addr is None else ecu_addr
    protocol_id = cfg["proto_id"] if protocol_id is None else protocol_id

    found = {}
    print(f"\n[SCAN] Brute-force Mode 22 (SID 0x22) DIDs on ECU 0x{ecu_addr:02X}...")
    for hi in did_hi_range:
        for lo in did_lo_range:
            result = query_mode22(j2534, ch_id, hi, lo, ecu_addr=ecu_addr, protocol_id=protocol_id)
            if result is not None and len(result) > 0:
                raw_hex = ' '.join(f'{b:02X}' for b in result[:8])
                did_key = (ecu_addr, hi, lo)
                known = MODE22_DIDS.get(did_key)
                label = known[0] if known else "UNKNOWN"
                print(f"  [FOUND] DID 0x{hi:02X}{lo:02X} ({label:30s}) -> [{raw_hex}]")
                found[(hi, lo)] = result
            time.sleep(0.05)
    print(f"\n[SCAN] Mode 22 ολοκληρώθηκε. Βρέθηκαν {len(found)} DIDs.\n")
    return found


# ───────────────────────────── Live Logger ──────────────────────────────────

FAST_PIDS_M21 = [0x01, 0x08, 0x0C, 0x10, 0x14, 0x20, 0x24, 0x60]  # VVT, Knock, Injector, A/F, Battery
FULL_PIDS_M21 = list(MODE21_PIDS.keys())                            # Όλοι οι γνωστοί PIDs

FAST_PIDS_M01 = [0x42, 0x0C, 0x06, 0x10, 0x0E]                     # Volt, RPM, STFT, MAF, Adv
FULL_PIDS_M01 = [0x42, 0x0C, 0x0D, 0x04, 0x11, 0x05, 0x06, 0x07, 0x10, 0x0E, 0x03]


def decode_mode01(pid, raw):
    """Αποκωδικοποίηση Mode 01 Standard OBD-II PIDs."""
    if not raw:
        return None
    A = raw[0] if len(raw) > 0 else 0
    B = raw[1] if len(raw) > 1 else 0
    if pid == 0x42: return round(((A * 256) + B) / 1000.0, 2)
    if pid == 0x0C: return int(((A * 256) + B) / 4)
    if pid == 0x0D: return A
    if pid == 0x04: return round((A * 100.0) / 255.0, 1)
    if pid == 0x11: return round((A * 100.0) / 255.0, 1)
    if pid == 0x05: return A - 40
    if pid == 0x06: return round((A - 128) * 100.0 / 128.0, 2)
    if pid == 0x07: return round((A - 128) * 100.0 / 128.0, 2)
    if pid == 0x10: return round(((A * 256) + B) / 100.0, 2)
    if pid == 0x0E: return round(A / 2.0 - 64.0, 1)
    if pid == 0x03: return A
    return raw[0]


def query_mode01(j2534, ch_id, pid, ecu_addr=0x6A, protocol_id=ISO9141, retries=2, timeout_ms=200):
    req = build_kline_header(protocol_id, ecu_addr, 2) + [0x01, pid]
    return raw_query(
        j2534, ch_id, req, response_sid=0x41, response_extra=pid,
        retries=retries, timeout_ms=timeout_ms, protocol_id=protocol_id,
    )


E12_EXTENDED_MODE01_PIDS = {
    0xE1: ("DTC / Readiness Ext", 2),
    0xE4: ("Engine Status E4",    1),
    0xE6: ("Injector / IACV E6",  1),
    0xE8: ("Switch Flags E8",     3),
    0xE9: ("Fuel / VVT Ext E9",   4),
    0xEB: ("Sensor Ext EB",       2),
    0xEF: ("Actuator Status EF",  3),
}


def decode_obd_bitmap(base_pid: int, data_bytes) -> list:
    """Decode a 4-byte OBD-II PID availability bitmap (e.g. 0xA0 -> 0xA1..0xC0)."""
    if not data_bytes or len(data_bytes) < 4:
        return []
    supported = []
    for byte_idx in range(4):
        b = int(data_bytes[byte_idx])
        for bit in range(8):
            if b & (0x80 >> bit):
                pid = base_pid + 1 + byte_idx * 8 + bit
                if pid <= 0xFF:
                    supported.append(pid)
    return supported


def decode_mode30_bitmap(bitmap_bytes) -> list:
    """Decode 4-byte Toyota Mode 0x30 supported Active Test IDs bitmap (1-based IDs 0x01..0x20)."""
    if not bitmap_bytes or len(bitmap_bytes) < 4:
        return []
    supported = []
    for byte_idx, val in enumerate(bitmap_bytes[:4]):
        for bit in range(8):
            if int(val) & (0x80 >> bit):
                supported.append(byte_idx * 8 + bit + 1)
    return supported


def query_mode30_supported(j2534, ch_id, ecu_addr=0x6A, protocol_id=ISO9141, timeout_ms=250) -> dict:
    """Safely probe Mode 0x30 support (68 6A F1 30 00, then bare 68 6A F1 30) without triggering actuators."""
    for sub in ([0x30, 0x00], [0x30]):
        try:
            j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)
        except Exception:
            pass
        req = build_kline_header(protocol_id, ecu_addr, len(sub)) + sub
        tx = PASSTHRU_MSG()
        tx.ProtocolID = protocol_id
        tx.DataSize = len(req)
        for i, b in enumerate(req):
            tx.Data[i] = b
        num = ctypes.c_ulong(1)
        if j2534.PassThruWriteMsgs(ch_id, ctypes.byref(tx), ctypes.byref(num), ctypes.c_ulong(300)) != 0:
            continue
        for _ in range(KLINE_MAX_READS):
            rx = PASSTHRU_MSG()
            rx_n = ctypes.c_ulong(1)
            stat = j2534.PassThruReadMsgs(ch_id, ctypes.byref(rx), ctypes.byref(rx_n), ctypes.c_ulong(timeout_ms))
            if stat != 0 or rx_n.value == 0:
                break
            if rx.RxStatus & KLINE_SKIP_RX_STATUS:
                continue
            data = list(rx.Data[: rx.DataSize])
            if data[:len(req)] == req:
                continue
            matched = match_kline_response(data, 0x70)
            if matched is not None:
                return {"supported": True, "request": sub, "payload": list(matched), "raw": data, "nrc": None}
            nrc = kline_nrc(data, 0x30)
            if nrc == 0x78:
                continue
            if nrc is not None:
                return {"supported": nrc != 0x11, "request": sub, "payload": [], "raw": data, "nrc": nrc}
    return {"supported": False, "request": [0x30, 0x00], "payload": [], "raw": [], "nrc": None}


def scan_mode01_extended_and_mode30(
    j2534,
    ch_id,
    ecu_addr=0x6A,
    protocol_id=ISO9141,
    pid_start=0xA0,
    pid_end=0xFF,
    stop_fn=None,
    progress_cb=None,
) -> dict:
    """
    Scan Mode 01 extended range (0xA0-0xFF, checking bitmaps 0xA0/0xC0/0xE0 first)
    and safely probe Mode 0x30 (30 00 / 30). Queries only advertised PIDs when any bitmap
    responds, otherwise sweeps pid_start..pid_end. Calls progress_cb(line) live on hits.
    """
    def _emit(line: str):
        if progress_cb:
            progress_cb(line)

    try:
        j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)
    except Exception:
        pass

    bitmap_pids = {}
    mode01_pids = {}

    for base in (0xA0, 0xC0, 0xE0):
        if stop_fn and stop_fn():
            break
        if pid_start <= base <= pid_end:
            raw = query_mode01(j2534, ch_id, base, ecu_addr=ecu_addr, protocol_id=protocol_id, retries=1, timeout_ms=150)
            if raw is not None:
                raw_list = list(raw)
                mode01_pids[base] = raw_list
                supported = decode_obd_bitmap(base, raw_list)
                bitmap_pids[base] = supported
                hex_bm = " ".join(f"{b:02X}" for b in raw_list)
                sup_str = ", ".join(f"0x{p:02X}" for p in supported) if supported else "none"
                _emit(f"  [BITMAP] Mode 01 0x{base:02X} = [{hex_bm}] -> advertised: {sup_str}")

    advertised = sorted(
        {
            p
            for lst in bitmap_pids.values()
            for p in lst
            if pid_start <= p <= pid_end and p not in mode01_pids
        }
    )
    target_pids = advertised if advertised else [
        p for p in range(pid_start, pid_end + 1) if p not in mode01_pids
    ]
    if advertised:
        _emit(f"  [SCAN] Using Mode 01 bitmaps ({len(advertised)} advertised PIDs)...")
    else:
        _emit(f"  [SCAN] No Mode 01 bitmap support advertised; sweeping 0x{pid_start:02X}-0x{pid_end:02X}...")

    for pid in target_pids:
        if stop_fn and stop_fn():
            break
        raw = query_mode01(j2534, ch_id, pid, ecu_addr=ecu_addr, protocol_id=protocol_id, retries=1, timeout_ms=120)
        if raw is not None:
            raw_list = list(raw)
            mode01_pids[pid] = raw_list
            hex_str = " ".join(f"{b:02X}" for b in raw_list[:12])
            known_e12 = E12_EXTENDED_MODE01_PIDS.get(pid)
            lbl = f" ({known_e12[0]})" if known_e12 else ""
            _emit(f"  [FOUND] Mode 01 PID 0x{pid:02X}{lbl} -> [{hex_str}]")
        time.sleep(0.02)

    mode30_res = {"supported": False, "request": [0x30, 0x00], "payload": [], "raw": [], "nrc": None}
    if not (stop_fn and stop_fn()):
        mode30_res = query_mode30_supported(j2534, ch_id, ecu_addr=ecu_addr, protocol_id=protocol_id)

    return {
        "bitmaps": bitmap_pids,
        "mode01": mode01_pids,
        "mode30": mode30_res,
    }


def _resolve_data_dir():
    """Επιλύει τον φάκελο δεδομένων (logs/templates) για repo (OBD/data) και εγκατάσταση."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    if os.path.basename(here).lower() == "src" and os.path.basename(parent).lower() == "desktop":
        repo_data = os.path.join(os.path.dirname(parent), "data")
        if os.path.isdir(repo_data):
            return repo_data
    for candidate in (r"C:\ToyotaDiagnosticStudio", r"C:\OBD"):
        if os.path.exists(candidate):
            return candidate
    return here


def run_logger(j2534, dev_id, ch_id, fast_mode=False, active_m21_pids=None, log_emps=False):
    """
    Συνδυαστική καταγραφή Mode 01 (standard) + Mode 21 (Toyota enhanced)
    + Mode 22 (EMPS optional).
    """
    m01_pids = FAST_PIDS_M01 if fast_mode else FULL_PIDS_M01
    csv_m01_pids = [0x42, 0x0C, 0x05, 0x06, 0x07, 0x10, 0x0E] if fast_mode else FULL_PIDS_M01
    m21_pids = active_m21_pids if active_m21_pids else (FAST_PIDS_M21 if fast_mode else FULL_PIDS_M21)

    # Δημιουργία header CSV
    m01_names = {
        0x42: "v_ecu", 0x0C: "rpm", 0x0D: "speed_kmh", 0x04: "load_pct",
        0x11: "tps_pct", 0x05: "coolant_c", 0x06: "stft_pct", 0x07: "ltft_pct",
        0x10: "maf_gs", 0x0E: "ign_adv", 0x03: "fuel_sys"
    }
    headers = ["timestamp"]
    headers += [m01_names.get(p, f"m01_{p:02X}") for p in csv_m01_pids]
    headers += [MODE21_PIDS[p][0].replace(" ", "_").replace("/", "_") for p in m21_pids if p in MODE21_PIDS]
    if log_emps:
        headers += ["EMPS_Torque_Nm", "EMPS_Motor_A", "EMPS_Battery_V"]

    tag = "FAST" if fast_mode else "FULL"
    base_dir = _resolve_data_dir()
    logs_dir = os.path.join(base_dir, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    prof_v = "toyota"
    try:
        from toyota_vehicles import get_vehicle_registry
        active_v = get_vehicle_registry().get_active()
        v = active_v.get("name", "") if isinstance(active_v, dict) else ""
        if not v:
            prof_path = os.path.join(base_dir, "templates", "vehicle_profile.json")
            if os.path.exists(prof_path):
                with open(prof_path, "r", encoding="utf-8") as pf:
                    v = json.load(pf).get("vehicle_name", "")
        if v:
            prof_v = re.sub(r"[^a-zA-Z0-9_-]", "_", v).strip("_").lower()
    except Exception:
        pass
    fname = os.path.join(logs_dir, f"{prof_v}_ENH_{tag}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
    print(f"\n[LOGGER] Καταγραφή Mode01 + Mode21 ({'FAST' if fast_mode else 'FULL'}) -> {fname}")
    print(f"[LOGGER] Mode 01 PIDs: {len(m01_pids)} | Mode 21 PIDs: {len(m21_pids)} | EMPS: {'ON' if log_emps else 'OFF'}")
    print("[LOGGER] Ctrl+C για διακοπή\n")

    loop_count = 0
    emps_fail_count = 0
    from toyota_logger import SmartVoltageReader
    v_reader = SmartVoltageReader(
        j2534, dev_id, ch_id,
        read_m01_fn=lambda pid: query_mode01(j2534, ch_id, pid),
    )

    # Αρχική ανάγνωση αργών PIDs (Coolant 0x05 & LTFT 0x07) & ανανέωση ανά 4.0s σε FAST mode
    cached_ect = decode_mode01(0x05, query_mode01(j2534, ch_id, 0x05))
    cached_ltft = decode_mode01(0x07, query_mode01(j2534, ch_id, 0x07))
    last_slow_poll = time.monotonic()

    with open(fname, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)

        while True:
            loop_count += 1
            row = {}

            # Mode 01 Standard OBD-II (ταχέα PIDs πρώτα ώστε το v_reader να έχει το τρέχον rpm)
            for pid in m01_pids:
                if pid == 0x42:
                    continue
                raw = query_mode01(j2534, ch_id, pid)
                val = decode_mode01(pid, raw)
                col = m01_names.get(pid, f"m01_{pid:02X}")
                row[col] = val if val is not None else ""
                if pid == 0x05 and val is not None:
                    cached_ect = val
                elif pid == 0x07 and val is not None:
                    cached_ltft = val

            if fast_mode:
                now_m = time.monotonic()
                if now_m - last_slow_poll >= 4.0:
                    ect_val = decode_mode01(0x05, query_mode01(j2534, ch_id, 0x05))
                    ltft_val = decode_mode01(0x07, query_mode01(j2534, ch_id, 0x07))
                    if ect_val is not None:
                        cached_ect = ect_val
                    if ltft_val is not None:
                        cached_ltft = ltft_val
                    last_slow_poll = now_m
                row["coolant_c"] = cached_ect if cached_ect is not None else ""
                row["ltft_pct"] = cached_ltft if cached_ltft is not None else ""

            if 0x42 in m01_pids:
                row["v_ecu"] = v_reader.read(row.get("rpm"))

            # Mode 21 Toyota Enhanced
            for pid in m21_pids:
                if pid not in MODE21_PIDS:
                    continue
                name, unit, _, expected_bytes, decode_fn = MODE21_PIDS[pid]
                raw = query_mode21(j2534, ch_id, pid)
                try:
                    val = decode_fn(raw) if (raw and len(raw) >= expected_bytes) else ""
                except Exception:
                    val = ""
                col = name.replace(" ", "_").replace("/", "_")
                row[col] = val

            if not row.get("v_ecu") and row.get("Battery_Voltage"):
                row["v_ecu"] = row["Battery_Voltage"]

            # Mode 22 EMPS (με χαμηλό timeout για προστασία του K-Line keep-alive)
            if log_emps:
                # Αν το EMPS δεν απαντά για 3 συνεχόμενους κύκλους, ρωτάμε αραιότερα (κάθε 20 κύκλους)
                should_query_emps = (emps_fail_count < 3) or (loop_count % 20 == 0)
                got_emps_data = False

                if should_query_emps:
                    emps_addr = get_active_enhanced_config()["emps_addr"]
                    for did_hi, did_lo, col_name in [
                        (0x0A, 0x01, "EMPS_Torque_Nm"),
                        (0x0A, 0x02, "EMPS_Motor_A"),
                        (0x0C, 0x01, "EMPS_Battery_V"),
                    ]:
                        raw = query_mode22(j2534, ch_id, did_hi, did_lo, emps_addr, retries=1, timeout_ms=120)
                        if raw and len(raw) >= 2:
                            got_emps_data = True
                            val = round(((raw[0] * 256) + raw[1] - 32768) / 10.0, 1)
                            if col_name == "EMPS_Motor_A":
                                val = round(((raw[0] * 256) + raw[1] - 32768) / 100.0, 2)
                            elif col_name == "EMPS_Battery_V":
                                val = round(((raw[0] * 256) + raw[1]) / 1000.0, 2)
                        else:
                            val = ""
                        row[col_name] = val

                    if got_emps_data:
                        emps_fail_count = 0
                    else:
                        emps_fail_count += 1
                else:
                    row["EMPS_Torque_Nm"] = ""
                    row["EMPS_Motor_A"] = ""
                    row["EMPS_Battery_V"] = ""

            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

            # Print live
            vvt_a   = row.get("VVT_Actual_Advance", "")
            vvt_t   = row.get("VVT_Target_Advance", "")
            knock   = row.get("Total_Knock_Retard", "")
            inj     = row.get("Injector_PW_Average", "")
            af      = row.get("Target_A_F_Ratio", "")
            volt    = row.get("v_ecu", "")
            rpm     = row.get("rpm", "")

            print(f"{ts[11:]} | V:{volt}V | RPM:{rpm} | "
                  f"VVT:{vvt_a}°/{vvt_t}° | Knock:{knock}° | "
                  f"INJ:{inj}ms | A/F:{af}λ")

            writer.writerow([ts] + [row.get(h, "") for h in headers[1:]])
            f.flush()
            time.sleep(0.03 if fast_mode else 0.08)


# ─────────────────────────────────── Main ───────────────────────────────────

def connect_j2534():
    from toyota_logger import load_j2534_dll
    dll_path = find_mvci_dll()
    if not dll_path:
        raise FileNotFoundError("Δεν βρέθηκε το αρχείο MVCI32.dll.")
    print(f"[J2534] DLL: {dll_path}")
    j2534 = load_j2534_dll(dll_path)
    if not j2534:
        raise RuntimeError("Αδυναμία φόρτωσης του MVCI32.dll.")
    dev_id = ctypes.c_ulong()
    ch_id  = ctypes.c_ulong()

    if j2534.PassThruOpen(None, ctypes.byref(dev_id)) != 0:
        raise RuntimeError("PassThruOpen απέτυχε. Ελέγξτε το USB.")

    cfg = get_active_enhanced_config()
    ch_id, efi_addr, proto_id = open_enhanced_channel(j2534, dev_id, cfg, target="efi")
    if ch_id:
        print(f"[J2534] Σύνδεση OK! ({cfg['proto_name']} @ 0x{efi_addr:02X})")
        return j2534, dev_id, ch_id

    ch_id = ctypes.c_ulong()
    if j2534.PassThruConnect(dev_id, ISO9141, 0, 10400, ctypes.byref(ch_id)) != 0:
        raise RuntimeError("PassThruConnect (ISO 9141-2) απέτυχε.")

    mask = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
    pat  = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
    fid  = ctypes.c_ulong()
    if j2534.PassThruStartMsgFilter(ch_id, PASS_FILTER,
                                     ctypes.byref(mask), ctypes.byref(pat),
                                     None, ctypes.byref(fid)) != 0:
        print("[J2534] Προειδοποίηση: απέτυχε η εγκατάσταση φίλτρου μηνυμάτων (pass-all).")

    in_b  = (ctypes.c_ubyte * 1)(0x33)
    out_b = (ctypes.c_ubyte * 2)()
    in_a  = SBYTE_ARRAY(1, in_b)
    out_a = SBYTE_ARRAY(2, out_b)
    if j2534.PassThruIoctl(ch_id, FIVE_BAUD_INIT,
                            ctypes.byref(in_a), ctypes.byref(out_a)) != 0:
        raise RuntimeError("5-Baud Init απέτυχε. Διακόπτης στο ON;")
    j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)

    print("[J2534] Σύνδεση OK!")
    return j2534, dev_id, ch_id


def print_help():
    print("""
Toyota Enhanced Diagnostic Scanner - Toyota VVT-i (ISO 9141-2 / J2534)
========================================================================
Χρήση:
  python toyota_enhanced.py [ΕΝΤΟΛΗ] [ΠΑΡΑΜΕΤΡΟΙ]

Εντολές:
  scan21              Brute-force σάρωση Mode 21 PIDs (0x00-0x7F)
  scan22              Brute-force σάρωση Mode 22 DIDs (EMPS + EFI)
  scan_all            Πλήρης σάρωση Mode 21 + Mode 22
  log                 Καταγραφή Mode01 + Mode21 (FULL, όλοι οι γνωστοί PIDs)
  log --fast          Καταγραφή Mode01 + Mode21 (FAST, 8 βασικοί PIDs)
  log --emps          Καταγραφή + Mode22 EMPS (ρεύμα τιμονιού, ροπή)
  log --fast --emps   Συνδυαστική γρήγορη καταγραφή με EMPS

Παραδείγματα:
  python toyota_enhanced.py scan21
  python toyota_enhanced.py log --fast --emps
  python toyota_enhanced.py scan_all
""")


def main():
    args = sys.argv[1:]

    if not args or "--help" in args or "-h" in args:
        print_help()
        return

    cmd = args[0].lower() if args else "log"
    fast_mode = "--fast" in args
    log_emps  = "--emps" in args

    try:
        j2534, dev_id, ch_id = connect_j2534()
    except Exception as e:
        print(f"[ERROR] {e}")
        return

    try:
        if cmd == "scan21":
            found = scan_mode21_pids(j2534, ch_id, None, range(0x00, 0x80))
            print("\n[ΑΠΟΤΕΛΕΣΜΑ] Active Mode 21 PIDs:")
            for pid, raw in found.items():
                known = MODE21_PIDS.get(pid)
                if known:
                    try:
                        val = known[4](raw)
                        print(f"  0x{pid:02X}  {known[0]:35s} = {val} {known[1]}")
                    except Exception:
                        print(f"  0x{pid:02X}  {known[0]:35s} = [raw: {' '.join(f'{b:02X}' for b in raw[:6])}]")
                else:
                    print(f"  0x{pid:02X}  {'UNKNOWN':35s} = [{' '.join(f'{b:02X}' for b in raw[:6])}]")

        elif cmd == "scan22":
            print("\n[SCAN22] EMPS ECU Primary (0x40):")
            res_40 = scan_mode22_dids(j2534, ch_id, ECU_EMPS,
                                      did_hi_range=[0x0A, 0x0B, 0x0C, 0x0D, 0x0E],
                                      did_lo_range=range(0x00, 0x20))
            if not res_40:
                print("\n[SCAN22] Δοκιμή EMPS Secondary Address (0x29)...")
                scan_mode22_dids(j2534, ch_id, ECU_EMPS_ALT,
                                 did_hi_range=[0x0A, 0x0B, 0x0C, 0x0D, 0x0E],
                                 did_lo_range=range(0x00, 0x20))
            print("\n[SCAN22] EFI ECU (0xEA):")
            scan_mode22_dids(j2534, ch_id, ECU_EFI,
                             did_hi_range=[0xF1],
                             did_lo_range=[0x90, 0x01, 0x91, 0x92, 0x80])

        elif cmd == "scan_all":
            scan_mode21_pids(j2534, ch_id, None, range(0x00, 0x80))
            scan_mode22_dids(j2534, ch_id, ECU_EMPS,
                             did_hi_range=[0x0A, 0x0B, 0x0C, 0x0D],
                             did_lo_range=range(0x00, 0x10))

        elif cmd == "log":
            run_logger(j2534, dev_id, ch_id, fast_mode=fast_mode, log_emps=log_emps)

        else:
            print(f"[ERROR] Άγνωστη εντολή: {cmd}")
            print_help()

    except KeyboardInterrupt:
        print("\n[STOP] Διακοπή από χρήστη.")
    finally:
        try:
            j2534.PassThruDisconnect(ch_id)
            j2534.PassThruClose(dev_id)
        except Exception:
            pass


if __name__ == "__main__":
    main()
