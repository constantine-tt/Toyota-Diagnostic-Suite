"""
Toyota Multi-ECU Health Check & DTC Diagnostic Scanner
Full diagnostic coverage across all 5 vehicle electronic control units:
  [1] Engine and ECT (EFI)            @ Addr: 0xEA / 0x6A
  [2] EMPS (Electric Power Steering)  @ Addr: 0x40 / 0x29
  [3] ABS / VSC / TRC Brake System    @ Addr: 0x28 / 0x08
  [4] SRS Airbag System               @ Addr: 0x58 / 0x15
  [5] Immobiliser System              @ Addr: 0x54 / 0xA5
"""

import ctypes
import winreg
import os
import sys
from datetime import datetime
from toyota_logger import (
    extract_kline_payload, match_kline_response, kline_nrc,
    KLINE_SKIP_RX_STATUS, KLINE_MAX_READS,
)
from toyota_app_log import get_logger

log = get_logger("dtc")

ISO9141 = 3
ISO14230 = 4
PASS_FILTER = 1
SET_CONFIG = 0x02
FIVE_BAUD_INIT = 0x04
FAST_INIT = 0x05
# J2534-1 v04.04: 0x07 is CLEAR_TX_BUFFER, 0x08 is CLEAR_RX_BUFFER (Techstream calls 0x08 before every request)
CLEAR_RX_BUFFER = 0x08
DATA_RATE = 0x01
# J2534-1 ConnectFlags: ISO9141_NO_CHECKSUM is 0x0200 (0x1000 is ISO9141_K_LINE_ONLY).
ISO14230_NO_CHECKSUM = 0x0200

