"""
Toyota Factory Diagnostic Catalog Interface (catalog.sqlite)
============================================================
Provides fast access to the official Toyota Techstream / GTS database (344MB):
- Vehicles, generations, and vehicle ECU install topologies.
- ECU definitions (Engine, Hybrid, ABS, EMPS, SRS, Body, Gateway, Meter, etc.).
- Vehicle Customizations (Group, Items, Bitfields, Valid Choices) filtered by vehicle compatibility.
- Data List PIDs/DIDs with exact formulas, bit offsets, scaling factors and units.
- Full Diagnostic Trouble Codes (DTCs) with descriptions and freeze frame layouts.
- Active Actuator Tests with parameter ranges and commands.
- Built-in GitHub LFS Downloader with chunked streaming, progress callbacks and cancel support.
"""

import os
import sys
import json
import sqlite3
import time
import hashlib
import zipfile
import shutil
import threading
from typing import Dict, List, Optional, Tuple, Any, Callable

import toyota_updater

CATALOG_SHA256 = "ff09ef63a171bf7c8386435bf9f83c4a7b84af28aa605733423244060eee1091"
CATALOG_LFS_OID = CATALOG_SHA256
CATALOG_LFS_SIZE = 344793088
CATALOG_ASSET_NAME = "catalog.sqlite"
# The catalog is published by its author; this project does not redistribute it.
# Public Git LFS download: no GitHub API call, no token.
CATALOG_UPSTREAM_REPO = "kaikozlov/toyota-diagnostics"
CATALOG_URL = (
    f"https://media.githubusercontent.com/media/{CATALOG_UPSTREAM_REPO}/main/catalog/{CATALOG_ASSET_NAME}"
)


def get_base_dir() -> str:
    """Επιστρέφει τον βασικό φάκελο της εφαρμογής."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_catalog_db() -> Optional[str]:
    """Εντοπίζει τη βάση catalog.sqlite αν υπάρχει ήδη τοπικά."""
    env_path = os.environ.get("TOYO_CATALOG", "").strip()
    if env_path and os.path.isfile(env_path) and os.path.getsize(env_path) > 1000000:
        return env_path

    base = get_base_dir()
    roots = []
    # Only walk up from the application directory: using os.getcwd() could pick
    # up an unrelated catalog.sqlite when the EXE is launched from another app's folder.
    for seed in (base,):
        cur = os.path.abspath(seed)
        for _ in range(3):
            if cur and cur not in roots:
                roots.append(cur)
            parent = os.path.dirname(cur)
            if not parent or parent == cur:
                break
            cur = parent

    candidates = []
    for root in roots:
        candidates.extend([
            os.path.join(root, "catalog", "catalog.sqlite"),
            os.path.join(root, "cli", "catalog", "catalog.sqlite"),
            os.path.join(root, "desktop", "catalog", "catalog.sqlite"),
            os.path.join(root, "data", "catalog", "catalog.sqlite"),
            os.path.join(root, "templates", "catalog.sqlite"),
            os.path.join(root, "catalog.sqlite"),
            os.path.join(root, "toyo_upstream", "catalog", "catalog.sqlite"),
        ])

    candidates.extend([
        r"C:\ToyotaDiagnosticStudio\catalog\catalog.sqlite",
        r"C:\OBD\catalog\catalog.sqlite",
        r"C:\OBD\cli\catalog\catalog.sqlite",
        r"C:\OBD\toyo_upstream\catalog\catalog.sqlite",
    ])

    for p in candidates:
        if os.path.isfile(p) and os.path.getsize(p) > 1000000:  # > 1MB (not a pointer)
            return p
    return None


def get_default_catalog_path() -> str:
    """Επιστρέφει τη διαδρομή προεπιλογής για αποθήκευση του catalog.sqlite."""
    base = get_base_dir()
    cat_dir = os.path.join(base, "catalog")
    os.makedirs(cat_dir, exist_ok=True)
    return os.path.join(cat_dir, "catalog.sqlite")


def is_catalog_available() -> bool:
    """Ελέγχει αν ο κατάλογος είναι διαθέσιμος και έγκυρος."""
    p = find_catalog_db()
    return p is not None


def verify_catalog_sha256(path: str) -> bool:
    """Return True if `path` exists and matches CATALOG_SHA256."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) <= 1000000:
        return False
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest().lower() == CATALOG_SHA256.lower()
    except OSError:
        return False


