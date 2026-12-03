"""
Toyota ECU Vehicle Customization Engine (Techstream Customize)
==============================================================
Provides factory vehicle personalization (Wireless Door Lock, Lighting, Windows, Buzzers):
- STRICT COMPATIBILITY FILTERING: Only shows parameters whose target ECU is actually installed on the vehicle.
- Dynamic Catalog Resolution: Queries catalog.sqlite for valid choices, bit definitions and merge modes.
- Direct UDS / Mode 22 Integration: ReadDID (0x22) and WriteDID (0x2E) with automatic read-back verification.
"""

from typing import Dict, List, Optional, Tuple, Any
from toyota_catalog import get_catalog
from toyota_vehicles import get_vehicle_registry


def extract_customize_value(payload: bytes, item: Dict[str, Any]) -> int:
    """
    Εξάγει την ακέραια τιμή της ρύθμισης από το byte buffer του εγκεφάλου,
    βάσει των current_bit_start και current_bit_end.
    """
    a = item.get("current_bit_start", 0)
    b = item.get("current_bit_end", 0)
    if a < 0 or b < a or b >= len(payload) * 8:
        raise ValueError(f"Μη έγκυρη γεωμετρία bit ({a}..{b}) για payload μήκους {len(payload)} bytes.")

    val = 0
    for bit in range(a, b + 1):
        bit_val = (payload[bit // 8] >> (7 - (bit % 8))) & 1
        val = (val << 1) | bit_val
    return val


def merge_customize_value(payload: bytes, item: Dict[str, Any], value: int) -> bytes:
    """
    Εισάγει τη νέα τιμή στα κατάλληλα bits (write_bit_start..write_bit_end)
    του byte buffer του εγκεφάλου για αποστολή WriteDID.
    """
    a = item.get("write_bit_start", 0)
    b = item.get("write_bit_end", 0)
    mode = item.get("merge_mode", 0)

    if a < 0 or b < a or b >= len(payload) * 8:
        raise ValueError(f"Μη έγκυρη γεωμετρία εγγραφής bit ({a}..{b}).")

    width = b - a + 1
    if width < 64 and value >= (1 << width):
        raise ValueError(f"Η τιμή {value} υπερβαίνει το εύρος των {width} bits.")

    out = bytearray(payload)

    if mode == 1:
        if width != 1:
            raise ValueError("Το merge mode 1 απαιτεί πεδίο 1 bit.")
        support_byte = (b // 8) - 1
        mask = 0x80 >> (b % 8)
        if support_byte < 0 or (out[support_byte] & mask) != mask:
            raise ValueError("Το πεδίο customization δεν υποστηρίζεται στο τρέχον ECU buffer.")

    for i in range(width):
        bit = b - i
        mask = 1 << (7 - (bit % 8))
        out[bit // 8] &= ~mask
        if (value & (1 << i)) != 0:
            out[bit // 8] |= mask

    return bytes(out)


class CustomizeManager:
    """Διαχειριστής προσαρμογών άνεσης οχήματος."""

    # Κατηγοριοποίηση ομάδων για φιλική παρουσίαση στο UI
    FRIENDLY_GROUPS = {
        "Wireless Door Lock": "🔒 Κεντρικό Κλείδωμα & Ασφάλεια",
        "Door Lock": "🔒 Αυτόματο Κλείδωμα Θυρών",
        "Light Control": "💡 Φώτα & Αυτόματος Φωτισμός",
        "Illuminated Entry": "💡 Εσωτερικός Φωτισμός & Welcome",
        "Power Window": "🪟 Ηλεκτρικά Παράθυρα",
        "Slide Roof": "🪟 Ηλιοροφή",
        "Warning": "🔔 Βομβητές & Ειδοποιήσεις",
        "Seatbelt": "🔔 Βομβητής Ζώνης Ασφαλείας",
        "Air Conditioner": "❄️ Κλιματισμός (A/C)",
        "Display": "📊 Ενδείξεις Καντράν & Οθόνης",
        "Wiper": "🌧️ Υαλοκαθαριστήρες & Αισθητήρας Βροχής",
        "Sensor": "📡 Αισθητήρες & Ραντάρ",
    }

    def __init__(self):
        self.catalog = get_catalog()

    def get_customizations_for_vehicle(self, vehicle: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """
        Επιστρέφει τις συμβατές προσαρμογές για το συγκεκριμένο όχημα.
        Εάν δεν δοθεί όχημα, χρησιμοποιεί το ενεργό προφίλ από το VehicleRegistry.
        """
        if vehicle is None:
            vehicle = get_vehicle_registry().get_active()

        installed_categories = vehicle.get("installed_categories", [])

        # Αν το όχημα έχει δηλωμένο vehicle_type στο catalog.sqlite, αντλούμε τα ECUs από εκεί
        region = vehicle.get("region", "EU")
        vtype = vehicle.get("vehicle_type")
        if vtype and self.catalog.is_open():
            ecus = self.catalog.get_ecus_for_vehicle(vtype, region=region)
            if ecus:
                installed_categories = list(set(installed_categories + [e["category_id"] for e in ecus]))

        if not installed_categories:
            return []

        # Ανάκτηση συμβατών items από τη βάση δεδομένων
        raw_items = self.catalog.get_customizations_for_vehicle(installed_categories, region=region)

        # Εμπλουτισμός με φιλικά ονόματα κατηγορίας
        processed = []
        for item in raw_items:
            g_raw = item.get("group_name", "Other")
            g_friendly = self.FRIENDLY_GROUPS.get(g_raw, f"⚙️ {g_raw}")
            item["friendly_category"] = g_friendly
            processed.append(item)

        return processed

    def read_item_value(
        self,
        can_client,
        tx_id: int,
        item: Dict[str, Any]
    ) -> Tuple[Optional[int], str]:
        """
        Διαβάζει την τρέχουσα τιμή μιας ρύθμισης από τον εγκέφαλο μέσω UDS Service 0x22 (ReadDID).
        Επιστρέφει (value: int, choice_name: str).
        """
        did = item.get("write_did")
        if not did:
            return None, "Χωρίς DID"

        payload = can_client.read_did(tx_id, did)
        if not payload:
            return None, "Αδυναμία ανάγνωσης"

        try:
            val = extract_customize_value(payload, item)
            # Αναζήτηση λεκτικού επιλογής
            choice_name = str(val)
            for c in item.get("choices", []):
                if c["value"] == val:
                    choice_name = c["name"]
                    break
            return val, choice_name
        except Exception as e:
            return None, f"Σφάλμα αποκωδικοποίησης: {e}"

    def write_item_value(
        self,
        can_client,
        tx_id: int,
        item: Dict[str, Any],
        new_value: int
    ) -> Tuple[Optional[bool], str]:
        """
        Εγγράφει μια νέα τιμή ρύθμισης στον εγκέφαλο (ReadDID -> Merge -> WriteDID -> Verify).
        """
        did = item.get("write_did")
        if not did:
            return False, "Η ρύθμιση δεν διαθέτει αναγνωριστικό write_did."

        # 1. Ανάγνωση του τρέχοντος buffer του εγκεφάλου
        current_payload = can_client.read_did(tx_id, did)
        if not current_payload:
            return False, "Αποτυχία αρχικής ανάγνωσης του buffer του εγκεφάλου."

        # 2. Ενσωμάτωση των νέων bits
        try:
            current_value = extract_customize_value(current_payload, item)
            updated_payload = merge_customize_value(current_payload, item, new_value)
        except Exception as e:
            return False, f"Σφάλμα υπολογισμού bits εγγραφής: {e}"

        # Αν δεν άλλαξε τίποτα, δεν χρειάζεται εγγραφή
        if updated_payload == current_payload and current_value == new_value:
            return True, "Η ρύθμιση έχει ήδη την επιθυμητή τιμή."

        # 3. Αποστολή WriteDID (Service 0x2E)
        ok = can_client.write_did(tx_id, did, updated_payload)
        if not ok:
            return False, "Ο εγκέφαλος απέρριψε την εντολή εγγραφής (WriteDID 0x2E)."

        # 4. Επαλήθευση (Read back)
        try:
            verify_payload = can_client.read_did(tx_id, did)
        except Exception as e:
            return None, f"Η εγγραφή έγινε αποδεκτή, αλλά απέτυχε η επαλήθευση: {e}"
        if verify_payload:
            try:
                verify_val = extract_customize_value(verify_payload, item)
            except Exception as e:
                return None, f"Εγγραφή εκτελέστηκε, αλλά απέτυχε η επαλήθευση: {e}"
            if verify_val == new_value:
                return True, "Η ρύθμιση αποθηκεύτηκε και επαληθεύτηκε επιτυχώς!"
            return False, (
                f"Ο εγκέφαλος απέρριψε ή επανέφερε την αλλαγή "
                f"(αναμενόταν {new_value}, διαβάστηκε {verify_val})."
            )

        return None, "Η εντολή εγγραφής εκτελέστηκε (χωρίς read-back επαλήθευση)."


# Singleton
_customize_mgr = None

def get_customize_manager() -> CustomizeManager:
    global _customize_mgr
    if _customize_mgr is None:
        _customize_mgr = CustomizeManager()
    return _customize_mgr