# ─────────────────── Πλήρης Βάση Δεδομένων Κωδικών Βλάβης ───────────────────
DTC_DATABASE = {
    # ── ΚΙΝΗΤΗΡΑΣ: Καύσιμο, Εισαγωγή & MAF (P01xx) ──────────────────────────
    "P0100": ("Mass or Volume Air Flow Circuit Malfunction", "Σφάλμα κυκλώματος αισθητήρα MAF."),
    "P0101": ("Mass Air Flow Circuit Range/Performance", "Εκτός ορίων σήμα MAF (έλεγχος διαρροής αέρα εισαγωγής ή φίλτρου)."),
    "P0102": ("Mass Air Flow Circuit Low Input", "Πολύ χαμηλή τάση MAF (πιθανή διαρροή ή αποσύνδεση)."),
    "P0103": ("Mass Air Flow Circuit High Input", "Πολύ υψηλή τάση MAF."),
    "P0110": ("Intake Air Temperature Circuit Malfunction", "Σφάλμα αισθητήρα θερμοκρασίας εισαγωγής (IAT)."),
    "P0115": ("Engine Coolant Temperature Circuit Malfunction", "Σφάλμα αισθητήρα θερμοκρασίας ψυκτικού (ECT)."),
    "P0120": ("Throttle Position Sensor Circuit Malfunction", "Σφάλμα κυκλώματος αισθητήρα θέσης πεταλούδας (TPS)."),
    "P0121": ("Throttle Position Sensor Range/Performance", "Εκτός εύρους σήμα TPS."),
    "P0125": ("Insufficient Coolant Temp for Closed Loop", "Χαμηλή θερμοκρασία για είσοδο σε Closed Loop."),
    "P0130": ("O2 Sensor Circuit Malfunction (Bank 1 Sensor 1)", "Σφάλμα κυκλώματος πρόσθιου αισθητήρα Λάμδα."),
    "P0133": ("O2 Sensor Circuit Slow Response (Bank 1 Sensor 1)", "Αργή απόκριση αισθητήρα Λάμδα (πριν τον καταλύτη)."),
    "P0135": ("O2 Sensor Heater Circuit Malfunction (Bank 1 Sensor 1)", "Σφάλμα αντίστασης προθέρμανσης αισθητήρα Λάμδα."),
    "P0136": ("O2 Sensor Circuit Malfunction (Bank 1 Sensor 2)", "Σφάλμα οπίσθιου αισθητήρα Λάμδα (μετά τον καταλύτη)."),
    "P0141": ("O2 Sensor Heater Circuit (Bank 1 Sensor 2)", "Προθέρμανση οπίσθιου αισθητήρα Λάμδα."),
    "P0171": ("System Too Lean (Bank 1)", 
              "ΚΡΙΣΙΜΟ: Πολύ φτωχό μείγμα (STFT/LTFT > +25%). "
              "Πιθανή εισροή αέρα μετά το MAF, χαμηλή πίεση καυσίμου, βουλωμένα μπεκ ή ελαττωματικός MAF."),
    "P0172": ("System Too Rich (Bank 1)", "Πολύ πλούσιο μείγμα (Bank 1)."),

    # ── ΚΙΝΗΤΗΡΑΣ: Ανάφλεξη & Knock Sensor (P03xx) ─────────────────────────
    "P0300": ("Random/Multiple Cylinder Misfire Detected", "Τυχαίες πολλαπλές διακοπές ανάφλεξης (Misfires)."),
    "P0301": ("Cylinder 1 Misfire Detected", "Διακοπή ανάφλεξης στον 1ο κύλινδρο."),
    "P0302": ("Cylinder 2 Misfire Detected", "Διακοπή ανάφλεξης στον 2ο κύλινδρο."),
    "P0303": ("Cylinder 3 Misfire Detected", "Διακοπή ανάφλεξης στον 3ο κύλινδρο."),
    "P0304": ("Cylinder 4 Misfire Detected", "Διακοπή ανάφλεξης στον 4ο κύλινδρο."),
    "P0325": ("Knock Sensor 1 Circuit Malfunction (Bank 1)", 
              "Σφάλμα κυκλώματος Knock Sensor (αισθητήρας κρουστικής καύσης). Η ECU μεταβαίνει σε safe mode υποχωρώντας το αβάνς."),
    "P0327": ("Knock Sensor 1 Circuit Low Input", "Χαμηλό σήμα αισθητήρα κρουστικής καύσης."),
    "P0328": ("Knock Sensor 1 Circuit High Input", "Υψηλό σήμα αισθητήρα κρουστικής καύσης."),
    "P0335": ("Crankshaft Position Sensor A Circuit Malfunction", "Σφάλμα αισθητήρα στροφάλου."),
    "P0340": ("Camshaft Position Sensor Circuit Malfunction", "Σφάλμα αισθητήρα εκκεντροφόρου (VVT)."),

    # ── ΚΙΝΗΤΗΡΑΣ: Καταλύτης & Ρελαντί (P04xx - P05xx) ──────────────────────
    "P0420": ("Catalyst System Efficiency Below Threshold (Bank 1)", 
              "Χαμηλή απόδοση καταλύτη (Bank 1). Έλεγχος καταλύτη ή οπίσθιου αισθητήρα λάμδα."),
    "P0500": ("Vehicle Speed Sensor Malfunction", "Σφάλμα κυκλώματος αισθητήρα ταχύτητας οχήματος (VSS)."),
    "P0505": ("Idle Air Control System Malfunction", "Σφάλμα βαλβίδας ελέγχου στροφών ρελαντί (IACV)."),
    "P0560": ("System Voltage Malfunction", "Ανωμαλία τάσης ηλεκτρικού κυκλώματος οχήματος."),
    "P0562": ("System Voltage Low", "Χαμηλή τάση συστήματος (< 11.5V) - Συσχετίζεται με βυθίσεις EMPS."),
    "P0563": ("System Voltage High", "Υπερβολική τάση συστήματος (> 16V)."),
    "P1346": ("VVT Sensor / Camshaft Position Range/Performance", "Χρονισμός VVT εκτός προδιαγραφών."),
    "P1349": ("VVT System Malfunction", "Σφάλμα ενεργοποιητή VVT-i (έλαιο / βαλβίδα OCV)."),

    # ── ΗΛΕΚΤΡΙΚΟ ΤΙΜΟΝΙ (EMPS @ 0x40 / 0x29) ──────────────────────────────
    "C1511": ("Torque Sensor Circuit Malfunction (EMPS)", "Σφάλμα αισθητήρα ροπής κολόνας ηλεκτρικού τιμονιού."),
    "C1512": ("Torque Sensor Circuit Range/Performance", "Απόκλιση σήματος αισθητήρα ροπής EMPS."),
    "C1521": ("Motor Malfunction (EMPS)", "Σφάλμα ηλεκτροκινητήρα υποβοήθησης τιμονιού."),
    "C1522": ("Motor Current Overload (EMPS)", "Υπερφόρτωση ρεύματος μοτέρ EMPS (μέγιστο φορτίο στο ρελαντί)."),
    "C1541": ("Vehicle Speed Signal Malfunction (EMPS)", "Απώλεια σήματος ταχύτητας προς τη μονάδα EMPS."),
    "C1551": ("Power Source Voltage Malfunction (EMPS)", "Στιγμιαία πτώση τάσης τροφοδοσίας εγκεφάλου EMPS κάτω από το όριο στο ρελαντί!"),
    "C1552": ("P/S Computer IG Power Supply Malfunction", "Πρόβλημα τροφοδοσίας διακόπτη ανάφλεξης EMPS."),
    "C1571": ("Vehicle Speed Signal Malfunction (EMPS)", 
              "Απώλεια ή ασυμφωνία σήματος ταχύτητας (SPD) προς το EMPS. Συχνά προκαλείται από στιγμιαία βύθιση τάσης στο καντράν/ABS κατά το στρίψιμο στο ρελαντί."),

    # ── ΦΡΕΝΑ ABS / VSC / TRC (@ 0x28 / 0x08) ──────────────────────────────
    "C0200": ("Front Speed Sensor RH Circuit Malfunction", "Σφάλμα κυκλώματος αισθητήρα ταχύτητας τροχού εμπρός δεξιά."),
    "C0205": ("Front Speed Sensor LH Circuit Malfunction", "Σφάλμα κυκλώματος αισθητήρα ταχύτητας τροχού εμπρός αριστερά."),
    "C0210": ("Rear Speed Sensor RH Circuit Malfunction", "Σφάλμα κυκλώματος αισθητήρα ταχύτητας τροχού πίσω δεξιά."),
    "C0215": ("Rear Speed Sensor LH Circuit Malfunction", "Σφάλμα κυκλώματος αισθητήρα ταχύτητας τροχού πίσω αριστερά."),
    "C0226": ("Brake Actuator SFR Solenoid Circuit", "Σφάλμα ηλεκτροβαλβίδας ABS εμπρός δεξιά."),
    "C0236": ("Brake Actuator SFL Solenoid Circuit", "Σφάλμα ηλεκτροβαλβίδας ABS εμπρός αριστερά."),
    "C0278": ("ABS Pump Motor Relay Circuit Malfunction", "Σφάλμα ρελέ ηλεκτροκινητήρα αντλίας ABS."),
    "C0279": ("ABS Solenoid Relay Circuit Malfunction", "Σφάλμα ρελέ ηλεκτροβαλβίδων ABS."),
    "C1201": ("Engine Control System Malfunction (ABS/VSC)", "Ο εγκέφαλος ABS απενεργοποίησε το VSC/TRC λόγω καταγεγραμμένης βλάβης στον Κινητήρα (Check Engine)."),
    "C1223": ("ABS Control System Malfunction", "Γενική βλάβη συστήματος ελέγχου ABS."),
    "C1241": ("Low Battery Positive Voltage (ABS)", "Χαμηλή τάση τροφοδοσίας μονάδας ABS (< 10.5V)."),
    "C1246": ("Master Cylinder Pressure Sensor Malfunction", "Σφάλμα αισθητήρα πίεσης κεντρικής αντλίας φρένων."),
    "C1249": ("Open Circuit in Stop Light Switch Circuit", "Διακοπή στο κύκλωμα διακόπτη φώτων φρένων."),

    # ── ΑΕΡΟΣΑΚΟΙ SRS AIRBAG (@ 0x58 / 0x15) ───────────────────────────────
    "B0100": ("Driver Side Airbag Squib Circuit Malfunction", "Σφάλμα κυκλώματος πυροκροτητή αερόσακου οδηγού (ταινία τιμονιού / clockspring)."),
    "B0101": ("Driver Side Airbag Squib Circuit Open", "Διακοπή κυκλώματος αερόσακου οδηγού."),
    "B0105": ("Passenger Side Airbag Squib Circuit Malfunction", "Σφάλμα κυκλώματος πυροκροτητή αερόσακου συνοδηγού."),
    "B0106": ("Passenger Side Airbag Squib Circuit Open", "Διακοπή κυκλώματος αερόσακου συνοδηγού."),
    "B0110": ("Side Airbag Squib RH Circuit Malfunction", "Σφάλμα πλευρικού αερόσακου δεξιά."),
    "B0115": ("Side Airbag Squib LH Circuit Malfunction", "Σφάλμα πλευρικού αερόσακου αριστερά."),
    "B0130": ("Seat Belt Pretensioner RH Circuit", "Σφάλμα προεντατήρα ζώνης ασφαλείας συνοδηγού."),
    "B0135": ("Seat Belt Pretensioner LH Circuit", "Σφάλμα προεντατήρα ζώνης ασφαλείας οδηγού."),
    "B1100": ("Airbag Sensor Assembly Malfunction", "Σφάλμα κεντρικής μονάδας αισθητήρων SRS."),
    "B1135": ("Disconnected Airbag Wire Harness", "Αποσυνδεδεμένη πλεξούδα καλωδίωσης αερόσακων."),

    # ── IMMOBILISER (@ 0x54 / 0xA5) ─────────────────────────────────────────
    "B2795": ("Unregistered Key Code", "Μη καταχωρημένος κωδικός κλειδιού στο σύστημα Immobiliser."),
    "B2796": ("No Communication in Immobiliser System", "Απουσία επικοινωνίας με το transponder chip του κλειδιού (κεραία διακόπτη)."),
    "B2797": ("Communication Malfunction No. 1", "Σφάλμα επικοινωνίας κλειδιού No. 1."),
    "B2798": ("Communication Malfunction No. 2", "Σφάλμα επικοινωνίας κλειδιού No. 2."),
    "B2799": ("Engine Immobiliser System Malfunction", 
              "Ασυμφωνία γραμμής επικοινωνίας μεταξύ Immobiliser Box και Εγκεφάλου Κινητήρα (EFI). Το αυτοκίνητο κόβει μίζα/έναυση."),
}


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


