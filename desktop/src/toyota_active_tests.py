"""
Toyota Techstream Active Actuator Tests - Toyota VVT-i (ISO 9141-2 / KWP2000)
Direct J2534 actuator diagnostic control via Toyota Mode 0x30 / KWP2000 IO Control:

Supported Active Tests:
  [1] Fuel Pump Relay (Circuit Opening Relay)       -> Prime fuel line / check pressure
  [2] Cylinder Power Balance (Cut Injector 1-4)     -> Isolate misfire / dead cylinder at idle
  [3] VVT-i Actuator Test (OCV Solenoid Step)       -> Test intake cam phaser movement at idle
  [4] Radiator Cooling Fan Relay (Low / High)       -> Test fan relays & motors
  [5] A/C Magnetic Compressor Clutch                -> Click compressor clutch relay
  [6] Check Engine Light (MIL Dashboard Bulb Test)   -> Verify instrument cluster bulb
  [7] EVAP Canister Purge VSV Solenoid              -> Pulse vacuum switching valve
  [8] EMPS P/S Warning Lamp & Steering Relay        -> Test power steering dash indicator
  [9] ABS Warning Lamp & Pump Motor Test            -> Test ABS dash light & solenoid click
"""

import ctypes
import winreg
import time
import os
import sys
from datetime import datetime
from toyota_logger import (
    extract_kline_payload, match_kline_response, kline_nrc, KLINE_SKIP_RX_STATUS, KLINE_MAX_READS,
)
from toyota_probe import get_active_enhanced_config, build_kline_header, open_enhanced_channel
from toyota_enhanced import decode_mode30_bitmap
from toyota_app_log import get_logger

log = get_logger("active_tests")

ISO9141 = 3
PASS_FILTER = 1
FIVE_BAUD_INIT = 0x04
# J2534-1 v04.04: 0x07 is CLEAR_TX_BUFFER, 0x08 is CLEAR_RX_BUFFER (Techstream calls 0x08 before every request)
CLEAR_RX_BUFFER = 0x08

ECU_EFI  = 0xEA   # Engine ECU (Denso VVT-i)
ECU_EMPS = 0x40   # Electric Power Steering ECU (K-Line alt: 0x32 @ 9600 FastInit)
ECU_ABS  = 0x28   # Anti-lock Brake System ECU
EFI_TESTER_ADDR = 0xF0

# Επιβεβαιωμένα Corolla E12 Engine Mode 0x30 commands (από Techstream J2534 trace)
E12_MODE30_COMMANDS = {
    "RELAY_05_BIT02_ON":  [0x68, 0x6A, 0xF0, 0x30, 0x05, 0x02, 0x02],  # αλλάζει PID 01 EF byte1 -> 0x02
    "RELAY_05_BIT02_OFF": [0x68, 0x6A, 0xF0, 0x30, 0x05, 0x02, 0x00],
    "RELAY_05_BIT10_ON":  [0x68, 0x6A, 0xF0, 0x30, 0x05, 0x10, 0x10],  # αλλάζει PID 01 EF byte1 -> 0x10
    "RELAY_05_BIT10_OFF": [0x68, 0x6A, 0xF0, 0x30, 0x05, 0x10, 0x00],
    "ACT_09_BIT02_ON":    [0x68, 0x6A, 0xF0, 0x30, 0x09, 0x02, 0x02],
    "ACT_09_BIT02_OFF":   [0x68, 0x6A, 0xF0, 0x30, 0x09, 0x02, 0x00],
    "ACT_09_BIT01_ON":    [0x68, 0x6A, 0xF0, 0x30, 0x09, 0x01, 0x01],
    "ACT_09_BIT01_OFF":   [0x68, 0x6A, 0xF0, 0x30, 0x09, 0x01, 0x00],
    "ACT_04_BIT01_ON":    [0x68, 0x6A, 0xF0, 0x30, 0x04, 0x01, 0x01],
    "ACT_04_BIT01_OFF":   [0x68, 0x6A, 0xF0, 0x30, 0x04, 0x01, 0x00],
    "INJ_OR_STEP_01":     [0x68, 0x6A, 0xF0, 0x30, 0x01, 0x40],        # 1-byte parameter (0x40 / 0xFF)
    "STEP_02_ADJUST":     [0x68, 0x6A, 0xF0, 0x30, 0x02, 0x66],        # 1-byte parameter (0x66..0x5D)
}

