"""
Toyota First-Connect & Re-Probe Capability Discovery
====================================================
Tests all 3 Toyota K-Line diagnostic handshakes for Engine ECU (EFI) & EMPS:
  1. ISO 14230 (KWP2000) @ 10400 baud — Fast Init (Functional 0x33 & Physical 0x10/0x13/0xEA)
  2. ISO 14230 (Toyota M-OBD) @ 9600 baud — 5-Baud Init (0x13 / 0x10)
  3. ISO 9141-2 @ 10400 baud — 5-Baud Init (0x33 with 0x6A/0x10 headers, and physical 0x10/0x13)

Also probes EMPS (0x40 / 0x29) via Fast Init & 5-Baud Init.
Can be imported by toyota_studio.py or run standalone: python toyota_probe.py
"""

import ctypes
import time
from datetime import datetime
from toyota_logger import (
    ISO9141, PASS_FILTER, FIVE_BAUD_INIT, CLEAR_RX_BUFFER,
    PASSTHRU_MSG, SBYTE_ARRAY,
    extract_kline_payload, match_kline_response, kline_nrc,
    KLINE_SKIP_RX_STATUS, KLINE_MAX_READS,
)
from toyota_app_log import get_logger

log = get_logger("probe")

ISO14230 = 4       # KWP2000 (ISO 14230-4)
FAST_INIT = 0x05   # J2534-1 IOCTL: pInput=PASSTHRU_MSG*, pOutput=PASSTHRU_MSG*
SET_CONFIG = 0x02
DATA_RATE = 0x01
# J2534-1 ConnectFlags: ISO9141_NO_CHECKSUM is 0x0200 (0x1000 is ISO9141_K_LINE_ONLY).
ISO14230_NO_CHECKSUM = 0x0200

EMPS_CANDIDATES = [0x32, 0x40, 0x29]

# Bus-idle time left between two initialisation attempts. ISO 9141-2 asks for at least
# 300 ms (W5) before a 5-baud address; ECUs that just saw a foreign address or a fast-init
# pulse need more, so stay well above the minimum.
KLINE_INIT_IDLE_S = 1.0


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


def _setup_pass_all(j2534, ch_id, proto):
    mask = PASSTHRU_MSG(ProtocolID=proto, DataSize=1)
    pat = PASSTHRU_MSG(ProtocolID=proto, DataSize=1)
    fid = ctypes.c_ulong(0)
    ret = j2534.PassThruStartMsgFilter(
        ch_id, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pat), None, ctypes.byref(fid)
    )
    if ret != 0:
        log.warning("Probe: pass-all StartMsgFilter failed ret=%s", ret)
    return ret


def _setup_techstream_filters(j2534, ch_id, proto):
    for pat_byte in (0xC0, 0x80, 0x40):
        mask = PASSTHRU_MSG(ProtocolID=proto, DataSize=1)
        pat = PASSTHRU_MSG(ProtocolID=proto, DataSize=1)
        mask.Data[0] = 0xC0
        pat.Data[0] = pat_byte
        fid = ctypes.c_ulong(0)
        ret = j2534.PassThruStartMsgFilter(
            ch_id, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pat), None, ctypes.byref(fid)
        )
        if ret != 0:
            log.warning("Probe: StartMsgFilter 0x%02X failed ret=%s", pat_byte, ret)


def _set_baud(j2534, ch_id, baud):
    # same 12-parameter SET_CONFIG as Techstream (DATA_RATE + KWP2000 timing, TINIL 35 ms at 9600)
    from toyota_dtc import kline_config_params
    params = kline_config_params(baud)
    arr = (SCONFIG * len(params))(*[SCONFIG(p, v) for p, v in params])
    lst = SCONFIG_LIST(len(params), ctypes.cast(arr, ctypes.POINTER(SCONFIG)))
    ret = j2534.PassThruIoctl(ch_id, SET_CONFIG, ctypes.byref(lst), None)
    if ret != 0:
        log.warning("Probe: SET_CONFIG (baud=%d) failed ret=%s", baud, ret)
    return ret