# J2534 KWP2000 timing parameters
P1_MAX, P3_MIN, P4_MIN = 0x07, 0x0A, 0x0C
W1, W2, W3, W4, W5 = 0x0E, 0x0F, 0x10, 0x11, 0x12
TIDLE, TINIL, TWUP = 0x13, 0x14, 0x15

# The 12-parameter SET_CONFIG Techstream sends before every init (techstream_e12.txt), in its
# order after DATA_RATE. 9600 is what preceded the successful FAST_INIT of EMPS 0x32 / SRS 0x58
# (TINIL 35 ms instead of 25 ms); 10400 is what preceded the 5-baud 0x33 engine init.
KLINE_TIMING = {
    9600: [(P1_MAX, 40), (P3_MIN, 110), (P4_MIN, 8), (TIDLE, 300), (TINIL, 35), (TWUP, 50),
           (W1, 110), (W2, 20), (W3, 20), (W4, 50), (W5, 330)],
    10400: [(P1_MAX, 40), (P3_MIN, 100), (P4_MIN, 10), (TIDLE, 300), (TINIL, 25), (TWUP, 50),
            (W1, 105), (W2, 20), (W3, 20), (W4, 50), (W5, 330)],
}


def kline_config_params(baud):
    """(parameter, value) pairs for SET_CONFIG: DATA_RATE plus Techstream's timing for that baud."""
    return [(DATA_RATE, baud)] + KLINE_TIMING.get(baud, [])


