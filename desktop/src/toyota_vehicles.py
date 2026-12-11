"""
Toyota Vehicle Profile Manager, Multi-Vehicle Registry & VIN Auto-Discovery Cross-Check
======================================================================================
Features:
- Multi-Vehicle Management: Stores and switches profiles in templates/vehicles_registry.json.
- Toyota VIN Decoder: Decodes WMI manufacturer, country, chassis/engine codes, model year.
- Cross-Check Engine: Validates live OBD-II/UDS VIN against active profile with smart switch/create prompts.
- Compatibility Mapping: Stores ECU category IDs for fast customization and sensor filtering.
"""

import os
import sys
import copy
import json
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any

# Map 10th character of VIN to Model Year (Toyota / ISO 3779 standard)
YEAR_CODES = {
    'X': 1999, 'Y': 2000,
    '1': 2001, '2': 2002, '3': 2003, '4': 2004, '5': 2005, '6': 2006, '7': 2007, '8': 2008, '9': 2009,
    'A': 2010, 'B': 2011, 'C': 2012, 'D': 2013, 'E': 2014, 'F': 2015, 'G': 2016, 'H': 2017, 'J': 2018,
    'K': 2019, 'L': 2020, 'M': 2021, 'N': 2022, 'P': 2023, 'R': 2024, 'S': 2025, 'T': 2026
}

# Known WMI (World Manufacturer Identifiers) for Toyota / Lexus
WMI_MAP = {
    "SB1": ("Toyota Motor Manufacturing UK (Burnaston)", "United Kingdom"),
    "JT1": ("Toyota Motor Corporation", "Japan"),
    "JT2": ("Toyota Motor Corporation", "Japan"),
    "JT3": ("Toyota Motor Corporation", "Japan"),
    "JT4": ("Toyota Motor Corporation", "Japan"),
    "JT5": ("Toyota Motor Corporation", "Japan"),
    "JT6": ("Lexus / Toyota Motor Corporation", "Japan"),
    "JT7": ("Toyota Motor Corporation", "Japan"),
    "JT8": ("Toyota Motor Corporation", "Japan"),
    "JTD": ("Toyota Motor Corporation", "Japan"),
    "JTE": ("Toyota Motor Corporation", "Japan"),
    "JTK": ("Toyota Motor Corporation", "Japan"),
    "JTN": ("Toyota Motor Corporation", "Japan"),
    "NMT": ("Toyota Motor Manufacturing Turkey (Sakarya)", "Turkey"),
    "NM0": ("Toyota Motor Manufacturing Turkey (Sakarya)", "Turkey"),
    "VNK": ("Toyota Motor Manufacturing France (Onnaing/Valenciennes)", "France"),
    "4T1": ("Toyota Motor Manufacturing Kentucky (TMMK)", "USA"),
    "4T3": ("Toyota Motor Manufacturing Kentucky (TMMK)", "USA"),
    "4T4": ("Toyota Motor Manufacturing Kentucky (TMMK)", "USA"),
    "5TD": ("Toyota Motor Manufacturing Indiana (TMMI)", "USA"),
    "5TF": ("Toyota Motor Manufacturing Texas (TMMTX)", "USA"),
    "2T1": ("Toyota Motor Manufacturing Canada (TMMC)", "Canada"),
    "2T2": ("Lexus / Toyota Motor Manufacturing Canada", "Canada"),
    "3TM": ("Toyota Motor Manufacturing de Baja California", "Mexico"),
    "AHT": ("Toyota South Africa Motors", "South Africa"),
    "MR0": ("Toyota Motor Thailand", "Thailand"),
    "LTV": ("FAW Toyota Motor", "China"),
    "LVG": ("GAC Toyota Motor", "China"),
}