def _fmt_hex(data, limit=12):
    if not data:
        return "EMPTY"
    return " ".join(f"{b:02X}" for b in data[:limit])


def build_kline_header(proto_id: int, ecu_addr: int, payload_len: int) -> list:
    """Return the K-Line header (KWP2000 format byte or classic ISO 9141 0x68)."""
    if proto_id == ISO14230:
        return [0x80 | (payload_len & 0x3F), ecu_addr, 0xF1]
    return [0x68, ecu_addr, 0xF1]


def _stop_kwp_comm(j2534, ch_id, addr, tester_addr: int = 0xF1):
    """Best-effort KWP2000 StopCommunication (0x82) so ECU releases session immediately.
    `tester_addr` must match the one used at init (0xF0 for the 9600 Techstream-style ECUs)."""
    try:
        tx = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=4)
        for i, b in enumerate((0x81, addr, tester_addr & 0xFF, 0x82)):
            tx.Data[i] = b
        n = ctypes.c_ulong(1)
        j2534.PassThruWriteMsgs(ch_id, ctypes.byref(tx), ctypes.byref(n), ctypes.c_ulong(150))
        time.sleep(0.05)
    except Exception:
        pass


def _kwp_tx_rx(j2534, ch_id, proto, req_bytes, timeout_ms=250):
    tx = PASSTHRU_MSG(ProtocolID=proto, DataSize=len(req_bytes))
    for i, b in enumerate(req_bytes):
        tx.Data[i] = b

    # Drop anything left over from the previous request so a late answer is never
    # attributed to this one.
    try:
        j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)
    except Exception:
        pass

    n = ctypes.c_ulong(1)
    if j2534.PassThruWriteMsgs(ch_id, ctypes.byref(tx), ctypes.byref(n), ctypes.c_ulong(250)) != 0:
        return None

    for _ in range(KLINE_MAX_READS):
        rx = PASSTHRU_MSG()
        rn = ctypes.c_ulong(1)
        if j2534.PassThruReadMsgs(ch_id, ctypes.byref(rx), ctypes.byref(rn), ctypes.c_ulong(timeout_ms)) != 0 or rn.value == 0:
            break
        data = list(rx.Data[:rx.DataSize])
        log.debug("      [RAW] rxstatus=0x%02X data=[%s]", rx.RxStatus, _fmt_hex(data, limit=24))
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        # A real answer is a 3-byte header plus at least a service id
        if len(data) < 4:
            continue
        # Ignore single-wire K-Line TX echo
        if data[:len(req_bytes)] == list(req_bytes):
            continue
        payload = extract_kline_payload(data)
        if len(payload) >= 3 and payload[0] == 0x7F and payload[2] == 0x78:
            continue
        return data
    return None


def _check_mode21_and_30(j2534, ch_id, proto, addr, log_cb=None):
    """
    Safely check Mode 21 & Mode 30 support without activating any actuator.
    Logs raw response bytes (including any 0x7F NRC) for diagnostics.
    """
    def _log(m):
        log.debug(m)
        if log_cb:
            log_cb(m)

    # 1. Mode 21 — try PID 0x01 (VVT / Data List), then fallback PID 0x00
    mode21_ok = False
    for pid in (0x01, 0x00):
        req21 = build_kline_header(proto, addr, 2) + [0x21, pid]
        r21 = _kwp_tx_rx(j2534, ch_id, proto, req21, timeout_ms=250)
        _log(f"    [DBG] Mode21 0x{pid:02X} @ 0x{addr:02X}: rx=[{_fmt_hex(r21)}]")
        if r21 and match_kline_response(r21, 0x61, pid) is not None:
            mode21_ok = True
            break
        # Stop early if ECU explicitly reports 7F 21 11 (ServiceNotSupported)
        if r21 and kline_nrc(r21, 0x21) == 0x11:
            break

    # 2. Safe Mode 30 probe (bare 1-byte SID so no actuator triggers)
    # Positive (0x70) or NRC != 0x11 (e.g. 0x12/0x13/0x22) indicates Mode 30 exists
    req30 = build_kline_header(proto, addr, 1) + [0x30]
    r30 = _kwp_tx_rx(j2534, ch_id, proto, req30, timeout_ms=250)
    _log(f"    [DBG] Mode30 probe @ 0x{addr:02X}: rx=[{_fmt_hex(r30)}]")

    mode30_ok = False
    if r30:
        if match_kline_response(r30, 0x70) is not None:
            mode30_ok = True
        else:
            nrc30 = kline_nrc(r30, 0x30)
            if nrc30 is not None and nrc30 != 0x11:
                mode30_ok = True

    return mode21_ok, mode30_ok


