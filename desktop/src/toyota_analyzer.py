"""
Toyota VVT-i Telemetry & Diagnostic Analyzer
Includes:
  - Diagnostic Goal A: Electrical Stability, EMPS Voltage Sags, Alternator Spikes (>15.0V) & Ground Drop
  - Diagnostic Goal B: Fuel Trims (STFT/LTFT), MAF Airflow, Horsepower (PS), Torque (Nm) & Injector Duty Cycle (IDC%)
  - Power & IDC Curve vs RPM
  - Teltonika FMB920 / Skytrack Telemetry Correlation:
      * Automatic parsing of packed 'params' column (ext_volt, batv, io239, gpslev)
      * Automatic fallback to FMB920 voltage when OBD Mode 01 PID 0x42 is N/A
      * True Doppler GPS Speed vs Gearbox OBD Speed Calibration
      * Interactive Leaflet.js Route Map with Event Pinning (CartoDB Dark Matter tiles, 403-free)
"""

import os
import re
import sys
import csv
import contextlib
import html
import math
import glob
import json
import webbrowser
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox, filedialog


def _resolve_analyzer_data_dir(source_file=None):
    """Resolve runtime data root (C:\\ToyotaDiagnosticStudio, repo data/, C:\\OBD, or source parent)."""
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
    if source_file:
        src_dir = os.path.dirname(os.path.abspath(source_file))
        if os.path.basename(src_dir).lower() in ("logs", "gps"):
            return os.path.dirname(src_dir)
        return src_dir
    return "."


def find_latest_log():
    data_dir = _resolve_analyzer_data_dir()
    patterns = [
        os.path.join(data_dir, "logs", "*.csv"),
        r"C:\ToyotaDiagnosticStudio\logs\*.csv",
        r"C:\OBD\logs\*.csv",
        r"logs\*.csv",
        r"C:\OBD\*.csv",
        r"*.csv",
    ]
    files = []
    for pat in patterns:
        for f in glob.glob(pat):
            fname = os.path.basename(f).lower()
            if not fname.endswith("_report.html") and "gps" not in fname and "fmb920" not in fname and "teltonika" not in fname and not is_gps_csv(f):
                files.append(f)
    files = list(set(files))
    if not files:
        return None
    files.sort(key=os.path.getmtime, reverse=True)
    return files[0]


def is_gps_csv(file_path):
    """
    Ελέγχει αν το αρχείο είναι πραγματικά αρχείο καταγραφής GPS (FMB920 / Skytrack / NMEA)
    και όχι OBD log, ελέγχοντας τις στήλες της κεφαλίδας (lat/lng/params).
    """
    try:
        if not os.path.isfile(file_path) or os.path.getsize(file_path) < 30:
            return False
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            header_line = f.readline().lower()
            if not header_line:
                return False
            # Αποκλεισμός αρχείων OBD βάσει χαρακτηριστικών OBD PIDs
            obd_keywords = ("rpm", "stft", "ltft", "coolant", "ecu_volt", "maf_gs", "load_pct", "fuel_sys", "ign_adv", "speed_kmh")
            if any(k in header_line for k in obd_keywords):
                return False
            # Έλεγχος υποχρεωτικών στηλών GPS
            gps_keywords = ("lat", "lng", "lon", "params", "altitude", "fmb920", "fixtime")
            return any(k in header_line for k in gps_keywords)
    except Exception:
        return False


def find_matching_gps_log(obd_path=None):
    candidates = []
    # Dedicated GPS directories where any CSV is a candidate GPS log
    gps_dirs = [
        r"C:\OBD\gps", "gps", r"C:\OBD\gps_exports",
        r"C:\ToyotaDiagnosticStudio\gps"
    ]
    # Other search directories where specific naming patterns must match
    search_dirs = [
        r"C:\OBD", r"C:\ToyotaDiagnosticStudio",
        os.path.dirname(obd_path) if obd_path else ".",
        os.path.join(os.path.expanduser("~"), "Desktop")
    ]
    
    # 1. First check dedicated GPS directories (must pass is_gps_csv)
    for d in set(gps_dirs):
        if d and os.path.isdir(d):
            for f in glob.glob(os.path.join(d, "*.csv")):
                fname = os.path.basename(f).lower()
                if f != obd_path and not fname.endswith("_report.html") and is_gps_csv(f):
                    candidates.append(f)
                        
    # 2. Check general directories with specific GPS naming patterns only (must pass is_gps_csv)
    gps_patterns = ("*gps*.csv", "*fmb920*.csv", "*teltonika*.csv", "*tracker*.csv")
    for d in set(search_dirs):
        if d and os.path.isdir(d):
            for pat in gps_patterns:
                for f in glob.glob(os.path.join(d, pat)):
                    fname = os.path.basename(f).lower()
                    if f != obd_path and not fname.endswith("_report.html") and is_gps_csv(f):
                        candidates.append(f)

    candidates = list(set(candidates))
    if not candidates:
        return None

    # If obd_path is provided, prioritize GPS file matching the OBD log date
    if obd_path and os.path.exists(obd_path):
        obd_name = os.path.basename(obd_path)
        m = re.search(r"(\d{4}[-_]\d{2}[-_]\d{2})", obd_name)
        if m:
            date_clean = m.group(1).replace("-", "").replace("_", "")
            date_matches = [c for c in candidates if date_clean in os.path.basename(c).replace("-", "").replace("_", "")]
            if date_matches:
                date_matches.sort(key=os.path.getmtime, reverse=True)
                return date_matches[0]

    candidates.sort(key=os.path.getmtime, reverse=True)
    return candidates[0]


# Alternator over-voltage threshold. Charging on a cold engine normally reaches about 14.7 V,
# so only readings above 15.0 V count as a spike.
OVERVOLT_V = 15.0
# Below this coolant temperature the engine is still warming up; lean samples there are
# reported separately instead of raising the 'danger' status.
WARMUP_COOLANT_C = 70.0


def parse_float(val, default=0.0):
    try:
        val_str = str(val).strip()
        if not val_str or val_str.lower() in ("nan", "none", "null"):
            return default
        # Greek Excel exports use a decimal comma (e.g. 14,1) instead of 14.1
        if "," in val_str and "." not in val_str:
            val_str = val_str.replace(",", ".")
        out = float(val_str)
        return out if math.isfinite(out) else default
    except (ValueError, TypeError):
        return default


# Columns that identify a Toyota/OBD-II CSV log (case-insensitive, after BOM/space cleanup).
OBD_CSV_KEYS = frozenset({
    "timestamp", "ecu_volt", "v_ecu", "battery_voltage", "rpm", "maf_gs",
    "stft_pct", "ltft_pct", "coolant_c", "speed_kmh", "load_pct", "tps_pct",
    "ign_adv", "fuel_sys",
})
OBD_SIGNAL_KEYS = (
    "ecu_volt", "rpm", "speed_kmh", "load_pct", "tps_pct", "coolant_c",
    "stft_pct", "ltft_pct", "maf_gs", "ign_adv",
)


@contextlib.contextmanager
def _open_csv_reader(filepath):
    """Open a CSV with BOM/UTF-16 detection and delimiter sniffing (`,` `;` tab or `|`)."""
    with open(filepath, "rb") as raw:
        head = raw.read(4096)
    encoding = "utf-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    f = open(filepath, "r", encoding=encoding, errors="replace", newline="")
    try:
        sample = f.read(8192)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        yield f, dialect
    finally:
        f.close()


def parse_timestamp(val):
    val = str(val).strip()
    if not val:
        return None
    try:
        f = float(val)
        if f > 1e11:
            return datetime.fromtimestamp(f / 1000.0)
        elif f > 1e8:
            return datetime.fromtimestamp(f)
    except ValueError:
        pass

    clean = val.replace("Z", "").replace("T", " ")
    try:
        return datetime.fromisoformat(clean)
    except Exception:
        pass

    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S.%f",
        "%d.%m.%Y %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            pass
    return None


# ────────────────────────────────── OBD Loader ──────────────────────────────

def load_obd_csv(filepath):
    records = []
    last_known_ltft = None

    with _open_csv_reader(filepath) as (f, dialect):
        reader = csv.DictReader(f, dialect=dialect)
        header = {str(h).strip().lower() for h in (reader.fieldnames or []) if h}
        rows = list(reader)

    # A semicolon-only or UTF-16 file parsed with the wrong dialect has no OBD columns at all.
    if not (header & OBD_CSV_KEYS):
        return []

    for idx, row in enumerate(rows):
        clean_row = {k.strip().lower(): v for k, v in row.items() if k}

        volt = (
            parse_float(clean_row.get("ecu_volt"))
            or parse_float(clean_row.get("v_ecu"))
            or parse_float(clean_row.get("battery_voltage"))
        )

        ts_str = str(row.get("timestamp") or clean_row.get("timestamp") or "")
        ts_dt = parse_timestamp(ts_str)

        rpm_val = parse_float(clean_row.get("rpm"))
        maf_val = parse_float(clean_row.get("maf_gs"))
        # Filter out 0xFFFF (655.35 g/s) when engine is stopped
        if maf_val >= 650.0 or (rpm_val == 0 and maf_val > 100.0):
            maf_val = 0.0

        ltft_raw = str(clean_row.get("ltft_pct", "")).strip()
        if ltft_raw != "":
            ltft_val = parse_float(ltft_raw)
            last_known_ltft = ltft_val
        else:
            ltft_val = last_known_ltft if last_known_ltft is not None else 0.0

        stft_val = parse_float(clean_row.get("stft_pct"))

        rec = {
            "idx": idx,
            "timestamp": ts_str,
            "dt": ts_dt,
            "epoch": ts_dt.timestamp() if ts_dt else idx * 0.1,
            "ecu_volt": volt,
            "rpm": rpm_val,
            "speed_kmh": parse_float(clean_row.get("speed_kmh")),
            "load_pct": parse_float(clean_row.get("load_pct")),
            "tps_pct": parse_float(clean_row.get("tps_pct")),
            "coolant_c": parse_float(clean_row.get("coolant_c")),
            "stft_pct": stft_val,
            "ltft_pct": ltft_val,
            "maf_gs": maf_val,
            "ign_adv": parse_float(clean_row.get("ign_adv")),
            "fuel_sys": int(parse_float(clean_row.get("fuel_sys", 0))),
            "emps_motor_a": parse_float(clean_row.get("emps_motor_a")),
            "emps_torque_nm": parse_float(clean_row.get("emps_torque_nm")),
            "emps_battery_v": parse_float(clean_row.get("emps_battery_v")),
            "vvt_actual": parse_float(clean_row.get("vvt_actual_advance")),
            "knock_retard": parse_float(clean_row.get("total_knock_retard")),
            "inj_pw": parse_float(clean_row.get("injector_pw_average")),
        }
        rec["total_trim"] = round(rec["stft_pct"] + rec["ltft_pct"], 2)
        records.append(rec)

    # Reject a "log" where every signal column stayed zero (wrong delimiter/encoding):
    # otherwise the analyzer would print a green, all-clear report from unparsed data.
    if records and not any(r.get(key) for key in OBD_SIGNAL_KEYS for r in records):
        return []

    # Detect clone J2534 READ_VBATT stub (constant 12.0V across active driving RPM)
    pos_volts = [r["ecu_volt"] for r in records if r["ecu_volt"] > 0]
    if len(pos_volts) >= 5 and set(pos_volts) == {12.0} and any(r["rpm"] > 1000 for r in records):
        for r in records:
            r["ecu_volt"] = 0.0
            r["_stubbed_vbatt_12v"] = True

    return records


# ───────────────────────────── Teltonika FMB920 Loader ──────────────────────

def load_fmb920_csv(filepath):
    """
    Universal Teltonika FMB920 parser + Skytrack packed 'params' support.
    """
    records = []
    with _open_csv_reader(filepath) as (f, dialect):
        reader = csv.DictReader(f, dialect=dialect)
        for idx, row in enumerate(reader):
            clean = {k.strip().lower().replace(" ", "_"): v for k, v in row.items() if k}

            # Unpack Skytrack 'params' string (e.g. "gpslev=16, move=1, io239=1, ext_volt=14.12")
            params_str = str(clean.get("params", ""))
            if params_str:
                for m in re.finditer(r"([a-zA-Z0-9_]+)=([\d\.\-]+)", params_str):
                    k_p, v_p = m.group(1).lower(), m.group(2)
                    if k_p not in clean or not clean[k_p]:
                        clean[k_p] = v_p

            ts_raw = None
            for key in ("dt", "timestamp", "datetime", "date_time", "time", "fixtime", "date"):
                if key in clean and clean[key]:
                    ts_raw = clean[key]
                    break
            dt = parse_timestamp(ts_raw)
            if not dt:
                continue

            volt_raw = 0.0
            for key in (
                "ext_volt", "ext_voltage", "io_66", "io66", "avl_66",
                "external_voltage", "power", "v_in", "vin", "voltage", "main_power"
            ):
                if key in clean and clean[key]:
                    volt_raw = parse_float(clean[key])
                    break
            ext_volt = round(volt_raw / 1000.0, 3) if volt_raw > 60.0 else round(volt_raw, 3)

            batt_raw = 0.0
            for key in ("batv", "io_67", "io67", "avl_67", "battery_voltage", "battery", "batt_volt"):
                if key in clean and clean[key]:
                    batt_raw = parse_float(clean[key])
                    break
            batt_volt = round(batt_raw / 1000.0, 2) if batt_raw > 100.0 else round(batt_raw, 2)

            speed_val = 0.0
            for key in ("speed", "gps_speed", "spd", "speed_kmh"):
                if key in clean and clean[key]:
                    speed_val = parse_float(clean[key])
                    break

            lat = 0.0
            for key in ("lat", "latitude", "y"):
                if key in clean and clean[key]:
                    lat = parse_float(clean[key])
                    break

            lon = 0.0
            for key in ("lng", "lon", "longitude", "x"):
                if key in clean and clean[key]:
                    lon = parse_float(clean[key])
                    break

            sats = 0
            for key in ("gpslev", "satellites", "sats", "sat", "sat_count"):
                if key in clean and clean[key]:
                    sats = int(parse_float(clean[key]))
                    break

            records.append({
                "idx": idx,
                "dt": dt,
                "epoch": dt.timestamp(),
                "ext_volt": ext_volt,
                "batt_volt": batt_volt,
                "gps_speed": speed_val,
                "lat": lat,
                "lon": lon,
                "sats": sats
            })

    records.sort(key=lambda r: r["epoch"])
    return records