def download_catalog(
    dest_path: Optional[str] = None,
    progress_callback: Optional[Callable[[int, int, float, float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    force: bool = False,
) -> Tuple[bool, str]:
    """
    Κατεβάζει το catalog.sqlite από το δημόσιο repository του δημιουργού του
    (kaikozlov/toyota-diagnostics, χωρίς GitHub token) και επαληθεύει το SHA-256 checksum.
    Αν υπάρχει ήδη έγκυρος κατάλογος στο path εγκατάστασης, παραλείπει τη λήψη.
    """
    existing = dest_path if dest_path is not None else find_catalog_db()
    if dest_path is None:
        dest_path = get_default_catalog_path()

    if not force and verify_catalog_sha256(existing):
        size_bytes = os.path.getsize(existing)
        size_mb = size_bytes // (1024 * 1024)
        if progress_callback:
            progress_callback(size_bytes, size_bytes, 100.0, 0.0)
        return True, f"Ο κατάλογος υπάρχει ήδη έγκυρος ({size_mb} MB): {existing}"

    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    tmp_dl = dest_path + ".dl.tmp"
    tmp_db = dest_path + ".tmp"

    try:
        asset = {"name": CATALOG_ASSET_NAME, "browser_download_url": CATALOG_URL, "size": CATALOG_LFS_SIZE}

        last_pct_cb = [0.0]

        def _on_prog(done, total, speed):
            now = time.time()
            pct = (done / total) * 100.0 if total > 0 else 0.0
            if progress_callback and (now - last_pct_cb[0] >= 0.15 or (total > 0 and done >= total)):
                progress_callback(done, total, pct, speed)
                last_pct_cb[0] = now

        ok, dl_err = toyota_updater.download_asset(
            asset, tmp_dl, progress_cb=_on_prog, cancel_event=cancel_event, anonymous=True
        )
        if not ok:
            return False, dl_err or "Αποτυχία λήψης βάσης δεδομένων."

        if cancel_event and cancel_event.is_set():
            return False, "Η λήψη ακυρώθηκε από τον χρήστη."

        is_zip = asset.get("name", "").lower().endswith(".zip")
        if is_zip:
            with zipfile.ZipFile(tmp_dl, "r") as zf:
                sql_names = [n for n in zf.namelist() if n.lower().endswith(".sqlite")]
                if not sql_names:
                    return False, "Το αρχείο ZIP δεν περιέχει catalog.sqlite."
                with zf.open(sql_names[0], "r") as src, open(tmp_db, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
            os.remove(tmp_dl)
        else:
            os.replace(tmp_dl, tmp_db)

        if not verify_catalog_sha256(tmp_db):
            os.remove(tmp_db)
            return False, "Αποτυχία επαλήθευσης ακεραιότητας SHA-256 του catalog.sqlite."

        if os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except Exception:
                pass
        os.replace(tmp_db, dest_path)
        size_mb = os.path.getsize(dest_path) // (1024 * 1024)
        return True, f"Η λήψη του καταλόγου ολοκληρώθηκε επιτυχώς ({size_mb} MB)."

    except Exception as e:
        return False, f"Σφάλμα κατά τη λήψη του καταλόγου: {e}"
    finally:
        for p in (tmp_dl, tmp_db):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


class ToyotaCatalog:
    """Wrapper κλάση για ανάγνωση της βάσης catalog.sqlite."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or find_catalog_db()
        self._conn = None
        self._lock = threading.Lock()

    def is_open(self) -> bool:
        return self.db_path is not None and os.path.isfile(self.db_path)

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            if not self.db_path or not os.path.isfile(self.db_path):
                raise FileNotFoundError("Η βάση catalog.sqlite δεν βρέθηκε.")
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def close(self):
        with self._lock:
            if self._conn:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def reload(self, db_path: Optional[str] = None) -> bool:
        """Close any cached SQLite handle and re-resolve catalog.sqlite on disk."""
        self.close()
        self.db_path = db_path or find_catalog_db()
        return self.is_open()

    # ─────────────────────────────────────────────────────────────────────────
    # Οχήματα & Μοντέλα (Vehicles)
    # ─────────────────────────────────────────────────────────────────────────
    def get_vehicle_models(self, region: str = "EU") -> List[str]:
        """Επιστρέφει μοναδικά ονόματα μοντέλων (π.χ. COROLLA, YARIS, PRIUS, AURIS)."""
        if not self.is_open():
            return []
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            c.execute(
                "SELECT DISTINCT name FROM vehicles WHERE region = ? ORDER BY name",
                (region,)
            )
            return [r[0] for r in c.fetchall()]

    def search_vehicles(self, query: str, region: str = "EU") -> List[Dict[str, Any]]:
        """Αναζητά οχήματα βάσει λέξης-κλειδιού (π.χ. 'Corolla', 'Yaris')."""
        if not self.is_open():
            return []
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            q = f"%{query}%"
            c.execute(
                """
                SELECT region, vehicle_type, name, install_set_ids
                FROM vehicles
                WHERE region = ? AND name LIKE ?
                ORDER BY name, vehicle_type
                LIMIT 50
                """,
                (region, q)
            )
            rows = c.fetchall()
            results = []
            for r in rows:
                results.append({
                    "region": r["region"],
                    "vehicle_type": r["vehicle_type"],
                    "name": r["name"],
                    "install_set_ids": json.loads(r["install_set_ids"]) if r["install_set_ids"] else []
                })
            return results

    def get_vehicle_by_type(self, vehicle_type: int, region: str = "EU") -> Optional[Dict[str, Any]]:
        """Επιστρέφει ένα συγκεκριμένο όχημα βάσει vehicle_type."""
        if not self.is_open():
            return None
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            c.execute(
                "SELECT region, vehicle_type, name, install_set_ids FROM vehicles WHERE region = ? AND vehicle_type = ?",
                (region, vehicle_type)
            )
            r = c.fetchone()
            if not r:
                return None
            return {
                "region": r["region"],
                "vehicle_type": r["vehicle_type"],
                "name": r["name"],
                "install_set_ids": json.loads(r["install_set_ids"]) if r["install_set_ids"] else []
            }

    # ─────────────────────────────────────────────────────────────────────────
    # Εγκέφαλοι Οχήματος (ECUs)
    # ─────────────────────────────────────────────────────────────────────────
    def get_ecus_for_vehicle(self, vehicle_type: int, region: str = "EU") -> List[Dict[str, Any]]:
        """
        Επιστρέφει τη λίστα των εγκεφάλων που είναι εργοστασιακά εγκατεστημένοι
        στο συγκεκριμένο όχημα (βάσει του vehicle_ecus view).
        """
        if not self.is_open():
            return []
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            query = """
                SELECT DISTINCT 
                    ve.category_id,
                    ve.route_key,
                    ve.request_address,
                    ve.transport_kind,
                    e.key AS ecu_key,
                    e.name AS ecu_name,
                    e.database_name,
                    e.support_mode
                FROM vehicle_ecus ve
                LEFT JOIN ecus e ON ve.category_id = e.category_id AND ve.region = e.region
                WHERE ve.region = ? AND ve.vehicle_type = ?
                ORDER BY e.name, ve.category_id
            """
            c.execute(query, (region, vehicle_type))
            rows = c.fetchall()
            ecus = []
            seen = set()
            for r in rows:
                cid = r["category_id"]
                if cid in seen:
                    continue
                seen.add(cid)
                ecus.append({
                    "category_id": cid,
                    "ecu_key": r["ecu_key"] or f"cat_{cid}",
                    "name": r["ecu_name"] or f"ECU {cid}",
                    "database_name": r["database_name"] or "",
                    "support_mode": r["support_mode"] or "",
                    "transport_kind": r["transport_kind"] or "ISO15765",
                    "request_address": r["request_address"]
                })
            return ecus

    def get_all_ecus(self, region: str = "EU") -> List[Dict[str, Any]]:
        """Επιστρέφει όλους τους γνωστούς εγκεφάλους της περιοχής."""
        if not self.is_open():
            return []
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            c.execute(
                "SELECT category_id, key, name, database_name, support_mode FROM ecus WHERE region = ? ORDER BY name",
                (region,)
            )
            return [
                {
                    "category_id": r["category_id"],
                    "key": r["key"],
                    "name": r["name"],
                    "database_name": r["database_name"],
                    "support_mode": r["support_mode"]
                }
                for r in c.fetchall()
            ]

    # ─────────────────────────────────────────────────────────────────────────
    # Προσαρμογές Οχήματος (Customizations) - ΦΙΛΤΡΑΡΙΣΜΕΝΕΣ ΒΑΣΕΙ ΣΥΜΒΑΤΟΤΗΤΑΣ
    # ─────────────────────────────────────────────────────────────────────────
    def get_customization_groups(self) -> List[Dict[str, Any]]:
        """Επιστρέφει όλες τις κατηγορίες προσαρμογών (Customize Groups)."""
        if not self.is_open():
            return []
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            query = """
                SELECT g.group_id, t.value AS group_name
                FROM customize_group_definitions g
                JOIN text_values t ON g.name_id = t.id
                ORDER BY g.group_id
            """
            c.execute(query)
            seen = set()
            groups = []
            for r in c.fetchall():
                gid = r["group_id"]
                if gid in seen:
                    continue
                seen.add(gid)
                groups.append({"group_id": gid, "name": r["group_name"]})
            return groups

    def get_customizations_for_vehicle(
        self,
        installed_category_ids: List[int],
        group_id: Optional[int] = None,
        region: str = "EU"
    ) -> List[Dict[str, Any]]:
        """
        Επιστρέφει ΑΠΟΚΛΕΙΣΤΙΚΑ τις προσαρμογές που είναι συμβατές με το όχημα:
        Δηλαδή όσα items έχουν target_category_id που περιλαμβάνεται στα
        installed_category_ids των εγκεφάλων του οχήματος.
        """
        if not self.is_open() or not installed_category_ids:
            return []

        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()

            placeholders = ",".join("?" * len(installed_category_ids))
            params: List[Any] = [region] + list(installed_category_ids)

            query = f"""
                SELECT 
                    i.id AS item_id,
                    i.group_id,
                    tg.value AS group_name,
                    ti.value AS item_name,
                    i.target_category_id,
                    ecu.name AS ecu_name,
                    i.write_did,
                    i.current_bit_start,
                    i.current_bit_end,
                    i.write_bit_start,
                    i.write_bit_end,
                    i.merge_mode,
                    i.choice_list_id
                FROM customize_item_definitions i
                JOIN customize_group_definitions g ON i.group_id = g.group_id
                JOIN text_values tg ON g.name_id = tg.id
                JOIN text_values ti ON i.name_id = ti.id
                LEFT JOIN ecus ecu ON i.target_category_id = ecu.category_id AND ecu.region = ?
                WHERE i.target_category_id IN ({placeholders})
            """

            if group_id is not None:
                query += " AND i.group_id = ?"
                params.append(group_id)

            query += " ORDER BY g.group_id, ti.value"

            c.execute(query, params)
            rows = c.fetchall()

            # Λήψη επιλογών (choices) για κάθε choice_list_id
            choice_cache = {}
            results = []
            seen_items = set()

            for r in rows:
                item_name = r["item_name"]
                group_name = r["group_name"]
                cat_id = r["target_category_id"]
                key = (group_name, item_name, cat_id)
                if key in seen_items:
                    continue
                seen_items.add(key)

                cl_id = r["choice_list_id"]
                choices = []
                if cl_id and cl_id not in choice_cache:
                    c.execute("""
                        SELECT m.position, d.value, tv.value AS choice_name
                        FROM customize_choice_members m
                        JOIN customize_choice_definitions d ON m.choice_id = d.id
                        JOIN text_values tv ON d.name_id = tv.id
                        WHERE m.list_id = ?
                        ORDER BY m.position
                    """, (cl_id,))
                    choice_cache[cl_id] = [
                        {"value": cr["value"], "name": cr["choice_name"]}
                        for cr in c.fetchall()
                    ]
                if cl_id:
                    choices = choice_cache.get(cl_id, [])

                results.append({
                    "item_id": r["item_id"],
                    "group_id": r["group_id"],
                    "group_name": group_name,
                    "item_name": item_name,
                    "target_category_id": cat_id,
                    "ecu_name": r["ecu_name"] or f"ECU {cat_id}",
                    "write_did": r["write_did"],
                    "current_bit_start": r["current_bit_start"],
                    "current_bit_end": r["current_bit_end"],
                    "write_bit_start": r["write_bit_start"],
                    "write_bit_end": r["write_bit_end"],
                    "merge_mode": r["merge_mode"],
                    "choices": choices
                })

            return results

    # ─────────────────────────────────────────────────────────────────────────
    # Κωδικοί Βλάβης (DTCs) & Περιγραφές
    # ─────────────────────────────────────────────────────────────────────────
    def lookup_dtc(self, code: str) -> Optional[Dict[str, str]]:
        """Αναζητά έναν κωδικό βλάβης (π.χ. 'P0171', 'C1551') στην εργοστασιακή βάση."""
        if not self.is_open():
            return None
        with self._lock:
            conn = self._get_conn()
            c = conn.cursor()
            query = """
                SELECT 
                    tc.value AS code,
                    td.value AS description,
                    tm.value AS comment,
                    tf.value AS failure
                FROM diagnostic_codes dc
                JOIN text_values tc ON dc.code_id = tc.id
                LEFT JOIN text_values td ON dc.description_id = td.id
                LEFT JOIN text_values tm ON dc.comment_id = tm.id
                LEFT JOIN text_values tf ON dc.failure_id = tf.id
                WHERE tc.value = ?
                LIMIT 1
            """
            c.execute(query, (code.strip().upper(),))
            r = c.fetchone()
            if not r:
                return None
            return {
                "code": r["code"],
                "description": r["description"] or "",
                "comment": r["comment"] or "",
                "failure": r["failure"] or ""
            }


# Singleton instance
_catalog_instance = None

def get_catalog() -> ToyotaCatalog:
    global _catalog_instance
    if _catalog_instance is None:
        _catalog_instance = ToyotaCatalog()
    elif not _catalog_instance.is_open():
        _catalog_instance.reload()
    return _catalog_instance