# The tests offered in the app: exactly the frames captured from Techstream (logs/techstream_e12.txt,
# 2026-11-29, engine off, ignition on), nothing else.
#   kind "mask": 30 <id> <mask> <mask>  switches the bit on, 30 <id> <mask> 00 switches it off.
#   kind "byte": 30 <id> <value>        sets a one-byte parameter; only captured values are listed.
# "watch" is the Mode 01 PID shown before / during / after the test:
#   - id 0x05: in the capture bit 0x02 / 0x10 appeared in PID EF byte 2 while the test was on.
#   - id 0x02: Techstream started its value sweep (66 -> 5D) at the value PID E6 reported (0x66/0x67).
#   - ids 0x09, 0x04, 0x01: no Mode 01 PID changed in the capture; EF is shown for reference.
# "name_key" (i18n): the name Techstream gives the same request id / mask in its legacy engine
# active-test definitions (catalog.sqlite: legacy_operation_programs -> legacy_operation_defs, identical
# in Engine_P3/Engine_2_P3/Engine_P4/Engine_P4_2/Engine_AdjustP4/Engine2AdjustP4/ECD_P3). On the car
# (2026-12-01, v0.9.5) 0x05 bit 0x02 ran the fuel pump and 0x05 bit 0x10 clicked like a valve, as named.
# "engine": the state in which the test shows an effect ("off" = ignition ON, engine stopped;
# "run" = engine idling, parked; "run_ac" = idling with the A/C switched on). "desc_key": what to expect.
# "engine_guard": "stopped" = the test is refused unless Mode 01 PID 0C reports 0 rpm.
#
# Seen on the car with the engine running (2026-12-01 17:33, dev build):
#   - PID EF byte 2 bit 0x02 is set whenever the fuel pump runs (engine running), byte 1 bit 0x01 while
#     the A/C is on; the A/C cut test cleared that bit, so 0x04 bit 0x01 really is the A/C cut.
#   - id 0x02: PID E6 follows the commanded value (8A -> 66, 8B -> 5D), so E6 is the ISC position. The
#     captured values are absolute positions taken with the engine stopped (E6 rested at 0x66). At a warm
#     idle E6 was 0x8A; forcing 0x5D was followed by the ECU going silent and an engine restart, i.e. the
#     engine most likely stalled. Techstream itself starts this test from the live value (catalog:
#     initial value from a monitor), so the two captured values are only safe with the engine stopped.
#   - id 0x01: catalog range is 0x40..0xFF with 0x80 = no change; (raw - 128) / 5.12 gives Toyota's
#     documented -12.5 % .. +24.8 %, so the captured values are the two ends of Techstream's range.
E12_ACTIVE_TESTS = [
    {"key": "T05_B02", "id": 0x05, "kind": "mask", "mask": 0x02, "watch": 0xEF, "name_key": "act_e12_name_fuel_pump",
     "desc_key": "act_e12_desc_fuel_pump", "engine": "off"},
    {"key": "T05_B10", "id": 0x05, "kind": "mask", "mask": 0x10, "watch": 0xEF, "name_key": "act_e12_name_evap_vsv",
     "desc_key": "act_e12_desc_evap_vsv", "engine": "off"},
    {"key": "T09_B01", "id": 0x09, "kind": "mask", "mask": 0x01, "watch": 0xEF, "name_key": "act_e12_name_idle_fc_prohibit",
     "desc_key": "act_e12_desc_idle_fc_prohibit", "engine": "run"},
    {"key": "T09_B02", "id": 0x09, "kind": "mask", "mask": 0x02, "watch": 0xEF, "name_key": "act_e12_name_tc_te1",
     "desc_key": "act_e12_desc_tc_te1", "engine": "run"},
    {"key": "T04_B01", "id": 0x04, "kind": "mask", "mask": 0x01, "watch": 0xEF, "name_key": "act_e12_name_ac_cut",
     "desc_key": "act_e12_desc_ac_cut", "engine": "run_ac"},
    {"key": "T01_V40", "id": 0x01, "kind": "byte", "value": 0x40, "watch": 0xEF, "name_key": "act_e12_name_injection_volume",
     "desc_key": "act_e12_desc_injection_volume", "engine": "run"},
    {"key": "T01_VFF", "id": 0x01, "kind": "byte", "value": 0xFF, "watch": 0xEF, "name_key": "act_e12_name_injection_volume",
     "desc_key": "act_e12_desc_injection_volume", "engine": "run"},
    {"key": "T02_V66", "id": 0x02, "kind": "byte", "value": 0x66, "watch": 0xE6, "name_key": "act_e12_name_isc_step",
     "desc_key": "act_e12_desc_isc_step", "engine": "off", "engine_guard": "stopped"},
    {"key": "T02_V5D", "id": 0x02, "kind": "byte", "value": 0x5D, "watch": 0xE6, "name_key": "act_e12_name_isc_step",
     "desc_key": "act_e12_desc_isc_step", "engine": "off", "engine_guard": "stopped"},
]
E12_ENGINE_REQ_KEYS = {"off": "act_e12_req_off", "run": "act_e12_req_run", "run_ac": "act_e12_req_run_ac"}
E12_ACTUATOR_STATUS_PID = 0xEF   # Mode 01 PID whose bytes follow the switched outputs

# Bits of PID 01 EF identified on the car (reply is 3 bytes [b0, b1, b2]; idle with ignition on = 00 00 02):
#   byte 0 bit 0x01  A/C on        (01 02 02 with the A/C running; the A/C cut test cleared it)
#   byte 1 bit 0x02  fuel pump     (set by the fuel pump test and whenever the engine runs)
#   byte 1 bit 0x10  EVAP purge VSV (set by the EVAP test)
E12_PID_EF_BITS = (
    ("ac_clutch", 0, 0x01, "A/C Clutch"),
    ("fuel_pump", 1, 0x02, "Fuel Pump"),
    ("evap_vsv",  1, 0x10, "EVAP VSV"),
)


def decode_e12_pid_ef(raw_bytes):
    """Decode a PID 01 EF payload into {"ac_clutch", "fuel_pump", "evap_vsv": bool, "raw": [...]}, or None."""
    if not raw_bytes or len(raw_bytes) < 2:
        return None
    out = {key: bool(raw_bytes[idx] & mask) for key, idx, mask, _label in E12_PID_EF_BITS}
    out["raw"] = [b & 0xFF for b in raw_bytes]
    return out