# Known Chassis / Platform prefixes: (regex, model, generation, production_span, protocol)
CHASSIS_MAP = [
    # Corolla E120 (9th Gen, K-Line) - Pre-Facelift 2001-2003 / Facelift 2004-2007
    (re.compile(r"^(?:JTDK[MTRV]2[02368]|SB1(?:KT2|KM2|KV2|ER2|EU2|EZ2)|NMT(?:KM2|KT2|KV2|EZ2))|ZZE12[0-9]|CDE120|NDE120", re.I),
     "Corolla", "E120 (9th Gen)", "2001–2007 (Pre-Facelift 01–03 / Facelift 04–07)", "K-LINE"),
    # Corolla / Auris E150 (CAN)
    (re.compile(r"^(?:SB1(?:KV5|KM5|KW5|KC5|KD5|KE5|BZ5|EA|HE|ZE15)|NMT(?:KV5|KM5|ZE15))|ZRE15[0-9]|ADE150|NDE150", re.I),
     "Auris", "E150 (Gen 1)", "2006–2012 (Facelift 2010+)", "CAN"),
    # Auris E180 (Gen 2, CAN)
    (re.compile(r"^(?:SB1(?:EE|EJ|EK|KS3|MS3|KE3|ZS3|ZE18))|ZWE186|NRE18[0-9]|ADE186", re.I),
     "Auris", "E180 (Gen 2)", "2012–2018 (Facelift 2015+)", "CAN"),
    # Corolla E210 (12th Gen, CAN)
    (re.compile(r"^(?:SB1(?:ME|MF|ZG|K93|Z93|B93)|NMT(?:K93|KZ3))|ZWE211|MZEA12|ZRE21[0-9]", re.I),
     "Corolla", "E210 (12th Gen)", "2018–2026", "CAN"),
    # Yaris XP10 (Gen 1, K-Line)
    (re.compile(r"^(?:JTDKW1|VNK(?:KL|KV|KW)1[0-9])|SCP1[0-9]|NLP10", re.I),
     "Yaris", "XP10 (Gen 1)", "1999–2005 (Facelift 2003+)", "K-LINE"),
    # Yaris XP90 (Gen 2, CAN)
    (re.compile(r"^(?:VNKK[DHJ]9|VNK(?:KD|KH)2)|KSP90|SCP90|NSP90|NLP90", re.I),
     "Yaris", "XP90 (Gen 2)", "2005–2011 (Facelift 2009+)", "CAN"),
    # Yaris XP130 (Gen 3, CAN)
    (re.compile(r"^(?:VNKK[DTJ][0-9]|VNK(?:KD|KT)13)|NHP130|KSP130|NSP130|NLP130", re.I),
     "Yaris", "XP130 (Gen 3)", "2011–2020 (Facelift 2014/2017)", "CAN"),
    # Yaris XP210 (Gen 4, CAN)
    (re.compile(r"^(?:VNK(?:PA|PH|K[AB])|YARK)|MXPH1[0-9]|MXPA1[0-9]", re.I),
     "Yaris", "XP210 (Gen 4)", "2020–2026", "CAN"),
    # Aygo (CAN)
    (re.compile(r"^(?:JTDKG1)", re.I),
     "Aygo", "AB10/AB40", "2005–2021", "CAN"),
    # Prius XW20 / XW30 / XW50 (CAN)
    (re.compile(r"^(?:JTDKB20)|NHW20", re.I), "Prius", "XW20 (Gen 2)", "2003–2009", "CAN"),
    (re.compile(r"^(?:JTDKN3)|ZVW30|ZVW35", re.I), "Prius", "XW30 (Gen 3)", "2009–2015", "CAN"),
    (re.compile(r"^(?:JTDKA[RF])|ZVW5[0-9]", re.I), "Prius", "XW50 (Gen 4)", "2015–2022", "CAN"),
    # RAV4 XA30 / XA40 / XA50 (CAN)
    (re.compile(r"^(?:JTM[BDRWZ])|ACA3[0-9]|ALA3[0-9]|AVA4[0-9]|ALA4[0-9]|ZSA4[0-9]|AXAH5[0-9]|MXAA5[0-9]", re.I),
     "RAV4", "XA30/XA40/XA50", "2005–2026", "CAN"),
    # Avensis T250 (K-Line) / T270 (CAN)
    (re.compile(r"^(?:SB1B[LRS]5|SB1(?:BA|BL)7)|ZZT25[0-9]|AZT25[0-9]|CDT250", re.I),
     "Avensis", "T250", "2003–2008 (Facelift 2006+)", "K-LINE"),
    (re.compile(r"^(?:SB1(?:B[BDE]|E[BDE])7)|ZRT27[0-9]|ADT27[0-9]", re.I),
     "Avensis", "T270", "2009–2018", "CAN"),
    # C-HR (CAN)
    (re.compile(r"^(?:NMT(?:CH|CZ|K[HYZ][13B]))|ZYX10|NGX10|MAXH10", re.I),
     "C-HR", "AX10 (Gen 1)", "2016–2023", "CAN"),
    # Hilux (CAN)
    (re.compile(r"GUN12[0-9]|KUN2[0-9]", re.I),
     "Hilux", "AN120 / N70", "2005–2026", "CAN"),
]

