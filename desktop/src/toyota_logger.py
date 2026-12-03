import ctypes
import winreg
import time
import csv
import os
import sys
from datetime import datetime

ISO9141 = 3
PASS_FILTER = 1
READ_VBATT = 0x03
FIVE_BAUD_INIT = 0x04
# J2534-1 v04.04: 0x07 is CLEAR_TX_BUFFER, 0x08 is CLEAR_RX_BUFFER (Techstream calls 0x08 before every request)
CLEAR_RX_BUFFER = 0x08
ECU_EFI = 0xEA


def find_mvci_dll():
    """Εντοπίζει αυτόματα το MVCI32.dll της Xhorse από το Windows Registry ή τοπικούς φακέλους."""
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

    bundle_dir = getattr(sys, "_MEIPASS", "")
    fallbacks = [
        r"C:\Program Files (x86)\XHorse Electronics\MVCI Driver for TOYOTA TIS\MVCI32.dll",
        os.path.join(bundle_dir, "xhorse_driver", "MVCI32.dll") if bundle_dir else None,
        r"C:\OBD\xhorse_driver\MVCI32.dll",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "xhorse_driver", "MVCI32.dll"),
        os.path.join(os.path.dirname(sys.executable), "xhorse_driver", "MVCI32.dll") if getattr(sys, "frozen", False) else None
    ]
    for fb in fallbacks:
        if fb and os.path.exists(fb):
            return fb
    return None


def load_j2534_dll(dll_path):
    """Ασφαλής φόρτωση του MVCI32.dll και των εξαρτήσεών του (ftd2xx.dll) χωρίς σφάλματα WinLicense."""
    if not dll_path or not os.path.exists(dll_path):
        return None

    dll_dir = os.path.dirname(os.path.abspath(dll_path))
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
        r"C:\OBD\xhorse_driver\ftd2xx.dll"
    ]:
        if os.path.exists(ftd):
            try:
                ctypes.WinDLL(ftd)
                break
            except Exception:
                pass

    return ctypes.WinDLL(dll_path)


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


# J2534 RxStatus bits that mark a frame as not ECU data: TX loopback (0x01) and the
# START_OF_MESSAGE indication (0x02), which carries only the first byte(s) of a message.
KLINE_SKIP_RX_STATUS = 0x03
# Reads per request: echo, indications, ResponsePending and the answer. Loops stop on the first empty read.
KLINE_MAX_READS = 8


def extract_kline_payload(data):
    """Strip 3-byte (ISO 9141-2 / KWP2000) or 4-byte (KWP2000 ext-len) K-Line header."""
    if not data:
        return []
    raw = list(data)
    if len(raw) < 3:
        return raw
    fmt = raw[0]
    if fmt & 0x80:
        hdr_len = fmt & 0x3F
        if hdr_len == 0:
            if len(raw) < 4:
                return []
            msg_len = raw[3]
            end = 4 + msg_len if msg_len > 0 and len(raw) >= 4 + msg_len else len(raw)
            return raw[4:end]
        end = 3 + hdr_len if len(raw) >= 3 + hdr_len else len(raw)
        return raw[3:end]
    if fmt in (0x48, 0x68) or raw[1] in (0x6A, 0x6B, 0xF1) or raw[2] == 0xF1:
        return raw[3:]
    return raw


def match_kline_response(data, expected_sid, expected_sub=None):
    """Verify K-Line payload starts at expected_sid (and optional sub-bytes), returning trailing data or None."""
    payload = extract_kline_payload(data)
    if not payload or payload[0] != expected_sid:
        return None
    if expected_sub is None:
        return payload[1:]
    sub = [expected_sub] if isinstance(expected_sub, int) else list(expected_sub)
    end = 1 + len(sub)
    if len(payload) < end or payload[1:end] != sub:
        return None
    return payload[end:]


def kline_nrc(data, expected_sid):
    """Return NRC byte if K-Line payload is negative response 7F <expected_sid> <NRC>, else None."""
    payload = extract_kline_payload(data)
    if len(payload) >= 3 and payload[0] == 0x7F and payload[1] == expected_sid:
        return payload[2]
    return None