def format_e12_pid_ef(raw_bytes):
    """One-line summary of PID 01 EF, e.g. 'A/C Clutch: ON | Fuel Pump: ON | EVAP VSV: OFF' ('' if invalid)."""
    decoded = decode_e12_pid_ef(raw_bytes)
    if not decoded:
        return ""
    return " | ".join(f"{label}: {'ON' if decoded[key] else 'OFF'}" for key, _idx, _mask, label in E12_PID_EF_BITS)


def e12_test_label(test):
    """Neutral label for an E12 test entry, e.g. 'Test 0x05 · bit 0x02' or 'Test 0x02 = 0x66'."""
    if test["kind"] == "mask":
        return f"Test 0x{test['id']:02X} · bit 0x{test['mask']:02X}"
    return f"Test 0x{test['id']:02X} = 0x{test['value']:02X}"


def e12_test_frames(test):
    """Return (on_frame, off_frame) for an E12 test entry; off_frame is None for byte tests."""
    if test["kind"] == "mask":
        mask = test["mask"] & 0xFF
        return build_mode30_frame(test["id"], [mask, mask]), build_mode30_frame(test["id"], [mask, 0x00])
    if test["kind"] == "byte":
        return build_mode30_frame(test["id"], [test["value"] & 0xFF]), None
    raise ValueError(f"Άγνωστο είδος Active Test: {test['kind']}")


def log_test_result(test_name, result_str):
    """Αποθηκεύει το αποτέλεσμα του διαγνωστικού τεστ στον φάκελο C:\\OBD\\tests."""
    try:
        base = r"C:\ToyotaDiagnosticStudio" if os.path.exists(r"C:\ToyotaDiagnosticStudio") else (r"C:\OBD" if os.path.exists(r"C:\OBD") else ".")
        tdir = os.path.join(base, "tests")
        os.makedirs(tdir, exist_ok=True)
        with open(os.path.join(tdir, "active_tests.log"), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {test_name} -> {result_str}\n")
    except Exception:
        pass


def find_mvci_dll():
    reg_paths = [
        r"SOFTWARE\WOW6432Node\PassThruSupport.04.04",
        r"SOFTWARE\PassThruSupport.04.04",
    ]
    for base_path in reg_paths:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as key:
                i = 0
                while True:
                    subkey_name = winreg.EnumKey(key, i)
                    i += 1
                    if "XHORSE" in subkey_name.upper() or "MVCI" in subkey_name.upper():
                        with winreg.OpenKey(key, subkey_name) as subkey:
                            dll_path, _ = winreg.QueryValueEx(subkey, "FunctionLibrary")
                            if dll_path and os.path.exists(dll_path):
                                return dll_path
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


class SBYTE_ARRAY(ctypes.Structure):
    _fields_ = [
        ("NumOfBytes", ctypes.c_ulong),
        ("BytePtr", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def send_actuator_cmd(j2534, channel_id, ecu_addr, test_id, control_param,
                      extra_param=None, timeout_ms=300, protocol_id=ISO9141):
    """
    Toyota Mode 0x30 / KWP2000 IO Control:
    Builds KWP2000 (0x8x, ECU_ADDR, 0xF1) or ISO 9141-2 (0x68, ECU_ADDR, 0xF1) header.
    Expected response: 0x70 TEST_ID ...
    """
    payload = [0x30, test_id, control_param]
    if extra_param is not None:
        payload.append(extra_param)

    req = build_kline_header(protocol_id, ecu_addr, len(payload)) + payload

    try:
        j2534.PassThruIoctl(channel_id, CLEAR_RX_BUFFER, None, None)
    except Exception:
        pass

    tx = PASSTHRU_MSG()
    tx.ProtocolID = protocol_id
    tx.DataSize = len(req)
    for i, b in enumerate(req):
        tx.Data[i] = b

    num_msgs = ctypes.c_ulong(1)
    if j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(300)) != 0:
        return False

    for _ in range(KLINE_MAX_READS):
        rx = PASSTHRU_MSG()
        rx_msgs = ctypes.c_ulong(1)
        r_stat = j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(timeout_ms))
        if r_stat != 0 or rx_msgs.value == 0:
            break
        data = list(rx.Data[: rx.DataSize])
        log.debug(
            "  [ACTUATOR RAW] test=0x%02X ctrl=0x%02X rxstatus=0x%02X data=[%s]",
            test_id,
            control_param,
            rx.RxStatus,
            " ".join(f"{b:02X}" for b in data[:24]) or "EMPTY",
        )
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        if data[:len(req)] == req:
            continue
        matched = match_kline_response(data, 0x70, test_id)
        if matched is None and extract_kline_payload(data) == [0x70]:
            # Pre-facelift Denso ISO 9141-2 ECUs may ACK Mode 30 with bare [48 6B 10 70]
            matched = []
        if matched is not None:
            log.info(
                "  [ACTUATOR OK] test=0x%02X ctrl=0x%02X reply=[%s]",
                test_id,
                control_param,
                " ".join(f"{b:02X}" for b in data[:16]),
            )
            return True
        nrc = kline_nrc(data, 0x30)
        if nrc == 0x78:
            continue
        if nrc is not None:
            log.warning("  [ACTUATOR NRC] test=0x%02X ctrl=0x%02X 7F 30 %02X", test_id, control_param, nrc)
            print(f"    [NRC] 7F 30 {nrc:02X} (Αποτυχία Mode 30 test 0x{test_id:02X})")
            log_test_result(f"ACTUATOR_0x{test_id:02X}", f"NRC 7F 30 {nrc:02X}")
            return False
    return False


def send_mode30_raw(j2534, channel_id, req_bytes, expected_sub=None, timeout_ms=300, protocol_id=ISO9141):
    """Send raw Mode 0x30 frame and return payload bytes after 0x70 (+ expected_sub), or None."""
    try:
        j2534.PassThruIoctl(channel_id, CLEAR_RX_BUFFER, None, None)
    except Exception:
        pass

    tx = PASSTHRU_MSG()
    tx.ProtocolID = protocol_id
    tx.DataSize = len(req_bytes)
    for i, b in enumerate(req_bytes):
        tx.Data[i] = b

    num_msgs = ctypes.c_ulong(1)
    if j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(300)) != 0:
        return None

    for _ in range(KLINE_MAX_READS):
        rx = PASSTHRU_MSG()
        rx_msgs = ctypes.c_ulong(1)
        r_stat = j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(timeout_ms))
        if r_stat != 0 or rx_msgs.value == 0:
            break
        data = list(rx.Data[: rx.DataSize])
        log.debug("  [MODE30 RAW] rxstatus=0x%02X data=[%s]", rx.RxStatus, " ".join(f"{b:02X}" for b in data[:24]) or "EMPTY")
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        if data[:len(req_bytes)] == list(req_bytes):
            continue
        matched = match_kline_response(data, 0x70, expected_sub)
        if matched is not None:
            return matched
        nrc = kline_nrc(data, 0x30)
        if nrc == 0x78:
            continue
        if nrc is not None:
            log.debug("  [MODE30 NRC] 7F 30 %02X", nrc)
            return None
    return None