# Known VDS-to-Engine mappings: (regex, engine_code, capacity_l, capacity_cc, display_text)
ENGINE_MAP = [
    (re.compile(r"^(?:JTDKM2[0268]E)", re.I),
     "4ZZ-FE", "1.4L", 1398, "4ZZ-FE 1.4L VVT-i (1,398 cc)"),
    (re.compile(r"^(?:SB1(?:KM2|KT2|KV2))", re.I),
     "4ZZ-FE / 3ZZ-FE", "1.4L / 1.6L", None, "4ZZ-FE 1.4L or 3ZZ-FE 1.6L VVT-i"),
    (re.compile(r"^(?:JTDKB20|NHW20)", re.I),
     "1NZ-FXE", "1.5L", 1497, "1NZ-FXE 1.5L Hybrid (1,497 cc)"),
    (re.compile(r"^(?:JTDKN3|ZVW30)", re.I),
     "2ZR-FXE", "1.8L", 1798, "2ZR-FXE 1.8L Hybrid (1,798 cc)"),
    (re.compile(r"^(?:VNKKD3)", re.I),
     "1NZ-FXE", "1.5L", 1497, "1NZ-FXE 1.5L Hybrid (1,497 cc)"),
    (re.compile(r"^(?:JTDKG1)", re.I),
     "1KR-FE", "1.0L", 998, "1KR-FE 1.0L (998 cc)"),
]


def decode_vin(vin: str) -> Dict[str, Any]:
    """
    Αποκωδικοποιεί έναν 17-ψήφιο αριθμό πλαισίου (VIN) οχήματος Toyota.
    """
    clean_vin = re.sub(r"[^A-HJ-NPR-Z0-9]", "", vin.strip().upper())
    if len(clean_vin) != 17:
        return {
            "valid": False,
            "vin": clean_vin,
            "error": f"Invalid VIN length ({len(clean_vin)} instead of 17 characters)."
        }

    wmi = clean_vin[0:3]
    vds = clean_vin[3:9]
    year_char = clean_vin[9]
    plant_char = clean_vin[10]
    serial = clean_vin[11:17]

    manufacturer, country = WMI_MAP.get(wmi, ("Toyota / Lexus", "Unknown"))
    exact_year = YEAR_CODES.get(year_char) if year_char != "0" else None

    detected_model = "Toyota Unknown"
    detected_gen = ""
    year_range = ""
    suggested_protocol = "CAN" if (isinstance(exact_year, int) and exact_year >= 2005) else "K-LINE"

    for pattern, model_name, gen_name, span, proto in CHASSIS_MAP:
        if pattern.search(clean_vin):
            detected_model = model_name
            detected_gen = gen_name
            year_range = span
            suggested_protocol = proto
            break

    if isinstance(exact_year, int):
        model_year = exact_year
    elif year_range:
        model_year = f"{year_range} (EU VIN: pos 10=0)" if year_char == "0" else year_range
    elif year_char == "0":
        model_year = "EU/JP (pos 10=0; check EPC)"
    else:
        model_year = "Unknown"

    engine_code = ""
    engine_capacity = ""
    engine_cc = None
    detected_engine = ""
    for pat, e_code, e_cap, e_cc, e_disp in ENGINE_MAP:
        if pat.search(clean_vin):
            engine_code = e_code
            engine_capacity = e_cap
            engine_cc = e_cc
            detected_engine = e_disp
            break

    return {
        "valid": True,
        "vin": clean_vin,
        "wmi": wmi,
        "manufacturer": manufacturer,
        "country": country,
        "model_year": model_year,
        "year_range": year_range,
        "plant": plant_char,
        "serial": serial,
        "detected_model": detected_model,
        "detected_generation": detected_gen,
        "detected_engine": detected_engine,
        "engine_code": engine_code,
        "engine_capacity": engine_capacity,
        "engine_cc": engine_cc,
        "suggested_protocol": suggested_protocol
    }


