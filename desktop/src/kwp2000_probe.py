"""
Standalone KWP2000 (ISO 14230) & ISO 9141-2 Diagnostic Session Probe
for Pre-Facelift / Facelift Toyota Corolla E12 (Xhorse Mini VCI J2534).

Tests:
  1. ISO14230 (ProtocolID = 4) + FAST_INIT (0x05) StartCommunication (0x81 <addr> 0xF1 0x81)
     followed by Mode 21 PID 0x01, Mode 1A ECU ID, and Mode 01 PID 0x00.
  2. ISO14230 (ProtocolID = 4) + FIVE_BAUD_INIT (0x04) at physical ECU addresses
     (0x10, 0x13, 0xEA, 0x40, 0x29, 0x33).
  3. ISO9141 (ProtocolID = 3) + FIVE_BAUD_INIT (0x04) at physical ECU addresses
     (0x10, 0x13, 0xEA, 0x40, 0x29).

Run with ignition ON (while Studio is disconnected so the cable is free):
    python desktop/src/kwp2000_probe.py
"""

import ctypes
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from toyota_logger import (
    find_mvci_dll,
    load_j2534_dll,
    PASSTHRU_MSG,
    SBYTE_ARRAY,
    ISO9141,
    PASS_FILTER,
    FIVE_BAUD_INIT,
    CLEAR_RX_BUFFER,
)

ISO14230 = 4
FAST_INIT = 0x05

CANDIDATE_ECUS = [
    ("EFI_10", 0x10),
    ("EFI_13", 0x13),
    ("EFI_11", 0x11),
    ("EFI_EA", 0xEA),
    ("EMPS_40", 0x40),
    ("EMPS_29", 0x29),
    ("OBD_33", 0x33),
]


def _fmt_hex(data):
    return " ".join(f"{b:02X}" for b in data)


def _send_and_read(j2534, ch_id, protocol_id, frame, timeout_ms=300):
    tx = PASSTHRU_MSG()
    tx.ProtocolID = protocol_id
    tx.DataSize = len(frame)
    for i, b in enumerate(frame):
        tx.Data[i] = b

    n = ctypes.c_ulong(1)
    if j2534.PassThruWriteMsgs(ch_id, ctypes.byref(tx), ctypes.byref(n), ctypes.c_ulong(300)) != 0:
        return []

    frames = []
    for _ in range(4):
        rx = PASSTHRU_MSG()
        rx_n = ctypes.c_ulong(1)
        st = j2534.PassThruReadMsgs(ch_id, ctypes.byref(rx), ctypes.byref(rx_n), ctypes.c_ulong(timeout_ms))
        if st != 0 or rx_n.value == 0:
            break
        raw = list(rx.Data[: rx.DataSize])
        if raw and raw != frame:
            frames.append(raw)
    return frames


def _setup_pass_filter(j2534, ch_id, protocol_id):
    mask = PASSTHRU_MSG(ProtocolID=protocol_id, DataSize=1)
    pattern = PASSTHRU_MSG(ProtocolID=protocol_id, DataSize=1)
    fid = ctypes.c_ulong(0)
    return j2534.PassThruStartMsgFilter(
        ch_id, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pattern), None, ctypes.byref(fid)
    )