def build_mode30_frame(test_id, payload=None):
    """Κατασκευάζει frame Mode 0x30 με header 68 6A F0."""
    frame = [0x68, 0x6A, EFI_TESTER_ADDR, 0x30]
    if test_id is not None:
        frame.append(test_id & 0xFF)
        if payload:
            frame.extend(b & 0xFF for b in payload)
    return frame


def query_supported_active_tests(j2534, channel_id, ecu_addr=0x6A, tester_addr=EFI_TESTER_ADDR, protocol_id=ISO9141):
    """Read supported Mode 0x30 Active Test IDs bitmap (68 6A F0 30 00 -> 70 00 <4 bytes>)."""
    if ecu_addr == 0x6A and tester_addr == EFI_TESTER_ADDR and protocol_id == ISO9141:
        req = build_mode30_frame(0x00)
    elif protocol_id == ISO9141:
        req = [0x68, ecu_addr, tester_addr, 0x30, 0x00]
    else:
        req = [0x82, ecu_addr, tester_addr, 0x30, 0x00]
    resp = send_mode30_raw(j2534, channel_id, req, expected_sub=[0x00], protocol_id=protocol_id)
    if not resp or len(resp) < 4:
        return []
    return decode_mode30_bitmap(resp[:4])


def stop_all_active_tests(j2534, channel_id, ecu_addr=0x6A, tester_addr=EFI_TESTER_ADDR, protocol_id=ISO9141):
    """Terminate active Mode 0x30 actuator control and return control to ECU (68 6A F0 30 -> 70)."""
    if ecu_addr == 0x6A and tester_addr == EFI_TESTER_ADDR and protocol_id == ISO9141:
        req = build_mode30_frame(None)
    elif protocol_id == ISO9141:
        req = [0x68, ecu_addr, tester_addr, 0x30]
    else:
        req = [0x81, ecu_addr, tester_addr, 0x30]
    return send_mode30_raw(j2534, channel_id, req, expected_sub=None, protocol_id=protocol_id) is not None


def run_e12_mode30_test(j2534, channel_id, test_id, mode="mask_val", mask=0x00, state=False, value=None):
    """
    Εκτελεί Mode 0x30 test στην E12 (68 6A F0 30 <id> ...) και επαναφέρει πάντα στην ECU.
    - mode='mask_val': [0x68, 0x6A, 0xF0, 0x30, test_id, mask, mask if state else 0x00]
    - mode='byte':     [0x68, 0x6A, 0xF0, 0x30, test_id, value & 0xFF]
    """
    if mode == "mask_val":
        cmd = build_mode30_frame(test_id, [mask & 0xFF, (mask & 0xFF) if state else 0x00])
    elif mode == "byte":
        if value is None:
            raise ValueError("Απαιτείται value για mode='byte'")
        cmd = build_mode30_frame(test_id, [value & 0xFF])
    else:
        raise ValueError(f"Άγνωστο mode Active Test: {mode}")

    try:
        resp = send_mode30_raw(j2534, channel_id, cmd, expected_sub=[test_id & 0xFF])
        return resp is not None
    finally:
        stop_all_active_tests(j2534, channel_id)