def get_registry_path() -> str:
    """Επιστρέφει τη διαδρομή του αρχείου templates/vehicles_registry.json."""
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.join(os.path.dirname(sys.executable), "templates"))
    # Repository layout: desktop/src -> root/data/templates & desktop/templates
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
        fp = os.path.join(tdir, "vehicles_registry.json")
        if os.path.isfile(fp):
            return fp
    tdir = candidates[0] if candidates else os.path.join(here, "templates")
    os.makedirs(tdir, exist_ok=True)
    return os.path.join(tdir, "vehicles_registry.json")


class VehicleRegistry:
    """Διαχειριστής μητρώου πολλαπλών οχημάτων χρήστη."""

    DEFAULT_PROFILES: List[Dict[str, Any]] = []

    UNCONFIGURED_VEHICLE: Dict[str, Any] = {
        "id": "",
        "name": "",
        "model": "",
        "generation": "",
        "engine": "",
        "engine_cc": None,
        "injector_cc": None,
        "year": "",
        "vehicle_type": None,
        "vin": "",
        "protocol": "AUTO",
        "adapter_preference": "xhorse",
        "installed_categories": [],
        "capabilities": None,
    }

    def __init__(self, filepath: Optional[str] = None):
        self.filepath = filepath or get_registry_path()
        self.active_id: str = ""
        self.vehicles: List[Dict[str, Any]] = []
        self.load()

    def load(self):
        """Φορτώνει το μητρώο οχημάτων από το JSON αρχείο."""
        if os.path.isfile(self.filepath):
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.active_id = data.get("active_vehicle_id", "")
                    loaded = data.get("vehicles", [])
                    self.vehicles = loaded if isinstance(loaded, list) else []
                    return
            except Exception as e:
                print(f"[VehicleRegistry] Σφάλμα ανάγνωσης {self.filepath}: {e}")
                # Never write over a corrupt file: keep it for recovery and start empty in memory.
                self._quarantine_corrupt_file()
                self.vehicles = []
                self.active_id = ""
                return

        # Ξεκινά κενό χωρίς προεπιλεγμένο όχημα — ο χρήστης θα επιλέξει μοντέλο ή VIN
        self.vehicles = []
        self.active_id = ""

    def _quarantine_corrupt_file(self):
        """Rename an unreadable registry to *.corrupt-<timestamp> instead of overwriting it."""
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = f"{self.filepath}.corrupt-{stamp}"
            os.replace(self.filepath, backup)
            print(f"[VehicleRegistry] Το κατεστραμμένο αρχείο μετονομάστηκε σε {backup}")
        except Exception as e:
            print(f"[VehicleRegistry] Αδυναμία δημιουργίας αντιγράφου ασφαλείας: {e}")

    def has_configured_vehicle(self) -> bool:
        """Επιστρέφει True αν υπάρχει τουλάχιστον ένα αποθηκευμένο όχημα χρήστη."""
        if not self.vehicles:
            return False
        if self.active_id and any(v.get("id") == self.active_id for v in self.vehicles):
            return True
        return bool(self.vehicles[0].get("id"))

    def save(self):
        """Αποθηκεύει το μητρώο οχημάτων στο JSON αρχείο (ατομικά, χωρίς truncate)."""
        tmp_path = self.filepath + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.filepath), exist_ok=True)
            data = {
                "version": "2.0",
                "active_vehicle_id": self.active_id,
                "vehicles": self.vehicles,
                "last_updated": datetime.now().isoformat()
            }
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.filepath)
        except Exception as e:
            print(f"[VehicleRegistry] Σφάλμα αποθήκευσης {self.filepath}: {e}")
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass

    def get_all(self) -> List[Dict[str, Any]]:
        return self.vehicles

    def get_active(self) -> Dict[str, Any]:
        """Επιστρέφει το ενεργό προφίλ οχήματος ή κενό placeholder αν δεν έχει επιλεγεί."""
        for v in self.vehicles:
            if v.get("id") == self.active_id:
                return v
        if self.vehicles:
            return self.vehicles[0]
        return copy.deepcopy(self.UNCONFIGURED_VEHICLE)

    def set_active(self, vehicle_id: str) -> bool:
        """Ορίζει το ενεργό όχημα."""
        for v in self.vehicles:
            if v["id"] == vehicle_id:
                self.active_id = vehicle_id
                self.save()
                return True
        return False

    def add_or_update(self, profile: Dict[str, Any]) -> str:
        """Προσθέτει νέο όχημα ή ενημερώνει υπάρχον διατηρώντας τα αποθηκευμένα capabilities."""
        merged = dict(profile)
        vid = merged.get("id") or f"vehicle_{int(datetime.now().timestamp())}"
        merged["id"] = vid

        found = False
        for i, v in enumerate(self.vehicles):
            if v.get("id") == vid:
                if merged.get("capabilities") is None and v.get("capabilities"):
                    merged["capabilities"] = v["capabilities"]
                if "installed_categories" not in merged and v.get("installed_categories"):
                    merged["installed_categories"] = v["installed_categories"]
                self.vehicles[i] = merged
                found = True
                break
        if not found:
            self.vehicles.append(merged)

        self.save()
        return vid

    def delete(self, vehicle_id: str) -> bool:
        """Διαγράφει ένα προφίλ οχήματος."""
        before = len(self.vehicles)
        self.vehicles = [v for v in self.vehicles if v.get("id") != vehicle_id]
        if len(self.vehicles) == before:
            return False
        if self.active_id == vehicle_id:
            self.active_id = self.vehicles[0]["id"] if self.vehicles else ""
        self.save()
        return True

    def cross_check_vin(self, live_vin: str) -> Dict[str, Any]:
        """
        Διασταύρωση του αναγνωσθέντος VIN από το OBD με το ενεργό προφίλ:
        Επιστρέφει:
        - status: 'MATCH', 'MATCH_VIN_UPDATED', 'SWITCH_EXISTING', 'NEW_VEHICLE'
        - message: Επεξηγηματικό μήνυμα στα ελληνικά
        - detected_info: Αποκωδικοποιημένα στοιχεία VIN
        - suggested_vehicle_id: ID προτεινόμενου οχήματος (αν βρεθεί άλλο)
        """
        decoded = decode_vin(live_vin)
        if not decoded.get("valid"):
            return {
                "status": "INVALID_VIN",
                "message": decoded.get("error", "Μη έγκυρο VIN."),
                "detected_info": decoded
            }

        vin_clean = decoded["vin"]
        active = self.get_active()
        active_vin = active.get("vin", "").strip().upper()

        # 1. Απόλυτη ταύτιση με το αποθηκευμένο VIN του ενεργού προφίλ
        if active_vin and active_vin == vin_clean:
            return {
                "status": "MATCH",
                "message": f"Επιτυχής ταύτιση VIN: {vin_clean} με το ενεργό όχημα «{active['name']}».",
                "detected_info": decoded,
                "matched_vehicle": active
            }

        # 2. Το ενεργό προφίλ δεν είχε καταγεγραμμένο VIN, αλλά ταιριάζει το μοντέλο
        if not active_vin and active.get("id"):
            det_model = decoded.get("detected_model", "").upper()
            act_model = active.get("model", "").upper()
            if det_model and act_model and (det_model in act_model or act_model in det_model):
                active["vin"] = vin_clean
                self.save()
                return {
                    "status": "MATCH_VIN_UPDATED",
                    "message": f"Το VIN {vin_clean} αποθηκεύτηκε αυτόματα στο ενεργό προφίλ «{active['name']}».",
                    "detected_info": decoded,
                    "matched_vehicle": active
                }

        # 3. Έλεγχος αν το VIN ταιριάζει με κάποιο ΑΛΛΟ αποθηκευμένο όχημα του χρήστη
        for v in self.vehicles:
            if v["id"] != active["id"]:
                v_vin = v.get("vin", "").strip().upper()
                if v_vin and v_vin == vin_clean:
                    return {
                        "status": "SWITCH_EXISTING",
                        "message": (
                            f"ΠΡΟΣΟΧΗ: Το όχημα που συνδέθηκε (VIN: {vin_clean}) αντιστοιχεί στο προφίλ "
                            f"«{v['name']}», ενώ ενεργό είναι το «{active['name']}»!"
                        ),
                        "detected_info": decoded,
                        "suggested_vehicle": v
                    }

        # 4. Το συνδεδεμένο όχημα είναι εντελώς νέο / διαφορετικό
        return {
            "status": "NEW_VEHICLE",
            "message": (
                f"Εντοπίστηκε νέο όχημα (VIN: {vin_clean} - {decoded.get('detected_model')} "
                f"{decoded.get('detected_generation')}, {decoded.get('model_year')}). "
                f"Το ενεργό προφίλ είναι «{active['name']}»."
            ),
            "detected_info": decoded
        }

    def get_capabilities(self, vin: str = "") -> Optional[Dict[str, Any]]:
        """Επιστρέφει τις αποθηκευμένες δυνατότητες ECU για το VIN ή το ενεργό όχημα."""
        vin_clean = (vin or "").strip().upper()
        if vin_clean:
            for v in self.vehicles:
                if v.get("vin", "").strip().upper() == vin_clean:
                    return v.get("capabilities")
        return self.get_active().get("capabilities")

    def save_capabilities(self, capabilities: Dict[str, Any], vin: str = "") -> Optional[Dict[str, Any]]:
        """Δένει μόνιμα το αποτέλεσμα του πρώτου probe με το όχημα (μέσω VIN ή active_id)."""
        vin_clean = (vin or "").strip().upper()
        target = None

        if vin_clean:
            for v in self.vehicles:
                if v.get("vin", "").strip().upper() == vin_clean:
                    target = v
                    break

        if target is None:
            for v in self.vehicles:
                if v.get("id") == self.active_id:
                    target = v
                    break

        if target is None and self.vehicles:
            target = self.vehicles[0]

        if target is not None:
            if vin_clean and not target.get("vin"):
                target["vin"] = vin_clean
            target["capabilities"] = capabilities
            self.save()
        return target