def _set_kline_baud(j2534, channel_id, baud):
    params = kline_config_params(baud)
    arr = (SCONFIG * len(params))(*[SCONFIG(p, v) for p, v in params])
    lst = SCONFIG_LIST(len(params), ctypes.cast(arr, ctypes.POINTER(SCONFIG)))
    ret = j2534.PassThruIoctl(channel_id, SET_CONFIG, ctypes.byref(lst), None)
    if ret != 0:
        log.warning("SET_CONFIG (baud=%d) failed ret=%s", baud, ret)
    return ret


def send_raw_command(j2534, channel_id, cmd_bytes, expected_resp_header=None, retries=3, timeout_ms=250, protocol_id=ISO9141,
                     on_rejection=None):
    try:
        j2534.PassThruIoctl(channel_id, CLEAR_RX_BUFFER, None, None)
    except Exception:
        pass

    tx = PASSTHRU_MSG()
    tx.ProtocolID = protocol_id
    tx.DataSize = len(cmd_bytes)
    for i, b in enumerate(cmd_bytes):
        tx.Data[i] = b

    num_msgs = ctypes.c_ulong(1)
    status = j2534.PassThruWriteMsgs(channel_id, ctypes.byref(tx), ctypes.byref(num_msgs), ctypes.c_ulong(300))
    if status != 0:
        log.debug("DTC TX failed (ret=%s) cmd=[%s]", status, " ".join(f"{b:02X}" for b in cmd_bytes))
        return None

    if expected_resp_header is None:
        return []

    expected_sid = expected_resp_header[0]
    expected_sub = expected_resp_header[1:] if len(expected_resp_header) > 1 else None
    req_payload = extract_kline_payload(cmd_bytes)
    req_sid = req_payload[0] if req_payload else (expected_sid - 0x40 if expected_sid >= 0x40 else None)

    for _ in range(max(retries, KLINE_MAX_READS)):
        rx = PASSTHRU_MSG()
        rx_msgs = ctypes.c_ulong(1)
        r_stat = j2534.PassThruReadMsgs(channel_id, ctypes.byref(rx), ctypes.byref(rx_msgs), ctypes.c_ulong(timeout_ms))
        if r_stat != 0 or rx_msgs.value == 0:
            break
        if rx.RxStatus & KLINE_SKIP_RX_STATUS:
            continue
        data = list(rx.Data[: rx.DataSize])
        if data[:len(cmd_bytes)] == list(cmd_bytes):
            continue
        matched = match_kline_response(data, expected_sid, expected_sub)
        if matched is not None:
            log.debug("DTC RX match sid=0x%02X raw=[%s]", expected_sid, " ".join(f"{b:02X}" for b in data[:20]))
            return matched
        if req_sid is not None:
            nrc = kline_nrc(data, req_sid)
            if nrc == 0x78:
                continue
            if nrc is not None:
                if on_rejection is not None:
                    on_rejection(nrc)
                log.debug("DTC NRC 7F %02X %02X for cmd=[%s]", req_sid, nrc, " ".join(f"{b:02X}" for b in cmd_bytes))
                return None
    return None


def decode_dtc(b1, b2):
    """Μετατροπή 2 bytes OBD-II σε στάνταρ κωδικό DTC (π.χ. P0171, C1571, B2799)."""
    if b1 == 0x00 and b2 == 0x00:
        return None
    type_map = {0: "P", 1: "C", 2: "B", 3: "U"}
    prefix = type_map.get((b1 >> 6) & 0x03, "P")
    d1 = (b1 >> 4) & 0x03
    d2 = b1 & 0x0F
    d3 = (b2 >> 4) & 0x0F
    d4 = b2 & 0x0F
    return f"{prefix}{d1}{d2:X}{d3:X}{d4:X}"


def parse_mode03_dtcs(raw_bytes):
    """Αποκωδικοποίηση ISO 9141 Mode 03/07 (σταθερά ζεύγη 2 bytes ανά DTC, χωρίς count byte)."""
    dtcs = []
    if not raw_bytes:
        return dtcs
    for i in range(0, len(raw_bytes) - 1, 2):
        code = decode_dtc(raw_bytes[i], raw_bytes[i + 1])
        if code and code not in dtcs:
            dtcs.append(code)
    return dtcs