def read_e12_actuator_status(j2534, channel_id, timeout_ms=250, pid=E12_ACTUATOR_STATUS_PID):
    """Read a Mode 01 PID with the Techstream tester address (68 6A F0 01 <pid>). Returns bytes or None."""
    req = [0x68, 0x6A, EFI_TESTER_ADDR, 0x01, pid & 0xFF]
    tx = PASSTHRU_MSG()
    tx.ProtocolID = ISO9141
    tx.DataSize = len(req)
    for i, b in enumerate(req):
        tx.Data[i] = b
    num_msgs = ctypes.c_ulong(1)
    if j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(300)) != 0:
        return None
    for _ in range(KLINE_MAX_READS):
        rx = PASSTHRU_MSG()
        rx_msgs = ctypes.c_ulong(1)
        r_stat = j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(timeout_ms))
        if r_stat != 0 or rx_msgs.value == 0:
            break
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        data = list(rx.Data[: rx.DataSize])
        if data[:len(req)] == req:
            continue
        matched = match_kline_response(data, 0x41, pid & 0xFF)
        if matched is not None:
            return matched
    return None


def read_e12_engine_rpm(j2534, channel_id):
    """Engine speed from Mode 01 PID 0C with the Techstream tester address. None when the ECU does not answer."""
    data = read_e12_actuator_status(j2534, channel_id, pid=0x0C)
    if not data or len(data) < 2:
        return None
    return ((data[0] << 8) | data[1]) // 4


def run_e12_active_test(j2534, channel_id, test, hold_s=3.0, supported_ids=None, status_cb=None,
                        sleep_fn=time.sleep, stop_fn=None, watch_cb=None):
    """
    Run one entry of E12_ACTIVE_TESTS: switch on, hold, switch off, return control to the ECU.

    watch_cb(pid, raw_bytes), if given, receives every reading of the watch PID (before / during / after).

    The test is sent only if the ECU itself lists its id in the Mode 0x30 bitmap. While holding,
    the test's "watch" PID (default 01 EF) is polled about twice a second: it shows what the ECU
    changed and keeps the K-Line session alive. The off frame and the "return control" frame are
    sent on every path.

    The engine speed is read first and logged. A test marked "engine_guard": "stopped" is sent only
    when the ECU reports 0 rpm (unknown speed counts as running).

    Returns a dict: ok, reason ("ok", "no_bitmap", "not_declared", "engine_running", "no_rpm",
    "no_reply", "stopped"), supported (list of ids), rpm_before, watch_pid, before / during / after
    (lists of bytes or None).
    """
    def _say(msg):
        log.info("[ACTIVE TEST] %s", msg)
        if status_cb:
            status_cb(msg)

    label = e12_test_label(test)
    watch = test.get("watch", E12_ACTUATOR_STATUS_PID)
    pid_name = f"PID 01 {watch:02X}"
    result = {"ok": False, "reason": "", "supported": [], "watch_pid": watch, "rpm_before": None,
              "before": None, "during": None, "after": None}

    supported = list(supported_ids) if supported_ids is not None else query_supported_active_tests(j2534, channel_id)
    result["supported"] = supported
    if not supported:
        result["reason"] = "no_bitmap"
        _say(f"{label}: the ECU did not report its supported tests (30 00); nothing was sent.")
        return result
    if test["id"] not in supported:
        result["reason"] = "not_declared"
        _say(f"{label}: id 0x{test['id']:02X} is not in the ECU list "
             f"[{', '.join(f'0x{i:02X}' for i in supported)}]; nothing was sent.")
        return result

    rpm = read_e12_engine_rpm(j2534, channel_id)
    result["rpm_before"] = rpm
    _say(f"{label}: engine speed = {'no reply' if rpm is None else f'{rpm} rpm'}")
    if test.get("engine_guard") == "stopped" and (rpm is None or rpm > 0):
        result["reason"] = "no_rpm" if rpm is None else "engine_running"
        _say(f"{label}: this test is only for a stopped engine "
             f"({'engine speed unknown' if rpm is None else 'engine is running'}); nothing was sent.")
        return result

    on_frame, off_frame = e12_test_frames(test)
    fmt = lambda b: " ".join(f"{x:02X}" for x in b) if b else "no reply"

    def _fmt_watch(raw):
        text = f"[{fmt(raw)}]"
        decoded = format_e12_pid_ef(raw) if watch == E12_ACTUATOR_STATUS_PID else ""
        return f"{text} ({decoded})" if decoded else text

    def _notify_watch(raw):
        if watch_cb and raw is not None:
            watch_cb(watch, raw)

    result["before"] = read_e12_actuator_status(j2534, channel_id, pid=watch)
    _notify_watch(result["before"])
    _say(f"{label}: {pid_name} before = {_fmt_watch(result['before'])}")
    try:
        _say(f"{label}: ON  -> {fmt(on_frame)}")
        ack = send_mode30_raw(j2534, channel_id, on_frame, expected_sub=[test["id"] & 0xFF])
        if ack is None:
            result["reason"] = "no_reply"
            _say(f"{label}: the ECU did not acknowledge the command.")
        else:
            result["ok"] = True
            result["reason"] = "ok"
            waited = 0.0
            while waited < hold_s:
                if stop_fn and stop_fn():
                    result["reason"] = "stopped"
                    break
                sleep_fn(0.4)
                waited += 0.5   # 0.4 s sleep plus roughly 0.1 s for the status read
                now = read_e12_actuator_status(j2534, channel_id, pid=watch)
                if now is not None and now != result["during"]:
                    result["during"] = now
                    _notify_watch(now)
                    _say(f"{label}: {pid_name} during = {_fmt_watch(now)}")
    finally:
        if off_frame is not None:
            _say(f"{label}: OFF -> {fmt(off_frame)}")
            send_mode30_raw(j2534, channel_id, off_frame, expected_sub=[test["id"] & 0xFF])
        returned = stop_all_active_tests(j2534, channel_id)
        _say(f"{label}: control returned to the ECU ({'acknowledged' if returned else 'no acknowledgement'}).")
    result["after"] = read_e12_actuator_status(j2534, channel_id, pid=watch)
    _notify_watch(result["after"])
    _say(f"{label}: {pid_name} after = {_fmt_watch(result['after'])}")
    log_test_result(f"E12 {label}", result["reason"].upper())
    return result