def correlate_obd_and_gps(obd_records, gps_records):
    """
    Συγχρονίζει τα OBD logs με τα δεδομένα του Teltonika FMB920.
    Εάν το OBD log δεν περιέχει ecu_volt (π.χ. Mode 01 0x42 N/A), χρησιμοποιεί αυτόματα την τάση του FMB920.
    """
    if not obd_records or not gps_records:
        return obd_records, {}

    valid_obd_dt = [r["epoch"] for r in obd_records if r.get("dt")]
    valid_gps_dt = [r["epoch"] for r in gps_records if r.get("dt")]
    if not valid_obd_dt or not valid_gps_dt:
        return obd_records, {}

    # Υπολογισμός διαφοράς ζώνης ώρας μόνο για εγγραφές της ίδιας ημέρας
    obd_min_t, obd_max_t = min(valid_obd_dt), max(valid_obd_dt)
    nearby_gps = [t for t in valid_gps_dt if (obd_min_t - 43200) <= t <= (obd_max_t + 43200)]
    tz_applied_sec = 0.0
    round_hours = 0

    if nearby_gps:
        mean_obd = sum(valid_obd_dt) / len(valid_obd_dt)
        mean_gps = sum(nearby_gps) / len(nearby_gps)
        diff_hours = (mean_obd - mean_gps) / 3600.0
        cand_hours = round(diff_hours)
        if abs(diff_hours - cand_hours) < 0.25 and cand_hours in (-3, -2, 2, 3):
            round_hours = cand_hours
            tz_applied_sec = round_hours * 3600.0
            print(f"[GPS SYNC] Αυτόματη διόρθωση ζώνης ώρας Teltonika FMB920: {round_hours:+.1f} ώρες")
    else:
        # Τα αρχεία προέρχονται από εντελώς διαφορετικές ημέρες/ώρες
        for r in obd_records:
            r["gps_volt"] = None
            r["gps_speed"] = None
            r["gps_lat"] = None
            r["gps_lon"] = None
            r["gps_sats"] = None
            r["gps_synced"] = False

        gps_summary = {
            "matched_count": 0,
            "total_obd": len(obd_records),
            "total_gps": len(gps_records),
            "tz_offset_hours": 0,
            "avg_v_harness_drop": 0.0,
            "max_v_harness_drop": 0.0,
            "avg_speed_diff": 0.0,
            "used_gps_volt_fallback": False,
            "has_coordinates": any(g.get("lat") and g["lat"] != 0 for g in gps_records),
            "unmatched_gps_records": gps_records
        }
        return obd_records, gps_summary

    import bisect
    gps_timeline = []
    for g in gps_records:
        g_copy = dict(g)
        g_copy["sync_epoch"] = g["epoch"] + tz_applied_sec
        gps_timeline.append(g_copy)

    gps_timeline.sort(key=lambda g: g["sync_epoch"])
    gps_sync_epochs = [g["sync_epoch"] for g in gps_timeline]

    matched_count = 0
    delta_volts = []
    speed_diffs = []
    used_gps_volt_fallback = False

    for r in obd_records:
        t = r["epoch"]
        idx = bisect.bisect_left(gps_sync_epochs, t)
        cand_indices = []
        if idx < len(gps_timeline):
            cand_indices.append(idx)
        if idx > 0:
            cand_indices.append(idx - 1)

        best_idx = min(cand_indices, key=lambda i: abs(gps_sync_epochs[i] - t))
        best_g = gps_timeline[best_idx]
        time_diff = abs(best_g["sync_epoch"] - t)

        if time_diff <= 15.0:
            matched_count += 1
            r["gps_volt"] = best_g["ext_volt"]
            r["gps_speed"] = best_g["gps_speed"]
            r["gps_lat"] = best_g["lat"]
            r["gps_lon"] = best_g["lon"]
            r["gps_sats"] = best_g["sats"]
            r["gps_synced"] = True

            if r["ecu_volt"] > 0 and best_g["ext_volt"] > 0:
                v_drop = round(best_g["ext_volt"] - r["ecu_volt"], 3)
                r["v_harness_drop"] = v_drop
                delta_volts.append(v_drop)
            elif r["ecu_volt"] == 0 and best_g["ext_volt"] > 0:
                # Fallback στην τάση του FMB920 όταν το OBD CSV είχε NaN/0 στο ecu_volt
                r["ecu_volt"] = best_g["ext_volt"]
                r["v_harness_drop"] = 0.0
                used_gps_volt_fallback = True

            if r["speed_kmh"] >= 15 and best_g["gps_speed"] >= 15:
                s_diff = round(r["speed_kmh"] - best_g["gps_speed"], 1)
                r["speed_diff"] = s_diff
                speed_diffs.append(s_diff)
        else:
            r["gps_volt"] = None
            r["gps_speed"] = None
            r["gps_lat"] = None
            r["gps_lon"] = None
            r["gps_sats"] = None
            r["gps_synced"] = False

    avg_v_drop = round(sum(delta_volts) / len(delta_volts), 3) if delta_volts else 0.0
    max_v_drop = round(max(delta_volts), 3) if delta_volts else 0.0
    avg_speed_diff = round(sum(speed_diffs) / len(speed_diffs), 1) if speed_diffs else 0.0

    gps_summary = {
        "matched_count": matched_count,
        "total_obd": len(obd_records),
        "total_gps": len(gps_records),
        "tz_offset_hours": round_hours,
        "avg_v_harness_drop": avg_v_drop,
        "max_v_harness_drop": max_v_drop,
        "avg_speed_diff": avg_speed_diff,
        "used_gps_volt_fallback": used_gps_volt_fallback,
        "has_coordinates": any(r.get("gps_lat") and r["gps_lat"] != 0 for r in obd_records) or any(g.get("lat") and g["lat"] != 0 for g in gps_records),
        "unmatched_gps_records": gps_records
    }

    return obd_records, gps_summary