def trace_kline_exchange(j2534, channel_id, request, timeout_ms=300, max_reads=10):
    """Send one K-Line request and return every frame read back as (rx_status, bytes), unfiltered.

    Diagnostic aid: shows echoes, indications and the raw answer exactly as the adapter delivers them.
    """
    tx = PASSTHRU_MSG()
    tx.ProtocolID = ISO9141
    tx.DataSize = len(request)
    for i, b in enumerate(request):
        tx.Data[i] = b
    num_msgs = ctypes.c_ulong(1)
    w_stat = j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(250))
    frames = []
    if w_stat != 0:
        return w_stat, frames
    for _ in range(max_reads):
        rx = PASSTHRU_MSG()
        rx_msgs = ctypes.c_ulong(1)
        r_stat = j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(timeout_ms))
        if r_stat != 0 or rx_msgs.value == 0:
            break
        frames.append((rx.RxStatus, list(rx.Data[: rx.DataSize])))
    return w_stat, frames


def query_pid(j2534, channel_id, pid):
    """Στέλνει αίτημα Mode 01 PID μέσω ISO 9141-2 και φιλτράρει το K-Line echo."""
    tx = PASSTHRU_MSG()
    tx.ProtocolID = ISO9141
    req = [0x68, 0x6A, 0xF1, 0x01, pid]
    tx.DataSize = len(req)
    for i, b in enumerate(req):
        tx.Data[i] = b

    num_msgs = ctypes.c_ulong(1)
    status = j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(250))
    if status != 0:
        return None

    # Διαβάζουμε έως 4 frames γιατί στο single-wire K-Line επιστρέφει πρώτα το TX echo (ή NRC 0x78)
    for _ in range(KLINE_MAX_READS):
        rx = PASSTHRU_MSG()
        rx_msgs = ctypes.c_ulong(1)
        r_stat = j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(200))
        if r_stat != 0 or rx_msgs.value == 0:
            break
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        data = list(rx.Data[: rx.DataSize])
        if data[:5] == [0x68, 0x6A, 0xF1, 0x01, pid]:
            continue
        matched = match_kline_response(data, 0x41, pid)
        if matched is not None:
            return matched
        nrc = kline_nrc(data, 0x01)
        if nrc == 0x78:
            continue
        if nrc is not None:
            return None
    return None


def query_mode21_volt(j2534, channel_id):
    """Fallback ανάγνωση τάσης μέσω Toyota Mode 21 PID 0x60 αν δεν απαντήσει το READ_VBATT."""
    for addr in (ECU_EFI, 0x6A):
        tx = PASSTHRU_MSG()
        tx.ProtocolID = ISO9141
        req = [0x68, addr, 0xF1, 0x21, 0x60]
        tx.DataSize = len(req)
        for i, b in enumerate(req):
            tx.Data[i] = b

        num_msgs = ctypes.c_ulong(1)
        if j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(200)) != 0:
            continue

        for _ in range(KLINE_MAX_READS):
            rx = PASSTHRU_MSG()
            rx_msgs = ctypes.c_ulong(1)
            if j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(150)) != 0 or rx_msgs.value == 0:
                break
            if rx.RxStatus & KLINE_SKIP_RX_STATUS:
                continue
            data = list(rx.Data[: rx.DataSize])
            if data[:len(req)] == req:
                continue
            matched = match_kline_response(data, 0x61, 0x60)
            if matched is not None and len(matched) >= 2:
                v = round(((matched[0] * 256) + matched[1]) / 1000.0, 2)
                if 5.0 < v < 20.0:
                    return v
            nrc = kline_nrc(data, 0x21)
            if nrc == 0x78:
                continue
            if nrc is not None:
                break
    return ""


def _has_handle(handle) -> bool:
    """Επιστρέφει True μόνο για έγκυρο μη-μηδενικό J2534 handle (c_ulong ή int)."""
    if handle is None:
        return False
    return bool(getattr(handle, "value", handle))