def _sleep_cancelable(seconds: float, stop_fn=None) -> bool:
    """Sleep in 0.1s slices; return True if cancelled early via stop_fn()."""
    if not seconds or seconds <= 0:
        return bool(stop_fn and stop_fn())
    steps = max(1, int(round(seconds / 0.1)))
    for _ in range(steps):
        if stop_fn and stop_fn():
            return True
        time.sleep(0.1)
    return bool(stop_fn and stop_fn())


def probe_vehicle_capabilities(j2534, dev_id, log_cb=None, wait_silence_sec: float = 5.5, stop_fn=None):
    """
    Probe all 3 Toyota K-Line protocols (10400 Fast Init, 9600 M-OBD 0x13, 10400 ISO9141)
    plus EMPS (0x40 / 0x29). If wait_silence_sec > 0, waits first for prior 0x33 P3 timeout.
    If stop_fn is provided and returns True, aborts cleanly without closing or leaking channels.
    """
    def _log(msg):
        log.debug(msg)
        if log_cb:
            log_cb(msg)

    def _stopped() -> bool:
        return bool(stop_fn and stop_fn())

    result = {
        "probed_at": datetime.now().isoformat(timespec="seconds"),
        "obd_protocol": "ISO9141",
        "enhanced_protocol": None,
        "enhanced_init": None,
        "enhanced_baud": 10400,
        "enhanced_init_addr": None,
        "efi_addr": None,
        "emps_addr": None,
        "emps_protocol": None,
        "emps_init": None,
        "mode21_supported": False,
        "mode30_supported": False,
        "mode22_emps_supported": False,
    }

    if wait_silence_sec and wait_silence_sec > 0:
        _log(f"[PROBE] Waiting {wait_silence_sec:.1f}s for K-Line P3 session timeout...")
        if _sleep_cancelable(wait_silence_sec, stop_fn):
            _log("[PROBE] Cancelled before start.")
            return result

    # ─────────────────────────────────────────────────────────────────────────
    # 1. KWP2000 Fast Init (ISO 14230 @ 10400 baud)
    # ─────────────────────────────────────────────────────────────────────────
    _log("[PROBE] [1/4] Testing ISO 14230 KWP2000 Fast Init @ 10400 baud...")
    fast_targets = [
        ("FUNC_0x33", [0xC1, 0x33, 0xF1, 0x81], 0x33, 0x10),
        ("EFI_0x10",  [0x81, 0x10, 0xF1, 0x81], 0x10, 0x10),
        ("EFI_0x13",  [0x81, 0x13, 0xF1, 0x81], 0x13, 0x13),
        ("EFI_0xEA",  [0x81, 0xEA, 0xF1, 0x81], 0xEA, 0xEA),
    ]

    for label, init_bytes, init_addr, test_addr in fast_targets:
        if _stopped():
            return result
        ch = ctypes.c_ulong(0)
        c_ret = j2534.PassThruConnect(dev_id, ISO14230, 0, 10400, ctypes.byref(ch))
        if c_ret != 0:
            _log(f"  [DBG] Connect ISO14230/10400 ({label}) failed: ret={c_ret}")
            continue
        try:
            _setup_pass_all(j2534, ch, ISO14230)
            tx = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=len(init_bytes))
            for i, b in enumerate(init_bytes):
                tx.Data[i] = b
            rx = PASSTHRU_MSG(ProtocolID=ISO14230)

            f_ret = j2534.PassThruIoctl(ch, FAST_INIT, ctypes.byref(tx), ctypes.byref(rx))
            resp = list(rx.Data[:rx.DataSize])
            _log(f"  [DBG] FastInit {label}: ret={f_ret} rx=[{_fmt_hex(resp)}]")

            if f_ret == 0 and match_kline_response(resp, 0xC1) is not None:
                actual_addr = test_addr
                if len(resp) >= 4 and resp[1] == 0xF1 and resp[3] == 0xC1:
                    actual_addr = resp[2]
                j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                m21, m30 = _check_mode21_and_30(j2534, ch, ISO14230, actual_addr, log_cb=log_cb)
                result.update({
                    "enhanced_protocol": "ISO14230",
                    "enhanced_init": "FAST_INIT",
                    "enhanced_baud": 10400,
                    "enhanced_init_addr": f"0x{init_addr:02X}",
                    "efi_addr": f"0x{actual_addr:02X}",
                    "mode21_supported": m21,
                    "mode30_supported": m30,
                })
                _stop_kwp_comm(j2534, ch, actual_addr)
                break
        finally:
            try:
                j2534.PassThruDisconnect(ch)
            except Exception:
                pass
        if _sleep_cancelable(KLINE_INIT_IDLE_S, stop_fn):
            return result

    # ─────────────────────────────────────────────────────────────────────────
    # 2. Toyota M-OBD: ISO 14230 @ 9600 baud with 5-Baud Init (0x13 / 0x10)
    # ─────────────────────────────────────────────────────────────────────────
    if not result["efi_addr"] and not _stopped():
        _log("[PROBE] [2/4] Testing Toyota M-OBD (ISO 14230 @ 9600 baud, 5-Baud 0x13/0x10)...")
        for addr in (0x13, 0x10):
            if _stopped():
                return result
            ch = ctypes.c_ulong(0)
            c_ret = j2534.PassThruConnect(dev_id, ISO14230, 0, 9600, ctypes.byref(ch))
            if c_ret != 0:
                _log(f"  [DBG] Connect ISO14230/9600 (0x{addr:02X}) failed: ret={c_ret}")
                continue
            try:
                _setup_pass_all(j2534, ch, ISO14230)
                in_b = (ctypes.c_ubyte * 1)(addr)
                out_b = (ctypes.c_ubyte * 2)()
                in_a, out_a = SBYTE_ARRAY(1, in_b), SBYTE_ARRAY(2, out_b)

                i_ret = j2534.PassThruIoctl(ch, FIVE_BAUD_INIT, ctypes.byref(in_a), ctypes.byref(out_a))
                kb = [out_b[0], out_b[1]]
                _log(f"  [DBG] M-OBD 9600 5-Baud 0x{addr:02X}: ret={i_ret} KB=[{kb[0]:02X} {kb[1]:02X}]")

                if i_ret == 0:
                    j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                    m21, m30 = _check_mode21_and_30(j2534, ch, ISO14230, addr, log_cb=log_cb)
                    result.update({
                        "enhanced_protocol": "ISO14230",
                        "enhanced_init": "FIVE_BAUD",
                        "enhanced_baud": 9600,
                        "enhanced_init_addr": f"0x{addr:02X}",
                        "efi_addr": f"0x{addr:02X}",
                        "mode21_supported": m21,
                        "mode30_supported": m30,
                    })
                    _stop_kwp_comm(j2534, ch, addr)
                    break
            finally:
                try:
                    j2534.PassThruDisconnect(ch)
                except Exception:
                    pass
            if _sleep_cancelable(KLINE_INIT_IDLE_S, stop_fn):
                return result

    # ─────────────────────────────────────────────────────────────────────────
    # 3. ISO 9141-2 @ 10400 baud with 5-Baud Init (0x33 -> 0x6A/0x10, and 0x10/0x13)
    # ─────────────────────────────────────────────────────────────────────────
    if not result["efi_addr"] and not _stopped():
        _log("[PROBE] [3/4] Testing ISO 9141-2 @ 10400 baud (5-Baud 0x33 / 0x10 / 0x13)...")
        iso9141_plan = [
            (0x33, [0x6A, 0x10]),
            (0x10, [0x10]),
            (0x13, [0x13]),
        ]
        for init_addr, header_addrs in iso9141_plan:
            if _stopped():
                return result
            ch = ctypes.c_ulong(0)
            c_ret = j2534.PassThruConnect(dev_id, ISO9141, 0, 10400, ctypes.byref(ch))
            if c_ret != 0:
                _log(f"  [DBG] Connect ISO9141/10400 (0x{init_addr:02X}) failed: ret={c_ret}")
                continue
            try:
                _setup_pass_all(j2534, ch, ISO9141)
                in_b = (ctypes.c_ubyte * 1)(init_addr)
                out_b = (ctypes.c_ubyte * 2)()
                in_a, out_a = SBYTE_ARRAY(1, in_b), SBYTE_ARRAY(2, out_b)

                i_ret = j2534.PassThruIoctl(ch, FIVE_BAUD_INIT, ctypes.byref(in_a), ctypes.byref(out_a))
                kb = [out_b[0], out_b[1]]
                _log(f"  [DBG] ISO9141 10400 5-Baud 0x{init_addr:02X}: ret={i_ret} KB=[{kb[0]:02X} {kb[1]:02X}]")

                if i_ret == 0:
                    j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                    for h_addr in header_addrs:
                        m21, m30 = _check_mode21_and_30(j2534, ch, ISO9141, h_addr, log_cb=log_cb)
                        if m21 or m30:
                            result.update({
                                "enhanced_protocol": "ISO9141",
                                "enhanced_init": "FIVE_BAUD",
                                "enhanced_baud": 10400,
                                "enhanced_init_addr": f"0x{init_addr:02X}",
                                "efi_addr": f"0x{h_addr:02X}",
                                "mode21_supported": m21,
                                "mode30_supported": m30,
                            })
                            break
                    if result["efi_addr"]:
                        # release the engine ECU (StopCommunication) before the EMPS FAST_INIT
                        _kwp_tx_rx(j2534, ch, ISO9141, [0x68, h_addr, 0xF1, 0x82], timeout_ms=150)
                        break
            finally:
                try:
                    j2534.PassThruDisconnect(ch)
                except Exception:
                    pass
            if _sleep_cancelable(KLINE_INIT_IDLE_S, stop_fn):
                return result

    # ─────────────────────────────────────────────────────────────────────────
    # 4. Probe EMPS (0x40 / 0x29) — Fast Init 10400 & 5-Baud 10400
    # ─────────────────────────────────────────────────────────────────────────
    if result["efi_addr"] and not _stopped():
        if _sleep_cancelable(KLINE_INIT_IDLE_S, stop_fn):
            return result
    if not _stopped():
        _log("[PROBE] [4/4] Testing EMPS (0x32 / 0x40 / 0x29)...")
    for e_addr in EMPS_CANDIDATES:
        if _stopped():
            break
        # 4a. KWP2000 Fast Init @ 9600 baud (Techstream E12 style: no-checksum flag + 0xF0)
        ch = ctypes.c_ulong(0)
        c_ret = j2534.PassThruConnect(dev_id, ISO14230, ISO14230_NO_CHECKSUM, 10400, ctypes.byref(ch))
        if c_ret != 0:
            c_ret = j2534.PassThruConnect(dev_id, ISO14230, 0, 10400, ctypes.byref(ch))
        if c_ret == 0:
            try:
                _setup_techstream_filters(j2534, ch, ISO14230)
                _set_baud(j2534, ch, 9600)
                for attempt in (1, 2):   # Techstream retries a timed-out FAST_INIT once
                    j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                    tx = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=4)
                    for i, b in enumerate([0x81, e_addr, 0xF0, 0x81]):
                        tx.Data[i] = b
                    rx = PASSTHRU_MSG(ProtocolID=ISO14230)
                    f_ret = j2534.PassThruIoctl(ch, FAST_INIT, ctypes.byref(tx), ctypes.byref(rx))
                    resp = list(rx.Data[:rx.DataSize])
                    _log(f"  [DBG] EMPS 9600 FastInit 0x{e_addr:02X}: ret={f_ret} rx=[{_fmt_hex(resp)}] (attempt {attempt}/2)")
                    if f_ret == 0:
                        break
                if f_ret == 0 and match_kline_response(resp, 0xC1) is not None:
                    r22 = _kwp_tx_rx(j2534, ch, ISO14230, [0x83, e_addr, 0xF0, 0x22, 0x0C, 0x01])
                    _log(f"    [DBG] EMPS Mode22 0x0C01: rx=[{_fmt_hex(r22)}]")
                    result.update({
                        "emps_addr": f"0x{e_addr:02X}",
                        "emps_protocol": "ISO14230",
                        "emps_init": "FAST_INIT",
                        "emps_baud": 9600,
                        "mode22_emps_supported": match_kline_response(r22, 0x62, [0x0C, 0x01]) is not None,
                    })
                    _stop_kwp_comm(j2534, ch, e_addr, tester_addr=0xF0)
                    break
            finally:
                try:
                    j2534.PassThruDisconnect(ch)
                except Exception:
                    pass
        if _sleep_cancelable(0.3, stop_fn):
            break

        # 4b. KWP2000 Fast Init @ 10400 baud
        ch = ctypes.c_ulong(0)
        c_ret = j2534.PassThruConnect(dev_id, ISO14230, 0, 10400, ctypes.byref(ch))
        if c_ret != 0:
            _log(f"  [DBG] Connect EMPS ISO14230/10400 (0x{e_addr:02X}) failed: ret={c_ret}")
        else:
            try:
                _setup_pass_all(j2534, ch, ISO14230)
                tx = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=4)
                for i, b in enumerate([0x81, e_addr, 0xF1, 0x81]):
                    tx.Data[i] = b
                rx = PASSTHRU_MSG(ProtocolID=ISO14230)
                f_ret = j2534.PassThruIoctl(ch, FAST_INIT, ctypes.byref(tx), ctypes.byref(rx))
                resp = list(rx.Data[:rx.DataSize])
                _log(f"  [DBG] EMPS FastInit 0x{e_addr:02X}: ret={f_ret} rx=[{_fmt_hex(resp)}]")
                if f_ret == 0 and match_kline_response(resp, 0xC1) is not None:
                    r22 = _kwp_tx_rx(j2534, ch, ISO14230, [0x83, e_addr, 0xF1, 0x22, 0x0C, 0x01])
                    _log(f"    [DBG] EMPS Mode22 0x0C01: rx=[{_fmt_hex(r22)}]")
                    result.update({
                        "emps_addr": f"0x{e_addr:02X}",
                        "emps_protocol": "ISO14230",
                        "emps_init": "FAST_INIT",
                        "mode22_emps_supported": match_kline_response(r22, 0x62, [0x0C, 0x01]) is not None,
                    })
                    _stop_kwp_comm(j2534, ch, e_addr)
                    break
            finally:
                try:
                    j2534.PassThruDisconnect(ch)
                except Exception:
                    pass
        if _sleep_cancelable(KLINE_INIT_IDLE_S, stop_fn):
            break

        # 4b. ISO 9141 5-Baud Init
        ch = ctypes.c_ulong(0)
        c_ret = j2534.PassThruConnect(dev_id, ISO9141, 0, 10400, ctypes.byref(ch))
        if c_ret != 0:
            _log(f"  [DBG] Connect EMPS ISO9141/10400 (0x{e_addr:02X}) failed: ret={c_ret}")
        else:
            try:
                _setup_pass_all(j2534, ch, ISO9141)
                in_b = (ctypes.c_ubyte * 1)(e_addr)
                out_b = (ctypes.c_ubyte * 2)()
                in_a, out_a = SBYTE_ARRAY(1, in_b), SBYTE_ARRAY(2, out_b)
                i_ret = j2534.PassThruIoctl(ch, FIVE_BAUD_INIT, ctypes.byref(in_a), ctypes.byref(out_a))
                kb = [out_b[0], out_b[1]]
                _log(f"  [DBG] EMPS 5-Baud 0x{e_addr:02X}: ret={i_ret} KB=[{kb[0]:02X} {kb[1]:02X}]")
                if i_ret == 0:
                    r22 = _kwp_tx_rx(j2534, ch, ISO9141, [0x68, e_addr, 0xF1, 0x22, 0x0C, 0x01])
                    _log(f"    [DBG] EMPS Mode22 0x0C01: rx=[{_fmt_hex(r22)}]")
                    result.update({
                        "emps_addr": f"0x{e_addr:02X}",
                        "emps_protocol": "ISO9141",
                        "emps_init": "FIVE_BAUD",
                        "mode22_emps_supported": match_kline_response(r22, 0x62, [0x0C, 0x01]) is not None,
                    })
                    break
            finally:
                try:
                    j2534.PassThruDisconnect(ch)
                except Exception:
                    pass
        if _sleep_cancelable(KLINE_INIT_IDLE_S, stop_fn):
            break

    log.info(
        "Probe complete: proto=%s init=%s baud=%s efi=%s emps=%s m21=%s m30=%s m22_emps=%s",
        result["enhanced_protocol"] or "OBD-II only",
        result["enhanced_init"],
        result["enhanced_baud"],
        result["efi_addr"],
        result["emps_addr"],
        result["mode21_supported"],
        result["mode30_supported"],
        result["mode22_emps_supported"],
    )
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Profile Config & Channel Open Helpers (used by Active Tests & Enhanced)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_hex_addr(val, default_int: int) -> int:
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return int(val.strip(), 16)
        except ValueError:
            pass
    return default_int