def parse_kwp13_dtcs(raw_bytes):
    """Αποκωδικοποίηση KWP Mode 0x13 (0x53): υποστηρίζει τόσο [b1, b2, ...] (ζυγό μήκος) όσο και [count, b1, b2, ...] (περιττό μήκος)."""
    dtcs = []
    if not raw_bytes or len(raw_bytes) < 2:
        return dtcs
    if len(raw_bytes) % 2 == 1:
        count = raw_bytes[0]
        body = raw_bytes[1:]
        pair_count = min(count, len(body) // 2)
    else:
        body = raw_bytes
        pair_count = len(body) // 2
    for idx in range(pair_count):
        code = decode_dtc(body[idx * 2], body[idx * 2 + 1])
        if code and code not in dtcs:
            dtcs.append(code)
    return dtcs


def parse_kwp18_dtcs(raw_bytes):
    """Αποκωδικοποίηση KWP Mode 0x18 (0x58): [count, b1, b2, status, ...]."""
    dtcs = []
    if not raw_bytes:
        return dtcs
    count = raw_bytes[0]
    body = raw_bytes[1:]
    for idx in range(min(count, len(body) // 3)):
        code = decode_dtc(body[idx * 3], body[idx * 3 + 1])
        if code and code not in dtcs:
            dtcs.append(code)
    return dtcs


def parse_dtc_bytes(raw_bytes):
    """Συμβατό alias για ISO 9141 Mode 03/07 DTCs (ζεύγη 2 bytes)."""
    return parse_mode03_dtcs(raw_bytes)


def print_dtc_details(code, category="CONFIRMED"):
    title, desc = DTC_DATABASE.get(
        code, 
        ("Άγνωστη / Εξειδικευμένη Βλάβη Toyota", "Ανατρέξτε στο εργοστασιακό εγχειρίδιο service Toyota.")
    )
    print(f"\n  [!] {code} - {title} [{category}]")
    print(f"      Τεχνική Σημείωση: {desc}")


# ─────────────────── Σύστημα Health Check 5 Εγκεφάλων ────────────────────────
ECU_TARGETS = [
    ("ENGINE & ECT (EFI)",             [0x6A, 0xEA], "Κινητήρας & Ψεκασμός Denso"),
    ("EMPS (ELECTRIC POWER STEERING)", [0x32, 0x40, 0x29], "Ηλεκτρικό Τιμόνι"),
    ("ABS / VSC / TRC BRAKE SYSTEM",   [0x29, 0x28, 0x08], "Σύστημα Αντιμπλοκαρίσματος Τροχών"),
    ("SRS AIRBAG SYSTEM",              [0x58, 0x15], "Σύστημα Αερόσακων & Προεντατήρων"),
    ("IMMOBILISER SYSTEM",             [0x54, 0xA5], "Σύστημα Ακινητοποίησης Κλειδιού"),
]

# ECUs using ISO 14230 (KWP2000 @ 9600 baud, FAST_INIT) as observed in Techstream captures
FAST_INIT_TARGETS = [
    ("EMPS", 0x32, 9600),
    ("ABS",  0x29, 9600),
    ("SRS",  0x58, 9600),
]
FAST_INIT_ATTEMPTS = 2


def _open_fastinit_channel(j2534, dev_id, addr, baud, what):
    """
    Open an ISO 14230 channel and FAST_INIT the ECU at `addr`, as Techstream does for EMPS 0x32,
    ABS 0x29 and SRS 0x58: connect at 10400 (no checksum flag first), pass-all filters, set the
    real baud rate, clear RX, then 81 <addr> F0 81. Returns the channel, or None (channel closed).
    """
    ch = ctypes.c_ulong()
    c_ret = j2534.PassThruConnect(dev_id, ISO14230, ISO14230_NO_CHECKSUM, 10400, ctypes.byref(ch))
    if c_ret != 0:
        c_ret = j2534.PassThruConnect(dev_id, ISO14230, 0, 10400, ctypes.byref(ch))
    if c_ret != 0:
        log.debug("%s (FastInit): PassThruConnect failed ret=%s for 0x%02X", what, c_ret, addr)
        return None

    ok = False
    try:
        for pat_byte in (0xC0, 0x80, 0x40):
            m = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=1)
            p = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=1)
            m.Data[0] = 0xC0
            p.Data[0] = pat_byte
            fid = ctypes.c_ulong()
            f_ret = j2534.PassThruStartMsgFilter(ch, PASS_FILTER, ctypes.byref(m), ctypes.byref(p), None, ctypes.byref(fid))
            if f_ret != 0:
                log.warning("%s (FastInit): StartMsgFilter 0x%02X failed ret=%s", what, pat_byte, f_ret)

        baud_ret = _set_kline_baud(j2534, ch, baud)
        if baud_ret != 0:
            log.debug("%s (FastInit): continuing with default timing; SET_CONFIG failed for 0x%02X", what, addr)

        # Techstream retries a FAST_INIT that times out once, clearing RX before each attempt
        for attempt in range(1, FAST_INIT_ATTEMPTS + 1):
            try:
                j2534.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
            except Exception:
                pass
            in_msg = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=4)
            out_msg = PASSTHRU_MSG(ProtocolID=ISO14230)
            for i, b in enumerate([0x81, addr, 0xF0, 0x81]):
                in_msg.Data[i] = b
            f_ret = j2534.PassThruIoctl(ch, FAST_INIT, ctypes.byref(in_msg), ctypes.byref(out_msg))
            if f_ret == 0:
                ok = True
                return ch
            log.debug("%s (FastInit): FAST_INIT 0x%02X failed ret=%s (attempt %d/%d)",
                      what, addr, f_ret, attempt, FAST_INIT_ATTEMPTS)
        return None
    finally:
        if not ok:
            try:
                j2534.PassThruDisconnect(ch)
            except Exception:
                pass


def _stop_fastinit_comm(j2534, ch, addr):
    """Best-effort KWP StopCommunication (81 <addr> F0 82) so the ECU releases the bus immediately."""
    try:
        stop_tx = PASSTHRU_MSG(ProtocolID=ISO14230, DataSize=4)
        for i, b in enumerate((0x81, addr, 0xF0, 0x82)):
            stop_tx.Data[i] = b
        n_stop = ctypes.c_ulong(1)
        j2534.PassThruWriteMsgs(ch, ctypes.byref(stop_tx), ctypes.byref(n_stop), ctypes.c_ulong(150))
    except Exception:
        pass