def probe_fast_init(j2534, dev_id, label, addr):
    ch_id = ctypes.c_ulong(0)
    res = j2534.PassThruConnect(dev_id, ISO14230, 0, 10400, ctypes.byref(ch_id))
    if res != 0:
        print(f"  [FAST_INIT {label} 0x{addr:02X}] PassThruConnect(ISO14230) failed: {res}")
        return

    try:
        _setup_pass_filter(j2534, ch_id, ISO14230)
        start_comm = [0x81, addr, 0xF1, 0x81]
        in_msg = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=len(start_comm))
        for i, b in enumerate(start_comm):
            in_msg.Data[i] = b
        out_msg = PASSTHRU_MSG()

        st = j2534.PassThruIoctl(ch_id, FAST_INIT, ctypes.byref(in_msg), ctypes.byref(out_msg))
        out_raw = list(out_msg.Data[: out_msg.DataSize]) if out_msg.DataSize else []
        print(f"  [FAST_INIT {label} 0x{addr:02X}] ioctl={st} rx=[{_fmt_hex(out_raw)}]")

        if st == 0:
            j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)
            for desc, req in (
                ("M21_01", [0x82, addr, 0xF1, 0x21, 0x01]),
                ("M1A_80", [0x82, addr, 0xF1, 0x1A, 0x80]),
                ("M01_00", [0x82, addr, 0xF1, 0x01, 0x00]),
            ):
                rx = _send_and_read(j2534, ch_id, ISO14230, req)
                print(f"    {desc} [{_fmt_hex(req)}] -> {[ _fmt_hex(r) for r in rx ]}")
    finally:
        j2534.PassThruDisconnect(ch_id)


def probe_five_baud(j2534, dev_id, proto_id, proto_name, label, addr):
    ch_id = ctypes.c_ulong(0)
    res = j2534.PassThruConnect(dev_id, proto_id, 0, 10400, ctypes.byref(ch_id))
    if res != 0:
        print(f"  [5BAUD {proto_name} {label} 0x{addr:02X}] PassThruConnect failed: {res}")
        return

    try:
        _setup_pass_filter(j2534, ch_id, proto_id)
        in_b = (ctypes.c_ubyte * 1)(addr)
        out_b = (ctypes.c_ubyte * 2)()
        in_a = SBYTE_ARRAY(1, in_b)
        out_a = SBYTE_ARRAY(2, out_b)
        st = j2534.PassThruIoctl(ch_id, FIVE_BAUD_INIT, ctypes.byref(in_a), ctypes.byref(out_a))
        kb = f"{out_b[0]:02X} {out_b[1]:02X}"
        print(f"  [5BAUD {proto_name} {label} 0x{addr:02X}] ioctl={st} keybytes=[{kb}]")

        if st == 0:
            j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)
            for desc, req in (
                ("KWP_M21_01", [0x82, addr, 0xF1, 0x21, 0x01]),
                ("ISO_M21_01", [0x68, addr, 0xF1, 0x21, 0x01]),
                ("KWP_M1A_80", [0x82, addr, 0xF1, 0x1A, 0x80]),
            ):
                rx = _send_and_read(j2534, ch_id, proto_id, req)
                print(f"    {desc} [{_fmt_hex(req)}] -> {[ _fmt_hex(r) for r in rx ]}")
    finally:
        j2534.PassThruDisconnect(ch_id)


def main():
    dll_path = find_mvci_dll()
    if not dll_path:
        print("[ERROR] MVCI32.dll not found.")
        return 1
    print(f"Using J2534 DLL: {dll_path}")
    j2534 = load_j2534_dll(dll_path)
    if not j2534:
        print("[ERROR] Failed to load MVCI32.dll.")
        return 1

    dev_id = ctypes.c_ulong(0)
    if j2534.PassThruOpen(None, ctypes.byref(dev_id)) != 0:
        print("[ERROR] PassThruOpen failed. Ensure Xhorse cable is plugged in.")
        return 1

    try:
        print("\n=== Phase 1: ISO14230 (KWP2000) Fast Init ===")
        for label, addr in CANDIDATE_ECUS:
            probe_fast_init(j2534, dev_id, label, addr)
            time.sleep(0.15)

        print("\n=== Phase 2: ISO14230 (KWP2000) 5-Baud Init ===")
        for label, addr in CANDIDATE_ECUS:
            probe_five_baud(j2534, dev_id, ISO14230, "ISO14230", label, addr)
            time.sleep(0.15)

        print("\n=== Phase 3: ISO9141 Physical 5-Baud Init ===")
        for label, addr in CANDIDATE_ECUS[:-1]:
            probe_five_baud(j2534, dev_id, ISO9141, "ISO9141", label, addr)
            time.sleep(0.15)
    finally:
        j2534.PassThruClose(dev_id)

    print("\nProbe complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