def get_active_enhanced_config(vin: str = "") -> dict:
    """Read stored ECU capabilities from vehicles_registry.json with safe defaults."""
    from toyota_vehicles import get_vehicle_registry
    caps = get_vehicle_registry().get_capabilities(vin) or {}

    proto_str = (caps.get("enhanced_protocol") or "ISO9141").upper()
    proto_id = ISO14230 if proto_str == "ISO14230" else ISO9141

    emps_proto_str = (caps.get("emps_protocol") or proto_str).upper()
    emps_proto_id = ISO14230 if emps_proto_str == "ISO14230" else ISO9141
    emps_init = (caps.get("emps_init") or ("FAST_INIT" if emps_proto_id == ISO14230 else "FIVE_BAUD")).upper()

    return {
        "proto_id": proto_id,
        "proto_name": proto_str,
        "init_mode": (caps.get("enhanced_init") or "FIVE_BAUD").upper(),
        "baud": int(caps.get("enhanced_baud") or 10400),
        "init_addr": _parse_hex_addr(caps.get("enhanced_init_addr"), 0x33),
        "efi_addr": _parse_hex_addr(caps.get("efi_addr"), 0x10),
        "emps_addr": _parse_hex_addr(caps.get("emps_addr"), 0x40),
        "emps_proto_id": emps_proto_id,
        "emps_init_mode": emps_init,
        "emps_baud": int(caps.get("emps_baud") or (9600 if emps_init == "FAST_INIT_9600" else 10400)),
        "mode21_supported": bool(caps.get("mode21_supported", False)),
        "mode30_supported": bool(caps.get("mode30_supported", False)),
        "mode22_emps_supported": bool(caps.get("mode22_emps_supported", False)),
    }