def scan_fastinit_ecu(j2534, dev_id, ecu_name, addr, baud=9600, stop_fn=None):
    """Σάρωση Toyota KWP2000 ECU (EMPS 0x32, ABS/Module 0x29, SRS 0x58) με FAST_INIT @ 9600 baud."""
    if stop_fn and stop_fn():
        return None
    log.info("Health Check (FastInit): scanning %s @ 0x%02X (%d baud)", ecu_name, addr, baud)
    ch = _open_fastinit_channel(j2534, dev_id, addr, baud, "Health Check")
    if ch is None:
        return None

    try:
        found_codes = []
        responded = False

        # 1. KWP Mode 0x13 (π.χ. EMPS 0x32 -> 83 F0 32 53 55 71 = C1571)
        resp_13 = send_raw_command(
            j2534, ch, [0x81, addr, 0xF0, 0x13], [0x53],
            retries=2, timeout_ms=250, protocol_id=ISO14230,
        )
        if resp_13 is not None:
            responded = True
            for c in parse_kwp13_dtcs(resp_13):
                if c not in found_codes:
                    found_codes.append(c)

        # 2. Toyota Mode 0x21 0xE1 (DTC count/status check για SRS 0x58, 0x29, EMPS 0x32)
        if resp_13 is None:
            resp_e1 = send_raw_command(
                j2534, ch, [0x82, addr, 0xF0, 0x21, 0xE1], [0x61, 0xE1],
                retries=2, timeout_ms=250, protocol_id=ISO14230,
            )
            if resp_e1 is not None:
                responded = True
                if len(resp_e1) >= 1 and resp_e1[0] > 0:
                    resp_18 = send_raw_command(
                        j2534, ch, [0x84, addr, 0xF0, 0x18, 0x00, 0xFF, 0x00], [0x58],
                        retries=2, timeout_ms=250, protocol_id=ISO14230,
                    )
                    if resp_18 is not None:
                        for c in parse_kwp18_dtcs(resp_18):
                            if c not in found_codes:
                                found_codes.append(c)

        _stop_fastinit_comm(j2534, ch, addr)

        if not responded:
            return None
        log.info("Health Check (FastInit): %s responded @ 0x%02X -> %d DTC(s): %s", ecu_name, addr, len(found_codes), found_codes)
        return found_codes
    finally:
        try:
            j2534.PassThruDisconnect(ch)
        except Exception:
            pass


# KWP2000 ClearDiagnosticInformation variants, tried in order until one is acknowledged (54 ...).
# No Techstream capture of a clear on these ECUs exists yet, so the standard forms are used:
# without group, all groups (FF 00), then group 00 00.
FASTINIT_CLEAR_REQUESTS = (
    lambda addr: [0x81, addr, 0xF0, 0x14],
    lambda addr: [0x83, addr, 0xF0, 0x14, 0xFF, 0x00],
    lambda addr: [0x83, addr, 0xF0, 0x14, 0x00, 0x00],
)


def clear_fastinit_ecu(j2534, dev_id, ecu_name, addr, baud=9600, stop_fn=None, on_rejection=None):
    """Διαγραφή βλαβών Toyota KWP2000 ECU (EMPS 0x32, ABS 0x29, SRS 0x58) με FAST_INIT @ 9600 baud.

    Returns True when the ECU acknowledged a clear request, False otherwise.
    """
    if stop_fn and stop_fn():
        return False
    log.info("DTC Clear (FastInit): clearing %s @ 0x%02X (%d baud)", ecu_name, addr, baud)
    ch = _open_fastinit_channel(j2534, dev_id, addr, baud, "DTC Clear")
    if ch is None:
        return False
    try:
        cleared = False
        for build in FASTINIT_CLEAR_REQUESTS:
            if stop_fn and stop_fn():
                break
            req = build(addr)
            if send_raw_command(j2534, ch, req, [0x54], retries=2, timeout_ms=250, protocol_id=ISO14230,
                                on_rejection=on_rejection) is not None:
                cleared = True
                log.info("DTC Clear (FastInit): %s cleared @ 0x%02X with [%s]", ecu_name, addr,
                         " ".join(f"{b:02X}" for b in req))
                break
        if not cleared:
            log.info("DTC Clear (FastInit): %s @ 0x%02X did not acknowledge any clear request", ecu_name, addr)
        _stop_fastinit_comm(j2534, ch, addr)
        return cleared
    finally:
        try:
            j2534.PassThruDisconnect(ch)
        except Exception:
            pass