def infer_engine_cc_from_text(engine_text: str) -> Optional[int]:
    """Εξάγει κυβισμό (cc) από περιγραφή κινητήρα (π.χ. '1,794 cc', '4ZZ-FE / 1ZZ 1.8L')."""
    txt = (engine_text or "").strip()
    if not txt:
        return None
    m_cc = re.search(r"(\d[\d,\.]{2,4})\s*cc\b", txt, re.I)
    if m_cc:
        try:
            val = int(re.sub(r"[^\d]", "", m_cc.group(1)))
            if 500 <= val <= 7000:
                return val
        except ValueError:
            pass

    liters_matches = [float(x) for x in re.findall(r"\b(\d\.\d)\s*L\b", txt, re.I)]
    single_l_cc = int(round(liters_matches[0] * 1000)) if len(liters_matches) == 1 else None

    upper = txt.upper()
    code_cc = {
        "4ZZ": 1398, "3ZZ": 1598, "1ZZ": 1794, "2ZZ": 1796,
        "1KR": 998, "1NZ": 1497, "2NZ": 1299, "1ZR": 1598, "2ZR": 1798,
    }
    matched_ccs = [cc for code, cc in code_cc.items() if code in upper]

    if single_l_cc is not None:
        for cc in matched_ccs:
            if abs(cc - single_l_cc) <= 100:
                return cc
        return single_l_cc

    if matched_ccs:
        return matched_ccs[0]
    return None


def get_profile_fuel_specs(profile: Optional[Dict[str, Any]]) -> Tuple[int, float]:
    """Επιστρέφει (engine_cc, injector_cc) για το προφίλ με ασφαλή defaults (1794 cc, 190 cc/min)."""
    prof = profile or {}
    eng_cc = None
    try:
        v_cc = prof.get("engine_cc")
        if v_cc is not None and str(v_cc).strip() != "":
            parsed = int(round(float(v_cc)))
            if 500 <= parsed <= 7000:
                eng_cc = parsed
    except (TypeError, ValueError):
        pass
    if eng_cc is None:
        eng_cc = infer_engine_cc_from_text(prof.get("engine", "")) or 1794

    inj_cc = 190.0
    try:
        v_inj = prof.get("injector_cc")
        if v_inj is not None and str(v_inj).strip() != "":
            parsed_inj = float(v_inj)
            if 50.0 <= parsed_inj <= 2000.0:
                inj_cc = parsed_inj
    except (TypeError, ValueError):
        pass
    return eng_cc, inj_cc


# Singleton instance
_registry_instance = None

def get_vehicle_registry() -> VehicleRegistry:
    global _registry_instance
    if _registry_instance is None:
        _registry_instance = VehicleRegistry()
    return _registry_instance