def read_vbatt(j2534, dev_id, channel_id=None):
    """
    Διαβάζει την τάση της φύσας OBD-II (Pin 16) απευθείας μέσω J2534 READ_VBATT (Ioctl 0x03).
    Εκτελείται σε < 2ms χωρίς να επιβαρύνει το K-Line.
    """
    mv = ctypes.c_ulong(0)
    if _has_handle(dev_id):
        try:
            if j2534.PassThruIoctl(dev_id, READ_VBATT, None, ctypes.byref(mv)) == 0 and mv.value > 5000:
                return round(mv.value / 1000.0, 2)
        except Exception:
            pass
    if _has_handle(channel_id):
        try:
            if j2534.PassThruIoctl(channel_id, READ_VBATT, None, ctypes.byref(mv)) == 0 and mv.value > 5000:
                return round(mv.value / 1000.0, 2)
        except Exception:
            pass
    return ""


def read_voltage(j2534, dev_id, channel_id=None):
    """Ενιαία μέθοδος ανάγνωσης τάσης: READ_VBATT -> Mode 21 PID 0x60 -> Mode 01 PID 0x42."""
    v = read_vbatt(j2534, dev_id, channel_id)
    if v != "":
        return v
    if not _has_handle(channel_id):
        return ""
    v_m21 = query_mode21_volt(j2534, channel_id)
    if v_m21 != "":
        return v_m21
    r_volt = query_pid(j2534, channel_id, 0x42)
    if r_volt and len(r_volt) >= 2:
        return round(((r_volt[0] * 256) + r_volt[1]) / 1000.0, 2)
    return ""


class SmartVoltageReader:
    """
    Ενιαίος αναγνώστης τάσης: αξιοποιεί READ_VBATT, ανιχνεύει το σταθερό stub 12.0V
    των κλώνων Xhorse (δοκιμάζοντας Mode 21 0x60 σε K-Line ή Mode 01 0x42) και
    αποτρέπει ψευδείς καταγραφές 12.0V εν κινήσει όταν η ECU δεν παρέχει τάση.
    """

    def __init__(self, j2534=None, dev_id=None, channel_id=None, read_m01_fn=None, is_can=False):
        self.j2534 = j2534
        self.dev_id = dev_id
        self.channel_id = channel_id
        self.read_m01_fn = read_m01_fn
        self.is_can = bool(is_can)
        self._saw_live_vbatt = False
        self._ecu_source = None  # None (unprobed), "m21", "m01_42", "none"
        self._fixed_12v_running_hits = 0

    def _read_m01_42(self):
        if self.read_m01_fn:
            r_v = self.read_m01_fn(0x42)
        elif self.j2534 and _has_handle(self.channel_id):
            r_v = query_pid(self.j2534, self.channel_id, 0x42)
        else:
            r_v = None
        if r_v and len(r_v) >= 2:
            v = round(((r_v[0] * 256) + r_v[1]) / 1000.0, 2)
            if 5.0 < v < 20.0:
                return v
        return ""

    def _read_ecu_volt(self):
        if self._ecu_source == "none":
            return ""
        if self._ecu_source == "m21":
            if not self.is_can and self.j2534 and _has_handle(self.channel_id):
                return query_mode21_volt(self.j2534, self.channel_id)
            return ""
        if self._ecu_source == "m01_42":
            return self._read_m01_42()

        # Probe ECU voltage sources once (skip K-Line Mode 21 when running over CAN)
        if not self.is_can and self.j2534 and _has_handle(self.channel_id):
            v_m21 = query_mode21_volt(self.j2534, self.channel_id)
            if v_m21 != "":
                self._ecu_source = "m21"
                return v_m21
        v_42 = self._read_m01_42()
        if v_42 != "":
            self._ecu_source = "m01_42"
            return v_42
        self._ecu_source = "none"
        return ""

    def read(self, rpm=None):
        vb = (
            read_vbatt(self.j2534, self.dev_id, self.channel_id)
            if (self.j2534 and (_has_handle(self.dev_id) or _has_handle(self.channel_id)))
            else ""
        )
        if vb != "" and vb != 12.0:
            self._saw_live_vbatt = True
            self._fixed_12v_running_hits = 0
            return vb
        if self._saw_live_vbatt and vb != "":
            return vb

        # vb is "" or stuck at exact 12.0V: check ECU voltage PIDs once
        ev = self._read_ecu_volt()
        if ev != "":
            return ev
        if vb == 12.0:
            if self._fixed_12v_running_hits >= 5:
                return ""
            if isinstance(rpm, (int, float)) and rpm > 400:
                self._fixed_12v_running_hits += 1
                if self._fixed_12v_running_hits >= 5:
                    return ""
            return 12.0
        return ""


