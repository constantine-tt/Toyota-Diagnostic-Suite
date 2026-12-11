"""
Toyota CAN Bus, ISO-TP (ISO 15765-2) & UDS Diagnostic Client
============================================================
Enables high-speed CAN (500 kbps) diagnostics across all modern Toyota models (2005+):
- Full ISO-TP support:
    - Native Hardware ISO-TP for J2534 (PassThru Channel Type ISO15765 = 6).
    - Software ISO-TP for Comma Panda / Raw CAN (Single Frame, First Frame, Flow Control, Consecutive Frames).
- Diagnostic Services:
    - VIN Discovery: UDS Service 0x22 (DID 0xF190) and Mode 0x09 PID 0x02.
    - ReadDataByIdentifier (Service 0x22): Customizations, Mode 21/22 Live Data.
    - WriteDataByIdentifier (Service 0x2E): Customization settings.
    - ReadDTCInformation (Service 0x19): Multi-ECU trouble codes & status.
    - ClearDiagnosticInformation (Service 0x14 / Mode 0x04).
    - Multi-ECU Topology Ping: Discovers all responding CAN ECUs on the bus.
"""

import time
import threading
from typing import Dict, List, Optional, Any
from toyota_adapter import BaseAdapter, ISO15765

# Standard Toyota CAN Addresses
CAN_BROADCAST_FUNCTIONAL = 0x7DF
CAN_ADDR_ENGINE          = 0x7E0  # Response: 0x7E8
CAN_ADDR_HYBRID          = 0x7E2  # Response: 0x7EA
CAN_ADDR_TRANSMISSION    = 0x7E1  # Response: 0x7E9
CAN_ADDR_ABS_VSC         = 0x7B0  # Response: 0x7B8
CAN_ADDR_EPS_EMPS        = 0x7B1  # Response: 0x7B9
CAN_ADDR_AIRBAG_SRS      = 0x7B3  # Response: 0x7BB
CAN_ADDR_BODY_GATEWAY    = 0x750  # Response: 0x758
CAN_ADDR_AIR_CONDITIONER = 0x7C4  # Response: 0x7CC
CAN_ADDR_METER_CLUSTER   = 0x7C0  # Response: 0x7C8

CAN_RESPONSE_OFFSET = 8  # Standard Toyota 11-bit CAN Rx = Tx + 8