def scan_single_ecu(j2534, channel_id, ecu_name, addrs, claimed_addrs=None):
    log.info("Health Check: scanning %s (addrs=%s)", ecu_name, [f"0x{a:02X}" for a in addrs])
    found_codes = []
    responded = False

    # 0x29 is a candidate for both EMPS and ABS/VSC. Once one ECU has answered on
    # an address, no later ECU may claim it again (keeps a DTC out of two cards).
    if claimed_addrs is not None:
        addrs = [a for a in addrs if a not in claimed_addrs]

    for addr in addrs:
        # 1. Toyota KWP Mode 0x13 (Read DTC by status: 0x53 [count, hi, lo, ...])
        resp_13 = send_raw_command(j2534, channel_id, [0x68, addr, 0xF1, 0x13, 0x00], [0x53], retries=2, timeout_ms=200)
        if resp_13 is not None:
            responded = True
            for c in parse_kwp13_dtcs(resp_13):
                if c not in found_codes:
                    found_codes.append(c)

        # 2. Standard OBD-II Mode 03 (Confirmed DTCs)
        resp_03 = send_raw_command(j2534, channel_id, [0x68, addr, 0xF1, 0x03], [0x43], retries=2, timeout_ms=200)
        if resp_03 is not None:
            responded = True
            for c in parse_mode03_dtcs(resp_03):
                if c not in found_codes:
                    found_codes.append(c)

        # 3. Toyota Mode 0x18 (0x58 [count, hi, lo, status, ...])
        resp_18 = send_raw_command(j2534, channel_id, [0x68, addr, 0xF1, 0x18, 0x00, 0xFF, 0x00], [0x58], retries=1, timeout_ms=180)
        if resp_18 is not None:
            responded = True
            for c in parse_kwp18_dtcs(resp_18):
                if c not in found_codes:
                    found_codes.append(c)

        # 4. Standard OBD-II Mode 07 (Pending DTCs)
        resp_07 = send_raw_command(j2534, channel_id, [0x68, addr, 0xF1, 0x07], [0x47], retries=2, timeout_ms=200)
        if resp_07 is not None:
            responded = True
            for c in parse_mode03_dtcs(resp_07):
                if c not in found_codes:
                    found_codes.append(c)

        if responded:
            log.info("Health Check: %s responded @ 0x%02X -> %d DTC(s): %s", ecu_name, addr, len(found_codes), found_codes)
            if claimed_addrs is not None:
                claimed_addrs.add(addr)
            break

    if not responded:
        log.info("Health Check: %s did not respond", ecu_name)
        return None

    return found_codes