def _legacy_test_blocked(proto_id, test_name):
    """
    The generic tests below send 30 <id> <01/00> with tester F1. An ISO 9141-2 Denso engine ECU
    (Corolla E12) reads the same ids as mask/value or one-byte parameter tests, so a generic
    frame would set an arbitrary parameter. Refuse them there; use E12_ACTIVE_TESTS instead.
    """
    if proto_id == ISO9141:
        msg = f"{test_name}: generic Mode 0x30 test is not valid for this ISO 9141-2 ECU; use the E12 tests."
        log.warning(msg)
        print(f"    [!] {msg}")
        log_test_result(test_name, "BLOCKED (ISO 9141-2 ECU)")
        return True
    return False


def _resolve_target(kwargs, target="efi"):
    cfg = get_active_enhanced_config()
    if target == "emps":
        return kwargs.get("ecu_addr", cfg["emps_addr"]), kwargs.get("protocol_id", cfg.get("emps_proto_id", cfg["proto_id"]))
    return kwargs.get("ecu_addr", cfg["efi_addr"]), kwargs.get("protocol_id", cfg["proto_id"])


def test_fuel_pump(j2534, channel_id, duration_sec=5, **kwargs):
    duration_sec = kwargs.get("seconds", duration_sec)
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "FUEL_PUMP"):
        return False
    print(f"\n[+] ΕΝΕΡΓΟΠΟΙΗΣΗ ΑΝΤΛΙΑΣ ΚΑΥΣΙΜΟΥ (Circuit Opening Relay) για {duration_sec} δευτερόλεπτα...")
    ok = send_actuator_cmd(j2534, channel_id, ecu_addr, 0x02, 0x01, protocol_id=proto_id)
    if ok:
        print("    [OK] Εντολή εστάλη επιτυχώς. Αντλία: ON")
        try:
            time.sleep(duration_sec)
        finally:
            # Always restore, even on cancel/exception: never leave the pump relay latched.
            send_actuator_cmd(j2534, channel_id, ecu_addr, 0x02, 0x00, protocol_id=proto_id)
            print("    [OK] Αντλία καυσίμου: OFF (Επαναφορά)")
    else:
        print("    [!] Η ECU δεν απάντησε θετικά στην εντολή αντλίας.")
    log_test_result(f"FUEL_PUMP ({duration_sec}s)", "OK" if ok else "FAIL/NO_RESPONSE")
    return ok


def test_cylinder_cut(j2534, channel_id, cyl_num=1, duration_sec=4, **kwargs):
    cyl_num = kwargs.get("cylinder", cyl_num)
    duration_sec = kwargs.get("seconds", duration_sec)
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "CYLINDER_CUT"):
        return False
    print(f"\n[+] ΔΙΑΚΟΠΗ ΨΕΚΑΣΜΟΥ (CYLINDER CUT) ΣΤΟΝ ΚΥΛΙΝΔΡΟ #{cyl_num} για {duration_sec} δευτερόλεπτα...")
    ok = send_actuator_cmd(j2534, channel_id, ecu_addr, 0x0A, cyl_num, extra_param=0x01, protocol_id=proto_id)
    if ok:
        print(f"    [OK] Μπεκ #{cyl_num}: ΑΠΕΝΕΡΓΟΠΟΙΗΘΗΚΕ")
        try:
            time.sleep(duration_sec)
        finally:
            # Always re-enable the injector, even on cancel/exception.
            send_actuator_cmd(j2534, channel_id, ecu_addr, 0x0A, cyl_num, extra_param=0x00, protocol_id=proto_id)
            print(f"    [OK] Μπεκ #{cyl_num}: ΕΠΑΝΑΦΟΡΑ ΣΕ ΛΕΙΤΟΥΡΓΙΑ")
    else:
        print(f"    [!] Αποτυχία αποστολής εντολής διακοπής στον κύλινδρο #{cyl_num}.")
    log_test_result(f"CYLINDER_CUT #{cyl_num} ({duration_sec}s)", "OK" if ok else "FAIL/NO_RESPONSE")
    return ok