class ToyotaCANClient:
    """UDS Client over CAN for Toyota diagnostics."""

    def __init__(self, adapter: BaseAdapter):
        self.adapter = adapter
        self.lock = threading.RLock()

    def send_raw_isotp(self, tx_id: int, payload: bytes) -> bool:
        """
        Αποστέλλει πακέτο ISO-TP. Εάν το adapter υποστηρίζει Hardware ISO15765,
        η τμηματοποίηση γίνεται αυτόματα από το J2534 DLL.
        Διαφορετικά (π.χ. Comma Panda), γίνεται software ISO-TP framing.
        """
        with self.lock:
            if self.adapter.active_protocol == ISO15765:
                return self.adapter.send(payload, target_addr=tx_id)

            # Software ISO-TP framing (για Panda / Raw CAN)
            length = len(payload)
            if length <= 7:
                # Single Frame (SF)
                frame = bytes([length]) + payload + bytes([0xAA] * (7 - length))
                return self.adapter.send(frame, target_addr=tx_id)
            else:
                # First Frame (FF)
                ff = bytes([0x10 | ((length >> 8) & 0x0F), length & 0xFF]) + payload[:6]
                if not self.adapter.send(ff, target_addr=tx_id):
                    return False

                # Wait for Flow Control (FC: 0x30=CTS, 0x31=WAIT, 0x32=OVFLW)
                expected_rx = tx_id + CAN_RESPONSE_OFFSET if tx_id != CAN_BROADCAST_FUNCTIONAL else None
                fc_received = False
                block_size = 0
                st_min_s = 0.005
                deadline = time.time() + 0.5
                while time.time() < deadline:
                    rx = self.adapter.recv(timeout_ms=50, rx_id=expected_rx)
                    if rx and len(rx) >= 3 and (rx[0] & 0xF0) == 0x30:
                        fs = rx[0] & 0x0F
                        if fs == 0x00:  # Clear To Send
                            block_size = rx[1]
                            st_raw = rx[2]
                            if st_raw <= 0x7F:
                                st_min_s = max(0.001, st_raw / 1000.0)
                            elif 0xF1 <= st_raw <= 0xF9:
                                st_min_s = max(0.001, (st_raw - 0xF0) * 0.0001)
                            fc_received = True
                            break
                        elif fs == 0x01:  # Wait
                            deadline = max(deadline, time.time() + 0.3)
                            continue
                        else:  # Overflow / Abort
                            return False
                    time.sleep(0.005)

                if not fc_received:
                    return False

                # Consecutive Frames (CF)
                seq = 1
                idx = 6
                sent_in_block = 0
                while idx < length:
                    chunk = payload[idx:idx + 7]
                    cf = bytes([0x20 | (seq & 0x0F)]) + chunk + bytes([0xAA] * (7 - len(chunk)))
                    if not self.adapter.send(cf, target_addr=tx_id):
                        return False
                    seq = (seq + 1) & 0x0F
                    idx += len(chunk)
                    sent_in_block += 1
                    if idx < length and block_size > 0 and sent_in_block >= block_size:
                        sent_in_block = 0
                        fc_ok = False
                        fc_deadline = time.time() + 0.5
                        while time.time() < fc_deadline:
                            rx = self.adapter.recv(timeout_ms=50, rx_id=expected_rx)
                            if rx and len(rx) >= 3 and (rx[0] & 0xF0) == 0x30:
                                fs = rx[0] & 0x0F
                                if fs == 0x00:
                                    block_size = rx[1]
                                    fc_ok = True
                                    break
                                if fs == 0x02:
                                    return False
                            time.sleep(0.005)
                        if not fc_ok:
                            return False
                    time.sleep(st_min_s)

                return True

    def recv_raw_isotp(self, rx_id: int, timeout_ms: int = 400) -> Optional[bytes]:
        """Λαμβάνει και συναρμολογεί πακέτο ISO-TP φιλτράροντας αυστηρά κατά rx_id."""
        with self.lock:
            if self.adapter.active_protocol == ISO15765:
                return self.adapter.recv(timeout_ms=timeout_ms, rx_id=rx_id)

            # Software ISO-TP reassembly
            deadline = time.time() + (timeout_ms / 1000.0)
            assembled = bytearray()
            expected_len = 0
            expected_seq = 1

            while time.time() < deadline:
                rx = self.adapter.recv(timeout_ms=50, rx_id=rx_id)
                if not rx or len(rx) < 2:
                    time.sleep(0.005)
                    continue

                frame_type = (rx[0] & 0xF0) >> 4

                if frame_type == 0:  # Single Frame
                    sf_len = rx[0] & 0x0F
                    if sf_len <= len(rx) - 1:
                        return bytes(rx[1:1 + sf_len])

                elif frame_type == 1:  # First Frame
                    expected_len = ((rx[0] & 0x0F) << 8) | rx[1]
                    assembled = bytearray(rx[2:8])
                    expected_seq = 1
                    # Never send Flow Control to functional broadcast address (0x7DF)
                    tx_id = rx_id - CAN_RESPONSE_OFFSET
                    if tx_id != CAN_BROADCAST_FUNCTIONAL:
                        fc = bytes([0x30, 0x00, 0x00, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA])
                        self.adapter.send(fc, target_addr=tx_id)

                elif frame_type == 2 and expected_len > 0:  # Consecutive Frame
                    seq = rx[0] & 0x0F
                    if seq == expected_seq:
                        chunk = rx[1:8]
                        assembled.extend(chunk)
                        expected_seq = (expected_seq + 1) & 0x0F
                        if len(assembled) >= expected_len:
                            return bytes(assembled[:expected_len])

                time.sleep(0.005)

            return bytes(assembled[:expected_len]) if expected_len > 0 and len(assembled) >= expected_len else None

    def _recv_final(self, rx_id: int, request_sid: int, timeout_ms: int = 500,
                    max_pending: int = 5) -> Optional[bytes]:
        """Receive the final UDS answer, transparently skipping ``7F xx 78`` (response pending).

        Toyota body/gateway ECUs answer slow 0x22/0x2E requests with a pending NRC before the
        real positive response. Treating that first frame as the answer makes Customizations
        and VIN reads fail even though the ECU replies moments later.
        """
        deadline = time.time() + (timeout_ms / 1000.0)
        pending = 0
        while True:
            remaining_ms = int((deadline - time.time()) * 1000)
            if remaining_ms <= 0:
                return None
            rx = self.recv_raw_isotp(rx_id, timeout_ms=max(1, remaining_ms))
            if not rx:
                return None
            if len(rx) >= 3 and rx[0] == 0x7F and rx[1] == request_sid:
                if rx[2] == 0x78 and pending < max_pending:
                    pending += 1
                    # ECU asked us to wait: extend P2* without shortening the base timeout.
                    deadline = time.time() + max(timeout_ms, 2000) / 1000.0
                    continue
                return None
            return rx

    # ─────────────────────────────────────────────────────────────────────────
    # Διαγνωστικές Λειτουργίες UDS
    # ─────────────────────────────────────────────────────────────────────────

    def read_vin(self, timeout_ms: int = 500) -> Optional[str]:
        """
        Αναζητά και διαβάζει το VIN μέσω CAN UDS (Service 0x22 DID 0xF190)
        και Mode 0x09 PID 0x02, χρησιμοποιώντας φυσικές διευθύνσεις ECU (όχι broadcast Flow Control).
        """
        # 1. UDS Service 0x22 DID 0xF190 across physical ECU addresses
        uds_req = bytes([0x22, 0xF1, 0x90])
        for tx in [CAN_ADDR_ENGINE, CAN_ADDR_HYBRID, CAN_ADDR_BODY_GATEWAY]:
            if self.send_raw_isotp(tx, uds_req):
                rx = self._recv_final(tx + CAN_RESPONSE_OFFSET, 0x22, timeout_ms=timeout_ms)
                if rx and len(rx) >= 20 and rx[0] == 0x62 and rx[1] == 0xF1 and rx[2] == 0x90:
                    vin_candidate = rx[3:20].decode("ascii", errors="ignore").strip("\x00 ")
                    if len(vin_candidate) == 17 and vin_candidate.isalnum():
                        return vin_candidate

        # 2. Mode 0x09 PID 0x02 on physical Engine / Hybrid ECUs
        obd_req = bytes([0x09, 0x02])
        for tx in [CAN_ADDR_ENGINE, CAN_ADDR_HYBRID]:
            if self.send_raw_isotp(tx, obd_req):
                rx = self._recv_final(tx + CAN_RESPONSE_OFFSET, 0x09, timeout_ms=timeout_ms)
                if rx and len(rx) >= 20 and rx[0] == 0x49 and rx[1] == 0x02:
                    raw_vin = rx[3:20].decode("ascii", errors="ignore").strip("\x00 ")
                    if len(raw_vin) == 17 and raw_vin.isalnum():
                        return raw_vin

        return None

    def read_did(self, tx_id: int, did: int, timeout_ms: int = 400) -> Optional[bytes]:
        """
        Ανάγνωση Data Identifier (Service 0x22):
        Αίτημα: [0x22, did_hi, did_lo]
        Απόκριση: [0x62, did_hi, did_lo, payload...]
        """
        req = bytes([0x22, (did >> 8) & 0xFF, did & 0xFF])
        if self.send_raw_isotp(tx_id, req):
            rx = self._recv_final(tx_id + CAN_RESPONSE_OFFSET, 0x22, timeout_ms=timeout_ms)
            if rx and len(rx) >= 3 and rx[0] == 0x62:
                resp_did = (rx[1] << 8) | rx[2]
                if resp_did == did:
                    return rx[3:]
        return None

    def write_did(self, tx_id: int, did: int, payload: bytes, timeout_ms: int = 500) -> bool:
        """
        Εγγραφή Data Identifier (Service 0x2E - Customize Settings):
        Αίτημα: [0x2E, did_hi, did_lo] + payload
        Απόκριση: [0x6E, did_hi, did_lo]
        """
        req = bytes([0x2E, (did >> 8) & 0xFF, did & 0xFF]) + payload
        if self.send_raw_isotp(tx_id, req):
            rx = self._recv_final(tx_id + CAN_RESPONSE_OFFSET, 0x2E, timeout_ms=timeout_ms)
            if rx and len(rx) >= 3 and rx[0] == 0x6E:
                resp_did = (rx[1] << 8) | rx[2]
                return resp_did == did
        return False

    def scan_active_can_ecus(self, timeout_ms: int = 400) -> List[Dict[str, Any]]:
        """
        Σαρώνει το CAN bus στέλνοντας Functional Tester Present (0x3E 0x00)
        και φυσικά αιτήματα σε γνωστούς εγκεφάλους Toyota.
        """
        found = []
        seen_tx = set()
        known_ecus = [
            (CAN_ADDR_ENGINE, "Engine and ECT"),
            (CAN_ADDR_HYBRID, "Hybrid Control"),
            (CAN_ADDR_TRANSMISSION, "Automatic Transmission"),
            (CAN_ADDR_ABS_VSC, "ABS / VSC / TRC"),
            (CAN_ADDR_EPS_EMPS, "Electric Power Steering"),
            (CAN_ADDR_AIRBAG_SRS, "SRS Airbag"),
            (CAN_ADDR_BODY_GATEWAY, "Main Body / Gateway"),
            (CAN_ADDR_AIR_CONDITIONER, "Air Conditioning"),
            (CAN_ADDR_METER_CLUSTER, "Combination Meter"),
        ]
        known_names = dict(known_ecus)

        with self.lock:
            req = bytes([0x3E, 0x00])
            # 1. Functional Broadcast 0x7DF (captures all responding ECUs quickly)
            if self.send_raw_isotp(CAN_BROADCAST_FUNCTIONAL, req):
                deadline = time.time() + (timeout_ms / 1000.0)
                while time.time() < deadline:
                    res = self.adapter.recv_with_id(timeout_ms=50)
                    if res:
                        resp_id, rx = res
                        # Strip ISO-TP SF length byte if raw CAN
                        if self.adapter.active_protocol != ISO15765 and len(rx) >= 2 and (rx[0] & 0xF0) == 0:
                            sf_len = rx[0] & 0x0F
                            payload = rx[1:1 + sf_len]
                        else:
                            payload = rx
                        if payload and len(payload) >= 1 and payload[0] in (0x7E, 0x50):
                            tx_id = resp_id - CAN_RESPONSE_OFFSET
                            if tx_id > 0 and tx_id not in seen_tx:
                                seen_tx.add(tx_id)
                                found.append({
                                    "tx_id": tx_id,
                                    "rx_id": resp_id,
                                    "name": known_names.get(tx_id, f"ECU 0x{tx_id:03X}")
                                })
                    time.sleep(0.01)

            # 2. Physical probe for remaining known ECUs (e.g. Body/ABS that ignore 0x7DF)
            for tx_id, name in known_ecus:
                if tx_id in seen_tx:
                    continue
                if self.send_raw_isotp(tx_id, req):
                    rx = self.recv_raw_isotp(tx_id + CAN_RESPONSE_OFFSET, timeout_ms=80)
                    if rx and len(rx) >= 1 and rx[0] in (0x7E, 0x50):
                        seen_tx.add(tx_id)
                        found.append({
                            "tx_id": tx_id,
                            "rx_id": tx_id + CAN_RESPONSE_OFFSET,
                            "name": name
                        })

        return found