def run_dtc_scan(j2534, channel_id, dev_id=None):
    print("=" * 76)
    print("   TOYOTA TECHSTREAM FULL HEALTH CHECK (5 ΕΓΚΕΦΑΛΟΙ)")
    print("=" * 76)

    # 1. Κατάσταση MIL Check Engine
    mil_resp = send_raw_command(j2534, channel_id, [0x68, 0x6A, 0xF1, 0x01, 0x01], [0x41, 0x01], retries=2)
    if mil_resp and len(mil_resp) >= 4:
        mil_on = bool(mil_resp[0] & 0x80)
        dtc_count = mil_resp[0] & 0x7F
        mil_status = "ΑΝΑΜΜΕΝΟ (MIL ON)" if mil_on else "ΣΒΗΣΤΟ (MIL OFF)"
        print(f"\n-> Κατάσταση Check Engine: {mil_status} | Καταγεγραμμένοι κωδικοί EFI: {dtc_count}")
    else:
        print("\n-> Κατάσταση Check Engine: Μη διαθέσιμη")

    total_dtcs = 0
    active_ecus = 0
    ecu_results = []
    short_map = {}

    # Σάρωση και των 5 Εγκεφάλων
    claimed_addrs = set()
    for ecu_name, addrs, desc in ECU_TARGETS:
        res = scan_single_ecu(j2534, channel_id, f"{ecu_name} ({desc})", addrs, claimed_addrs=claimed_addrs)
        ecu_results.append((ecu_name, res))
        short_k = ecu_name.split()[0]
        short_map[short_k] = len(ecu_results) - 1
        if res is not None:
            active_ecus += 1
            total_dtcs += len(res)

    if dev_id is not None:
        pending_fast = [
            (sk, addr, baud)
            for sk, addr, baud in FAST_INIT_TARGETS
            if sk in short_map and ecu_results[short_map[sk]][1] is None
        ]
        if pending_fast:
            try:
                send_raw_command(j2534, channel_id, [0x68, 0x6A, 0xF1, 0x82], [0xC2], retries=1, timeout_ms=150)
            except Exception:
                pass
            try:
                j2534.PassThruDisconnect(channel_id)
            except Exception:
                pass
            for sk, addr, baud in pending_fast:
                res = scan_fastinit_ecu(j2534, dev_id, sk, addr, baud=baud)
                idx = short_map[sk]
                ecu_results[idx] = (ecu_results[idx][0], res)
                if res is not None:
                    active_ecus += 1
                    total_dtcs += len(res)

    print("\n" + "=" * 76)
    print(f" ΣΥΝΟΛΙΚΟ ΑΠΟΤΕΛΕΣΜΑ HEALTH CHECK: {active_ecus}/{len(ECU_TARGETS)} Εγκέφαλοι ενεργοί | {total_dtcs} Συνολικές Βλάβες")
    print("=" * 76)

    try:
        here = os.path.dirname(os.path.abspath(__file__))
        parent = os.path.dirname(here)
        repo_data = os.path.join(os.path.dirname(parent), "data")
        if os.path.exists(r"C:\ToyotaDiagnosticStudio"):
            base = r"C:\ToyotaDiagnosticStudio"
        elif os.path.isdir(repo_data):
            base = repo_data
        elif os.path.exists(r"C:\OBD"):
            base = r"C:\OBD"
        else:
            base = "."
        tdir = os.path.join(base, "tests")
        os.makedirs(tdir, exist_ok=True)
        fname = os.path.join(tdir, f"health_check_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        with open(fname, "w", encoding="utf-8") as f:
            f.write(f"TOYOTA HEALTH CHECK REPORT - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"Active ECUs: {active_ecus}/{len(ECU_TARGETS)} | Total DTCs: {total_dtcs}\n\n")
            for ecu_name, codes in ecu_results:
                if codes is None:
                    f.write(f"[{ecu_name}] Not Responsive\n")
                elif not codes:
                    f.write(f"[{ecu_name}] OK (0 DTCs)\n")
                else:
                    f.write(f"[{ecu_name}] {len(codes)} DTC(s):\n")
                    for c in codes:
                        title, desc = DTC_DATABASE.get(c, ("Unknown Toyota DTC", ""))
                        f.write(f"  - {c}: {title}\n")
        print(f"[+] Το αποτέλεσμα αποθηκεύτηκε στο: {fname}")
    except Exception:
        pass


def run_dtc_clear(j2534, channel_id, dev_id=None):
    print("\n" + "=" * 76)
    print("   ΔΙΑΓΡΑΦΗ ΚΩΔΙΚΩΝ ΒΛΑΒΗΣ ΣΕ ΟΛΟΥΣ ΤΟΥΣ ΕΓΚΕΦΑΛΟΥΣ (CLEAR ALL ECUS)")
    print("=" * 76)

    cleared_keys = set()
    claimed_addrs = set()
    for ecu_name, addrs, desc in ECU_TARGETS:
        print(f"[+] Καθαρισμός {ecu_name}...")
        cleared = False
        for addr in addrs:
            if addr in claimed_addrs:
                continue
            # Mode 04 Standard
            r04 = send_raw_command(j2534, channel_id, [0x68, addr, 0xF1, 0x04], [0x44], retries=2, timeout_ms=200)
            # Mode 14 KWP Clear
            r14 = send_raw_command(j2534, channel_id, [0x68, addr, 0xF1, 0x14, 0x00, 0x00], [0x54], retries=1, timeout_ms=200)
            if r04 is not None or r14 is not None:
                cleared = True
                cleared_keys.add(ecu_name.split()[0])
                claimed_addrs.add(addr)
                print(f"    [OK] Η μνήμη βλαβών καθαρίστηκε επιτυχώς (Addr: 0x{addr:02X}).")
                break
        if not cleared:
            print(f"    [-] Δεν απαιτήθηκε ενέργεια ή δεν αποκρίθηκε η μονάδα.")

    # KWP2000 9600-baud ECUs (EMPS 0x32, ABS 0x29, SRS 0x58) are not on the 0x33 session:
    # close it, clear each over its own FAST_INIT channel
    pending_fast = [(sk, addr, baud) for sk, addr, baud in FAST_INIT_TARGETS if sk not in cleared_keys]
    if dev_id is not None and pending_fast:
        try:
            send_raw_command(j2534, channel_id, [0x68, 0x6A, 0xF1, 0x82], [0xC2], retries=1, timeout_ms=150)
        except Exception:
            pass
        try:
            j2534.PassThruDisconnect(channel_id)
        except Exception:
            pass
        for sk, addr, baud in pending_fast:
            print(f"[+] Καθαρισμός {sk} (FastInit 0x{addr:02X} @ {baud})...")
            if clear_fastinit_ecu(j2534, dev_id, sk, addr, baud=baud):
                cleared_keys.add(sk)
                print(f"    [OK] Η μνήμη βλαβών {sk} καθαρίστηκε επιτυχώς (Addr: 0x{addr:02X}).")
            else:
                print(f"    [-] Δεν απαιτήθηκε ενέργεια ή δεν αποκρίθηκε η μονάδα {sk}.")

    print(f"\nΕπιβεβαίωση εντολής διαγραφής: {len(cleared_keys)}/{len(ECU_TARGETS)} ECU. "
          "Εκτελέστε νέο Health Check για έλεγχο των κωδικών.")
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
        if j2534.PassThruConnect(dev_id, ISO9141, 0, 10400, ctypes.byref(ch_id)) != 0:
            raise RuntimeError("Αποτυχία PassThruConnect στο πρωτόκολλο ISO 9141-2.")

        mask = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
        pat = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
        fid = ctypes.c_ulong()
        j2534.PassThruStartMsgFilter(ch_id, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pat), None, ctypes.byref(fid))

        # 5-Baud init to 0x33
        in_b = (ctypes.c_ubyte * 1)(0x33)
        out_b = (ctypes.c_ubyte * 2)()
        in_a = SBYTE_ARRAY(1, in_b)
        out_a = SBYTE_ARRAY(2, out_b)
        if j2534.PassThruIoctl(ch_id, FIVE_BAUD_INIT, ctypes.byref(in_a), ctypes.byref(out_a)) != 0:
            raise RuntimeError("5-Baud Init failed. Ο διακόπτης είναι στο ON;")

        j2534.PassThruIoctl(ch_id, CLEAR_RX_BUFFER, None, None)

        if "--clear" in sys.argv:
            run_dtc_clear(j2534, ch_id, dev_id=dev_id)
        else:
            run_dtc_scan(j2534, ch_id, dev_id=dev_id)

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