def haversine_km(lat1, lon1, lat2, lon2):
    """Υπολογισμός απόστασης σε χιλιόμετρα μεταξύ δύο σημείων GPS (Great-circle distance)."""
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def analyze_gps_only(gps_records):
    """Υπολογίζει συγκεντρωτικά στατιστικά από ιστορικό τηλεμετρίας Teltonika FMB920 (gprs.gr)."""
    if not gps_records:
        return {
            "total_dist_km": 0.0, "max_speed": 0.0, "avg_speed": 0.0,
            "moving_pct": 0.0, "v_min": 0.0, "v_max": 0.0, "v_avg": 0.0,
            "avg_sats": 0, "total_samples": 0, "duration_str": "0 λεπτά",
            "t_start": "", "t_end": ""
        }

    total_dist = 0.0
    valid_coords = [g for g in gps_records if g.get("lat") and g.get("lon") and g["lat"] != 0]
    for i in range(len(valid_coords) - 1):
        d = haversine_km(valid_coords[i]["lat"], valid_coords[i]["lon"],
                         valid_coords[i+1]["lat"], valid_coords[i+1]["lon"])
        if d < 50.0:  # Αγνοούμε αναπηδήσεις αισθητήρα > 50km
            total_dist += d

    speeds = [g.get("gps_speed", 0.0) for g in gps_records]
    moving_speeds = [s for s in speeds if s > 2.0]
    max_speed = max(speeds) if speeds else 0.0
    avg_speed = (sum(moving_speeds) / len(moving_speeds)) if moving_speeds else 0.0
    moving_pct = (len(moving_speeds) / len(speeds) * 100.0) if speeds else 0.0

    volts = [g.get("ext_volt", 0.0) for g in gps_records if g.get("ext_volt", 0.0) > 0.0]
    v_min = min(volts) if volts else 0.0
    v_max = max(volts) if volts else 0.0
    v_avg = (sum(volts) / len(volts)) if volts else 0.0

    sats = [g.get("sats", 0) for g in gps_records if g.get("sats", 0) > 0]
    avg_sats = (sum(sats) / len(sats)) if sats else 0

    t_start = gps_records[0]["dt"].strftime("%Y-%m-%d %H:%M:%S") if gps_records[0].get("dt") else ""
    t_end = gps_records[-1]["dt"].strftime("%Y-%m-%d %H:%M:%S") if gps_records[-1].get("dt") else ""

    dur_mins = 0
    if gps_records[0].get("dt") and gps_records[-1].get("dt"):
        diff = abs(gps_records[-1]["dt"] - gps_records[0]["dt"])
        dur_mins = int(diff.total_seconds() // 60)
    dur_str = f"{dur_mins // 60}ώ {dur_mins % 60}λ" if dur_mins >= 60 else f"{dur_mins} λεπτά"

    return {
        "total_dist_km": round(total_dist, 2),
        "max_speed": round(max_speed, 1),
        "avg_speed": round(avg_speed, 1),
        "moving_pct": round(moving_pct, 1),
        "v_min": round(v_min, 2),
        "v_max": round(v_max, 2),
        "v_avg": round(v_avg, 2),
        "avg_sats": round(avg_sats),
        "total_samples": len(gps_records),
        "duration_str": dur_str,
        "t_start": t_start,
        "t_end": t_end,
    }


# ────────────────────────── Diagnostic Goal A & B ───────────────────────────

def analyze_electrical(records, gps_summary=None):
    """Ανάλυση ηλεκτρικής ευστάθειας, βυθίσεων EMPS & υπερτάσεων δυναμό (>15.0V)."""
    voltages = [r["ecu_volt"] for r in records if r["ecu_volt"] > 0]
    if not voltages:
        return {
            "v_min": 0.0, "v_max": 0.0, "v_avg": 0.0,
            "total_samples": 0, "sag_count": 0, "spike_count": 0,
            "sag_events": [], "spike_events": [],
            "stubbed_12v": any(r.get("_stubbed_vbatt_12v") for r in records)
        }

    v_min = min(voltages)
    v_max = max(voltages)
    v_avg = sum(voltages) / len(voltages)

    # 1. Ανίχνευση βυθίσεων (< 13.3V με κινητήρα σε λειτουργία, ή < 11.5V με σβηστό κινητήρα)
    sags = []
    in_sag = False
    current_sag = []

    for r in records:
        v = r["ecu_volt"]
        is_sag_sample = (0 < v < 13.3 and r.get("rpm", 0) > 300) or (0 < v < 11.5)
        if is_sag_sample:
            if not in_sag:
                in_sag = True
                current_sag = [r]
            else:
                current_sag.append(r)
        else:
            if in_sag:
                in_sag = False
                sags.append(current_sag)
                current_sag = []
    if in_sag and current_sag:
        sags.append(current_sag)

    sag_events = []
    for s in sags:
        min_v = min(r["ecu_volt"] for r in s)
        mean_rpm = sum(r["rpm"] for r in s) / len(s) if s else 0
        t_start = s[0]["timestamp"]
        t_end = s[-1]["timestamp"]
        gps_s_volts = [r["gps_volt"] for r in s if r.get("gps_volt")]
        min_gps_v = min(gps_s_volts) if gps_s_volts else None
        drops = [r["v_harness_drop"] for r in s if r.get("v_harness_drop") is not None]
        max_drop = max(drops) if drops else None

        if mean_rpm <= 300:
            diag = "Χαμηλή τάση μπαταρίας (<11.5V) με σβηστό κινητήρα"
        elif min_v < 12.0:
            diag = "Βαθιά βύθιση τάσης (<12.0V) υπό φορτίο"
        else:
            diag = "Ήπια πτώση τάσης (<13.3V) υπό ηλεκτρικό φορτίο"

        sag_events.append({
            "start": t_start,
            "end": t_end,
            "samples": len(s),
            "v_min": round(min_v, 2),
            "gps_v_min": round(min_gps_v, 2) if min_gps_v else None,
            "max_drop": max_drop,
            "avg_rpm": round(mean_rpm, 0),
            "at_idle": mean_rpm < 1000,
            "diagnosis": diag,
            "lat": s[0].get("gps_lat"),
            "lon": s[0].get("gps_lon")
        })

    # 2. Ανίχνευση υπερτάσεων / Voltage Spikes (> OVERVOLT_V)
    spikes = []
    in_spike = False
    current_spike = []
    for r in records:
        v = max(r["ecu_volt"], r.get("gps_volt") or 0.0)
        if v > OVERVOLT_V:
            if not in_spike:
                in_spike = True
                current_spike = [r]
            else:
                current_spike.append(r)
        else:
            if in_spike:
                in_spike = False
                spikes.append(current_spike)
                current_spike = []
    if in_spike and current_spike:
        spikes.append(current_spike)

    spike_events = []
    for sp in spikes:
        max_v = max(max(r["ecu_volt"], r.get("gps_volt") or 0.0) for r in sp)
        mean_rpm = sum(r["rpm"] for r in sp) / len(sp) if sp else 0
        spike_events.append({
            "start": sp[0]["timestamp"],
            "v_max": round(max_v, 2),
            "avg_rpm": round(mean_rpm, 0),
            "diagnosis": f"Υπέρταση δυναμό/ρυθμιστή (Load Dump Overshoot > {OVERVOLT_V:.1f}V)"
        })

    return {
        "v_min": round(v_min, 2),
        "v_max": round(v_max, 2),
        "v_avg": round(v_avg, 2),
        "total_samples": len(voltages),
        "sag_count": len(sag_events),
        "spike_count": len(spike_events),
        "sag_events": sag_events,
        "spike_events": spike_events
    }


def analyze_fuel_and_timing(records, engine_cc=1794, injector_cc=190.0):
    """Ανάλυση Fuel Trims, MAF, Ιπποδύναμης (PS), Ροπής (Nm) και IDC% μπεκ βάσει κυβισμού & παροχής μπεκ."""
    valid = [r for r in records if r["rpm"] > 400]
    if not valid:
        return None
    try:
        disp_l = float(engine_cc) / 1000.0 if (engine_cc and float(engine_cc) > 0) else 1.794
    except (TypeError, ValueError):
        disp_l = 1.794
    try:
        inj_cc = float(injector_cc) if (injector_cc and float(injector_cc) > 0) else 190.0
    except (TypeError, ValueError):
        inj_cc = 190.0

    idle_recs = [r for r in valid if r["rpm"] < 950 and (r["tps_pct"] == 0 or r["tps_pct"] < 15)]
    cruise_recs = [r for r in valid if 1400 <= r["rpm"] <= 3400 and (r["tps_pct"] == 0 or r["tps_pct"] < 40)]
    wot_recs = [r for r in valid if r["tps_pct"] > 60 or r["load_pct"] > 42 or r["maf_gs"] > 35.0]

    def trim_stats(subset):
        if not subset:
            return None
        stfts = [r["stft_pct"] for r in subset]
        ltfts = [r["ltft_pct"] for r in subset]
        totals = [r["total_trim"] for r in subset]
        return {
            "avg_stft": round(sum(stfts) / len(stfts), 2),
            "avg_ltft": round(sum(ltfts) / len(ltfts), 2),
            "avg_total": round(sum(totals) / len(totals), 2),
            "max_total": round(max(totals), 2),
            "min_total": round(min(totals), 2),
            "count": len(subset)
        }

    # WOT / High-Airflow Pulls Detection
    wot_pulls = []
    in_pull = False
    current_pull = []

    for r in valid:
        is_wot = (r["tps_pct"] > 60 or r["load_pct"] > 42 or r["maf_gs"] >= 35.0) and r["rpm"] > 1800
        if is_wot:
            if not in_pull:
                in_pull = True
                current_pull = [r]
            else:
                current_pull.append(r)
        else:
            if in_pull:
                in_pull = False
                if len(current_pull) >= 2 and max(x["maf_gs"] for x in current_pull) >= 35.0:
                    wot_pulls.append(current_pull)
                current_pull = []
    if in_pull and len(current_pull) >= 2 and max(x["maf_gs"] for x in current_pull) >= 35.0:
        wot_pulls.append(current_pull)

    pull_analyses = []
    for p in wot_pulls:
        rpm_start = p[0]["rpm"]
        peak_rec = max(p, key=lambda x: x["maf_gs"])
        rpm_at_peak_maf = peak_rec["rpm"]
        rpm_end = max(r["rpm"] for r in p)
        peak_maf = peak_rec["maf_gs"]

        # Theoretical 100% VE MAF at rpm_at_peak_maf for configured displacement
        theo_maf_100 = (rpm_at_peak_maf / 120.0) * disp_l * 1.20
        ve_pct = round((peak_maf / theo_maf_100) * 100.0, 1) if theo_maf_100 > 0 else 0.0

        # Estimated Horsepower (PS), Torque (Nm) & Injector Duty Cycle (IDC %)
        est_ps = round(peak_maf * 1.30, 1)
        est_torque_nm = round((est_ps * 7023.5) / rpm_at_peak_maf, 1) if rpm_at_peak_maf > 0 else 0.0

        fuel_cc_per_inj = ((peak_maf / 12.5) * 1.0234 * 60.0 / 0.745) / 4.0
        t_cycle_ms = (120.0 / rpm_at_peak_maf) * 1000.0 if rpm_at_peak_maf > 0 else 25.0
        pw_ms = ((fuel_cc_per_inj / inj_cc) * t_cycle_ms) + 0.75
        idc_pct = round((pw_ms / t_cycle_ms) * 100.0, 1)

        # Check for 5.065 RPM shift point projection
        peak_rpm_rec = max(p, key=lambda x: x["rpm"])
        has_shift_cut = peak_rpm_rec["rpm"] > 5000 and peak_rpm_rec["maf_gs"] < 15.0
        est_ps_peak_rpm = None
        est_torque_peak_rpm = None
        idc_pct_peak_rpm = None

        if has_shift_cut:
            proj_maf = round(peak_maf * (peak_rpm_rec["rpm"] / rpm_at_peak_maf), 2)
            est_ps_peak_rpm = round(proj_maf * 1.30, 1)
            est_torque_peak_rpm = round((est_ps_peak_rpm * 7023.5) / peak_rpm_rec["rpm"], 1)
            fuel_peak = ((proj_maf / 12.5) * 1.0234 * 60.0 / 0.745) / 4.0
            t_cycle_peak = (120.0 / peak_rpm_rec["rpm"]) * 1000.0
            pw_peak = ((fuel_peak / inj_cc) * t_cycle_peak) + 0.75
            idc_pct_peak_rpm = round((pw_peak / t_cycle_peak) * 100.0, 1)

        knock_events = []
        for i in range(1, len(p)):
            prev_adv = p[i - 1]["ign_adv"]
            curr_adv = p[i]["ign_adv"]
            if (prev_adv - curr_adv) >= 3.0 and p[i]["rpm"] >= p[i - 1]["rpm"]:
                knock_events.append({
                    "rpm": int(p[i]["rpm"]),
                    "drop_deg": round(prev_adv - curr_adv, 1),
                    "adv_from": prev_adv,
                    "adv_to": curr_adv
                })

        pull_analyses.append({
            "start_time": p[0]["timestamp"],
            "rpm_range": f"{int(rpm_start)} -> {int(rpm_end)} RPM",
            "rpm_at_peak_maf": int(rpm_at_peak_maf),
            "peak_rpm": int(rpm_end),
            "peak_maf": peak_maf,
            "ve_pct": ve_pct,
            "est_ps": est_ps,
            "est_torque_nm": est_torque_nm,
            "idc_pct": idc_pct,
            "pw_ms": round(pw_ms, 2),
            "has_shift_cut": has_shift_cut,
            "est_ps_peak_rpm": est_ps_peak_rpm,
            "est_torque_peak_rpm": est_torque_peak_rpm,
            "idc_pct_peak_rpm": idc_pct_peak_rpm,
            "knock_events": knock_events,
            "sample_count": len(p),
            "lat": peak_rec.get("gps_lat"),
            "lon": peak_rec.get("gps_lon")
        })

    lean_danger_samples = sum(1 for r in valid if r["total_trim"] > 20.0)
    lean_warn_samples = sum(1 for r in valid if 15.0 < r["total_trim"] <= 20.0)
    # Same samples, split by engine temperature: a cold engine in warm-up is expected to run
    # leaner trims for a while, a warm one is not.
    def _warming_up(r):
        return 0 < r["coolant_c"] < WARMUP_COOLANT_C
    lean_danger_warmup = sum(1 for r in valid if r["total_trim"] > 20.0 and _warming_up(r))
    lean_warn_warmup = sum(1 for r in valid if 15.0 < r["total_trim"] <= 20.0 and _warming_up(r))
    warmup_recs = [r for r in valid if _warming_up(r)]

    return {
        "idle": trim_stats(idle_recs),
        "cruise": trim_stats(cruise_recs),
        "wot": trim_stats(wot_recs),
        "warmup": trim_stats(warmup_recs),
        "lean_danger_samples": lean_danger_samples,
        "lean_warn_samples": lean_warn_samples,
        "lean_danger_warmup": lean_danger_warmup,
        "lean_warn_warmup": lean_warn_warmup,
        "wot_pulls": pull_analyses,
        "engine_cc": int(round(disp_l * 1000)),
        "injector_cc": round(inj_cc, 1),
    }


# ───────────────────────────── HTML Report Generator ────────────────────────

def generate_html_report(filepath, records, elec, fuel, gps_summary=None, gps_file=None, vehicle_name=None, **kwargs):
    if not gps_file:
        gps_file = kwargs.get("gps_path", None)
    if not vehicle_name:
        vehicle_name = kwargs.get("vehicle", None)
    if not vehicle_name:
        try:
            data_dir = _resolve_analyzer_data_dir(filepath)
            for prof_path in (
                os.path.join(data_dir, "templates", "vehicle_profile.json"),
                os.path.join(r"C:\ToyotaDiagnosticStudio", "templates", "vehicle_profile.json"),
                os.path.join(r"C:\OBD", "templates", "vehicle_profile.json"),
            ):
                if os.path.exists(prof_path):
                    with open(prof_path, "r", encoding="utf-8") as pf:
                        vehicle_name = json.load(pf).get("vehicle_name", "Toyota VVT-i")
                        break
        except Exception:
            vehicle_name = "Toyota VVT-i"
    if not vehicle_name:
        vehicle_name = "Toyota VVT-i"

    lang = kwargs.get("lang", None)
    if not lang:
        try:
            from toyota_i18n import get_language
            lang = get_language()
        except Exception:
            try:
                data_dir = _resolve_analyzer_data_dir(filepath)
                for prof_path in (
                    os.path.join(data_dir, "templates", "vehicle_profile.json"),
                    os.path.join(r"C:\ToyotaDiagnosticStudio", "templates", "vehicle_profile.json"),
                    os.path.join(r"C:\OBD", "templates", "vehicle_profile.json"),
                ):
                    if os.path.exists(prof_path):
                        with open(prof_path, "r", encoding="utf-8") as pf:
                            lang = json.load(pf).get("language", "en")
                            break
            except Exception:
                lang = "en"
    if lang not in ("en", "el"):
        lang = "en"

    if not records:
        if gps_file and os.path.exists(gps_file):
            return generate_gps_only_html_report(gps_file, vehicle_name=vehicle_name, **kwargs)
        raise ValueError("Δεν υπάρχουν εγγραφές OBD ή GPS για δημιουργία έκθεσης.")

    stem = os.path.splitext(os.path.basename(filepath))[0]
    base_name = f"{stem}_analysis_report.html"
    base_dir = _resolve_analyzer_data_dir(filepath)
    reports_dir = os.path.join(base_dir, "reports")
    os.makedirs(reports_dir, exist_ok=True)
    report_filename = os.path.join(reports_dir, base_name)
    step = max(1, len(records) // 400)
    sampled = records[::step]

    chart_labels, volt_ecu, volt_gps, rpm_data = [], [], [], []
    speed_obd, speed_gps, trim_data, maf_data, map_route = [], [], [], [], []

    has_gps = bool(gps_summary and gps_summary.get("matched_count", 0) > 0)

    for r in sampled:
        ts = r["timestamp"][11:19] if len(r["timestamp"]) >= 19 else str(r["idx"])
        chart_labels.append(ts)
        volt_ecu.append(r["ecu_volt"] if (r.get("ecu_volt") or 0) > 0 else None)
        volt_gps.append(r.get("gps_volt"))
        rpm_data.append(r["rpm"])
        speed_obd.append(r["speed_kmh"])
        speed_gps.append(r.get("gps_speed"))
        trim_data.append(r["total_trim"])
        maf_data.append(r["maf_gs"])

        if r.get("gps_lat") and r.get("gps_lon") and r["gps_lat"] != 0:
            map_route.append([r["gps_lat"], r["gps_lon"], r["rpm"], r["ecu_volt"], r["speed_kmh"]])

    # Αν δεν βρέθηκαν συντεταγμένες από συγχρονισμένες εγγραφές OBD, αλλά υπάρχει αρχείο GPS:
    unmatched_gps = gps_summary.get("unmatched_gps_records") if gps_summary else None
    if not map_route and unmatched_gps:
        step_g = max(1, len(unmatched_gps) // 500)
        for g in unmatched_gps[::step_g]:
            if g.get("lat") and g.get("lon") and g["lat"] != 0:
                map_route.append([g["lat"], g["lon"], 0, g.get("ext_volt", 0), g.get("gps_speed", 0)])

    fuel = fuel or {
        "idle": None, "cruise": None, "wot": None,
        "lean_danger_samples": 0, "lean_warn_samples": 0, "wot_pulls": []
    }
    has_volt = elec.get("v_min", 0.0) > 0.0
    if not has_volt:
        emps_status = "N/A"
    elif elec["v_max"] > OVERVOLT_V or elec["v_min"] < 12.0:
        emps_status = "WARNING"
    else:
        emps_status = "PASS"
    # Danger only for lean samples on a warm engine; lean samples seen only during warm-up are a warning
    warm_danger = fuel["lean_danger_samples"] - fuel.get("lean_danger_warmup", 0)
    any_lean = fuel["lean_danger_samples"] + fuel["lean_warn_samples"]
    fuel_status = "DANGER" if warm_danger > 0 else ("WARNING" if any_lean > 0 else "PASS")
    max_ps = max((p["est_ps"] for p in fuel["wot_pulls"]), default=0.0)
    max_idc = max((p["idc_pct"] for p in fuel["wot_pulls"]), default=0.0)

    # Detailed pull breakdown for high WOT
    main_pull = None
    if fuel["wot_pulls"]:
        main_pull = max(fuel["wot_pulls"], key=lambda p: p["peak_maf"])

    safe_vehicle = html.escape(str(vehicle_name))
    safe_obd_name = html.escape(os.path.basename(filepath))
    safe_gps_name = html.escape(os.path.basename(gps_file)) if gps_file else ""
    page_title = (
        f"{safe_vehicle} - Telemetry & Diagnostic Analysis"
        if lang == "en" else
        f"{safe_vehicle} - Έκθεση Τηλεμετρίας & Διάγνωσης"
    )

    html_out = f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="UTF-8">
<title>{page_title}</title>
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
    background: radial-gradient(ellipse at top, #111827 0%, #090d16 100%);
    color: #f8fafc;
    margin: 0;
    padding: 28px 20px;
    min-height: 100vh;
  }}
  .container {{ max-width: 1260px; margin: 0 auto; }}
  .header-card {{
    background: linear-gradient(135deg, rgba(30, 41, 59, 0.7) 0%, rgba(15, 23, 42, 0.8) 100%);
    backdrop-filter: blur(12px);
    border: 1px solid rgba(56, 189, 248, 0.2);
    border-radius: 16px;
    padding: 22px 28px;
    margin-bottom: 24px;
    box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.5);
  }}
  h1 {{ font-size: 26px; font-weight: 800; color: #38bdf8; margin: 0 0 6px 0; letter-spacing: -0.02em; }}
  .subtitle {{ color: #94a3b8; font-size: 13px; line-height: 1.6; margin: 0; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-bottom: 24px; }}
  .card {{
    background: rgba(30, 41, 59, 0.6);
    backdrop-filter: blur(8px);
    border-radius: 14px;
    padding: 18px 20px;
    border: 1px solid rgba(255, 255, 255, 0.07);
    box-shadow: 0 4px 20px rgba(0, 0, 0, 0.35);
    transition: transform 0.2s ease, border-color 0.2s ease;
  }}
  .card:hover {{
    transform: translateY(-2px);
    border-color: rgba(56, 189, 248, 0.3);
  }}
  .card-title {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: #94a3b8; font-weight: 700; margin-bottom: 8px; }}
  .card-value {{ font-size: 26px; font-weight: 800; font-family: "Consolas", monospace; margin-bottom: 6px; letter-spacing: -0.02em; }}
  .card-sub {{ font-size: 12px; color: #94a3b8; line-height: 1.4; }}
  .badge {{ display: inline-block; padding: 3px 9px; border-radius: 9999px; font-size: 11px; font-weight: 700; letter-spacing: 0.03em; }}
  .badge-pass {{ background: rgba(16, 185, 129, 0.2); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.3); }}
  .badge-warn {{ background: rgba(245, 158, 11, 0.2); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.3); }}
  .badge-danger {{ background: rgba(239, 68, 68, 0.2); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.3); }}
  .badge-neutral {{ background: rgba(148, 163, 184, 0.2); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.35); }}
  .badge-gps {{ background: rgba(59, 130, 246, 0.2); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.3); }}
  .section-title {{ font-size: 16px; font-weight: 700; color: #f1f5f9; margin-top: 30px; margin-bottom: 12px; display: flex; align-items: center; gap: 8px; }}
  .section-title::before {{ content: ""; display: inline-block; width: 4px; height: 16px; background: #38bdf8; border-radius: 2px; }}
  .chart-box {{
    background: rgba(24, 24, 27, 0.85);
    backdrop-filter: blur(10px);
    border-radius: 16px;
    padding: 18px 20px;
    border: 1px solid rgba(255, 255, 255, 0.08);
    box-shadow: 0 8px 30px rgba(0, 0, 0, 0.4);
    margin-bottom: 20px;
  }}
  canvas {{ width: 100% !important; height: 280px !important; }}
  table {{ width: 100%; border-collapse: separate; border-spacing: 0; margin-top: 10px; font-size: 13px; }}
  th, td {{ padding: 11px 14px; text-align: left; border-bottom: 1px solid rgba(255, 255, 255, 0.06); }}
  th {{ background: #0f172a; color: #94a3b8; font-weight: 700; text-transform: uppercase; font-size: 11px; letter-spacing: 0.05em; }}
  th:first-child {{ border-top-left-radius: 8px; }}
  th:last-child {{ border-top-right-radius: 8px; }}
  tr:hover td {{ background: rgba(255, 255, 255, 0.02); }}
  #map {{ height: 380px; width: 100%; border-radius: 12px; border: 1px solid rgba(255, 255, 255, 0.1); margin-top: 8px; }}
  .insight-box {{
    background: linear-gradient(135deg, rgba(15, 23, 42, 0.9) 0%, rgba(30, 41, 59, 0.7) 100%);
    border-left: 4px solid #38bdf8;
    border-radius: 12px;
    padding: 18px 22px;
    margin-top: 14px;
    font-size: 14px;
    line-height: 1.7;
    color: #e2e8f0;
    box-shadow: 0 4px 20px rgba(0, 0, 0, 0.3);
  }}
  .insight-box ol {{ margin: 10px 0 0 20px; padding: 0; }}
  .insight-box li {{ margin-bottom: 12px; }}
  .code-inline {{ background: #0f172a; padding: 3px 7px; border-radius: 6px; font-family: "Consolas", monospace; color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.3); font-size: 12px; }}
</style>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
"""
    if map_route:
        html_out += """<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
"""

    # Dynamic Mechanical Insights computed from actual run metrics
    cr_trim_val = fuel["cruise"]["avg_total"] if fuel["cruise"] else (fuel["idle"]["avg_total"] if fuel["idle"] else 0.0)
    if main_pull:
        mp_rpm = main_pull["rpm_at_peak_maf"]
        mp_maf = main_pull["peak_maf"]
        mp_ps = main_pull["est_ps"]
        mp_nm = main_pull["est_torque_nm"]
        mp_idc = main_pull["idc_pct"]
        mp_pw = main_pull["pw_ms"]
        en_i1 = (
            f"<strong>Peak recorded acceleration output:</strong> At <strong>{mp_rpm:,} RPM</strong> "
            f"(peak MAF <strong>{mp_maf:.2f} g/s</strong>), estimated output reached <strong>{mp_ps} PS "
            f"({mp_nm} Nm)</strong> with injector pulse width <strong>{mp_pw} ms ({mp_idc}% IDC)</strong>."
        )
        el_i1 = (
            f"<strong>Μέγιστη καταγεγραμμένη απόδοση επιτάχυνσης:</strong> Στις <strong>{mp_rpm:,} RPM</strong> "
            f"(μέγιστη ροή MAF <strong>{mp_maf:.2f} g/s</strong>), η εκτιμώμενη ισχύς έφτασε τους "
            f"<strong>{mp_ps} PS ({mp_nm} Nm)</strong> με παλμό μπεκ <strong>{mp_pw} ms ({mp_idc}% IDC)</strong>."
        )
    else:
        en_i1 = (
            f"<strong>No full-throttle (WOT) pulls recorded in this log:</strong> Maximum engine load was light/cruise. "
            f"Electrical and fuel trim behavior was evaluated across {len(records)} samples."
        )
        el_i1 = (
            f"<strong>Δεν καταγράφηκαν πατήματα πλήρους φορτίου (WOT) σε αυτό το log:</strong> "
            f"Η ηλεκτρική ευστάθεια και τα fuel trims αξιολογήθηκαν σε {len(records)} δείγματα."
        )

    if elec["v_min"] <= 0.0:
        if elec.get("stubbed_12v"):
            en_i2 = (
                "<strong>OBD voltage unavailable (clone 12.0V stub):</strong> The J2534 adapter reported a fixed 12.0 V stub and Mode 01/21 ECU voltage was N/A. "
                "Pair a Teltonika GPS CSV to analyze real battery/alternator voltage."
            )
            el_i2 = (
                "<strong>Μη διαθέσιμη τάση OBD (κλώνος 12.0V stub):</strong> Το καλώδιο J2534 επέστρεψε σταθερό 12.0 V και η ECU δεν έδωσε PID τάσης. "
                "Συνδυάστε το με Teltonika GPS CSV για έλεγχο πραγματικής τάσης μπαταρίας/δυναμό."
            )
        else:
            en_i2 = "<strong>No OBD voltage recorded:</strong> Pair a Teltonika GPS CSV for battery/alternator analysis."
            el_i2 = "<strong>Δεν καταγράφηκε τάση στο OBD log:</strong> Προσθέστε ένα Teltonika GPS CSV για ανάλυση μπαταρίας/δυναμό."
    elif elec["sag_count"] > 0 or (0 < elec["v_min"] < 12.0):
        en_i2 = (
            f"<strong>Electrical stability alert ({elec['sag_count']} voltage sag(s)):</strong> "
            f"Minimum voltage dropped to <strong>{elec['v_min']} V</strong> (avg {elec['v_avg']} V, "
            f"spikes &gt;{OVERVOLT_V:.1f}V: {elec['spike_count']}). Inspect battery terminals, alternator belt, and ground straps."
        )
        el_i2 = (
            f"<strong>Ειδοποίηση ηλεκτρικής ευστάθειας ({elec['sag_count']} πτώσεις τάσης):</strong> "
            f"Η ελάχιστη τάση έπεσε στα <strong>{elec['v_min']} V</strong> (μέση {elec['v_avg']} V, "
            f"υπερτάσεις &gt;{OVERVOLT_V:.1f}V: {elec['spike_count']}). Ελέγξτε πόλους μπαταρίας, ιμάντα δυναμό και γειώσεις."
        )
    else:
        en_i2 = (
            f"<strong>Electrical system healthy:</strong> Voltage remained stable between "
            f"<strong>{elec['v_min']} V</strong> and <strong>{elec['v_max']} V</strong> (avg {elec['v_avg']} V, 0 sags &lt;13.3V)."
        )
        el_i2 = (
            f"<strong>Ηλεκτρικό σύστημα υγιές:</strong> Η τάση παρέμεινε σταθερή μεταξύ "
            f"<strong>{elec['v_min']} V</strong> και <strong>{elec['v_max']} V</strong> (μέση {elec['v_avg']} V, 0 πτώσεις &lt;13.3V)."
        )

    en_i3 = (
        f"<strong>Fuel mixture &amp; trims:</strong> Average total trim is <strong>{cr_trim_val:+.2f}%</strong> "
        f"(lean warnings &gt;15%: {fuel['lean_warn_samples']}, danger &gt;20%: {fuel['lean_danger_samples']}; "
        f"of these during warm-up below {WARMUP_COOLANT_C:.0f}&deg;C: {fuel.get('lean_warn_warmup', 0)} and {fuel.get('lean_danger_warmup', 0)}). "
        f"Use Toyota Mode 21 PID <span class='code-inline'>0x14</span> (Injector PW) and <span class='code-inline'>0x08</span> (Knock Retard) for deeper verification."
    )
    el_i3 = (
        f"<strong>Μείγμα καυσίμου &amp; Fuel Trims:</strong> Το μέσο συνολικό trim είναι <strong>{cr_trim_val:+.2f}%</strong> "
        f"(προειδοποιήσεις &gt;15%: {fuel['lean_warn_samples']}, κρίσιμα &gt;20%: {fuel['lean_danger_samples']}· "
        f"από αυτά στο ζέσταμα κάτω από {WARMUP_COOLANT_C:.0f}&deg;C: {fuel.get('lean_warn_warmup', 0)} και {fuel.get('lean_danger_warmup', 0)}). "
        f"Με το Enhanced Logging (Mode 21 PID <span class='code-inline'>0x14</span> &amp; <span class='code-inline'>0x08</span>) ελέγχονται με ακρίβεια παλμός μπεκ και αβάνς."
    )

    tr = {
        "en": {
            "title": f"{safe_vehicle} - Telemetry & Diagnostic Analysis",
            "date": "Date:",
            "no_gps": "Without GPS data &nbsp;|&nbsp;",
            "synced": "Synced:",
            "c1_t": "Electrical Health (Vmin / Vmax)",
            "c1_s": f"Avg: {elec['v_avg']}V &nbsp;|&nbsp; Spikes &gt;{OVERVOLT_V:.1f}V: <strong>{elec['spike_count']}</strong> &nbsp;|&nbsp; Sags &lt;13.3V: <strong>{elec['sag_count']}</strong>",
            "c2_t": "Fuel Trims & Mixture (Total)",
            "c3_t": "Peak Power & Injector Duty Cycle (IDC %)",
            "c3_s": f"Peak Injector IDC: {max_idc}%" if max_idc > 0 else "No WOT pull recorded",
            "c4_t": "Speedometer OBD vs Doppler GPS",
            "c4_s": "Speedometer deviation from GPS" if has_gps else "Recorded throttle pulls",
            "sec_a": "Target A: Circuit Voltage (OBD / GPS Tracker) & Engine RPM",
            "sec_b": "Target B: Fuel Trim Mapping (Total Trim %) & Airflow MAF (g/s)",
            "sec_3": "3. Estimated Horsepower (~PS) & Injector Duty Cycle (IDC %) vs RPM Curve",
            "sec_3_sub": "The chart below shows estimated Power (~PS, MAF g/s × 1.30 rule of thumb) and Injector Duty Cycle (IDC %) across recorded RPM bands:",
            "sec_4": "4. Mechanical Insights & Engine Health Analysis",
            "insight_1": en_i1,
            "insight_2": en_i2,
            "insight_3": en_i3,
            "sec_tbl": "Acceleration Table, Horsepower (PS), Torque & Injector Duty Cycle Summary",
            "th_time": "Time",
            "th_rpm": "RPM Range",
            "th_maf": "Peak MAF",
            "th_ve": "VE (%)",
            "th_power": "Est. Power & Torque",
            "th_inj": "Pulse & IDC%",
            "th_ign": "Ignition Timing",
            "no_pulls": "No acceleration pulls with MAF &gt; 35 g/s detected.",
            "sec_map": "GPS Track & Incident Points (Teltonika FMB920)",
            "leg_sag": "● Voltage Sag",
            "leg_wot": "● WOT Acceleration",
            "leg_track": "━ Route Track",
            "chart_volt": "Circuit Voltage (V)",
            "chart_rpm": "Engine Speed (RPM)",
            "chart_ps": "Est. Power (~PS)",
            "chart_idc": "Real Injector Duty Cycle (IDC %)",
            "knock_cut": "Retard",
            "knock_smooth": "Smooth",
            "peak_lbl": "Peak",
            "map_sag": "Voltage Sag:"
        },
        "el": {
            "title": f"{safe_vehicle} - Τηλεμετρία & Διαγνωστική Ανάλυση",
            "date": "Ημερομηνία:",
            "no_gps": "Χωρίς σύνδεση GPS &nbsp;|&nbsp;",
            "synced": "Συγχρονισμένα:",
            "c1_t": "Ηλεκτρική Ευστάθεια (Vmin / Vmax)",
            "c1_s": f"Μέση: {elec['v_avg']}V &nbsp;|&nbsp; Spikes &gt;{OVERVOLT_V:.1f}V: <strong>{elec['spike_count']}</strong> &nbsp;|&nbsp; Πτώσεις &lt;13.3V: <strong>{elec['sag_count']}</strong>",
            "c2_t": "Μείγμα & Fuel Trims (Total)",
            "c3_t": "Μέγιστη Ισχύς & Φόρτος Μπεκ (IDC %)",
            "c3_s": f"Μέγιστο IDC Μπεκ: {max_idc}%" if max_idc > 0 else "Δεν έγινε πάτημα WOT",
            "c4_t": "Ταχύμετρο OBD vs Doppler GPS",
            "c4_s": "Μέση απόκλιση ταχυμέτρου από GPS" if has_gps else "Καταγεγραμμένα πατήματα",
            "sec_a": "Στόχος Α: Τάση Κυκλώματος (OBD / GPS Tracker) & Στροφές Κινητήρα",
            "sec_b": "Στόχος Β: Χαρτογράφηση Καυσίμου (Total Trim %) & Ροή Αέρα MAF (g/s)",
            "sec_3": "3. Γράφημα Εκτιμώμενης Ισχύος (~PS) & Φόρτου Μπεκ (IDC %) ανά Στροφές",
            "sec_3_sub": "Στο παρακάτω διάγραμμα αποτυπώνεται η κατά προσέγγιση ισχύς (~PS, MAF g/s × 1,30) και ο φόρτος των μπεκ (IDC %) ανά εύρος στροφών από το log:",
            "sec_4": "4. Τι σημαίνουν αυτά τα νούμερα για το Μοτέρ σου",
            "insight_1": el_i1,
            "insight_2": el_i2,
            "insight_3": el_i3,
            "sec_tbl": "Πίνακας Επιταχύνσεων, Ιπποδύναμης (PS), Ροπής & Injector Duty Cycle",
            "th_time": "Ώρα",
            "th_rpm": "Εύρος Στροφών",
            "th_maf": "Peak MAF",
            "th_ve": "VE (%)",
            "th_power": "Εκτιμ. Ισχύς & Ροπή",
            "th_inj": "Παλμός & IDC Μπεκ",
            "th_ign": "Έλεγχος Αβάνς",
            "no_pulls": "Δεν εντοπίστηκαν επιταχύνσεις με MAF &gt; 35 g/s.",
            "sec_map": "Διαδρομή GPS & Σημεία Συμβάντων (Teltonika FMB920)",
            "leg_sag": "● Βύθιση Τάσης",
            "leg_wot": "● Επιτάχυνση WOT",
            "leg_track": "━ Διαδρομή GPS",
            "chart_volt": "Τάση Κυκλώματος (V)",
            "chart_rpm": "Στροφές (RPM)",
            "chart_ps": "Εκτιμ. Ισχύς (~PS)",
            "chart_idc": "Πραγματικό IDC Μπεκ (%)",
            "knock_cut": "Κόψιμο",
            "knock_smooth": "Ομαλό",
            "peak_lbl": "Κορυφή",
            "map_sag": "Βύθιση Τάσης:"
        }
    }
    t = tr[lang]

    html_out += f"""</head>
<body>
<div class="container">
  <div class="header-card">
    <h1>{t['title']}</h1>
    <div class="subtitle">
      OBD Log: <code>{safe_obd_name}</code> &nbsp;|&nbsp;
      {f"GPS Tracker: <code>{safe_gps_name}</code> ({t['synced']} {gps_summary['matched_count']} samples) &nbsp;|&nbsp;" if has_gps else t['no_gps']}
      {t['date']} {datetime.now().strftime('%Y-%m-%d %H:%M')}
    </div>
  </div>

  <div class="grid">
    <div class="card" style="border-top: 3px solid {'#34d399' if emps_status=='PASS' else ('#fbbf24' if emps_status=='WARNING' else '#94a3b8')};">
      <div class="card-title">{t['c1_t']}</div>
      <div class="card-value" style="color: {'#34d399' if emps_status=='PASS' else ('#fbbf24' if emps_status=='WARNING' else '#94a3b8')};">
        {f"{elec['v_min']}V – {elec['v_max']}V" if has_volt else "N/A"} <span class="badge {'badge-pass' if emps_status=='PASS' else ('badge-warn' if emps_status=='WARNING' else 'badge-neutral')}">{emps_status}</span>
      </div>
      <div class="card-sub">{t['c1_s']}</div>
    </div>

    <div class="card" style="border-top: 3px solid #38bdf8;">
      <div class="card-title">{t['c2_t']}</div>
      <div class="card-value" style="color: #38bdf8;">
        {f"{fuel['cruise']['avg_total']:+.2f}%" if fuel['cruise'] else (f"{fuel['idle']['avg_total']:+.2f}%" if fuel['idle'] else "0.0%")}
        <span class="badge {'badge-pass' if fuel_status=='PASS' else ('badge-warn' if fuel_status=='WARNING' else 'badge-danger')}">{fuel_status}</span>
      </div>
      <div class="card-sub">LTFT: {fuel['cruise']['avg_ltft'] if fuel['cruise'] else (fuel['idle']['avg_ltft'] if fuel['idle'] else 'N/A')}% &nbsp;|&nbsp; STFT: {fuel['cruise']['avg_stft'] if fuel['cruise'] else '0.0'}%</div>
    </div>

    <div class="card" style="border-top: 3px solid #a855f7;">
      <div class="card-title">{t['c3_t']}</div>
      <div class="card-value" style="color: #a855f7;">
        {f"{max_ps} PS" if max_ps > 0 else "Cruise"}
      </div>
      <div class="card-sub">{t['c3_s']}</div>
    </div>

    <div class="card" style="border-top: 3px solid #fbbf24;">
      <div class="card-title">{t['c4_t']}</div>
      <div class="card-value" style="color: #fbbf24;">
        {f"{gps_summary['avg_speed_diff']:+.1f} km/h" if (has_gps and gps_summary['avg_speed_diff'] != 0) else f"{len(fuel['wot_pulls'])} Pulls"}
      </div>
      <div class="card-sub">{t['c4_s']}</div>
    </div>
  </div>

  <div class="section-title">{t['sec_a']}</div>
  <div class="chart-box"><canvas id="voltChart"></canvas></div>

  <div class="section-title">{t['sec_b']}</div>
  <div class="chart-box"><canvas id="trimChart"></canvas></div>

  <div class="section-title">{t['sec_3']}</div>
  <div class="subtitle" style="margin-bottom: 10px; color: #94a3b8;">
    {t['sec_3_sub']}
  </div>
  <div class="chart-box"><canvas id="powerIdcChart"></canvas></div>

  <div class="section-title">{t['sec_4']}</div>
  <div class="insight-box">
    <ol>
      <li>{t['insight_1']}</li>
      <li>{t['insight_2']}</li>
      <li>{t['insight_3']}</li>
    </ol>
  </div>

  <div class="section-title">{t['sec_tbl']}</div>
  <div class="chart-box" style="padding: 6px;">
    <table>
      <thead>
        <tr>
          <th>{t['th_time']}</th>
          <th>{t['th_rpm']}</th>
          <th>{t['th_maf']}</th>
          <th>{t['th_ve']}</th>
          <th>{t['th_power']}</th>
          <th>{t['th_inj']}</th>
          <th>{t['th_ign']}</th>
        </tr>
      </thead>
      <tbody>
"""
    if fuel["wot_pulls"]:
        for p in fuel["wot_pulls"]:
            knock_txt = f"<span style='color:#fbbf24;'>{t['knock_cut']} -{max(k['drop_deg'] for k in p['knock_events'])}°</span>" if p["knock_events"] else f"<span style='color:#34d399;'>{t['knock_smooth']}</span>"
            ext_info = ""
            if p.get("has_shift_cut") and p.get("est_ps_peak_rpm"):
                ext_info = f"<br><span style='font-size:11px; color:#cbd5e1;'>{t['peak_lbl']} {p['peak_rpm']} RPM: ~{p['est_ps_peak_rpm']} PS ({p['est_torque_peak_rpm']} Nm) | {p['idc_pct_peak_rpm']}% IDC</span>"

            html_out += f"""
        <tr>
          <td>{html.escape(str(p['start_time'])[11:19])}</td>
          <td>{html.escape(str(p['rpm_range']))}</td>
          <td><strong>{p['peak_maf']} g/s</strong></td>
          <td>{p['ve_pct']}%</td>
          <td style="color:#38bdf8; font-weight:bold;">~{p['est_ps']} PS ({p['est_torque_nm']} Nm){ext_info}</td>
          <td style="color:{'#f87171' if p['idc_pct']>85 else '#fbbf24'};">{p['pw_ms']} ms ({p['idc_pct']}% IDC)</td>
          <td>{knock_txt}</td>
        </tr>
"""
    else:
        html_out += f"""<tr><td colspan="7" style="text-align:center; color:#94a3b8;">{t['no_pulls']}</td></tr>"""

    html_out += """
      </tbody>
    </table>
  </div>
"""
    if map_route:
        html_out += f"""
  <div class="section-title">{t['sec_map']}</div>
  <div class="card">
    <div id="map"></div>
    <div style="font-size:12px; color:#94a3b8; margin-top:8px;">
      <span style="color:#ef4444;">{t['leg_sag']}</span> |
      <span style="color:#34d399;">{t['leg_wot']}</span> |
      <span style="color:#38bdf8;">{t['leg_track']}</span>
    </div>
  </div>
"""

    # Power & IDC Curve Data Points (dynamically binned by 500 RPM from loaded records)
    rpm_bins = {}
    for r in records:
        rpm_val = r.get("rpm", 0)
        maf_val = r.get("maf_gs", 0.0)
        if rpm_val > 800 and maf_val > 0:
            band = (int(rpm_val) // 500) * 500
            if band not in rpm_bins or maf_val > rpm_bins[band]["maf_gs"]:
                rpm_bins[band] = r

    curve_labels, curve_ps, curve_idc = [], [], []
    inj_cc_html = float((fuel or {}).get("injector_cc") or 190.0)
    for band in sorted(rpm_bins.keys()):
        rec = rpm_bins[band]
        r_rpm = rec["rpm"]
        r_maf = rec["maf_gs"]
        ps_val = round(r_maf * 1.30, 1)
        f_cc = ((r_maf / 12.5) * 1.0234 * 60.0 / 0.745) / 4.0
        t_cyc = (120.0 / r_rpm) * 1000.0 if r_rpm > 0 else 25.0
        pw_val = ((f_cc / inj_cc_html) * t_cyc) + 0.75
        idc_val = round((pw_val / t_cyc) * 100.0, 1)
        curve_labels.append(f"{band}–{band + 499} RPM")
        curve_ps.append(ps_val)
        curve_idc.append(idc_val)

    if not curve_labels:
        curve_labels = ["Idle / No Load"]
        curve_ps = [0.0]
        curve_idc = [0.0]

    html_out += f"""
</div>
<script>
  const labels = {json.dumps(chart_labels)};
  new Chart(document.getElementById('voltChart'), {{
    type: 'line',
    data: {{
      labels: labels,
      datasets: [
        {{
          label: {json.dumps(t['chart_volt'])},
          data: {json.dumps(volt_ecu)},
          borderColor: '#eab308',
          backgroundColor: 'rgba(234, 179, 8, 0.1)',
          fill: true,
          yAxisID: 'yVolt',
          tension: 0.3,
          borderWidth: 2.2,
          pointRadius: 0,
          pointHoverRadius: 4
        }},
        {{
          label: {json.dumps(t['chart_rpm'])},
          data: {json.dumps(rpm_data)},
          borderColor: '#38bdf8',
          backgroundColor: 'rgba(56, 189, 248, 0.05)',
          fill: true,
          borderDash: [4, 4],
          yAxisID: 'yRpm',
          tension: 0.3,
          borderWidth: 1.8,
          pointRadius: 0,
          pointHoverRadius: 4
        }}
      ]
    }},
    options: {{
      responsive: true,
      interaction: {{ mode: 'index', intersect: false }},
      scales: {{
        yVolt: {{ type: 'linear', position: 'left', min: 11.5, max: 16.0, grid: {{ color: 'rgba(255, 255, 255, 0.08)' }}, ticks: {{ color: '#eab308' }} }},
        yRpm: {{ type: 'linear', position: 'right', min: 0, max: 6500, grid: {{ display: false }}, ticks: {{ color: '#38bdf8' }} }},
        x: {{ grid: {{ color: 'rgba(255, 255, 255, 0.04)' }}, ticks: {{ color: '#94a3b8' }} }}
      }},
      plugins: {{
        legend: {{ labels: {{ color: '#e2e8f0', usePointStyle: true, boxWidth: 8 }} }}
      }}
    }}
  }});

  new Chart(document.getElementById('trimChart'), {{
    type: 'line',
    data: {{
      labels: labels,
      datasets: [
        {{
          label: 'Total Fuel Trim (STFT + LTFT %)',
          data: {json.dumps(trim_data)},
          borderColor: '#f43f5e',
          backgroundColor: 'rgba(244, 63, 94, 0.08)',
          fill: true,
          tension: 0.3,
          borderWidth: 2.2,
          pointRadius: 0,
          pointHoverRadius: 4
        }},
        {{
          label: 'MAF (g/s)',
          data: {json.dumps(maf_data)},
          borderColor: '#10b981',
          yAxisID: 'yMaf',
          tension: 0.3,
          borderWidth: 2.0,
          pointRadius: 0,
          pointHoverRadius: 4
        }}
      ]
    }},
    options: {{
      responsive: true,
      interaction: {{ mode: 'index', intersect: false }},
      scales: {{
        y: {{ grid: {{ color: 'rgba(255, 255, 255, 0.08)' }}, ticks: {{ color: '#f43f5e' }} }},
        yMaf: {{ position: 'right', grid: {{ display: false }}, ticks: {{ color: '#10b981' }} }},
        x: {{ grid: {{ color: 'rgba(255, 255, 255, 0.04)' }}, ticks: {{ color: '#94a3b8' }} }}
      }},
      plugins: {{
        legend: {{ labels: {{ color: '#e2e8f0', usePointStyle: true, boxWidth: 8 }} }}
      }}
    }}
  }});

  // 3. Power & Injector Duty Cycle Bar Chart
  new Chart(document.getElementById('powerIdcChart'), {{
    type: 'bar',
    data: {{
      labels: {json.dumps(curve_labels)},
      datasets: [
        {{
          label: {json.dumps(t['chart_ps'])},
          data: {json.dumps(curve_ps)},
          backgroundColor: '#38bdf8',
          hoverBackgroundColor: '#0284c7',
          borderRadius: 8,
          barPercentage: 0.55
        }},
        {{
          label: {json.dumps(t['chart_idc'])},
          data: {json.dumps(curve_idc)},
          backgroundColor: '#34d399',
          hoverBackgroundColor: '#059669',
          borderRadius: 8,
          barPercentage: 0.55
        }}
      ]
    }},
    options: {{
      responsive: true,
      scales: {{
        y: {{
          min: 0,
          suggestedMax: 150,
          grid: {{ color: 'rgba(255, 255, 255, 0.08)' }},
          ticks: {{ stepSize: 50, color: '#94a3b8' }}
        }},
        x: {{
          grid: {{ display: false }},
          ticks: {{ color: '#cbd5e1', font: {{ weight: 'bold' }} }}
        }}
      }},
      plugins: {{
        legend: {{
          labels: {{ color: '#e2e8f0', usePointStyle: true, boxWidth: 8 }}
        }}
      }}
    }}
  }});
"""
    if map_route:
        # CartoDB Dark Matter tiles (avoids OSM 403 block completely and matches dark theme)
        sags_json = json.dumps([[s["lat"], s["lon"], s["v_min"]] for s in elec.get("sag_events", []) if s.get("lat")])
        pulls_json = json.dumps([[p["lat"], p["lon"], p["peak_maf"]] for p in fuel.get("wot_pulls", []) if p.get("lat")])

        html_out += f"""
  const mapData = {json.dumps(map_route)};
  if (mapData.length > 0) {{
    const map = L.map('map').setView([mapData[0][0], mapData[0][1]], 14);
    L.tileLayer('https://{{s}}.basemaps.cartocdn.com/dark_all/{{z}}/{{x}}/{{y}}{{r}}.png', {{
      maxZoom: 19,
      subdomains: 'abcd',
      attribution: '&copy; <a href="https://carto.com/">CartoDB</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
    }}).addTo(map);

    const poly = L.polyline(mapData.map(pt => [pt[0], pt[1]]), {{ color: '#38bdf8', weight: 4, opacity: 0.85 }}).addTo(map);
    map.fitBounds(poly.getBounds());

    const sags = {sags_json};
    sags.forEach(pt => {{
      L.circleMarker([pt[0], pt[1]], {{ radius: 6, fillColor: '#ef4444', color: '#fff', weight: 1.5, fillOpacity: 0.9 }})
        .bindPopup(`<b>{t['map_sag']}</b> ${{pt[2]}}V`).addTo(map);
    }});

    const pulls = {pulls_json};
    pulls.forEach(pt => {{
      L.circleMarker([pt[0], pt[1]], {{ radius: 6, fillColor: '#34d399', color: '#fff', weight: 1.5, fillOpacity: 0.9 }})
        .bindPopup(`<b>WOT Pull:</b> Peak MAF ${{pt[2]}} g/s`).addTo(map);
    }});
  }}
"""
    html_out += "</script></body></html>"

    with open(report_filename, "w", encoding="utf-8") as f:
        f.write(html_out)
    return report_filename


def generate_gps_only_html_report(gps_file, gps_records=None, vehicle_name=None, **kwargs):
    """
    Δημιουργεί αυτόνομη διαδραστική αναφορά HTML αποκλειστικά για δεδομένα GPS Tracking
    όταν δεν υπάρχουν ταυτόχρονες εγγραφές διαγνωστικού OBD.
    """
    if not gps_records:
        gps_records = load_fmb920_csv(gps_file)

    if not vehicle_name:
        try:
            data_dir = _resolve_analyzer_data_dir(gps_file)
            for prof_path in (
                os.path.join(data_dir, "templates", "vehicle_profile.json"),
                os.path.join(r"C:\ToyotaDiagnosticStudio", "templates", "vehicle_profile.json"),
                os.path.join(r"C:\OBD", "templates", "vehicle_profile.json"),
            ):
                if os.path.exists(prof_path):
                    with open(prof_path, "r", encoding="utf-8") as pf:
                        vehicle_name = json.load(pf).get("vehicle_name", "Toyota VVT-i")
                        break
        except Exception:
            vehicle_name = "Toyota VVT-i"
    if not vehicle_name:
        vehicle_name = "Toyota VVT-i"

    gps_stats = analyze_gps_only(gps_records)

    stem = os.path.splitext(os.path.basename(gps_file))[0]
    base_name = f"{stem}_gps_report.html"
    base_dir = _resolve_analyzer_data_dir(gps_file)
    reports_dir = os.path.join(base_dir, "reports")
    os.makedirs(reports_dir, exist_ok=True)
    report_filename = os.path.join(reports_dir, base_name)
    safe_vehicle = html.escape(str(vehicle_name))
    safe_gps_file = html.escape(os.path.basename(gps_file))

    step = max(1, len(gps_records) // 500) if gps_records else 1
    sampled = gps_records[::step] if gps_records else []

    chart_labels = []
    volt_gps = []
    speed_gps = []
    map_route = []

    for g in sampled:
        ts = g["dt"].strftime("%H:%M:%S") if g.get("dt") else str(g["idx"])
        chart_labels.append(ts)
        volt_gps.append(g.get("ext_volt", 0.0))
        speed_gps.append(g.get("gps_speed", 0.0))
        if g.get("lat") and g.get("lon") and g["lat"] != 0:
            map_route.append([g["lat"], g["lon"], 0, g.get("ext_volt", 0.0), g.get("gps_speed", 0.0)])

    map_data_json = json.dumps(map_route)
    chart_labels_json = json.dumps(chart_labels)
    volt_gps_json = json.dumps(volt_gps)
    speed_gps_json = json.dumps(speed_gps)

    table_rows = ""
    step_tbl = max(1, len(gps_records) // 30) if gps_records else 1
    for g in gps_records[::step_tbl]:
        dt_str = g["dt"].strftime("%Y-%m-%d %H:%M:%S") if g.get("dt") else "--"
        table_rows += f"""<tr>
          <td>{dt_str}</td>
          <td>{g.get('lat', 0.0):.6f}, {g.get('lon', 0.0):.6f}</td>
          <td>{g.get('gps_speed', 0.0):.1f} km/h</td>
          <td>{g.get('ext_volt', 0.0):.2f} V</td>
          <td>{g.get('sats', 0)}</td>
        </tr>"""

    html_out = f"""<!DOCTYPE html>
<html lang="el">
<head>
<meta charset="UTF-8">
<title>{safe_vehicle} - Έκθεση Τηλεμετρίας & Διαδρομής GPS</title>
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
    background: radial-gradient(ellipse at top, #111827 0%, #090d16 100%);
    color: #f8fafc;
    margin: 0;
    padding: 28px 20px;
    min-height: 100vh;
  }}
  .container {{ max-width: 1260px; margin: 0 auto; }}
  .header-card {{
    background: linear-gradient(135deg, rgba(30, 41, 59, 0.7) 0%, rgba(15, 23, 42, 0.8) 100%);
    backdrop-filter: blur(12px);
    border: 1px solid rgba(56, 189, 248, 0.2);
    border-radius: 16px;
    padding: 22px 28px;
    margin-bottom: 24px;
    box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.5);
  }}
  h1 {{ font-size: 26px; font-weight: 800; color: #38bdf8; margin: 0 0 6px 0; letter-spacing: -0.02em; }}
  .subtitle {{ color: #94a3b8; font-size: 13px; line-height: 1.6; margin: 0; }}
  .badge-gps {{
    display: inline-block;
    background: rgba(16, 185, 129, 0.2);
    color: #10b981;
    border: 1px solid rgba(16, 185, 129, 0.4);
    padding: 3px 10px;
    border-radius: 9999px;
    font-size: 11px;
    font-weight: 700;
    margin-bottom: 8px;
  }}
  .banner-notice {{
    background: rgba(14, 165, 233, 0.12);
    border-left: 4px solid #0284c7;
    padding: 12px 16px;
    border-radius: 8px;
    margin-bottom: 20px;
    font-size: 13px;
    color: #bae6fd;
    line-height: 1.5;
  }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-bottom: 24px; }}
  .card {{
    background: rgba(30, 41, 59, 0.6);
    backdrop-filter: blur(8px);
    border-radius: 14px;
    padding: 18px 20px;
    border: 1px solid rgba(255, 255, 255, 0.07);
    box-shadow: 0 4px 20px rgba(0, 0, 0, 0.35);
  }}
  .card-label {{ font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: #94a3b8; margin-bottom: 6px; }}
  .card-val {{ font-size: 28px; font-weight: 800; color: #f8fafc; line-height: 1.1; }}
  .card-sub {{ font-size: 12px; color: #64748b; margin-top: 6px; }}
  .section-title {{
    font-size: 16px;
    font-weight: 700;
    color: #38bdf8;
    margin: 28px 0 12px 0;
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  #map {{
    height: 480px;
    width: 100%;
    border-radius: 12px;
    border: 1px solid rgba(255, 255, 255, 0.1);
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    margin-top: 10px;
  }}
  th {{
    text-align: left;
    padding: 10px 12px;
    background: rgba(15, 23, 42, 0.6);
    color: #94a3b8;
    border-bottom: 1px solid rgba(255, 255, 255, 0.1);
  }}
  td {{
    padding: 8px 12px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.05);
    color: #e2e8f0;
  }}
  tr:hover {{ background: rgba(56, 189, 248, 0.05); }}
</style>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body>
<div class="container">
  <div class="header-card">
    <div class="badge-gps">🛰️ TELTONIKA FMB920 TELEMETRY</div>
    <h1>{safe_vehicle} — Έκθεση GPS Tracking &amp; Διαδρομής</h1>
    <div class="subtitle">
      <strong>Αρχείο:</strong> {safe_gps_file} &bull;
      <strong>Διάστημα:</strong> {gps_stats['t_start']} &rarr; {gps_stats['t_end']} ({gps_stats['duration_str']}) &bull;
      <strong>Πηγή:</strong> gprs.gr (Skytrack)
    </div>
  </div>

  <div class="banner-notice">
    ℹ️ <strong>Αυτόνομα Στοιχεία GPS Tracking:</strong> Δεν εντοπίστηκαν δεδομένα διαγνωστικού OBD για το ίδιο χρονικό διάστημα. Η παρούσα αναφορά παρουσιάζει αποκλειστικά τα στοιχεία κίνησης, ταχύτητας, ηλεκτρικής τάσης μπαταρίας και χάρτη διαδρομής από τον tracker Teltonika FMB920.
  </div>

  <div class="grid">
    <div class="card">
      <div class="card-label">ΑΠΟΣΤΑΣΗ ΔΙΑΔΡΟΜΗΣ</div>
      <div class="card-val" style="color: #38bdf8;">{gps_stats['total_dist_km']:.2f} km</div>
      <div class="card-sub">Χρόνος: {gps_stats['duration_str']} &bull; Στίγματα: {gps_stats['total_samples']}</div>
    </div>
    <div class="card">
      <div class="card-label">ΤΑΧΥΤΗΤΑ GPS (DOPPLER)</div>
      <div class="card-val" style="color: #10b981;">{gps_stats['max_speed']:.1f} <span style="font-size: 16px;">km/h</span></div>
      <div class="card-sub">Μέση ταχύτητα: {gps_stats['avg_speed']:.1f} km/h (Σε κίνηση: {gps_stats['moving_pct']}%)</div>
    </div>
    <div class="card">
      <div class="card-label">ΤΑΣΗ ΜΠΑΤΑΡΙΑΣ (FMB920)</div>
      <div class="card-val" style="color: #fbbf24;">{gps_stats['v_avg']:.2f} V</div>
      <div class="card-sub">Min: {gps_stats['v_min']:.2f}V &bull; Max (Δυναμό): {gps_stats['v_max']:.2f}V</div>
    </div>
    <div class="card">
      <div class="card-label">ΔΟΡΥΦΟΡΟΙ &amp; ΣΗΜΑ</div>
      <div class="card-val" style="color: #a78bfa;">{gps_stats['avg_sats']} <span style="font-size: 16px;">Sats</span></div>
      <div class="card-sub">GNSS Fix OK &bull; GSM Signal: Ενεργό</div>
    </div>
  </div>

  <div class="section-title">🗺️ Διαδραστικός Χάρτης Διαδρομής &amp; Στιγμάτων</div>
  <div class="card">
    <div id="map"></div>
    <div style="font-size: 11px; color: #94a3b8; margin-top: 8px;">
      🟢 Έναρξη &bull; 🔴 Τερματισμός &bull; CartoDB Dark Matter tiles &bull; Κάντε κλικ στα στίγματα για λεπτομέρειες ταχύτητας και τάσης.
    </div>
  </div>

  <div class="section-title">⚡ Χρονοσειρά Τάσης Μπαταρίας &amp; Φόρτισης Δυναμό (ext_volt)</div>
  <div class="card">
    <canvas id="chartVolt" height="90"></canvas>
  </div>

  <div class="section-title">🚀 Χρονοσειρά Ταχύτητας Οχήματος (gps_speed)</div>
  <div class="card">
    <canvas id="chartSpeed" height="90"></canvas>
  </div>

  <div class="section-title">📋 Δειγματοληψία Τηλεμετρίας Teltonika FMB920</div>
  <div class="card" style="overflow-x: auto;">
    <table>
      <thead>
        <tr>
          <th>Ημερομηνία &amp; Ώρα</th>
          <th>Συντεταγμένες (Lat, Lng)</th>
          <th>Ταχύτητα GPS</th>
          <th>Τάση (ext_volt)</th>
          <th>Δορυφόροι</th>
        </tr>
      </thead>
      <tbody>
        {table_rows}
      </tbody>
    </table>
  </div>
</div>

<script>
  // 1. Leaflet Route Map
  const mapData = {map_data_json};
  if (mapData.length > 0) {{
    const startCoord = [mapData[0][0], mapData[0][1]];
    const map = L.map('map').setView(startCoord, 14);
    L.tileLayer('https://{{s}}.basemaps.cartocdn.com/dark_all/{{z}}/{{x}}/{{y}}{{r}}.png', {{
      attribution: '&copy; CartoDB',
      maxZoom: 19
    }}).addTo(map);

    const latlngs = mapData.map(p => [p[0], p[1]]);
    const polyline = L.polyline(latlngs, {{
      color: '#38bdf8',
      weight: 4,
      opacity: 0.85,
      smoothFactor: 1
    }}).addTo(map);
    map.fitBounds(polyline.getBounds(), {{ padding: [30, 30] }});

    // Start & End Markers
    L.circleMarker(latlngs[0], {{
      radius: 8, fillColor: '#10b981', color: '#ffffff', weight: 2, fillOpacity: 0.9
    }}).addTo(map).bindPopup('<b>🟢 Έναρξη Διαδρομής</b><br>Ώρα: {gps_stats["t_start"]}<br>Τάση: ' + mapData[0][3] + 'V');

    L.circleMarker(latlngs[latlngs.length - 1], {{
      radius: 8, fillColor: '#ef4444', color: '#ffffff', weight: 2, fillOpacity: 0.9
    }}).addTo(map).bindPopup('<b>🔴 Τερματισμός Διαδρομής</b><br>Ώρα: {gps_stats["t_end"]}<br>Τάση: ' + mapData[mapData.length - 1][3] + 'V');
  }}

  // 2. Chart Volt
  const ctxVolt = document.getElementById('chartVolt').getContext('2d');
  new Chart(ctxVolt, {{
    type: 'line',
    data: {{
      labels: {chart_labels_json},
      datasets: [{{
        label: 'Τάση FMB920 (ext_volt V)',
        data: {volt_gps_json},
        borderColor: '#fbbf24',
        backgroundColor: 'rgba(251, 191, 36, 0.1)',
        borderWidth: 2,
        fill: true,
        pointRadius: 0,
        tension: 0.2
      }}]
    }},
    options: {{
      responsive: true,
      plugins: {{ legend: {{ labels: {{ color: '#f8fafc' }} }} }},
      scales: {{
        x: {{ ticks: {{ color: '#94a3b8', maxTicksLimit: 12 }}, grid: {{ color: 'rgba(255,255,255,0.05)' }} }},
        y: {{
          ticks: {{ color: '#94a3b8' }},
          grid: {{ color: 'rgba(255,255,255,0.05)' }},
          title: {{ display: true, text: 'Volts (V)', color: '#94a3b8' }}
        }}
      }}
    }}
  }});

  // 3. Chart Speed
  const ctxSpeed = document.getElementById('chartSpeed').getContext('2d');
  new Chart(ctxSpeed, {{
    type: 'line',
    data: {{
      labels: {chart_labels_json},
      datasets: [{{
        label: 'Ταχύτητα GPS (km/h)',
        data: {speed_gps_json},
        borderColor: '#10b981',
        backgroundColor: 'rgba(16, 185, 129, 0.1)',
        borderWidth: 2,
        fill: true,
        pointRadius: 0,
        tension: 0.2
      }}]
    }},
    options: {{
      responsive: true,
      plugins: {{ legend: {{ labels: {{ color: '#f8fafc' }} }} }},
      scales: {{
        x: {{ ticks: {{ color: '#94a3b8', maxTicksLimit: 12 }}, grid: {{ color: 'rgba(255,255,255,0.05)' }} }},
        y: {{
          ticks: {{ color: '#94a3b8' }},
          grid: {{ color: 'rgba(255,255,255,0.05)' }},
          title: {{ display: true, text: 'Ταχύτητα (km/h)', color: '#94a3b8' }},
          min: 0
        }}
      }}
    }}
  }});
</script>
</body>
</html>"""

    with open(report_filename, "w", encoding="utf-8") as f:
        f.write(html_out)
    return report_filename


# ──────────────────────────────── CLI & Text Summary ───────────────────────────────

def generate_report_text(filepath, elec, fuel, gps_summary=None, gps_file=None, vehicle_name="Toyota"):
    lines = []
    lines.append("=" * 78)
    lines.append(f"          ΔΙΑΓΝΩΣΤΙΚΗ ΕΚΘΕΣΗ & ΑΝΑΛΥΣΗ ΤΗΛΕΜΕΤΡΙΑΣ - {vehicle_name.upper()}")
    lines.append(f"          Ημερομηνία Έκδοσης: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("=" * 78)
    lines.append(f"• Αρχείο OBD: {os.path.basename(filepath) if filepath else 'N/A'}")
    if gps_summary and gps_summary.get("matched_count", 0) > 0:
        fb_note = " [Τάση από GPS]" if gps_summary.get("used_gps_volt_fallback") else ""
        lines.append(f"• Αρχείο GPS Tracker: {os.path.basename(gps_file) if gps_file else 'N/A'} (Συγχρονισμένα σημεία: {gps_summary['matched_count']}){fb_note}")
    lines.append("")

    lines.append(" [1] ΣΤΟΧΟΣ Α: ΗΛΕΚΤΡΙΚΗ ΕΥΣΤΑΘΕΙΑ, ΒΥΘΙΣΕΙΣ ΤΑΣΗΣ & ΥΠΕΡΤΑΣΕΙΣ ΔΥΝΑΜΟ")
    lines.append("-" * 78)
    lines.append(f"  Εύρος Τάσης: Vmin = {elec.get('v_min', 0):.2f} V | Vavg = {elec.get('v_avg', 0):.2f} V | Vmax = {elec.get('v_max', 0):.2f} V")
    lines.append(f"  Πτώσεις < 13.3V στο ρελαντί: {elec.get('sag_count', 0)} | Υπερτάσεις > {OVERVOLT_V:.1f}V: {elec.get('spike_count', 0)}")
    if gps_summary and gps_summary.get("avg_speed_diff"):
        lines.append(f"  Απόκλιση ταχυμέτρου (OBD vs Doppler GPS): {gps_summary['avg_speed_diff']:+.1f} km/h")
    if gps_summary and gps_summary.get("max_v_harness_drop"):
        lines.append(f"  Μέγιστη πτώση καλωδίωσης/γείωσης (Μπαταρία vs ECU): {gps_summary['max_v_harness_drop']:.2f} V")

    if elec.get("sag_events"):
        lines.append("\n  Καταγεγραμμένες Πτώσεις Τάσης:")
        for s in elec["sag_events"][:8]:
            lines.append(f"   [ΠΤΩΣΗ]  {s['start'][11:19]} -> {s['v_min']:.2f}V @ ~{int(s['avg_rpm'])} RPM ({s['diagnosis']})")
    if elec.get("spike_events"):
        lines.append("\n  Καταγεγραμμένες Υπερτάσεις / Spikes:")
        for sp in elec["spike_events"][:8]:
            lines.append(f"   [SPIKE]  {sp['start'][11:19]} -> {sp['v_max']:.2f}V @ ~{int(sp['avg_rpm'])} RPM ({sp['diagnosis']})")

    eng_cc_txt = int((fuel or {}).get("engine_cc") or 1794)
    inj_cc_txt = float((fuel or {}).get("injector_cc") or 190.0)
    lines.append(f"\n [2] ΣΤΟΧΟΣ Β: ΧΑΡΤΟΓΡΑΦΗΣΗ ΚΑΥΣΙΜΟΥ, ΙΣΧΥΣ (PS), ΡΟΠΗ & ΜΠΕΚ ({eng_cc_txt} cc | {inj_cc_txt:g} cc/min)")
    lines.append("-" * 78)
    if fuel and fuel.get("idle"):
        lines.append(f"  Ρελαντί:     STFT: {fuel['idle']['avg_stft']:+0.2f}% | LTFT: {fuel['idle']['avg_ltft']:+0.2f}% | Total: {fuel['idle']['avg_total']:+0.2f}%")
    if fuel and fuel.get("cruise"):
        lines.append(f"  Cruising:    STFT: {fuel['cruise']['avg_stft']:+0.2f}% | LTFT: {fuel['cruise']['avg_ltft']:+0.2f}% | Total: {fuel['cruise']['avg_total']:+0.2f}%")

    pulls = fuel.get("wot_pulls", []) if fuel else []
    if pulls:
        lines.append(f"\n  Επιταχύνσεις / Πατήματα WOT ({len(pulls)}):")
        for idx, p in enumerate(pulls, 1):
            torque_str = f" ({p['est_torque_nm']} Nm)" if p.get("est_torque_nm") else ""
            lines.append(f"   [{idx}] {p['start_time'][11:19]} | {p['rpm_range']} | MAF: {p['peak_maf']} g/s (VE {p['ve_pct']}%) "
                         f"-> ~{p['est_ps']} PS{torque_str} | Μπεκ: {p['pw_ms']} ms ({p['idc_pct']}% IDC)")

    lines.append("\n [3] ΜΗΧΑΝΙΚΑ ΣΥΜΠΕΡΑΣΜΑΤΑ & ΣΥΣΤΑΣΕΙΣ")
    lines.append("-" * 78)
    vmin = elec.get("v_min", 14.0)
    sag_c = elec.get("sag_count", 0)
    if vmin <= 0.0:
        lines.append("  • Ηλεκτρικό Σύστημα: Δεν καταγράφηκαν δεδομένα τάσης στο OBD log (PID 0x42 N/A).")
    elif vmin < 11.5:
        lines.append("  • Ηλεκτρικό Σύστημα: ΚΡΙΣΙΜΗ ΒΥΘΙΣΗ (< 11.5V). Ελέγξτε άμεσα πόλους μπαταρίας, κύρια γείωση και δυναμό.")
    elif vmin < 12.0:
        lines.append("  • Ηλεκτρικό Σύστημα: ΒΥΘΙΣΗ ΤΑΣΗΣ (< 12.0V) υπό φορτίο στο ρελαντί. Συνιστάται έλεγχος μπαταρίας, ιμάντα και ρυθμιστή τάσης.")
    elif sag_c > 0:
        lines.append("  • Ηλεκτρικό Σύστημα: Ήπιες πτώσεις τάσης (< 13.3V) υπό ηλεκτρικό φορτίο.")
    else:
        lines.append("  • Ηλεκτρικό Σύστημα: ΑΡΙΣΤΟ. Σταθερή τάση φόρτισης, καμία βύθιση κάτω από 13.3V.")

    if fuel and fuel.get("idle") and abs(fuel["idle"]["avg_total"]) > 15:
        lines.append(f"  • Τροφοδοσία Καυσίμου: ΠΡΟΕΙΔΟΠΟΙΗΣΗ. Αυξημένο Total Trim ρελαντί ({fuel['idle']['avg_total']:+.1f}%). Ελέγξτε παροχή καυσίμου, αισθητήρα MAF ή μπεκ.")
    elif fuel and fuel.get("cruise") and abs(fuel["cruise"]["avg_total"]) > 15:
        lines.append(f"  • Τροφοδοσία Καυσίμου: ΠΡΟΕΙΔΟΠΟΙΗΣΗ. Αυξημένο Total Trim ταξιδιού ({fuel['cruise']['avg_total']:+.1f}%). Ελέγξτε πίεση βενζίνης ή αισθητήρα MAF.")
    else:
        lines.append("  • Τροφοδοσία Καυσίμου: ΦΥΣΙΟΛΟΓΙΚΗ. Fuel Trims εντός εργοστασιακών ορίων (±10%).")

    if pulls:
        max_idc = max(p.get("idc_pct", 0) for p in pulls)
        max_ps = max(p.get("est_ps", 0) for p in pulls)
        lines.append(f"  • Μπεκ & Ισχύς: Μέγιστο Duty Cycle {max_idc:.1f}% σε μέγιστη ισχύ ~{max_ps:.1f} PS. "
                     f"{'Επαρκές περιθώριο ασφαλείας (< 80%).' if max_idc < 80 else 'Προσοχή: Τα μπεκ πλησιάζουν στο μέγιστο όριο (> 80%).'}")

    lines.append("=" * 78)
    lines.append("                 Toyota Diagnostic Suite Pro - made with <3 by tsavman")
    lines.append("=" * 78)
    return "\n".join(lines)


def print_cli_summary(filepath, elec, fuel, gps_summary=None, gps_file=None):
    print("\n" + generate_report_text(filepath, elec, fuel, gps_summary, gps_file))


# ──────────────────────────────── In-App Report Viewer ───────────────────────────────

class InAppReportViewer(tk.Frame):
    def __init__(self, parent, filepath, records, elec, fuel, gps_summary=None, gps_file=None, vehicle_name=None, on_close=None):
        super().__init__(parent, bg="#0b1120")
        self.filepath = filepath
        self.records = records or []
        self.elec = elec or {}
        self.fuel = fuel or {}
        self.gps_summary = gps_summary or {}
        self.gps_file = gps_file
        self.vehicle_name = vehicle_name or "Toyota VVT-i"
        self.on_close = on_close

        self.build_ui()

    def build_ui(self):
        try:
            from toyota_i18n import t
        except Exception:
            def t(k, **kw):
                return k

        # 1. Header Frame
        hdr = tk.Frame(self, bg="#1e293b", padx=14, pady=10)
        hdr.pack(fill=tk.X, padx=10, pady=(8, 4))

        # Title & Meta Row
        r_top = tk.Frame(hdr, bg="#1e293b")
        r_top.pack(fill=tk.X)
        tk.Label(r_top, text=t("rep_hdr_title"), font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b").pack(side=tk.LEFT)

        pulls = self.fuel.get("wot_pulls", [])
        vmin = self.elec.get("v_min", 14.0)
        sag_count = self.elec.get("sag_count", 0)

        if vmin > 0 and (vmin < 12.0 or sag_count > 3):
            v_text = t("rep_v_danger")
            v_color = "#ef4444"
        elif sag_count > 0 or (self.fuel.get("idle") and abs(self.fuel["idle"]["avg_total"]) > 12):
            v_text = t("rep_v_warn")
            v_color = "#f59e0b"
        else:
            v_text = t("rep_v_ok")
            v_color = "#10b981"

        tk.Label(r_top, text=f"  {v_text}  ", font=("Segoe UI", 9, "bold"), fg="#ffffff", bg=v_color, padx=8, pady=2).pack(side=tk.RIGHT)

        meta_txt = t("rep_meta", veh=self.vehicle_name, file=os.path.basename(self.filepath) if self.filepath else 'N/A', n=len(self.records))
        if self.gps_file:
            meta_txt += f"  |  GPS: {os.path.basename(self.gps_file)}"
        tk.Label(hdr, text=meta_txt, font=("Segoe UI", 8), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(4, 0))

        # 2. KPI Summary Cards (4 Cards)
        cards_box = tk.Frame(self, bg="#0b1120")
        cards_box.pack(fill=tk.X, padx=10, pady=4)
        for c in range(4):
            cards_box.columnconfigure(c, weight=1)

        col_v = "#ef4444" if 0 < vmin < 12.0 else "#38bdf8"
        val_v = f"{vmin:.2f} V" if vmin > 0 else "N/A"
        self.create_card(cards_box, 0, t("rep_c_elec"), val_v,
                         t("rep_c_elec_s", vavg=self.elec.get('v_avg', 0), sags=sag_count), col_v)

        cr_trim = 0.0
        if self.fuel.get("cruise"):
            cr_trim = self.fuel["cruise"]["avg_total"]
        elif self.fuel.get("idle"):
            cr_trim = self.fuel["idle"]["avg_total"]
        ltft_val = self.fuel["cruise"]["avg_ltft"] if self.fuel.get("cruise") else (self.fuel["idle"]["avg_ltft"] if self.fuel.get("idle") else 0.0)
        stft_val = self.fuel["cruise"]["avg_stft"] if self.fuel.get("cruise") else (self.fuel["idle"]["avg_stft"] if self.fuel.get("idle") else 0.0)
        self.create_card(cards_box, 1, t("rep_c_fuel"), f"{cr_trim:+.2f} %",
                         f"LTFT: {ltft_val:+.1f}% | STFT: {stft_val:+.1f}%", "#fbbf24")

        max_ps = max([p.get("est_ps", 0) for p in pulls], default=0.0)
        max_maf = max([p.get("peak_maf", 0) for p in pulls], default=0.0)
        self.create_card(cards_box, 2, t("rep_c_pwr"), f"~{max_ps:.1f} PS",
                         f"{len(pulls)} WOT Pulls | Peak MAF: {max_maf:.1f} g/s", "#34d399")

        matched = self.gps_summary.get("matched_count", 0)
        if matched > 0:
            diff = self.gps_summary.get("avg_speed_diff", 0.0)
            self.create_card(cards_box, 3, t("rep_c_spd"), f"{diff:+.1f} km/h",
                             t("rep_c_spd_sync", n=matched), "#60a5fa")
        else:
            self.create_card(cards_box, 3, t("rep_c_spd"), t("rep_c_spd_no"),
                             t("rep_c_spd_no_s"), "#64748b")

        # 3. Notebook with In-App Tabs
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=(4, 6))

        self.tab_diag = tk.Frame(self.nb, bg="#0b1120")
        self.tab_charts = tk.Frame(self.nb, bg="#0b1120")
        self.tab_wot = tk.Frame(self.nb, bg="#0b1120")
        self.tab_events = tk.Frame(self.nb, bg="#0b1120")
        self.tab_raw = tk.Frame(self.nb, bg="#0b1120")

        self.nb.add(self.tab_diag, text=t("rep_t_diag"))
        self.nb.add(self.tab_charts, text=t("rep_t_charts"))
        self.nb.add(self.tab_wot, text=t("rep_t_wot", n=len(pulls)))
        event_count = len(self.elec.get("sag_events", [])) + len(self.elec.get("spike_events", []))
        self.nb.add(self.tab_events, text=t("rep_t_events", n=event_count))
        self.nb.add(self.tab_raw, text=t("rep_t_raw"))

        self.init_diag_tab()
        self.init_charts_tab()
        self.init_wot_tab()
        self.init_events_tab()
        self.init_raw_tab()

        # 4. Action Buttons Bar
        b_bar = tk.Frame(self, bg="#131e32", padx=12, pady=8, highlightbackground="#223554", highlightthickness=1)
        b_bar.pack(fill=tk.X, padx=10, pady=(0, 8))

        btn_exp = tk.Button(b_bar, text=t("rep_btn_exp"), font=("Segoe UI", 9, "bold"),
                            bg="#0284c7", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2",
                            command=self.on_export_txt)
        btn_exp.pack(side=tk.LEFT, padx=4)
        btn_exp.bind("<Enter>", lambda e: btn_exp.configure(bg="#0ea5e9"))
        btn_exp.bind("<Leave>", lambda e: btn_exp.configure(bg="#0284c7"))

        btn_cp = tk.Button(b_bar, text=t("rep_btn_cp"), font=("Segoe UI", 9, "bold"),
                           bg="#1e293b", fg="#f8fafc", padx=12, pady=4, relief="flat", cursor="hand2",
                           command=self.on_copy_txt)
        btn_cp.pack(side=tk.LEFT, padx=4)
        btn_cp.bind("<Enter>", lambda e: btn_cp.configure(bg="#334155"))
        btn_cp.bind("<Leave>", lambda e: btn_cp.configure(bg="#1e293b"))

        tk.Label(b_bar, text="made with ❤️ by tsavman", font=("Segoe UI", 9, "bold"), fg="#f43f5e", bg="#131e32").pack(side=tk.RIGHT, padx=12)

        if self.on_close:
            btn_cl = tk.Button(b_bar, text=t("rep_btn_close"), font=("Segoe UI", 9),
                               bg="#1e293b", fg="#94a3b8", padx=12, pady=4, relief="flat", cursor="hand2",
                               command=self.on_close)
            btn_cl.pack(side=tk.RIGHT, padx=4)
            btn_cl.bind("<Enter>", lambda e: btn_cl.configure(bg="#334155", fg="#ffffff"))
            btn_cl.bind("<Leave>", lambda e: btn_cl.configure(bg="#1e293b", fg="#94a3b8"))

        # Trigger charts redraw when switching to charts tab
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self.after(50, self.draw_all_charts))

    def create_card(self, parent, col, title, val, sub, color):
        f = tk.Frame(parent, bg="#131e32", padx=10, pady=8, highlightbackground="#223554", highlightthickness=1)
        f.grid(row=0, column=col, sticky="nsew", padx=3, pady=2)
        tk.Frame(f, bg=color, height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 4))
        tk.Label(f, text=title, font=("Segoe UI", 8, "bold"), fg="#94a3b8", bg="#131e32").pack(anchor="w")
        tk.Label(f, text=val, font=("Consolas", 16, "bold"), fg=color, bg="#131e32").pack(anchor="center", pady=2)
        tk.Label(f, text=sub, font=("Segoe UI", 8), fg="#64748b", bg="#131e32").pack(anchor="w")

    def init_diag_tab(self):
        f = tk.Frame(self.tab_diag, bg="#0f172a", padx=12, pady=10)
        f.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        txt = tk.Text(f, bg="#0f172a", fg="#f8fafc", font=("Consolas", 9), wrap=tk.WORD, relief="flat", padx=8, pady=8)
        sb = ttk.Scrollbar(f, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        txt.tag_configure("h1", font=("Segoe UI", 11, "bold"), foreground="#38bdf8")
        txt.tag_configure("h2", font=("Segoe UI", 10, "bold"), foreground="#34d399")
        txt.tag_configure("warn", font=("Segoe UI", 9, "bold"), foreground="#fbbf24")
        txt.tag_configure("alert", font=("Segoe UI", 9, "bold"), foreground="#f87171")
        txt.tag_configure("ok", font=("Segoe UI", 9, "bold"), foreground="#34d399")
        txt.tag_configure("norm", font=("Segoe UI", 9), foreground="#cbd5e1")

        rep = generate_report_text(self.filepath, self.elec, self.fuel, self.gps_summary, self.gps_file, self.vehicle_name)
        for line in rep.split("\n"):
            if line.startswith("=") or line.startswith("-"):
                txt.insert(tk.END, line + "\n", "norm")
            elif "ΔΙΑΓΝΩΣΤΙΚΗ ΕΚΘΕΣΗ" in line:
                txt.insert(tk.END, line + "\n", "h1")
            elif line.strip().startswith("[") and "]" in line:
                txt.insert(tk.END, "\n" + line + "\n", "h2")
            elif "ΚΡΙΣΙΜΗ ΒΥΘΙΣΗ" in line or "ΠΡΟΣΟΧΗ" in line or "SPIKE" in line:
                txt.insert(tk.END, line + "\n", "alert")
            elif "ΠΡΟΕΙΔΟΠΟΙΗΣΗ" in line or "ΒΥΘΙΣΗ ΤΑΣΗΣ" in line or "ΠΤΩΣΗ" in line:
                txt.insert(tk.END, line + "\n", "warn")
            elif "ΑΡΙΣΤΟ" in line or "ΦΥΣΙΟΛΟΓΙΚΗ" in line or "Επαρκές" in line:
                txt.insert(tk.END, line + "\n", "ok")
            else:
                txt.insert(tk.END, line + "\n", "norm")
        txt.configure(state=tk.DISABLED)

    def init_charts_tab(self):
        # Scrollable chart area: each plot keeps a readable minimum height instead of
        # being squeezed into ~100 px when the report viewer is embedded in a short window.
        host = tk.Frame(self.tab_charts, bg="#0b1120")
        host.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(host, bg="#0b1120", highlightthickness=0, bd=0, takefocus=0)
        vbar = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vbar.pack(side=tk.RIGHT, fill=tk.Y)

        f = tk.Frame(canvas, bg="#0b1120", padx=6, pady=4)
        window = canvas.create_window((0, 0), window=f, anchor="nw")

        min_chart_h = 210
        min_total_h = min_chart_h * 3 + 24

        def _sync(_event=None):
            canvas.itemconfigure(window, width=canvas.winfo_width(),
                                 height=max(canvas.winfo_height(), min_total_h))
            canvas.configure(scrollregion=canvas.bbox("all"))

        canvas.bind("<Configure>", _sync)
        f.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        self._charts_canvas = canvas
        self.after_idle(_sync)

        for r in range(3):
            f.rowconfigure(r, weight=1, minsize=min_chart_h)
        f.columnconfigure(0, weight=1)

        c1_box = tk.Frame(f, bg="#1e293b", padx=6, pady=4)
        c1_box.grid(row=0, column=0, sticky="nsew", pady=2)
        tk.Label(c1_box, text="⚡ ΤΑΣΗ ECU & ΜΠΑΤΑΡΙΑΣ (V) [Κόκκινη Γραμμή Ασφαλείας 12.0V]",
                 font=("Segoe UI", 8, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w")
        self.cv_volt = tk.Canvas(c1_box, bg="#0f172a", highlightthickness=0, height=130)
        self.cv_volt.pack(fill=tk.BOTH, expand=True)

        c2_box = tk.Frame(f, bg="#1e293b", padx=6, pady=4)
        c2_box.grid(row=1, column=0, sticky="nsew", pady=2)
        tk.Label(c2_box, text="⛽ FUEL TRIMS (% STFT / LTFT με Όρια ±10% & ±20%) & ΣΤΡΟΦΕΣ ΚΙΝΗΤΗΡΑ (RPM)",
                 font=("Segoe UI", 8, "bold"), fg="#fbbf24", bg="#1e293b").pack(anchor="w")
        self.cv_trim = tk.Canvas(c2_box, bg="#0f172a", highlightthickness=0, height=130)
        self.cv_trim.pack(fill=tk.BOTH, expand=True)

        c3_box = tk.Frame(f, bg="#1e293b", padx=6, pady=4)
        c3_box.grid(row=2, column=0, sticky="nsew", pady=2)
        tk.Label(c3_box, text="🏎️ ΕΚΤΙΜΩΜΕΝΗ ΙΠΠΟΔΥΝΑΜΗ (PS) & DUTY CYCLE ΜΠΕΚ (IDC % με Όριο Ασφαλείας 80%)",
                 font=("Segoe UI", 8, "bold"), fg="#34d399", bg="#1e293b").pack(anchor="w")
        self.cv_power = tk.Canvas(c3_box, bg="#0f172a", highlightthickness=0, height=130)
        self.cv_power.pack(fill=tk.BOTH, expand=True)

        self.cv_volt.bind("<Configure>", lambda e: self.draw_voltage_chart())
        self.cv_trim.bind("<Configure>", lambda e: self.draw_trim_chart())
        self.cv_power.bind("<Configure>", lambda e: self.draw_power_chart())

        self._bind_chart_wheel(f, canvas)

    def _bind_chart_wheel(self, widget, canvas):
        """Mouse-wheel scrolling for the chart area (labels, boxes and canvases included)."""
        def _on_wheel(event):
            bbox = canvas.bbox("all")
            if not bbox or canvas.winfo_height() >= bbox[3]:
                return "break"
            if abs(event.delta) >= 120:
                step = int(-event.delta / 120) * 3
            else:
                step = -1 if event.delta > 0 else 1
            canvas.yview_scroll(step, "units")
            return "break"

        widget.bind("<MouseWheel>", _on_wheel, add="+")
        for child in widget.winfo_children():
            self._bind_chart_wheel(child, canvas)

    def draw_all_charts(self):
        self.draw_voltage_chart()
        self.draw_trim_chart()
        self.draw_power_chart()

    def draw_voltage_chart(self):
        cv = self.cv_volt
        w = cv.winfo_width()
        h = cv.winfo_height()
        if w < 50 or h < 40:
            return
        cv.delete("all")

        pad_l, pad_r, pad_t, pad_b = 45, 20, 22, 20
        pw = w - pad_l - pad_r
        ph = h - pad_t - pad_b
        if pw <= 10 or ph <= 10:
            return

        v_min_scale, v_max_scale = 10.0, 16.0
        v_range = v_max_scale - v_min_scale

        def v_to_y(val):
            norm = (val - v_min_scale) / v_range
            return pad_t + ph - int(norm * ph)

        for vg in (11.0, 12.0, 13.0, 13.3, 14.0, 14.2, OVERVOLT_V):
            y = v_to_y(vg)
            col = "#1e293b"
            dash = ()
            if vg == 12.0:
                col = "#ef4444"
                dash = (3, 3)
            elif vg == 13.3:
                col = "#f59e0b"
                dash = (2, 2)
            elif vg == 14.2:
                col = "#10b981"
                dash = (2, 2)
            elif vg == OVERVOLT_V:
                col = "#f87171"
                dash = (2, 2)

            cv.create_line(pad_l, y, pad_l + pw, y, fill=col, dash=dash)
            cv.create_text(pad_l - 6, y, text=f"{vg:.1f}V", fill="#64748b", font=("Segoe UI", 7), anchor="e")

        recs = self._downsample(self.records, max(300, pw))
        n_recs = len(recs)
        if n_recs > 1:
            dx = pw / (n_recs - 1)
            seg = []
            for i, r in enumerate(recs):
                val = r.get("ecu_volt")
                if val and val > 0:
                    seg.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, v_to_y(val)))])
                else:
                    if len(seg) >= 4:
                        cv.create_line(seg, fill="#38bdf8", width=2, smooth=True)
                    seg = []
            if len(seg) >= 4:
                cv.create_line(seg, fill="#38bdf8", width=2, smooth=True)

        gps_pts = [r.get("gps_volt") for r in recs]
        has_gps = any(v and v > 0 for v in gps_pts)
        if has_gps and n_recs > 1:
            dx = pw / (n_recs - 1)
            pts_g = []
            for i, val in enumerate(gps_pts):
                if val and val > 0:
                    pts_g.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, v_to_y(val)))])
                else:
                    if len(pts_g) >= 4:
                        cv.create_line(pts_g, fill="#34d399", width=2, smooth=True)
                    pts_g = []
            if len(pts_g) >= 4:
                cv.create_line(pts_g, fill="#34d399", width=2, smooth=True)

        cv.create_line(pad_l + 10, 10, pad_l + 25, 10, fill="#38bdf8", width=2)
        cv.create_text(pad_l + 30, 10, text="Τάση ECU (OBD)", fill="#38bdf8", font=("Segoe UI", 7, "bold"), anchor="w")
        if has_gps:
            cv.create_line(pad_l + 130, 10, pad_l + 145, 10, fill="#34d399", width=2)
            cv.create_text(pad_l + 150, 10, text="Τάση Μπαταρίας (GPS)", fill="#34d399", font=("Segoe UI", 7, "bold"), anchor="w")
        cv.create_line(pad_l + 270, 10, pad_l + 285, 10, fill="#ef4444", width=2, dash=(3, 3))
        cv.create_text(pad_l + 290, 10, text="Όριο 12.0V", fill="#ef4444", font=("Segoe UI", 7), anchor="w")

    def draw_trim_chart(self):
        cv = self.cv_trim
        w = cv.winfo_width()
        h = cv.winfo_height()
        if w < 50 or h < 40:
            return
        cv.delete("all")

        pad_l, pad_r, pad_t, pad_b = 45, 20, 22, 20
        pw = w - pad_l - pad_r
        ph = h - pad_t - pad_b
        if pw <= 10 or ph <= 10:
            return

        def trim_to_y(val):
            norm = (val - (-25.0)) / 50.0
            return pad_t + ph - int(norm * ph)

        for tg in (-20.0, -10.0, 0.0, 10.0, 20.0):
            y = trim_to_y(tg)
            col = "#ef4444" if abs(tg) == 20 else ("#10b981" if abs(tg) == 10 else "#334155")
            dash = (3, 3) if abs(tg) in (10, 20) else ()
            cv.create_line(pad_l, y, pad_l + pw, y, fill=col, dash=dash)
            cv.create_text(pad_l - 6, y, text=f"{tg:+.0f}%", fill="#64748b", font=("Segoe UI", 7), anchor="e")

        recs = self._downsample(self.records, max(300, pw))
        rpms = [r.get("rpm", 0) for r in recs]
        if len(rpms) > 1:
            dx = pw / max(len(rpms) - 1, 1)
            pts_rpm = []
            for i, r_val in enumerate(rpms):
                y_r = pad_t + ph - int((r_val / 6500.0) * ph)
                pts_rpm.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, y_r))])
            cv.create_line(pts_rpm, fill="#065f46", width=1, smooth=True)

        stfts = [r.get("stft_pct", 0.0) for r in recs]
        if len(stfts) > 1:
            dx = pw / max(len(stfts) - 1, 1)
            pts_s = []
            for i, s_val in enumerate(stfts):
                pts_s.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, trim_to_y(s_val)))])
            cv.create_line(pts_s, fill="#38bdf8", width=1, smooth=True)

        ltfts = [r.get("ltft_pct", 0.0) for r in recs]
        if len(ltfts) > 1:
            dx = pw / max(len(ltfts) - 1, 1)
            pts_l = []
            for i, l_val in enumerate(ltfts):
                pts_l.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, trim_to_y(l_val)))])
            cv.create_line(pts_l, fill="#fbbf24", width=2, smooth=True)

        cv.create_line(pad_l + 10, 10, pad_l + 25, 10, fill="#38bdf8", width=1)
        cv.create_text(pad_l + 30, 10, text="STFT (%)", fill="#38bdf8", font=("Segoe UI", 7, "bold"), anchor="w")
        cv.create_line(pad_l + 90, 10, pad_l + 105, 10, fill="#fbbf24", width=2)
        cv.create_text(pad_l + 110, 10, text="LTFT (%)", fill="#fbbf24", font=("Segoe UI", 7, "bold"), anchor="w")
        cv.create_line(pad_l + 170, 10, pad_l + 185, 10, fill="#065f46", width=1)
        cv.create_text(pad_l + 190, 10, text="RPM / 6500", fill="#10b981", font=("Segoe UI", 7), anchor="w")

    @staticmethod
    def _downsample(items, max_pts=450):
        n = len(items)
        if n <= max_pts or max_pts <= 1:
            return items
        step = max(1, n // max_pts)
        sampled = items[::step]
        if sampled[-1] is not items[-1] and len(sampled) < max_pts + 1:
            sampled.append(items[-1])
        return sampled

    def draw_power_chart(self):
        cv = self.cv_power
        w = cv.winfo_width()
        h = cv.winfo_height()
        if w < 50 or h < 40:
            return
        cv.delete("all")

        pad_l, pad_r, pad_t, pad_b = 45, 45, 22, 20
        pw = w - pad_l - pad_r
        ph = h - pad_t - pad_b
        if pw <= 10 or ph <= 10:
            return

        for ps_g in (40, 80, 120, 160):
            y = pad_t + ph - int((ps_g / 160.0) * ph)
            cv.create_line(pad_l, y, pad_l + pw, y, fill="#1e293b")
            cv.create_text(pad_l - 6, y, text=f"{ps_g}PS", fill="#c084fc", font=("Segoe UI", 7), anchor="e")

        for idc_g in (25, 50, 75, 80, 100):
            y = pad_t + ph - int((idc_g / 100.0) * ph)
            if idc_g == 80:
                cv.create_line(pad_l, y, pad_l + pw, y, fill="#ef4444", dash=(3, 3))
            cv.create_text(pad_l + pw + 6, y, text=f"{idc_g}%", fill="#f87171" if idc_g == 80 else "#facc15", font=("Segoe UI", 7), anchor="w")

        recs = self._downsample(self.records, max(300, pw))
        ps_pts = [round(r.get("maf_gs", 0.0) * 1.30, 1) for r in recs]
        inj_cc_cv = float((self.fuel or {}).get("injector_cc") or 190.0)
        idc_pts = []
        for r in recs:
            rpm_v = r.get("rpm", 0)
            maf_v = r.get("maf_gs", 0.0)
            if rpm_v > 400 and maf_v > 0:
                f_cc = ((maf_v / 12.5) * 1.0234 * 60.0 / 0.745) / 4.0
                t_cyc = (120.0 / rpm_v) * 1000.0
                pw_v = ((f_cc / inj_cc_cv) * t_cyc) + 0.75
                idc_pts.append(round(min(100.0, (pw_v / t_cyc) * 100.0), 1))
            else:
                idc_pts.append(0.0)

        if len(ps_pts) > 1:
            dx = pw / max(len(ps_pts) - 1, 1)
            pts_p = []
            for i, p_val in enumerate(ps_pts):
                y_p = pad_t + ph - int((p_val / 160.0) * ph)
                pts_p.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, y_p))])
            cv.create_line(pts_p, fill="#c084fc", width=2, smooth=True)

            pts_idc = []
            for i, idc_val in enumerate(idc_pts):
                y_i = pad_t + ph - int((idc_val / 100.0) * ph)
                pts_idc.extend([pad_l + int(i * dx), max(pad_t, min(pad_t + ph, y_i))])
            cv.create_line(pts_idc, fill="#facc15", width=2, smooth=True)

        cv.create_line(pad_l + 10, 10, pad_l + 25, 10, fill="#c084fc", width=2)
        cv.create_text(pad_l + 30, 10, text="Εκτιμώμενη Ισχύς (~PS)", fill="#c084fc", font=("Segoe UI", 7, "bold"), anchor="w")
        cv.create_line(pad_l + 170, 10, pad_l + 185, 10, fill="#facc15", width=2)
        cv.create_text(pad_l + 190, 10, text="Duty Cycle Μπεκ (IDC %)", fill="#facc15", font=("Segoe UI", 7, "bold"), anchor="w")
        cv.create_line(pad_l + 340, 10, pad_l + 355, 10, fill="#ef4444", width=2, dash=(3, 3))
        cv.create_text(pad_l + 360, 10, text="80% Όριο Ασφαλείας", fill="#ef4444", font=("Segoe UI", 7), anchor="w")

    def init_wot_tab(self):
        f = tk.Frame(self.tab_wot, bg="#0f172a", padx=8, pady=8)
        f.pack(fill=tk.BOTH, expand=True)

        cols = ("#", "start", "rpm_range", "maf", "ve", "ps", "torque", "pw", "idc")
        headers = ("#", "Ώρα", "Εύρος Στροφών", "Peak MAF (g/s)", "VE (%)", "Ισχύς (~PS)", "Ροπή (Nm)", "Μπεκ (ms)", "IDC (%)")

        tv = ttk.Treeview(f, columns=cols, show="headings", height=12)
        for c, h in zip(cols, headers):
            tv.heading(c, text=h)
            w = 50 if c == "#" else (100 if "rpm" in c else 85)
            tv.column(c, width=w, anchor="center")

        sb = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        pulls = self.fuel.get("wot_pulls", [])
        for idx, p in enumerate(pulls, 1):
            tv.insert("", tk.END, values=(
                idx,
                p.get("start_time", "")[11:19],
                p.get("rpm_range", ""),
                f"{p.get('peak_maf', 0):.1f}",
                f"{p.get('ve_pct', 0):.1f}%",
                f"~{p.get('est_ps', 0):.1f} PS",
                f"{p.get('est_torque_nm', 0):.1f} Nm" if p.get("est_torque_nm") else "--",
                f"{p.get('pw_ms', 0):.2f} ms",
                f"{p.get('idc_pct', 0):.1f}%"
            ))

    def init_events_tab(self):
        f = tk.Frame(self.tab_events, bg="#0f172a", padx=8, pady=8)
        f.pack(fill=tk.BOTH, expand=True)

        cols = ("type", "start", "end", "volt", "rpm", "diag")
        headers = ("Τύπος", "Ώρα Έναρξης", "Ώρα Λήξης", "Τάση (V)", "Στροφές (RPM)", "Μηχανική Διάγνωση")

        tv = ttk.Treeview(f, columns=cols, show="headings", height=12)
        for c, h in zip(cols, headers):
            tv.heading(c, text=h)
            w = 80 if c in ("type", "volt", "rpm") else (100 if "start" in c or "end" in c else 250)
            tv.column(c, width=w, anchor="w" if c == "diag" else "center")

        sb = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        for s in self.elec.get("sag_events", []):
            tv.insert("", tk.END, values=(
                "ΠΤΩΣΗ",
                s.get("start", "")[11:19],
                s.get("end", "")[11:19],
                f"{s.get('v_min', 0):.2f} V",
                f"{int(s.get('avg_rpm', 0))}",
                s.get("diagnosis", "")
            ))

        for sp in self.elec.get("spike_events", []):
            tv.insert("", tk.END, values=(
                "ΥΠΕΡΤΑΣΗ",
                sp.get("start", "")[11:19],
                sp.get("start", "")[11:19],
                f"{sp.get('v_max', 0):.2f} V",
                f"{int(sp.get('avg_rpm', 0))}",
                sp.get("diagnosis", "")
            ))

    def init_raw_tab(self):
        f = tk.Frame(self.tab_raw, bg="#0f172a", padx=10, pady=8)
        f.pack(fill=tk.BOTH, expand=True)

        txt = tk.Text(f, bg="#0f172a", fg="#f8fafc", font=("Consolas", 9), wrap=tk.WORD, relief="flat", padx=8, pady=8)
        sb = ttk.Scrollbar(f, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        rep = generate_report_text(self.filepath, self.elec, self.fuel, self.gps_summary, self.gps_file, self.vehicle_name)
        txt.insert(tk.END, rep)
        txt.configure(state=tk.DISABLED)

    def on_export_txt(self):
        default_name = f"toyota_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        out = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=default_name,
                                           filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")])
        if out:
            rep = generate_report_text(self.filepath, self.elec, self.fuel, self.gps_summary, self.gps_file, self.vehicle_name)
            with open(out, "w", encoding="utf-8") as f:
                f.write(rep)
            messagebox.showinfo("Εξαγωγή", f"Η αναφορά αποθηκεύτηκε επιτυχώς στο:\n{out}")

    def on_copy_txt(self):
        rep = generate_report_text(self.filepath, self.elec, self.fuel, self.gps_summary, self.gps_file, self.vehicle_name)
        self.clipboard_clear()
        self.clipboard_append(rep)
        messagebox.showinfo("Αντιγραφή", "Η πλήρης αναφορά αντιγράφηκε στο Πρόχειρο (Clipboard)!")


def show_in_app_report_window(filepath, records, elec, fuel, gps_summary=None, gps_file=None, vehicle_name=None, parent=None):
    """
    Εμφανίζει την πλήρη αναφορά εντός της εφαρμογής (In-App Report Viewer).
    Αν δοθεί parent (π.χ. toyota_studio), ανοίγει Toplevel παράθυρο.
    Αν είναι αυτόνομη εκτέλεση, δημιουργεί Tk root window.
    """
    is_standalone = parent is None
    if is_standalone:
        root = tk.Tk()
        top = root
    else:
        top = tk.Toplevel(parent)

    top.title("📊 Toyota Diagnostic Suite Pro - Διαγνωστική Έκθεση & Ανάλυση Τηλεμετρίας")
    top.geometry("1060x720")
    top.minsize(850, 580)
    top.configure(bg="#0b1120")

    # Set icon if available
    base_dir = _resolve_analyzer_data_dir()
    ico = os.path.join(base_dir, "toyota_logo.ico")
    if not os.path.exists(ico):
        ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toyota_logo.ico")
    if os.path.exists(ico):
        try:
            top.iconbitmap(ico)
        except Exception:
            pass

    on_close = top.destroy
    viewer = InAppReportViewer(top, filepath, records, elec, fuel, gps_summary, gps_file, vehicle_name, on_close=on_close)
    viewer.pack(fill=tk.BOTH, expand=True)

    if is_standalone:
        root.mainloop()
    return top


def main():
    args = sys.argv[1:]
    target_gps = None

    if "--gps" in args:
        idx = args.index("--gps")
        if idx + 1 < len(args):
            target_gps = args[idx + 1]
            args = args[:idx] + args[idx + 2:]

    non_flags = [a for a in args if not a.startswith("--")]
    target_obd = non_flags[0] if non_flags else find_latest_log()

    # Έλεγχος αν δόθηκε απευθείας αρχείο GPS αντί για OBD
    if target_obd and is_gps_csv(target_obd):
        target_gps = target_obd
        target_obd = None

    if not target_obd and not target_gps:
        target_gps = find_matching_gps_log()

    if not target_obd:
        if target_gps and os.path.exists(target_gps):
            print(f"[+] Αυτόνομη ανάλυση GPS Tracking: {target_gps}")
            gps_records = load_fmb920_csv(target_gps)
            stats = analyze_gps_only(gps_records)
            print(f"  Απόσταση: {stats['total_dist_km']} km | Μέγιστη Ταχύτητα: {stats['max_speed']} km/h")
            print(f"  Τάση Μπαταρίας (FMB920): {stats['v_avg']}V (Min: {stats['v_min']}V, Max: {stats['v_max']}V)")
            html_file = generate_gps_only_html_report(target_gps, gps_records)
            print(f"[+] Αποθηκεύτηκε εφεδρική έκθεση GPS: {html_file}")
            return
        print("Δεν βρέθηκε αρχείο καταγραφής OBD ή GPS για ανάλυση.")
        return

    if not target_gps:
        target_gps = find_matching_gps_log(target_obd)

    records = load_obd_csv(target_obd)
    if not records:
        print(f"Το αρχείο {target_obd} είναι άδειο.")
        return

    gps_summary = None
    if target_gps and os.path.exists(target_gps):
        gps_records = load_fmb920_csv(target_gps)
        records, gps_summary = correlate_obd_and_gps(records, gps_records)

    elec = analyze_electrical(records, gps_summary)
    fuel = analyze_fuel_and_timing(records)

    print_cli_summary(target_obd, elec, fuel, gps_summary, target_gps)

    # Optional background HTML export (for archiving), but NEVER opens browser!
    html_file = generate_html_report(target_obd, records, elec, fuel, gps_summary, target_gps)
    if html_file:
        print(f"[+] Αποθηκεύτηκε εφεδρικό αρχείο HTML: {html_file}")

    # Display inside the application window (and optionally open HTML in browser if --open is passed)
    if "--open" in args and html_file and os.path.exists(html_file):
        try:
            webbrowser.open("file:///" + html_file.replace(os.sep, "/"))
        except Exception:
            pass
    if "--cli" not in args and "--no-gui" not in args:
        print("[+] Προβολή αναφοράς εντός της εφαρμογής (In-App Report Viewer)...")
        show_in_app_report_window(target_obd, records, elec, fuel, gps_summary, target_gps)


if __name__ == "__main__":
    main()