def test_vvti_actuator(j2534, channel_id, duration_sec=4, **kwargs):
    duration_sec = kwargs.get("seconds", duration_sec)
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "VVTI_OCV_STEP"):
        return False
    print(f"\n[+] ΕΛΕΓΧΟΣ ΜΕΤΑΒΛΗΤΟΥ ΧΡΟΝΙΣΜΟΥ (VVT-i OCV STEP ADVANCE) για {duration_sec} δευτερόλεπτα...")
    ok = send_actuator_cmd(j2534, channel_id, ecu_addr, 0x05, 0x80, protocol_id=proto_id)
    if ok:
        print("    [OK] VVT-i OCV: ΒΗΜΑ ΠΡΟΠΟΡΕΙΑΣ 50% (ON)")
        try:
            time.sleep(duration_sec)
        finally:
            # Always return the OCV to normal timing.
            send_actuator_cmd(j2534, channel_id, ecu_addr, 0x05, 0x00, protocol_id=proto_id)
            print("    [OK] VVT-i OCV: ΕΠΑΝΑΦΟΡΑ ΣΕ ΚΑΝΟΝΙΚΟ ΧΡΟΝΙΣΜΟ (OFF)")
    else:
        print("    [!] Η ECU δεν απάντησε στην εντολή VVT-i.")
    log_test_result(f"VVTI_OCV_STEP ({duration_sec}s)", "OK" if ok else "FAIL/NO_RESPONSE")
    return ok


def test_cooling_fan(j2534, channel_id, high_speed=False, **kwargs):
    if "speed" in kwargs:
        high_speed = (str(kwargs["speed"]).upper() == "HIGH")
    duration_sec = kwargs.get("seconds", 5)
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "COOLING_FAN"):
        return False
    speed_tag = "HIGH SPEED" if high_speed else "LOW SPEED"
    test_id = 0x09 if high_speed else 0x08
    print(f"\n[+] ΕΛΕΓΧΟΣ ΒΕΝΤΙΛΑΤΕΡ ΨΥΓΕΙΟΥ ({speed_tag}) για {duration_sec} δευτερόλεπτα...")
    ok = send_actuator_cmd(j2534, channel_id, ecu_addr, test_id, 0x01, protocol_id=proto_id)
    if ok:
        print(f"    [OK] Ρελέ Βεντιλατέρ ({speed_tag}): ON")
        try:
            time.sleep(duration_sec)
        finally:
            # Always release the fan relay.
            send_actuator_cmd(j2534, channel_id, ecu_addr, test_id, 0x00, protocol_id=proto_id)
            print(f"    [OK] Ρελέ Βεντιλατέρ ({speed_tag}): OFF (Επαναφορά)")
    else:
        print("    [!] Η ECU δεν απάντησε στην εντολή βεντιλατέρ.")
    log_test_result(f"COOLING_FAN ({speed_tag}, {duration_sec}s)", "OK" if ok else "FAIL/NO_RESPONSE")
    return ok


def test_ac_clutch(j2534, channel_id, **kwargs):
    clicks = kwargs.get("clicks", 3)
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "AC_CLUTCH"):
        return False
    print("\n[+] ΕΛΕΓΧΟΣ ΜΑΓΝΗΤΙΚΟΥ ΣΥΜΠΛΕΚΤΗ A/C (Compressor Magnetic Clutch)...")
    any_ok = False
    for i in range(clicks):
        try:
            if send_actuator_cmd(j2534, channel_id, ecu_addr, 0x03, 0x01, protocol_id=proto_id):
                any_ok = True
            time.sleep(1.2)
        finally:
            # De-energise the clutch after every click, even if the hold is interrupted.
            send_actuator_cmd(j2534, channel_id, ecu_addr, 0x03, 0x00, protocol_id=proto_id)
        time.sleep(0.8)
    log_test_result(f"AC_CLUTCH ({clicks}x)", "OK" if any_ok else "FAIL/NO_RESPONSE")
    return any_ok


def test_check_engine_light(j2534, channel_id, **kwargs):
    flashes = kwargs.get("flashes", 3)
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "MIL_BULB_TEST"):
        return False
    print("\n[+] ΕΛΕΓΧΟΣ ΛΑΜΠΑΣ CHECK ENGINE (MIL BULB TEST)...")
    any_ok = False
    for i in range(flashes):
        try:
            if send_actuator_cmd(j2534, channel_id, ecu_addr, 0x01, 0x01, protocol_id=proto_id):
                any_ok = True
            time.sleep(0.8)
        finally:
            # Always switch the MIL back off.
            send_actuator_cmd(j2534, channel_id, ecu_addr, 0x01, 0x00, protocol_id=proto_id)
        time.sleep(0.8)
    log_test_result(f"MIL_BULB_TEST ({flashes}x)", "OK" if any_ok else "FAIL/NO_RESPONSE")
    return any_ok


def test_purge_vsv(j2534, channel_id, **kwargs):
    ecu_addr, proto_id = _resolve_target(kwargs, "efi")
    if _legacy_test_blocked(proto_id, "EVAP_PURGE_VSV"):
        return False
    print("\n[+] ΕΛΕΓΧΟΣ ΒΑΛΒΙΔΑΣ ΑΝΑΡΡΟΦΗΣΗΣ ΑΝΑΘΥΜΙΑΣΕΩΝ (EVAP Purge VSV)...")
    ok = send_actuator_cmd(j2534, channel_id, ecu_addr, 0x04, 0x01, protocol_id=proto_id)
    if ok:
        try:
            time.sleep(4)
        finally:
            # Always close the purge valve.
            send_actuator_cmd(j2534, channel_id, ecu_addr, 0x04, 0x00, protocol_id=proto_id)
    log_test_result("EVAP_PURGE_VSV", "OK" if ok else "FAIL/NO_RESPONSE")
    return ok