def get_logs_dir():
    """Επιστρέφει τον φάκελο καταγραφής logs (C:\\OBD\\logs) δημιουργώντας τον αν δεν υπάρχει."""
    base = r"C:\ToyotaDiagnosticStudio" if os.path.exists(r"C:\ToyotaDiagnosticStudio") else (r"C:\OBD" if os.path.exists(r"C:\OBD") else os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "logs")
    os.makedirs(d, exist_ok=True)
    return d


def main():
    fast_mode = "--fast" in sys.argv

    dll_path = find_mvci_dll()
    if not dll_path:
        print("Σφάλμα: Δεν βρέθηκε το MVCI32.dll. Ελέγξτε την εγκατάσταση του driver της Xhorse.")
        return

    print(f"Φόρτωση Xhorse J2534 DLL: {dll_path}")
    j2534 = load_j2534_dll(dll_path)
    if not j2534:
        print("[ΣΦΑΛΜΑ] Αδυναμία φόρτωσης του MVCI32.dll.")
        return

    dev_id = ctypes.c_ulong()
    ch_id = ctypes.c_ulong()

    res_open = j2534.PassThruOpen(None, ctypes.byref(dev_id))
    if res_open != 0:
        print(f"\nΑποτυχία PassThruOpen (Κωδικός: {res_open}).")
        print("Βεβαιωθείτε ότι το καλώδιο Xhorse Mini VCI είναι συνδεδεμένο στη θύρα USB.")
        return

    try:
        v_init = read_vbatt(j2534, dev_id)
        if v_init != "":
            print(f"Τάση OBD-II (Pin 16 READ_VBATT): {v_init} V")

        if j2534.PassThruConnect(dev_id, ISO9141, 0, 10400, ctypes.byref(ch_id)) != 0:
            raise RuntimeError("Αποτυχία PassThruConnect στο πρωτόκολλο ISO 9141-2.")

        mask = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
        pattern = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
        filter_id = ctypes.c_ulong()
        j2534.PassThruStartMsgFilter(
            ch_id, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pattern), None, ctypes.byref(filter_id)
        )

        print("Εκτέλεση 5-Baud Init (0x33) στην ECU...")
        in_bytes = (ctypes.c_ubyte * 1)(0x33)
        out_bytes = (ctypes.c_ubyte * 2)()
        in_arr = SBYTE_ARRAY(1, in_bytes)
        out_arr = SBYTE_ARRAY(2, out_bytes)

        if j2534.PassThruIoctl(ch_id, FIVE_BAUD_INIT, ctypes.byref(in_arr), ctypes.byref(out_arr)) != 0:
            raise RuntimeError("Αποτυχία 5-Baud Init: Βεβαιωθείτε ότι ο διακόπτης είναι στη θέση ON.")

        j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)

        mode_str = "FAST" if fast_mode else "FULL"
        filename = os.path.join(get_logs_dir(), f"toyota_{mode_str}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
        print(f"Συνδέθηκε ({mode_str} MODE)! Καταγραφή στο: {filename} (Ctrl+C για διακοπή)\n")

        headers = [
            "timestamp", "ecu_volt", "rpm", "speed_kmh", "load_pct",
            "tps_pct", "coolant_c", "stft_pct", "ltft_pct", "maf_gs",
            "ign_adv", "fuel_sys"
        ]

        # Στο FAST mode διαβάζουμε στην αρχή & περιοδικά (κάθε 4s) τα LTFT & Coolant ώστε να ενημερώνονται ζωντανά
        init_ect = query_pid(j2534, ch_id, 0x05)
        init_ltft = query_pid(j2534, ch_id, 0x07)
        cached_ect = (init_ect[0] - 40) if init_ect and len(init_ect) >= 1 else ""
        cached_ltft = round((init_ltft[0] - 128) * 100.0 / 128.0, 2) if init_ltft and len(init_ltft) >= 1 else ""
        last_slow_poll = time.monotonic()
        v_reader = SmartVoltageReader(j2534, dev_id, ch_id)

        with open(filename, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(headers)

            while True:
                # 1. Βασικά PIDs (RPM, STFT, MAF, Ignition Advance)
                r_rpm = query_pid(j2534, ch_id, 0x0C)
                r_stft = query_pid(j2534, ch_id, 0x06)
                r_maf = query_pid(j2534, ch_id, 0x10)
                r_adv = query_pid(j2534, ch_id, 0x0E)
                rpm = int(round(((r_rpm[0] * 256) + r_rpm[1]) / 4.0)) if r_rpm and len(r_rpm) >= 2 else ""

                # 2. Ταχύτατη ανάγνωση τάσης (READ_VBATT + αυτόματη προστασία από stub 12.0V)
                volt = v_reader.read(rpm)

                now_m = time.monotonic()
                if not fast_mode:
                    r_spd = query_pid(j2534, ch_id, 0x0D)
                    r_load = query_pid(j2534, ch_id, 0x04)
                    r_tps = query_pid(j2534, ch_id, 0x11)
                    r_ect = query_pid(j2534, ch_id, 0x05)
                    r_ltft = query_pid(j2534, ch_id, 0x07)
                    r_fsys = query_pid(j2534, ch_id, 0x03)
                    last_slow_poll = now_m
                elif now_m - last_slow_poll >= 4.0:
                    r_spd = r_load = r_tps = r_fsys = None
                    r_ect = query_pid(j2534, ch_id, 0x05)
                    r_ltft = query_pid(j2534, ch_id, 0x07)
                    last_slow_poll = now_m
                else:
                    r_spd = r_load = r_tps = r_ect = r_ltft = r_fsys = None

                spd = r_spd[0] if r_spd and len(r_spd) >= 1 else ""
                load = round((r_load[0] * 100.0) / 255.0, 1) if r_load and len(r_load) >= 1 else ""
                tps = round((r_tps[0] * 100.0) / 255.0, 1) if r_tps and len(r_tps) >= 1 else ""
                if r_ect and len(r_ect) >= 1:
                    cached_ect = r_ect[0] - 40
                ect = cached_ect
                stft = round((r_stft[0] - 128) * 100.0 / 128.0, 2) if r_stft and len(r_stft) >= 1 else ""
                if r_ltft and len(r_ltft) >= 1:
                    cached_ltft = round((r_ltft[0] - 128) * 100.0 / 128.0, 2)
                ltft = cached_ltft
                maf = round(((r_maf[0] * 256) + r_maf[1]) / 100.0, 2) if r_maf and len(r_maf) >= 2 else ""
                adv = round((r_adv[0] / 2.0) - 64.0, 1) if r_adv and len(r_adv) >= 1 else ""
                fsys = r_fsys[0] if r_fsys and len(r_fsys) >= 1 else ""

                # Φιλτράρισμα τιμής 655.35 g/s (0xFFFF) όταν σβήνει ο κινητήρας (RPM == 0)
                if maf == 655.35 or (rpm == 0 and isinstance(maf, float) and maf > 200.0):
                    maf = 0.0

                ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                print(
                    f"{ts[11:]} | V:{volt}V | RPM:{rpm} | "
                    f"STFT:{stft}% LTFT:{ltft}% | MAF:{maf}g/s | Adv:{adv}°"
                )
                writer.writerow([ts, volt, rpm, spd, load, tps, ect, stft, ltft, maf, adv, fsys])
                f.flush()
                time.sleep(0.01 if fast_mode else 0.03)

    except KeyboardInterrupt:
        print("\nΗ καταγραφή ολοκληρώθηκε.")
    finally:
        try:
            j2534.PassThruDisconnect(ch_id)
            j2534.PassThruClose(dev_id)
        except Exception:
            pass


if __name__ == "__main__":
    main()