def open_enhanced_channel(j2534, dev_id, cfg: dict, target: str = "efi"):
    """
    Open a J2534 channel using the stored protocol, baudrate, and init mode from the profile.
    Returns (ch_id, ecu_addr, proto_id) or (None, ecu_addr, proto_id) on failure.
    """
    if target == "emps":
        proto_id = cfg["emps_proto_id"]
        init_mode = cfg["emps_init_mode"]
        ecu_addr = cfg["emps_addr"]
        init_addr = ecu_addr
        baud = int(cfg.get("emps_baud") or 10400)
    else:
        proto_id = cfg["proto_id"]
        init_mode = cfg["init_mode"]
        ecu_addr = cfg["efi_addr"]
        init_addr = cfg["init_addr"]
        baud = cfg["baud"]

    ch = ctypes.c_ulong(0)
    connect_flags = ISO14230_NO_CHECKSUM if (proto_id == ISO14230 and baud == 9600) else 0
    connect_baud = 10400 if (proto_id == ISO14230 and baud == 9600) else baud
    c_ret = j2534.PassThruConnect(dev_id, proto_id, connect_flags, connect_baud, ctypes.byref(ch))
    if c_ret != 0 and connect_flags != 0:
        c_ret = j2534.PassThruConnect(dev_id, proto_id, 0, connect_baud, ctypes.byref(ch))
    if c_ret != 0:
        return None, ecu_addr, proto_id

    if proto_id == ISO14230 and baud == 9600:
        _setup_techstream_filters(j2534, ch, proto_id)
        _set_baud(j2534, ch, 9600)
    else:
        _setup_pass_all(j2534, ch, proto_id)

    ok = False
    if proto_id == ISO14230 and init_mode in ("FAST_INIT", "FAST_INIT_9600"):
        tester = 0xF0 if (target == "emps" and baud == 9600) else 0xF1
        init_bytes = [0xC1, 0x33, 0xF1, 0x81] if init_addr == 0x33 else [0x81, ecu_addr, tester, 0x81]
        for _attempt in (1, 2):   # Techstream retries a timed-out FAST_INIT once
            try:
                j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
            except Exception:
                pass
            tx = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=len(init_bytes))
            for i, b in enumerate(init_bytes):
                tx.Data[i] = b
            rx = PASSTHRU_MSG(ProtocolID=ISO14230)
            if j2534.PassThruIoctl(ch, FAST_INIT, ctypes.byref(tx), ctypes.byref(rx)) == 0:
                ok = (match_kline_response(list(rx.Data[:rx.DataSize]), 0xC1) is not None)
                if ok:
                    break
    else:
        in_b = (ctypes.c_ubyte * 1)(init_addr)
        out_b = (ctypes.c_ubyte * 2)()
        in_a, out_a = SBYTE_ARRAY(1, in_b), SBYTE_ARRAY(2, out_b)
        ok = (j2534.PassThruIoctl(ch, FIVE_BAUD_INIT, ctypes.byref(in_a), ctypes.byref(out_a)) == 0)

    if not ok:
        try:
            j2534.PassThruDisconnect(ch)
        except Exception:
            pass
        return None, ecu_addr, proto_id

    j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
    return ch, ecu_addr, proto_id


if __name__ == "__main__":
    from toyota_logger import find_mvci_dll, load_j2534_dll

    dll_path = find_mvci_dll()
    if not dll_path:
        print("[ERROR] MVCI32.dll not found.")
        raise SystemExit(1)

    j2534 = load_j2534_dll(dll_path)
    dev_id = ctypes.c_ulong(0)
    if j2534.PassThruOpen(None, ctypes.byref(dev_id)) != 0:
        print("[ERROR] PassThruOpen failed. Check Xhorse USB.")
        raise SystemExit(1)

    try:
        res = probe_vehicle_capabilities(j2534, dev_id, log_cb=print, wait_silence_sec=0.0)
        print("\n=== PROBE RESULT ===")
        for k, v in res.items():
            print(f"  {k}: {v}")
    finally:
        j2534.PassThruClose(dev_id)