def test_emps_warning(j2534, channel_id, **kwargs):
    duration_sec = kwargs.get("seconds", 4)
    emps_addr, proto_id = _resolve_target(kwargs, "emps")
    print(f"\n[+] ΕΛΕΓΧΟΣ ΛΥΧΝΙΑΣ ΗΛΕΚΤΡΙΚΟΥ ΤΙΜΟΝΙΟΥ (EMPS P/S LIGHT @ 0x{emps_addr:02X})...")
    ok = send_actuator_cmd(j2534, channel_id, emps_addr, 0x01, 0x01, protocol_id=proto_id)
    if ok:
        try:
            time.sleep(duration_sec)
        finally:
            # Always switch the P/S warning lamp back off.
            send_actuator_cmd(j2534, channel_id, emps_addr, 0x01, 0x00, protocol_id=proto_id)
    log_test_result(f"EMPS_WARNING_LAMP ({duration_sec}s)", "OK" if ok else "FAIL/NO_RESPONSE")
    return ok


def show_menu():
    print("\n" + "=" * 76)
    print("     TOYOTA TECHSTREAM ACTIVE TESTS (ΔΙΑΓΝΩΣΤΙΚΑ ΤΕΣΤΣ ΕΝΕΡΓΟΠΟΙΗΤΩΝ)")
    print("=" * 76)
    print("  [1] Έλεγχος Αντλίας Καυσίμου (Fuel Pump Relay ON / Πίεση γραμμής)")
    print("  [2] Cylinder Power Balance (Διακοπή Μπεκ Κυλίνδρων 1-4 στο ρελαντί)")
    print("  [3] Έλεγχος Μεταβλητού Χρονισμού VVT-i (OCV Advance Step Test)")
    print("  [4] Έλεγχος Βεντιλατέρ Ψυγείου (Fan Low Speed Relay)")
    print("  [5] Έλεγχος Βεντιλατέρ Ψυγείου (Fan High Speed Relay)")
    print("  [6] Έλεγχος Μαγνητικού Συμπλέκτη A/C (A/C Clutch Click Test)")
    print("  [7] Έλεγχος Λυχνίας Check Engine (MIL Bulb Flash Test)")
    print("  [8] Έλεγχος Ηλεκτροβαλβίδας Αναθυμιάσεων (EVAP Purge VSV)")
    print("  [9] Έλεγχος Λυχνίας Ηλεκτρικού Τιμονιού (EMPS P/S Light)")
    print("  [0] Έξοδος")
    print("=" * 76)


def main():
    try:
        from toyota_logger import load_j2534_dll
        dll_path = find_mvci_dll()
        if not dll_path:
            raise FileNotFoundError("Δεν βρέθηκε το αρχείο MVCI32.dll.")
        print(f"Φόρτωση Xhorse J2534 DLL: {dll_path}")
        j2534 = load_j2534_dll(dll_path)
        if not j2534:
            raise RuntimeError("Αδυναμία φόρτωσης του MVCI32.dll.")
    except Exception as e:
        print(f"[ΣΦΑΛΜΑ] {e}")
        print("Βεβαιωθείτε ότι είναι εγκατεστημένος ο Xhorse J2534 driver και συνδεδεμένο το καλώδιο.")
        return

    dev_id = ctypes.c_ulong()
    ch_id = ctypes.c_ulong()

    if j2534.PassThruOpen(None, ctypes.byref(dev_id)) != 0:
        print("[ΣΦΑΛΜΑ] PassThruOpen failed. Το καλώδιο Xhorse είναι συνδεδεμένο;")
        return

    try:
        cfg = get_active_enhanced_config()
        ch_id, efi_addr, proto_id = open_enhanced_channel(j2534, dev_id, cfg, target="efi")
        if not ch_id:
            raise RuntimeError("Αποτυχία σύνδεσης Enhanced J2534. Ο διακόπτης είναι στο ON;")
        print(f"[OK] Σύνδεση J2534 επιτυχής ({cfg['proto_name']} @ 0x{efi_addr:02X}). Τα ενεργά διαγνωστικά τεστ είναι έτοιμα.")

        while True:
            show_menu()
            choice = input("Επιλέξτε τεστ (0-9): ").strip()

            if choice == "1":
                test_fuel_pump(j2534, ch_id, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "2":
                cyl = input("Επιλέξτε κύλινδρο για διακοπή (1, 2, 3 ή 4): ").strip()
                if cyl in ("1", "2", "3", "4"):
                    test_cylinder_cut(j2534, ch_id, int(cyl), ecu_addr=efi_addr, protocol_id=proto_id)
                else:
                    print("Άκυρη επιλογή κυλίνδρου.")
            elif choice == "3":
                test_vvti_actuator(j2534, ch_id, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "4":
                test_cooling_fan(j2534, ch_id, high_speed=False, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "5":
                test_cooling_fan(j2534, ch_id, high_speed=True, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "6":
                test_ac_clutch(j2534, ch_id, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "7":
                test_check_engine_light(j2534, ch_id, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "8":
                test_purge_vsv(j2534, ch_id, ecu_addr=efi_addr, protocol_id=proto_id)
            elif choice == "9":
                test_emps_warning(j2534, ch_id)
            elif choice == "0":
                break
            else:
                print("Μη έγκυρη επιλογή.")

    except Exception as e:
        print(f"\n[ΣΦΑΛΜΑ] {e}")
    finally:
        try:
            j2534.PassThruDisconnect(ch_id)
            j2534.PassThruClose(dev_id)
        except Exception:
            pass


if __name__ == "__main__":
    main()
