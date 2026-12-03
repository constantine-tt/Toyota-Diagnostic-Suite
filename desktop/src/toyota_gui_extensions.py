"""
Toyota Diagnostic Suite - Advanced GUI Components & Extensions
==============================================================
Includes:
1. CatalogDownloadDialog: First-boot & On-demand GitHub LFS streaming downloader with live progress.
2. VehicleManagerDialog: Multi-vehicle profile creation, switching, editing, and catalog search.
3. CustomizationsTabFrame: Tab 6 ECU Customization view with strict vehicle compatibility filtering.
4. AutoDiscoveryDialog: Cross-check alert when live OBD VIN differs from active vehicle profile.
5. AdapterSetupFrame: Hardware selection (Xhorse vs Panda) and 1-Click driver installers.
"""

import os
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple, Any
import tkinter as tk
from tkinter import ttk, messagebox

from toyota_catalog import get_catalog, is_catalog_available, download_catalog
from toyota_vehicles import get_vehicle_registry, decode_vin, infer_engine_cc_from_text, get_profile_fuel_specs
from toyota_adapter import ADAPTER_XHORSE, ADAPTER_PANDA, ADAPTER_LABELS, adapter_type_from_label
from toyota_customize import get_customize_manager
from toyota_i18n import t, get_language


# ─────────────────────────────────────────────────────────────────────────────
# 1. CATALOG DOWNLOAD DIALOG (First-boot / On-demand GitHub Downloader)
# ─────────────────────────────────────────────────────────────────────────────

class CatalogDownloadDialog(tk.Toplevel):
    """Παράθυρο λήψης του επίσημου καταλόγου Toyota (catalog.sqlite - ~328 MB) από το GitHub."""

    def __init__(self, parent, on_complete_callback=None):
        super().__init__(parent)
        is_en = get_language() == "en"
        self.title("📥 Download Official Toyota Catalog (catalog.sqlite)" if is_en else "📥 Λήψη Επίσημου Καταλόγου Toyota (catalog.sqlite)")
        self.geometry("580x420")
        self.resizable(False, False)
        self.configure(bg="#0f172a")
        self.transient(parent)
        self.grab_set()

        self.on_complete_callback = on_complete_callback
        self.cancel_event = threading.Event()
        self.is_downloading = False

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 580) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 420) // 2
            self.geometry(f"+{max(10, x)}+{max(10, y)}")
        except Exception:
            pass

        self.build_ui()

    def build_ui(self):
        is_en = get_language() == "en"
        # Header
        hdr = tk.Frame(self, bg="#1e293b", padx=16, pady=12)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="📦 Factory Toyota Techstream Catalog" if is_en else "📦 Εργοστασιακός Κατάλογος Toyota Techstream", font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w")
        tk.Label(hdr, text="Download the official database for full diagnostic coverage of 6,400+ ECUs." if is_en else "Λήψη της επίσημης βάσης δεδομένων για πλήρη διαγνωστική κάλυψη 6.400+ ECUs.",
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(2, 0))

        # Body
        body = tk.Frame(self, bg="#0f172a", padx=18, pady=14)
        body.pack(fill=tk.BOTH, expand=True)

        desc = (
            "To enable:\n"
            "• Official vehicle customizations (Techstream ECU Customizations)\n"
            "• Thousands of proprietary PIDs / DIDs with factory formulas\n"
            "• Complete catalog of 290+ Toyota/Lexus models (EU, NA, JP)\n\n"
            "Downloading «catalog.sqlite» (~329 MB) from its author's repository\n"
            "(github.com/kaikozlov/toyota-diagnostics) is recommended. It is saved permanently on your PC."
        ) if is_en else (
            "Για να ενεργοποιηθούν:\n"
            "• Οι επίσημες προσαρμογές οχήματος (Techstream ECU Customizations)\n"
            "• Χιλιάδες ιδιοταγή PIDs / DIDs με εργοστασιακές φόρμουλες\n"
            "• Πλήρης κατάλογος 290+ μοντέλων Toyota/Lexus (EU, NA, JP)\n\n"
            "Συνιστάται η λήψη του αρχείου «catalog.sqlite» (~329 MB) από το repository του δημιουργού του\n"
            "(github.com/kaikozlov/toyota-diagnostics). Αποθηκεύεται μόνιμα στο PC."
        )
        tk.Label(body, text=desc, font=("Segoe UI", 9), fg="#cbd5e1", bg="#0f172a", justify=tk.LEFT).pack(anchor="w", pady=(0, 10))

        # Progress elements
        self.lbl_status = tk.Label(body, text="Ready to download (~329 MB)." if is_en else "Έτοιμο για λήψη (~329 MB).", font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#0f172a")
        self.lbl_status.pack(anchor="w", pady=(0, 4))

        self.progress_bar = ttk.Progressbar(body, orient="horizontal", mode="determinate", length=520)
        self.progress_bar.pack(fill=tk.X, pady=(0, 6))

        self.lbl_stats = tk.Label(body, text="0.0 MB / 328.8 MB (0%) | 0.0 MB/s", font=("Segoe UI", 8), fg="#64748b", bg="#0f172a")
        self.lbl_stats.pack(anchor="w", pady=(0, 12))

        # Actions
        f_act = tk.Frame(body, bg="#0f172a")
        f_act.pack(fill=tk.X, side=tk.BOTTOM)

        self.btn_download = tk.Button(f_act, text="⬇️ Start Download Now" if is_en else "⬇️ Έναρξη Λήψης Τώρα", font=("Segoe UI", 10, "bold"),
                                      bg="#0284c7", fg="#ffffff", padx=16, pady=6, relief="flat", cursor="hand2",
                                      command=self.start_download)
        self.btn_download.pack(side=tk.LEFT)

        self.btn_skip = tk.Button(f_act, text="Skip (Basic PIDs)" if is_en else "Παράλειψη (Βασικά PIDs)", font=("Segoe UI", 9),
                                  bg="#334155", fg="#94a3b8", padx=12, pady=6, relief="flat", cursor="hand2",
                                  command=self.on_skip)
        self.btn_skip.pack(side=tk.RIGHT)

    def _safe_after(self, fn):
        if self.cancel_event.is_set():
            return
        try:
            if self.winfo_exists():
                self.after(0, fn)
        except tk.TclError:
            pass

    def start_download(self):
        if self.is_downloading:
            return
        is_en = get_language() == "en"
        self.is_downloading = True
        self.cancel_event.clear()
        self.btn_download.configure(state=tk.DISABLED, bg="#475569")
        self.btn_skip.configure(text="Cancel" if is_en else "Ακύρωση")
        self.lbl_status.configure(text="⏳ Connecting to GitHub..." if is_en else "⏳ Σύνδεση με το GitHub...", fg="#fbbf24")

        def progress_cb(dl_bytes, total_bytes, pct, speed_mbps):
            dl_mb = dl_bytes / (1024 * 1024)
            tot_mb = total_bytes / (1024 * 1024)
            self._safe_after(lambda d=dl_mb, t=tot_mb, p=pct, s=speed_mbps: self.update_progress(d, t, p, s))

        def worker():
            ok, msg = download_catalog(progress_callback=progress_cb, cancel_event=self.cancel_event)
            self._safe_after(lambda o=ok, m=msg: self.finish_download(o, m))

        threading.Thread(target=worker, daemon=True).start()

    def update_progress(self, dl_mb, tot_mb, pct, speed_mbps):
        if not self.winfo_exists():
            return
        is_en = get_language() == "en"
        self.progress_bar["value"] = pct
        self.lbl_status.configure(
            text=(f"⬇️ Downloading ({pct:.1f}%)..." if is_en else f"⬇️ Λήψη σε εξέλιξη ({pct:.1f}%)..."),
            fg="#38bdf8"
        )
        self.lbl_stats.configure(text=f"{dl_mb:.1f} MB / {tot_mb:.1f} MB ({pct:.1f}%) | {speed_mbps:.2f} MB/s")

    def finish_download(self, ok: bool, msg: str):
        if not self.winfo_exists():
            return
        is_en = get_language() == "en"
        self.is_downloading = False
        if ok:
            self.lbl_status.configure(text="✅ Download completed successfully!" if is_en else "✅ Η λήψη ολοκληρώθηκε επιτυχώς!", fg="#34d399")
            messagebox.showinfo(
                "Success" if is_en else "Επιτυχία",
                ("Official Toyota catalog installed successfully!\nAll Customizations and PIDs are now available."
                 if is_en else
                 "Ο εργοστασιακός κατάλογος Toyota εγκαταστάθηκε επιτυχώς!\nΌλες οι λειτουργίες Customizations και PIDs είναι πλέον διαθέσιμες."),
                parent=self
            )
            if self.on_complete_callback:
                self.on_complete_callback()
            self.destroy()
        else:
            self.lbl_status.configure(text=f"❌ {msg}", fg="#f87171")
            self.btn_download.configure(state=tk.NORMAL, bg="#0284c7", text="Retry" if is_en else "Δοκιμή Ξανά")
            self.btn_skip.configure(text="Close" if is_en else "Κλείσιμο")

    def on_skip(self):
        if self.is_downloading:
            self.cancel_event.set()
            try:
                self.lbl_status.configure(
                    text="Cancelling download..." if get_language() == "en" else "Ακύρωση λήψης...",
                    fg="#f87171"
                )
            except tk.TclError:
                pass
        self.destroy()


# ─────────────────────────────────────────────────────────────────────────────
# 2. VEHICLE SETUP / VIN DECODER DIALOG & MULTI-VEHICLE MANAGER
# ─────────────────────────────────────────────────────────────────────────────

BASE_TOYOTA_MODELS = [
    "COROLLA", "YARIS", "AURIS", "PRIUS", "C-HR", "RAV4", "AVENSIS",
    "AYGO", "CAMRY", "HILUX", "LAND CRUISER", "VERSO", "PROACE", "SUPRA", "GR86",
    "LEXUS UX", "LEXUS NX", "LEXUS RX", "LEXUS IS", "LEXUS CT",
]


def _collect_toyota_models(catalog) -> List[str]:
    """Collect model names from catalog.sqlite (if available) merged with common Toyota/Lexus models."""
    models = list(BASE_TOYOTA_MODELS)
    if catalog and catalog.is_open():
        try:
            cat_models = [m.strip() for m in catalog.get_vehicle_models("EU") if m and m.strip()]
            models = sorted(list(set(models + cat_models)))
        except Exception:
            pass
    else:
        models = sorted(list(set(models)))
    return models


def _parse_fuel_spec_inputs(cc_str: str, inj_str: str) -> Tuple[Optional[int], Optional[float]]:
    """Parse optional displacement (cc) and injector flow (cc/min) inputs from UI fields."""
    eng_cc = None
    inj_cc = None
    c_raw = (cc_str or "").strip().replace(",", "")
    if c_raw:
        try:
            v = int(round(float(c_raw)))
            if 500 <= v <= 7000:
                eng_cc = v
        except ValueError:
            pass
    i_raw = (inj_str or "").strip().replace(",", ".")
    if i_raw:
        try:
            v_i = float(i_raw)
            if 50.0 <= v_i <= 2000.0:
                inj_cc = round(v_i, 1)
        except ValueError:
            pass
    return eng_cc, inj_cc


class VehicleSetupDialog(tk.Toplevel):
    """
    First-boot / On-demand Vehicle Selector & VIN Decoder Dialog.
    Asks the user which Toyota model they drive and provides VIN decoding
    (manual entry or live OBD read) without pre-creating a Corolla profile.
    """

    def __init__(self, parent, on_vehicle_saved=None, read_vin_cb=None, initial_vin: str = ""):
        super().__init__(parent)
        is_en = get_language() == "en"
        self.title("🚗 Select Toyota Model & VIN Decode" if is_en else "🚗 Επιλογή Μοντέλου Toyota & VIN Decode")
        self.geometry("600x575")
        self.resizable(False, False)
        self.configure(bg="#0f172a")
        self.transient(parent)
        self.grab_set()

        self.on_vehicle_saved = on_vehicle_saved
        self.read_vin_cb = read_vin_cb
        self.registry = get_vehicle_registry()
        self.catalog = get_catalog()
        self._name_manually_edited = False
        self.result = None

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 600) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 575) // 2
            self.geometry(f"+{max(10, x)}+{max(10, y)}")
        except Exception:
            pass

        self.build_ui(initial_vin)

    def build_ui(self, initial_vin: str):
        is_en = get_language() == "en"

        # Header
        hdr = tk.Frame(self, bg="#1e293b", padx=18, pady=12)
        hdr.pack(fill=tk.X)
        tk.Label(
            hdr,
            text="🚗 Which Toyota / Lexus model are you diagnosing?" if is_en else "🚗 Ποιο μοντέλο Toyota / Lexus συνδέετε;",
            font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b"
        ).pack(anchor="w")
        tk.Label(
            hdr,
            text="Decode your 17-character VIN automatically or choose your model from the list below."
            if is_en else
            "Κάντε αποκωδικοποίηση του 17-ψήφιου VIN ή επιλέξτε το μοντέλο σας από τη λίστα παρακάτω.",
            font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w", pady=(2, 0))

        body = tk.Frame(self, bg="#0f172a", padx=18, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        # Card 1: VIN Decoder
        f_vin = tk.Frame(body, bg="#1e293b", padx=14, pady=10, highlightthickness=1, highlightbackground="#334155")
        f_vin.pack(fill=tk.X, pady=(0, 10))
        tk.Label(
            f_vin,
            text="🔍 Option A: Decode Vehicle Identification Number (VIN)" if is_en else "🔍 Επιλογή Α: Αποκωδικοποίηση VIN (Αριθμός Πλαισίου)",
            font=("Segoe UI", 10, "bold"), fg="#10b981", bg="#1e293b"
        ).pack(anchor="w", pady=(0, 6))

        vin_row = tk.Frame(f_vin, bg="#1e293b")
        vin_row.pack(fill=tk.X)
        self.ent_vin = tk.Entry(vin_row, font=("Consolas", 10, "bold"), bg="#090d16", fg="#10b981",
                                insertbackground="#10b981", relief="flat", width=22)
        self.ent_vin.pack(side=tk.LEFT, padx=(0, 8), ipady=4)
        if initial_vin:
            self.ent_vin.insert(0, initial_vin.strip().upper())

        btn_decode = tk.Button(
            vin_row, text="🔍 Decode VIN" if is_en else "🔍 Αποκωδικοποίηση VIN",
            font=("Segoe UI", 9, "bold"), bg="#0284c7", fg="#ffffff",
            padx=10, pady=4, relief="flat", cursor="hand2", command=self.on_decode_vin
        )
        btn_decode.pack(side=tk.LEFT, padx=(0, 6))

        if self.read_vin_cb:
            self.btn_read_obd = tk.Button(
                vin_row, text="🔌 Read OBD VIN" if is_en else "🔌 Ανάγνωση από OBD",
                font=("Segoe UI", 9, "bold"), bg="#4f46e5", fg="#ffffff",
                padx=10, pady=4, relief="flat", cursor="hand2", command=self.on_read_obd_vin
            )
            self.btn_read_obd.pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            vin_row, text="🌐 ToyoDIY" if is_en else "🌐 ToyoDIY",
            font=("Segoe UI", 8, "bold"), bg="#334155", fg="#cbd5e1",
            padx=8, pady=4, relief="flat", cursor="hand2", command=self.on_open_toyodiy
        ).pack(side=tk.LEFT)

        self.lbl_vin_status = tk.Label(
            f_vin,
            text="Enter a 17-character VIN (e.g. SB1..., JT..., VNK..., NMT...) or skip to select manually."
            if is_en else
            "Εισάγετε 17-ψήφιο VIN (π.χ. SB1..., JT..., VNK..., NMT...) ή επιλέξτε μοντέλο παρακάτω.",
            font=("Segoe UI", 8), fg="#94a3b8", bg="#1e293b", justify=tk.LEFT, wraplength=530
        )
        self.lbl_vin_status.pack(anchor="w", pady=(6, 0))

        # Card 2: Model & Specs Selection
        f_mod = tk.Frame(body, bg="#1e293b", padx=14, pady=12, highlightthickness=1, highlightbackground="#334155")
        f_mod.pack(fill=tk.BOTH, expand=True)
        tk.Label(
            f_mod,
            text="🚗 Option B: Select Toyota Model & Details" if is_en else "🚗 Επιλογή Β: Επιλογή Μοντέλου & Στοιχείων",
            font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#1e293b"
        ).pack(anchor="w", pady=(0, 8))

        g = tk.Frame(f_mod, bg="#1e293b")
        g.pack(fill=tk.X)

        model_list = _collect_toyota_models(self.catalog)
        tk.Label(g, text="Toyota Model *:" if is_en else "Μοντέλο Toyota *:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=0, column=0, sticky="w", pady=4)
        self.cmb_model = ttk.Combobox(g, values=model_list, font=("Segoe UI", 9, "bold"), width=30)
        self.cmb_model.grid(row=0, column=1, sticky="w", padx=8, pady=4)
        self.cmb_model.set("")  # Never pre-select Corolla by default
        self.cmb_model.bind("<<ComboboxSelected>>", self._on_model_changed)

        tk.Label(g, text="Generation / Year:" if is_en else "Γενιά / Έτος:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=1, column=0, sticky="w", pady=4)
        self.ent_gen = tk.Entry(g, font=("Segoe UI", 9), bg="#090d16", fg="#f8fafc", insertbackground="#38bdf8", relief="flat", width=33)
        self.ent_gen.grid(row=1, column=1, sticky="w", padx=8, pady=4)

        tk.Label(g, text="Engine:" if is_en else "Κινητήρας:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=2, column=0, sticky="w", pady=4)
        self.ent_eng = tk.Entry(g, font=("Segoe UI", 9), bg="#090d16", fg="#f8fafc", insertbackground="#38bdf8", relief="flat", width=33)
        self.ent_eng.grid(row=2, column=1, sticky="w", padx=8, pady=4)

        tk.Label(g, text="Displacement / Injectors:" if is_en else "Κυβισμός / Μπεκ:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=3, column=0, sticky="w", pady=4)
        spec_row = tk.Frame(g, bg="#1e293b")
        spec_row.grid(row=3, column=1, sticky="w", padx=8, pady=4)
        self.ent_engine_cc = tk.Entry(spec_row, font=("Segoe UI", 9), bg="#090d16", fg="#10b981", insertbackground="#10b981", relief="flat", width=9)
        self.ent_engine_cc.pack(side=tk.LEFT)
        tk.Label(spec_row, text="cc  |", font=("Segoe UI", 8), fg="#94a3b8", bg="#1e293b").pack(side=tk.LEFT, padx=(4, 6))
        self.ent_injector_cc = tk.Entry(spec_row, font=("Segoe UI", 9), bg="#090d16", fg="#fbbf24", insertbackground="#fbbf24", relief="flat", width=8)
        self.ent_injector_cc.pack(side=tk.LEFT)
        self.ent_injector_cc.insert(0, "190")
        tk.Label(spec_row, text="cc/min", font=("Segoe UI", 8), fg="#94a3b8", bg="#1e293b").pack(side=tk.LEFT, padx=(4, 0))

        tk.Label(g, text="Vehicle:" if is_en else "Όχημα:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=4, column=0, sticky="w", pady=4)
        self.ent_name = tk.Entry(g, font=("Segoe UI", 9), bg="#090d16", fg="#38bdf8", insertbackground="#38bdf8", relief="flat", width=33)
        self.ent_name.grid(row=4, column=1, sticky="w", padx=8, pady=4)
        self.ent_name.bind("<KeyRelease>", lambda e: setattr(self, "_name_manually_edited", bool(self.ent_name.get().strip())))

        tk.Label(g, text="Preferred Adapter:" if is_en else "Προτιμώμενο Καλώδιο:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=5, column=0, sticky="w", pady=4)
        self.cmb_adapter = ttk.Combobox(
            g,
            values=[ADAPTER_LABELS[ADAPTER_XHORSE], ADAPTER_LABELS[ADAPTER_PANDA]],
            font=("Segoe UI", 9), state="readonly", width=30
        )
        self.cmb_adapter.grid(row=5, column=1, sticky="w", padx=8, pady=4)
        self.cmb_adapter.current(0)

        tk.Label(g, text="Connection Protocol:" if is_en else "Πρωτόκολλο Σύνδεσης:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=6, column=0, sticky="w", pady=4)
        self.cmb_protocol = ttk.Combobox(
            g,
            values=[
                "AUTO (Auto-Detect)" if is_en else "AUTO (Αυτόματη Ανίχνευση)",
                "K-LINE (ISO 9141-2 / KWP2000)",
                "CAN (ISO 15765-4 / 500k)",
            ],
            font=("Segoe UI", 9), state="readonly", width=30
        )
        self.cmb_protocol.grid(row=6, column=1, sticky="w", padx=8, pady=4)
        self.cmb_protocol.current(0)

        # Footer
        foot = tk.Frame(body, bg="#0f172a")
        foot.pack(fill=tk.X, pady=(10, 0))
        tk.Button(
            foot,
            text="✅ Save & Select Vehicle" if is_en else "✅ Αποθήκευση & Επιλογή",
            font=("Segoe UI", 10, "bold"), bg="#059669", fg="#ffffff",
            padx=16, pady=6, relief="flat", cursor="hand2", command=self.on_save
        ).pack(side=tk.RIGHT, padx=(8, 0))
        tk.Button(
            foot,
            text="Skip for now" if is_en else "Παράλειψη προς το παρόν",
            font=("Segoe UI", 9), bg="#334155", fg="#cbd5e1",
            padx=12, pady=6, relief="flat", cursor="hand2", command=self.destroy
        ).pack(side=tk.RIGHT)

        if initial_vin and initial_vin.strip():
            self.on_decode_vin()

    def _on_model_changed(self, event=None):
        if not self._name_manually_edited:
            mod = self.cmb_model.get().strip()
            gen = self.ent_gen.get().strip()
            if mod:
                label = mod.title() if mod.isupper() and len(mod) > 4 else mod
                self.ent_name.delete(0, tk.END)
                self.ent_name.insert(0, f"Toyota {label}" + (f" {gen}" if gen else ""))

    def on_decode_vin(self):
        is_en = get_language() == "en"
        vin = self.ent_vin.get().strip().upper()
        if not vin:
            messagebox.showinfo(
                "VIN Decoder",
                "Enter a 17-character VIN first." if is_en else "Εισάγετε πρώτα έναν 17-ψήφιο αριθμό πλαισίου (VIN).",
                parent=self
            )
            return
        dec = decode_vin(vin)
        if not dec.get("valid"):
            self.lbl_vin_status.configure(text=f"❌ {dec.get('error', 'Invalid VIN')}", fg="#f87171")
            return

        self.ent_vin.delete(0, tk.END)
        self.ent_vin.insert(0, dec["vin"])
        mod = dec.get("detected_model", "")
        gen = dec.get("detected_generation", "")
        yr = dec.get("model_year", "")
        yr_span = dec.get("year_range", "")
        if mod and mod != "Toyota Unknown":
            self.cmb_model.set(mod.upper())
        if gen or isinstance(yr, int) or yr_span:
            if gen and isinstance(yr, int):
                gen_txt = f"{gen} ({yr})"
            elif gen and yr_span:
                short_span = yr_span.split(" (")[0]
                gen_txt = f"{gen} | {short_span}"
            else:
                gen_txt = gen or str(yr)
            self.ent_gen.delete(0, tk.END)
            self.ent_gen.insert(0, gen_txt)
        eng = dec.get("detected_engine", "")
        if eng:
            self.ent_eng.delete(0, tk.END)
            self.ent_eng.insert(0, eng)
        self.ent_engine_cc.delete(0, tk.END)
        self.ent_injector_cc.delete(0, tk.END)
        self.ent_injector_cc.insert(0, "190")
        dec_cc = dec.get("engine_cc") or infer_engine_cc_from_text(eng)
        if dec_cc:
            self.ent_engine_cc.insert(0, str(dec_cc))
        if dec.get("suggested_protocol") == "CAN":
            self.cmb_protocol.set("CAN (ISO 15765-4 / 500k)")
        else:
            self.cmb_protocol.set("K-LINE (ISO 9141-2 / KWP2000)")

        if not self._name_manually_edited:
            parts = ["Toyota"]
            if mod and mod != "Toyota Unknown":
                parts.append(mod)
            if gen:
                parts.append(gen)
            elif isinstance(yr, int):
                parts.append(str(yr))
            self.ent_name.delete(0, tk.END)
            self.ent_name.insert(0, " ".join(parts))

        eng_part = f" | Engine: {eng}" if eng else ""
        self.lbl_vin_status.configure(
            text=f"✔️ {dec['manufacturer']} ({dec['country']}) | "
                 f"{'Model' if is_en else 'Μοντέλο'}: {mod} {gen}{eng_part} | {'Year' if is_en else 'Έτος'}: {yr} | [{dec.get('suggested_protocol')}]",
            fg="#34d399"
        )

    def on_open_toyodiy(self):
        import webbrowser
        vin = self.ent_vin.get().strip().upper()
        url = f"https://www.toyodiy.com/parts/q?vin={vin}" if vin else "https://www.toyodiy.com/parts/q.html"
        webbrowser.open(url)

    def on_read_obd_vin(self):
        if not self.read_vin_cb:
            return
        is_en = get_language() == "en"
        self.btn_read_obd.configure(state=tk.DISABLED)
        self.lbl_vin_status.configure(
            text="⏳ Reading VIN from OBD cable..." if is_en else "⏳ Ανάγνωση VIN από το καλώδιο OBD...",
            fg="#fbbf24"
        )

        def worker():
            vin, err = self.read_vin_cb()
            def done():
                if not self.winfo_exists():
                    return
                self.btn_read_obd.configure(state=tk.NORMAL)
                if vin:
                    self.ent_vin.delete(0, tk.END)
                    self.ent_vin.insert(0, vin)
                    self.on_decode_vin()
                else:
                    self.lbl_vin_status.configure(
                        text=f"❌ {err or ('Could not read VIN over OBD. Enter it manually above.' if is_en else 'Αδυναμία ανάγνωσης VIN από OBD. Πληκτρολογήστε το χειροκίνητα.')}",
                        fg="#f87171"
                    )
            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def on_save(self):
        is_en = get_language() == "en"
        vin = self.ent_vin.get().strip().upper()
        model = self.cmb_model.get().strip().upper()
        gen = self.ent_gen.get().strip()
        eng = self.ent_eng.get().strip()
        name = self.ent_name.get().strip()

        if not model and not name:
            messagebox.showwarning(
                "Select Vehicle" if is_en else "Επιλογή Οχήματος",
                "Please select a Toyota model or decode a valid VIN first."
                if is_en else
                "Παρακαλώ επιλέξτε μοντέλο Toyota ή κάντε αποκωδικοποίηση VIN.",
                parent=self
            )
            return

        if not name:
            name = f"Toyota {model.title()}" + (f" {gen}" if gen else "")

        proto_sel = self.cmb_protocol.get()
        proto = "K-LINE" if "K-LINE" in proto_sel else ("CAN" if "CAN" in proto_sel else "AUTO")
        adap = adapter_type_from_label(self.cmb_adapter.get())

        vtype = None
        if self.catalog.is_open() and model:
            matches = self.catalog.search_vehicles(model, "EU")
            if matches:
                vtype = matches[0]["vehicle_type"]

        eng_cc, inj_cc = _parse_fuel_spec_inputs(self.ent_engine_cc.get(), self.ent_injector_cc.get())
        profile = {
            "id": f"veh_{int(time.time())}",
            "name": name,
            "model": model or name.upper(),
            "generation": gen,
            "engine": eng,
            "engine_cc": eng_cc,
            "injector_cc": inj_cc,
            "vin": vin,
            "protocol": proto,
            "adapter_preference": adap,
            "vehicle_type": vtype,
            "installed_categories": [8, 13, 97, 15, 84] if proto == "K-LINE" else [1, 2, 3, 8, 13, 15, 26, 47, 123],
        }
        self.registry.add_or_update(profile)
        self.registry.set_active(profile["id"])
        self.result = profile
        if self.on_vehicle_saved:
            self.on_vehicle_saved(profile)
        self.destroy()


class VehicleManagerDialog(tk.Toplevel):
    """Multi-vehicle profile manager (Add, Edit, Delete, Select)."""

    def __init__(self, parent, on_vehicle_changed=None, read_vin_cb=None):
        super().__init__(parent)
        is_en = get_language() == "en"
        self.title("🚗 Multi-Vehicle Profile Manager" if is_en else "🚗 Διαχείριση Προφίλ Οχημάτων (Multi-Vehicle Manager)")
        self.geometry("780x610")
        self.minsize(720, 565)
        self.configure(bg="#0f172a")
        self.transient(parent)
        self.grab_set()

        self.on_vehicle_changed = on_vehicle_changed
        self.read_vin_cb = read_vin_cb
        self.registry = get_vehicle_registry()
        self.catalog = get_catalog()

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 720) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 540) // 2
            self.geometry(f"+{max(10, x)}+{max(10, y)}")
        except Exception:
            pass

        self.build_ui()

    def build_ui(self):
        is_en = get_language() == "en"
        # Header
        hdr = tk.Frame(self, bg="#1e293b", padx=16, pady=12)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="🚗 Fleet & Vehicle Profile Manager" if is_en else "🚗 Διαχείριση Στόλου & Προφίλ Οχημάτων",
                 font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w")
        tk.Label(hdr, text="Save multiple vehicles, set cable preferences, and auto-cross-check VIN." if is_en else "Αποθηκεύστε πολλαπλά αυτοκίνητα, ορίστε προτιμήσεις καλωδίου και διασταυρώστε αυτόματα το VIN.",
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(2, 0))

        # Main Layout: 2 Columns (Listbox on Left, Edit Form on Right)
        body = tk.Frame(self, bg="#0f172a", padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        left_col = tk.Frame(body, bg="#0f172a", width=260)
        left_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=False, padx=(0, 12))

        tk.Label(left_col, text="Saved Vehicles:" if is_en else "Αποθηκευμένα Οχήματα:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#0f172a").pack(anchor="w", pady=(0, 4))

        self.lst_vehicles = tk.Listbox(left_col, bg="#1e293b", fg="#f8fafc", font=("Segoe UI", 9),
                                       selectbackground="#0284c7", relief="flat", highlightthickness=1,
                                       highlightbackground="#334155", width=28)
        self.lst_vehicles.pack(fill=tk.BOTH, expand=True, pady=(0, 8))
        self.lst_vehicles.bind("<<ListboxSelect>>", self.on_select_vehicle)

        btn_box_left = tk.Frame(left_col, bg="#0f172a")
        btn_box_left.pack(fill=tk.X)

        tk.Button(btn_box_left, text="➕ New" if is_en else "➕ Νέο Όχημα", font=("Segoe UI", 9, "bold"), bg="#059669", fg="#ffffff",
                  relief="flat", cursor="hand2", padx=8, pady=4, command=self.on_new_vehicle).pack(side=tk.LEFT, padx=(0, 4))

        tk.Button(btn_box_left, text="⭐ Active" if is_en else "⭐ Ενεργό", font=("Segoe UI", 9, "bold"), bg="#0284c7", fg="#ffffff",
                  relief="flat", cursor="hand2", padx=8, pady=4, command=self.on_set_active).pack(side=tk.LEFT, padx=(0, 4))

        tk.Button(btn_box_left, text="🗑️", font=("Segoe UI", 9, "bold"), bg="#7f1d1d", fg="#fecaca",
                  relief="flat", cursor="hand2", padx=8, pady=4, command=self.on_delete_vehicle).pack(side=tk.LEFT)

        # Right Column (Edit Form)
        right_col = tk.Frame(body, bg="#1e293b", padx=14, pady=12, highlightthickness=1, highlightbackground="#334155")
        right_col.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        tk.Label(right_col, text="Vehicle Details & Settings" if is_en else "Στοιχεία & Ρυθμίσεις Οχήματος", font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w", pady=(0, 8))

        form_grid = tk.Frame(right_col, bg="#1e293b")
        form_grid.pack(fill=tk.X)

        self._loaded_name = ""
        tk.Label(form_grid, text="Vehicle:" if is_en else "Όχημα:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=0, column=0, sticky="w", pady=4)
        name_f = tk.Frame(form_grid, bg="#1e293b")
        name_f.grid(row=0, column=1, sticky="we", padx=8, pady=4)
        self.ent_name = tk.Entry(name_f, font=("Segoe UI", 9), bg="#0f172a", fg="#38bdf8", relief="flat", width=24)
        self.ent_name.pack(side=tk.LEFT)
        self.ent_name.bind("<KeyRelease>", self._on_name_edited)
        self.ent_name.bind("<Return>", lambda e: self.on_save_vehicle_name())
        self.btn_save_name = tk.Button(
            name_f, text="💾 Save" if is_en else "💾 Αποθήκευση",
            font=("Segoe UI", 8, "bold"), bg="#059669", fg="#ffffff",
            padx=8, pady=2, relief="flat", cursor="hand2",
            command=self.on_save_vehicle_name,
        )

        tk.Label(form_grid, text="VIN Number:" if is_en else "Αριθμός Πλαισίου (VIN):", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=1, column=0, sticky="w", pady=4)
        vin_f = tk.Frame(form_grid, bg="#1e293b")
        vin_f.grid(row=1, column=1, sticky="w", padx=8, pady=4)
        self.ent_vin = tk.Entry(vin_f, font=("Segoe UI", 9), bg="#0f172a", fg="#10b981", relief="flat", width=19)
        self.ent_vin.pack(side=tk.LEFT)
        tk.Button(vin_f, text="🔍 Decode" if is_en else "🔍 Decode", font=("Segoe UI", 8), bg="#334155", fg="#cbd5e1", relief="flat", cursor="hand2", command=self.on_decode_vin_click).pack(side=tk.LEFT, padx=4)
        if self.read_vin_cb:
            self.btn_read_vin_obd = tk.Button(vin_f, text="🔌 OBD", font=("Segoe UI", 8), bg="#4f46e5", fg="#ffffff", relief="flat", cursor="hand2", command=self.on_read_vin_obd_click)
            self.btn_read_vin_obd.pack(side=tk.LEFT)

        tk.Label(form_grid, text="Toyota Model:" if is_en else "Μοντέλο Toyota:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=2, column=0, sticky="w", pady=4)
        model_list = _collect_toyota_models(self.catalog)

        self.cmb_model = ttk.Combobox(form_grid, values=model_list, font=("Segoe UI", 9), width=28)
        self.cmb_model.grid(row=2, column=1, sticky="w", padx=8, pady=4)

        tk.Label(form_grid, text="Generation / Year:" if is_en else "Γενιά / Έτος:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=3, column=0, sticky="w", pady=4)
        self.ent_gen = tk.Entry(form_grid, font=("Segoe UI", 9), bg="#0f172a", fg="#f8fafc", relief="flat", width=30)
        self.ent_gen.grid(row=3, column=1, sticky="w", padx=8, pady=4)

        tk.Label(form_grid, text="Engine:" if is_en else "Κινητήρας (Engine):", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=4, column=0, sticky="w", pady=4)
        self.ent_eng = tk.Entry(form_grid, font=("Segoe UI", 9), bg="#0f172a", fg="#f8fafc", relief="flat", width=30)
        self.ent_eng.grid(row=4, column=1, sticky="w", padx=8, pady=4)

        tk.Label(form_grid, text="Displacement / Injectors:" if is_en else "Κυβισμός / Μπεκ:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=5, column=0, sticky="w", pady=4)
        spec_f = tk.Frame(form_grid, bg="#1e293b")
        spec_f.grid(row=5, column=1, sticky="w", padx=8, pady=4)
        self.ent_engine_cc = tk.Entry(spec_f, font=("Segoe UI", 9), bg="#0f172a", fg="#10b981", relief="flat", width=9)
        self.ent_engine_cc.pack(side=tk.LEFT)
        tk.Label(spec_f, text="cc  |", font=("Segoe UI", 8), fg="#94a3b8", bg="#1e293b").pack(side=tk.LEFT, padx=(4, 6))
        self.ent_injector_cc = tk.Entry(spec_f, font=("Segoe UI", 9), bg="#0f172a", fg="#fbbf24", relief="flat", width=8)
        self.ent_injector_cc.pack(side=tk.LEFT)
        tk.Label(spec_f, text="cc/min", font=("Segoe UI", 8), fg="#94a3b8", bg="#1e293b").pack(side=tk.LEFT, padx=(4, 0))

        tk.Label(form_grid, text="Preferred Adapter:" if is_en else "Προτιμώμενο Καλώδιο:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=6, column=0, sticky="w", pady=4)
        self.cmb_adapter = ttk.Combobox(form_grid, values=[ADAPTER_LABELS[ADAPTER_XHORSE], ADAPTER_LABELS[ADAPTER_PANDA]],
                                        font=("Segoe UI", 9), state="readonly", width=28)
        self.cmb_adapter.grid(row=6, column=1, sticky="w", padx=8, pady=4)

        tk.Label(form_grid, text="Connection Protocol:" if is_en else "Πρωτόκολλο Σύνδεσης:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").grid(row=7, column=0, sticky="w", pady=4)
        self.cmb_protocol = ttk.Combobox(form_grid, values=["AUTO (Auto-Detect)" if is_en else "AUTO (Αυτόματη Ανίχνευση)", "K-LINE (ISO 9141-2 / KWP2000)", "CAN (ISO 15765-4 / 500k)"],
                                         font=("Segoe UI", 9), state="readonly", width=28)
        self.cmb_protocol.grid(row=7, column=1, sticky="w", padx=8, pady=4)

        self.lbl_vin_info = tk.Label(
            right_col, text="", font=("Segoe UI", 8), fg="#38bdf8", bg="#1e293b",
            anchor="w", justify=tk.LEFT, wraplength=420,
        )
        self.lbl_vin_info.pack(fill=tk.X, anchor="w", pady=(8, 4))
        right_col.bind(
            "<Configure>",
            lambda e: self.lbl_vin_info.configure(wraplength=max(260, e.width - 32)),
        )

        btn_save = tk.Button(right_col, text="💾 Save Vehicle Profile" if is_en else "💾 Αποθήκευση Προφίλ Οχήματος", font=("Segoe UI", 10, "bold"),
                             bg="#059669", fg="#ffffff", padx=14, pady=6, relief="flat", cursor="hand2",
                             command=self.on_save_vehicle)
        btn_save.pack(anchor="e", pady=(8, 0))

        self.refresh_list()

    def _refresh_listbox_only(self, select_vid: Optional[str] = None) -> None:
        """Repopulate left vehicle list without overwriting pending edits in the form."""
        self.lst_vehicles.delete(0, tk.END)
        active_id = self.registry.active_id
        target_id = select_vid or active_id
        vehicles = self.registry.get_all()
        for v in vehicles:
            star = "⭐ " if v["id"] == active_id else "   "
            self.lst_vehicles.insert(tk.END, f"{star}{v['name']}")
        for i, v in enumerate(vehicles):
            if v["id"] == target_id:
                self.lst_vehicles.selection_set(i)
                break

    def refresh_list(self, select_vid: Optional[str] = None):
        vehicles = self.registry.get_all()
        if not vehicles:
            self.lst_vehicles.delete(0, tk.END)
            self.on_new_vehicle()
            return
        target_id = select_vid or self.registry.active_id
        self._refresh_listbox_only(select_vid=target_id)
        for v in vehicles:
            if v["id"] == target_id:
                self.load_vehicle_into_form(v)
                break

    def _sync_save_name_btn(self):
        if not hasattr(self, "btn_save_name"):
            return
        cur = self.ent_name.get().strip()
        show = bool(getattr(self, "current_vid", None) and cur and cur != getattr(self, "_loaded_name", ""))
        if show and not self.btn_save_name.winfo_ismapped():
            self.btn_save_name.pack(side=tk.LEFT, padx=(6, 0))
        elif not show and self.btn_save_name.winfo_ismapped():
            self.btn_save_name.pack_forget()

    def _on_name_edited(self, event=None):
        self._sync_save_name_btn()

    def on_save_vehicle_name(self):
        vid = getattr(self, "current_vid", None)
        new_name = self.ent_name.get().strip()
        if not vid or not new_name or new_name == getattr(self, "_loaded_name", ""):
            return
        existing = next((dict(v) for v in self.registry.get_all() if v.get("id") == vid), None)
        if not existing:
            return
        existing["name"] = new_name
        self.registry.add_or_update(existing)
        self._loaded_name = new_name
        self._sync_save_name_btn()
        self._refresh_listbox_only(select_vid=vid)
        if vid == self.registry.active_id and self.on_vehicle_changed:
            self.on_vehicle_changed(self.registry.get_active())

    def on_select_vehicle(self, event=None):
        sel = self.lst_vehicles.curselection()
        if not sel:
            return
        idx = sel[0]
        vehicles = self.registry.get_all()
        if idx < len(vehicles):
            self.load_vehicle_into_form(vehicles[idx])

    def load_vehicle_into_form(self, v: Dict[str, Any]):
        self.current_vid = v.get("id")
        self._loaded_name = v.get("name", "")
        self.ent_name.delete(0, tk.END)
        self.ent_name.insert(0, self._loaded_name)
        self._sync_save_name_btn()

        self.ent_vin.delete(0, tk.END)
        self.ent_vin.insert(0, v.get("vin", ""))

        self.cmb_model.set(v.get("model", ""))

        self.ent_gen.delete(0, tk.END)
        self.ent_gen.insert(0, v.get("generation", ""))

        self.ent_eng.delete(0, tk.END)
        self.ent_eng.insert(0, v.get("engine", ""))

        self.ent_engine_cc.delete(0, tk.END)
        self.ent_injector_cc.delete(0, tk.END)
        eff_cc, eff_inj = get_profile_fuel_specs(v)
        self.ent_engine_cc.insert(0, str(v.get("engine_cc") or eff_cc))
        self.ent_injector_cc.insert(0, str(v.get("injector_cc") or int(eff_inj)))

        proto = v.get("protocol", "AUTO").upper()
        proto_auto = "AUTO (Auto-Detect)" if get_language() == "en" else "AUTO (Αυτόματη Ανίχνευση)"
        if "K-LINE" in proto or "KLINE" in proto:
            self.cmb_protocol.set("K-LINE (ISO 9141-2 / KWP2000)")
        elif "CAN" in proto:
            self.cmb_protocol.set("CAN (ISO 15765-4 / 500k)")
        else:
            self.cmb_protocol.set(proto_auto)

        pref = v.get("adapter_preference", ADAPTER_XHORSE)
        self.cmb_adapter.set(ADAPTER_LABELS.get(pref, ADAPTER_LABELS[ADAPTER_XHORSE]))

        if v.get("vin"):
            dec = decode_vin(v["vin"])
            if dec.get("valid"):
                self.lbl_vin_info.configure(text=f"ℹ️ {dec['manufacturer']} ({dec['country']}) | Έτος: {dec['model_year']}")
            else:
                self.lbl_vin_info.configure(text="")
        else:
            self.lbl_vin_info.configure(text="")

    def on_decode_vin_click(self):
        vin = self.ent_vin.get().strip().upper()
        if not vin:
            messagebox.showinfo("VIN Decoder", "Συμπληρώστε πρώτα έναν αριθμό πλαισίου (VIN).", parent=self)
            return
        dec = decode_vin(vin)
        if not dec.get("valid"):
            messagebox.showerror("VIN Decoder", dec.get("error", "Μη έγκυρο VIN."), parent=self)
            return

        eng = dec.get("detected_engine", "")
        eng_part = f" | Engine: {eng}" if eng else ""
        self.lbl_vin_info.configure(
            text=f"✔️ {dec['manufacturer']} ({dec['country']})\nΜοντέλο: {dec['detected_model']} {dec['detected_generation']}{eng_part} | Έτος: {dec['model_year']}"
        )
        if dec.get("detected_model") and dec["detected_model"] != "Toyota Unknown":
            self.cmb_model.set(dec["detected_model"].upper())
        if dec.get("detected_generation"):
            self.ent_gen.delete(0, tk.END)
            self.ent_gen.insert(0, dec["detected_generation"])
        if eng:
            self.ent_eng.delete(0, tk.END)
            self.ent_eng.insert(0, eng)
        self.ent_engine_cc.delete(0, tk.END)
        self.ent_injector_cc.delete(0, tk.END)
        self.ent_injector_cc.insert(0, "190")
        dec_cc = dec.get("engine_cc") or infer_engine_cc_from_text(eng)
        if dec_cc:
            self.ent_engine_cc.insert(0, str(dec_cc))
        if dec.get("suggested_protocol") == "CAN":
            self.cmb_protocol.set("CAN (ISO 15765-4 / 500k)")
        else:
            self.cmb_protocol.set("K-LINE (ISO 9141-2 / KWP2000)")

    def on_read_vin_obd_click(self):
        if not self.read_vin_cb:
            return
        is_en = get_language() == "en"
        self.btn_read_vin_obd.configure(state=tk.DISABLED)
        self.lbl_vin_info.configure(text="⏳ Reading VIN..." if is_en else "⏳ Ανάγνωση VIN...")

        def worker():
            vin, err = self.read_vin_cb()
            def done():
                if not self.winfo_exists():
                    return
                self.btn_read_vin_obd.configure(state=tk.NORMAL)
                if vin:
                    self.ent_vin.delete(0, tk.END)
                    self.ent_vin.insert(0, vin)
                    self.on_decode_vin_click()
                else:
                    self.lbl_vin_info.configure(text=f"❌ {err or 'VIN read failed'}")
            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def on_new_vehicle(self):
        is_en = get_language() == "en"
        self.current_vid = None
        self._loaded_name = ""
        self.ent_name.delete(0, tk.END)
        self._sync_save_name_btn()
        self.ent_vin.delete(0, tk.END)
        self.cmb_model.set("")
        self.ent_gen.delete(0, tk.END)
        self.ent_eng.delete(0, tk.END)
        self.ent_engine_cc.delete(0, tk.END)
        self.ent_injector_cc.delete(0, tk.END)
        self.ent_injector_cc.insert(0, "190")
        self.cmb_protocol.set("AUTO (Auto-Detect)" if is_en else "AUTO (Αυτόματη Ανίχνευση)")
        self.cmb_adapter.set(ADAPTER_LABELS[ADAPTER_XHORSE])
        self.lbl_vin_info.configure(text="")

    def on_set_active(self):
        sel = self.lst_vehicles.curselection()
        if not sel:
            return
        idx = sel[0]
        vehicles = self.registry.get_all()
        if idx < len(vehicles):
            vid = vehicles[idx]["id"]
            self.registry.set_active(vid)
            self.refresh_list()
            if self.on_vehicle_changed:
                self.on_vehicle_changed(self.registry.get_active())

    def on_delete_vehicle(self):
        sel = self.lst_vehicles.curselection()
        if not sel:
            return
        v = self.registry.get_all()[sel[0]]
        is_en = get_language() == "en"
        if messagebox.askyesno("Delete" if is_en else "Διαγραφή", f"Delete profile «{v['name']}»?" if is_en else f"Θέλετε να διαγράψετε το προφίλ «{v['name']}»;", parent=self):
            self.registry.delete(v["id"])
            self.refresh_list()
            if self.on_vehicle_changed:
                self.on_vehicle_changed(self.registry.get_active())

    def on_save_vehicle(self):
        is_en = get_language() == "en"
        vin = self.ent_vin.get().strip().upper()
        model = self.cmb_model.get().strip().upper()
        gen = self.ent_gen.get().strip()
        eng = self.ent_eng.get().strip()
        name = self.ent_name.get().strip()
        if not model and not name:
            messagebox.showwarning(
                "Model Required" if is_en else "Απαιτείται Μοντέλο",
                "Select a Toyota model or decode a VIN first." if is_en else "Επιλέξτε μοντέλο Toyota ή κάντε αποκωδικοποίηση VIN.",
                parent=self
            )
            return
        if not name:
            name = f"Toyota {model.title()}" + (f" {gen}" if gen else "")

        proto_sel = self.cmb_protocol.get()
        proto = "K-LINE" if "K-LINE" in proto_sel else ("CAN" if "CAN" in proto_sel else "AUTO")

        adap_sel = self.cmb_adapter.get()
        adap = adapter_type_from_label(adap_sel)

        # Εύρεση vehicle_type από το catalog
        vtype = None
        if self.catalog.is_open() and model:
            matches = self.catalog.search_vehicles(model, "EU")
            if matches:
                vtype = matches[0]["vehicle_type"]

        vid = getattr(self, "current_vid", None) or f"veh_{int(time.time())}"
        existing = next((v for v in self.registry.get_all() if v.get("id") == vid), {})

        # Preserve probed capabilities, region, and custom categories when editing
        default_cats = [8, 13, 97, 15, 84] if proto == "K-LINE" else [1, 2, 3, 8, 13, 15, 26, 47, 123]
        if existing.get("protocol") == proto and existing.get("installed_categories"):
            installed_cats = existing["installed_categories"]
        else:
            installed_cats = default_cats

        eng_cc, inj_cc = _parse_fuel_spec_inputs(self.ent_engine_cc.get(), self.ent_injector_cc.get())
        profile = {
            "id": vid,
            "name": name,
            "model": model,
            "generation": gen,
            "engine": eng,
            "engine_cc": eng_cc,
            "injector_cc": inj_cc,
            "vin": vin,
            "protocol": proto,
            "adapter_preference": adap,
            "region": existing.get("region", "EU"),
            "vehicle_type": vtype if vtype is not None else existing.get("vehicle_type"),
            "installed_categories": installed_cats,
            "capabilities": existing.get("capabilities"),
        }

        self.registry.add_or_update(profile)
        self.registry.set_active(profile["id"])
        self.refresh_list()
        messagebox.showinfo("Αποθήκευση", f"Το προφίλ «{name}» αποθηκεύτηκε επιτυχώς!", parent=self)
        if self.on_vehicle_changed:
            self.on_vehicle_changed(self.registry.get_active())


# ─────────────────────────────────────────────────────────────────────────────
# 3. AUTO-DISCOVERY CROSS-CHECK DIALOG
# ─────────────────────────────────────────────────────────────────────────────

def handle_vin_cross_check(parent, live_vin: str, on_vehicle_switched=None) -> bool:
    """
    Εκτελεί cross-check του αναγνωσθέντος VIN και προβάλλει έξυπνο διάλογο
    σε περίπτωση αναντιστοιχίας οχήματος.
    """
    reg = get_vehicle_registry()
    res = reg.cross_check_vin(live_vin)
    status = res.get("status")

    if status == "MATCH":
        return True

    elif status == "MATCH_VIN_UPDATED":
        messagebox.showinfo("Επιβεβαίωση VIN", res["message"], parent=parent)
        return True

    elif status == "SWITCH_EXISTING":
        sug = res.get("suggested_vehicle", {})
        prompt = (
            f"⚠️ ΕΝΤΟΠΙΣΤΗΚΕ ΑΛΛΟ ΟΧΗΜΑ!\n\n"
            f"Συνδέθηκε όχημα με VIN: {live_vin}\n"
            f"Αντιστοιχεί στο αποθηκευμένο προφίλ: «{sug.get('name')}».\n\n"
            f"Ενεργό προφίλ αυτή τη στιγμή: «{reg.get_active()['name']}».\n\n"
            f"Θέλετε να μεταβείτε αυτόματα στο προφίλ του «{sug.get('name')}»;"
        )
        if messagebox.askyesno("Αυτόματη Εναλλαγή Οχήματος", prompt, parent=parent):
            reg.set_active(sug["id"])
            if on_vehicle_switched:
                on_vehicle_switched(reg.get_active())
            return True
        return False

    elif status == "NEW_VEHICLE":
        det = res.get("detected_info", {})
        prompt = (
            f"🔍 ΕΝΤΟΠΙΣΤΗΚΕ ΝΕΟ ΟΧΗΜΑ!\n\n"
            f"VIN: {live_vin}\n"
            f"Κατασκευαστής: {det.get('manufacturer')} ({det.get('country')})\n"
            f"Μοντέλο: {det.get('detected_model')} {det.get('detected_generation')} (Έτος: {det.get('model_year')})\n\n"
            f"Θέλετε να δημιουργήσετε νέο προφίλ για αυτό το αυτοκίνητο;"
        )
        if messagebox.askyesno("Νέο Όχημα", prompt, parent=parent):
            dlg = VehicleManagerDialog(parent, on_vehicle_changed=on_vehicle_switched)
            dlg.on_new_vehicle()
            dlg.ent_vin.insert(0, live_vin)
            dlg.on_decode_vin_click()
            return True
        return False

    return True


# ─────────────────────────────────────────────────────────────────────────────
# 4. TAB 6: ECU CUSTOMIZATIONS VIEW (Filtered by Vehicle Compatibility)
# ─────────────────────────────────────────────────────────────────────────────

class CustomizationsTabFrame(tk.Frame):
    """
    ECU Customizations Tab (Techstream Customize)
    with strict per-vehicle compatibility filtering.
    """

    def __init__(self, parent, get_active_vehicle_cb, get_connection_cb, open_can_session_cb=None, on_select_vehicle_cb=None):
        super().__init__(parent, bg="#0b1120", padx=12, pady=12)
        self.get_active_vehicle_cb = get_active_vehicle_cb
        self.get_connection_cb = get_connection_cb
        self.open_can_session_cb = open_can_session_cb
        self.on_select_vehicle_cb = on_select_vehicle_cb
        self.cust_mgr = get_customize_manager()
        self.items = []
        self.choice_combos = {}

        self.build_ui()

    def build_ui(self):
        # Top Toolbar
        top_bar = tk.Frame(self, bg="#1e293b", padx=14, pady=10, highlightthickness=1, highlightbackground="#334155")
        top_bar.pack(fill=tk.X, pady=(0, 10))

        v = self.get_active_vehicle_cb()
        self.lbl_veh_title = tk.Label(top_bar, text=t("cust_title", name=v.get("name")),
                                      font=("Segoe UI", 11, "bold"), fg="#38bdf8", bg="#1e293b")
        self.lbl_veh_title.pack(side=tk.LEFT)

        btn_box = tk.Frame(top_bar, bg="#1e293b")
        btn_box.pack(side=tk.RIGHT)

        self.btn_cust_refresh = tk.Button(btn_box, text=t("cust_refresh"), font=("Segoe UI", 9, "bold"), bg="#334155", fg="#f8fafc",
                                          padx=10, pady=4, relief="flat", cursor="hand2", command=self.reload_items)
        self.btn_cust_refresh.pack(side=tk.LEFT, padx=4)

        self.btn_cust_read = tk.Button(btn_box, text=t("cust_read_all"), font=("Segoe UI", 9, "bold"), bg="#0284c7", fg="#ffffff",
                                       padx=10, pady=4, relief="flat", cursor="hand2", command=self.on_read_all)
        self.btn_cust_read.pack(side=tk.LEFT, padx=4)

        self.btn_cust_edit = tk.Button(btn_box, text="✏️ Edit / Write" if get_language() == "en" else "✏️ Επεξεργασία / Εγγραφή",
                                       font=("Segoe UI", 9, "bold"), bg="#059669", fg="#ffffff",
                                       padx=10, pady=4, relief="flat", cursor="hand2", command=self.on_edit_selected)
        self.btn_cust_edit.pack(side=tk.LEFT, padx=4)

        # Main Split: Categories on Left, Settings Table on Right
        split_frame = tk.Frame(self, bg="#0b1120")
        split_frame.pack(fill=tk.BOTH, expand=True)

        # Left Categories Pane
        left_cat = tk.Frame(split_frame, bg="#1e293b", width=240, padx=10, pady=10, highlightthickness=1, highlightbackground="#334155")
        left_cat.pack(side=tk.LEFT, fill=tk.BOTH, expand=False, padx=(0, 10))

        self.lbl_cust_cats = tk.Label(left_cat, text=t("cust_cats"), font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b")
        self.lbl_cust_cats.pack(anchor="w", pady=(0, 6))

        self.lst_cats = tk.Listbox(left_cat, bg="#0f172a", fg="#f8fafc", font=("Segoe UI", 9),
                                   selectbackground="#0284c7", relief="flat", highlightthickness=0, width=26)
        self.lst_cats.pack(fill=tk.BOTH, expand=True)
        self.lst_cats.bind("<<ListboxSelect>>", self.on_category_select)

        # Right Items Table
        self.right_pane = tk.Frame(split_frame, bg="#1e293b", padx=12, pady=10, highlightthickness=1, highlightbackground="#334155")
        self.right_pane.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        # Empty / Incompatible Placeholder Frame
        self.placeholder_frame = tk.Frame(self.right_pane, bg="#1e293b")

        # Treeview for settings
        cols = ("name", "ecu", "current", "choices", "action")
        self.tree = ttk.Treeview(self.right_pane, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text=t("cust_col_name"))
        self.tree.heading("ecu", text=t("cust_col_ecu"))
        self.tree.heading("current", text=t("cust_col_cur"))
        self.tree.heading("choices", text=t("cust_col_choices"))
        self.tree.heading("action", text=t("cust_col_action"))

        self.tree.column("name", width=260, anchor="w")
        self.tree.column("ecu", width=140, anchor="w")
        self.tree.column("current", width=120, anchor="center")
        self.tree.column("choices", width=220, anchor="w")
        self.tree.column("action", width=100, anchor="center")

        sb = ttk.Scrollbar(self.right_pane, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Double-1>", lambda e: self.on_edit_selected())

        self.sb = sb
        self._item_by_id = {}
        self.reload_items()

    def apply_language(self):
        """Refresh all UI labels/headings in this tab for the active language."""
        self.btn_cust_refresh.configure(text=t("cust_refresh"))
        self.btn_cust_read.configure(text=t("cust_read_all"))
        if hasattr(self, "btn_cust_edit"):
            self.btn_cust_edit.configure(text="✏️ Edit / Write" if get_language() == "en" else "✏️ Επεξεργασία / Εγγραφή")
        self.lbl_cust_cats.configure(text=t("cust_cats"))
        self.tree.heading("name", text=t("cust_col_name"))
        self.tree.heading("ecu", text=t("cust_col_ecu"))
        self.tree.heading("current", text=t("cust_col_cur"))
        self.tree.heading("choices", text=t("cust_col_choices"))
        self.tree.heading("action", text=t("cust_col_action"))
        self.reload_items()

    def reload_items(self):
        v = self.get_active_vehicle_cb()
        if not v.get("id"):
            is_en = get_language() == "en"
            self.lbl_veh_title.configure(text="⚙️ Customizations (No Vehicle Selected)" if is_en else "⚙️ Προσαρμογές (Δεν έχει επιλεγεί όχημα)")
            self.show_no_vehicle_view()
            return
        self.lbl_veh_title.configure(text=t("cust_title", name=v.get("name")))

        if not is_catalog_available():
            self.show_no_catalog_view()
            return

        self.items = self.cust_mgr.get_customizations_for_vehicle(v)
        self._item_by_id = {str(itm["item_id"]): itm for itm in self.items}
        if not self.items:
            self.show_incompatible_view(v)
            return

        # Show Table
        self.placeholder_frame.pack_forget()
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.sb.pack(side=tk.RIGHT, fill=tk.Y)

        # Populate Categories
        categories = sorted(list(set(item["friendly_category"] for item in self.items)))
        self.lst_cats.delete(0, tk.END)
        self.lst_cats.insert(tk.END, t("cust_all_cats"))
        for cat in categories:
            self.lst_cats.insert(tk.END, cat)
        self.lst_cats.selection_set(0)

        self.filter_items(None)

    def filter_items(self, category_filter=None):
        for item in self.tree.get_children():
            self.tree.delete(item)

        all_label = t("cust_all_cats")
        for itm in self.items:
            if category_filter and category_filter != all_label:
                if itm["friendly_category"] != category_filter:
                    continue

            choices_str = ", ".join(c["name"] for c in itm.get("choices", []))
            self.tree.insert("", tk.END, values=(
                itm["item_name"],
                itm["ecu_name"],
                t("cust_press_read"),
                choices_str or t("cust_binary"),
                t("cust_ready")
            ), tags=(str(itm["item_id"]),))

    def on_category_select(self, event=None):
        sel = self.lst_cats.curselection()
        if not sel:
            return
        cat_name = self.lst_cats.get(sel[0])
        self.filter_items(cat_name)

    def show_no_vehicle_view(self):
        is_en = get_language() == "en"
        self.tree.pack_forget()
        self.sb.pack_forget()
        self.placeholder_frame.pack(fill=tk.BOTH, expand=True)
        for child in self.placeholder_frame.winfo_children():
            child.destroy()

        tk.Label(
            self.placeholder_frame,
            text="🚗 No Toyota Model Selected" if is_en else "🚗 Δεν έχει επιλεγεί Μοντέλο Toyota",
            font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b"
        ).pack(pady=(40, 8))
        tk.Label(
            self.placeholder_frame,
            text="Select your Toyota model or decode your VIN to view compatible ECU customizations."
            if is_en else
            "Επιλέξτε το μοντέλο Toyota σας ή κάντε αποκωδικοποίηση VIN για να δείτε τις συμβατές προσαρμογές ECU.",
            font=("Segoe UI", 10), fg="#cbd5e1", bg="#1e293b", justify=tk.CENTER
        ).pack(pady=6)
        if self.on_select_vehicle_cb:
            tk.Button(
                self.placeholder_frame,
                text="🔍 Select Model / VIN Decode" if is_en else "🔍 Επιλογή Μοντέλου / VIN Decode",
                font=("Segoe UI", 10, "bold"), bg="#059669", fg="#ffffff",
                padx=16, pady=6, relief="flat", cursor="hand2",
                command=self.on_select_vehicle_cb
            ).pack(pady=12)

    def show_incompatible_view(self, v: Dict[str, Any]):
        self.tree.pack_forget()
        self.sb.pack_forget()
        self.placeholder_frame.pack(fill=tk.BOTH, expand=True)

        for child in self.placeholder_frame.winfo_children():
            child.destroy()

        tk.Label(self.placeholder_frame, text=t("cust_incompat_title"),
                 font=("Segoe UI", 12, "bold"), fg="#fbbf24", bg="#1e293b").pack(pady=(40, 8))

        msg = t("cust_incompat_msg", name=v.get("name"))
        tk.Label(self.placeholder_frame, text=msg, font=("Segoe UI", 10), fg="#cbd5e1", bg="#1e293b", justify=tk.CENTER).pack(pady=6)

    def show_no_catalog_view(self):
        self.tree.pack_forget()
        self.sb.pack_forget()
        self.placeholder_frame.pack(fill=tk.BOTH, expand=True)

        for child in self.placeholder_frame.winfo_children():
            child.destroy()

        tk.Label(self.placeholder_frame, text=t("cust_nocat_title"),
                 font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b").pack(pady=(40, 8))

        msg = t("cust_nocat_msg")
        tk.Label(self.placeholder_frame, text=msg, font=("Segoe UI", 10), fg="#cbd5e1", bg="#1e293b", justify=tk.CENTER).pack(pady=6)

        tk.Button(self.placeholder_frame, text=t("cust_nocat_btn"), font=("Segoe UI", 10, "bold"),
                  bg="#0284c7", fg="#ffffff", padx=16, pady=6, relief="flat", cursor="hand2",
                  command=lambda: CatalogDownloadDialog(self.winfo_toplevel(), on_complete_callback=self.reload_items)).pack(pady=12)

    def _resolve_tx_id(self, itm: Dict[str, Any]) -> int:
        """Map customization ECU metadata to its standard Toyota CAN Tx address."""
        from toyota_can import (
            CAN_ADDR_BODY_GATEWAY, CAN_ADDR_AIR_CONDITIONER, CAN_ADDR_METER_CLUSTER,
            CAN_ADDR_ENGINE, CAN_ADDR_HYBRID, CAN_ADDR_TRANSMISSION,
            CAN_ADDR_ABS_VSC, CAN_ADDR_EPS_EMPS, CAN_ADDR_AIRBAG_SRS,
        )
        ecu_name = (itm.get("ecu_name") or "").upper()
        if "AIR" in ecu_name and "BAG" not in ecu_name or "A/C" in ecu_name or "CLIMATE" in ecu_name:
            return CAN_ADDR_AIR_CONDITIONER
        if "SRS" in ecu_name or "AIRBAG" in ecu_name:
            return CAN_ADDR_AIRBAG_SRS
        if "HYBRID" in ecu_name or "HV" in ecu_name:
            return CAN_ADDR_HYBRID
        if "TRANS" in ecu_name or "ECT" == ecu_name:
            return CAN_ADDR_TRANSMISSION
        if "METER" in ecu_name or "COMBINATION" in ecu_name or "CLUSTER" in ecu_name:
            return CAN_ADDR_METER_CLUSTER
        if "ENGINE" in ecu_name or "EFI" in ecu_name:
            return CAN_ADDR_ENGINE
        if "ABS" in ecu_name or "VSC" in ecu_name or "BRAKE" in ecu_name:
            return CAN_ADDR_ABS_VSC
        if "EPS" in ecu_name or "STEER" in ecu_name:
            return CAN_ADDR_EPS_EMPS
        return CAN_ADDR_BODY_GATEWAY

    def on_read_all(self):
        conn = self.get_connection_cb()
        is_en = get_language() == "en"
        if not conn or conn == "DISCONNECTED":
            messagebox.showwarning(
                "Warning" if is_en else "Προσοχή",
                "Connect to the vehicle first." if is_en else "Συνδεθείτε πρώτα στο όχημα.",
                parent=self
            )
            return

        row_ids = list(self.tree.get_children())
        if not row_ids:
            return

        # Collect items on the main thread before spawning background I/O
        work_items = []
        for row_id in row_ids:
            tags = self.tree.item(row_id, "tags")
            itm = self._item_by_id.get(str(tags[0])) if tags else None
            if itm:
                work_items.append((row_id, itm))
        if not work_items:
            return

        # Live hardware read over CAN UDS (Service 0x22)
        v = self.get_active_vehicle_cb()
        adapter_type = v.get("adapter_preference", ADAPTER_XHORSE)
        self.btn_cust_read.configure(state=tk.DISABLED)

        def _open_can():
            if self.open_can_session_cb:
                return self.open_can_session_cb(adapter_type)
            from contextlib import contextmanager
            from toyota_adapter import get_adapter
            from toyota_can import ToyotaCANClient

            @contextmanager
            def _standalone():
                ad = get_adapter(adapter_type)
                ok_c, err_c = ad.connect("CAN")
                if not ok_c:
                    yield None, err_c
                    return
                try:
                    yield ToyotaCANClient(ad), None
                finally:
                    ad.disconnect()
            return _standalone()

        def worker():
            try:
                with _open_can() as (client, err_msg):
                    if client is None:
                        err_txt = str(err_msg or "CAN connection failed")
                        self.after(0, lambda m=err_txt: (
                            messagebox.showerror("CAN Connection Error" if is_en else "Σφάλμα Σύνδεσης CAN", m, parent=self)
                            if self.winfo_exists() else None
                        ))
                        return

                    for row_id, itm in work_items:
                        tx_id = self._resolve_tx_id(itm)
                        val, choice_label = self.cust_mgr.read_item_value(client, tx_id, itm)
                        status_txt = t("cust_verified") if val is not None else ("N/A" if is_en else "Μη διαθέσιμο")

                        def upd(rid=row_id, ch=choice_label, st=status_txt):
                            if self.winfo_exists() and self.tree.exists(rid):
                                vals = list(self.tree.item(rid, "values"))
                                vals[2] = ch
                                vals[4] = st
                                self.tree.item(rid, values=vals)

                        self.after(0, upd)
            finally:
                self.after(0, lambda: self.btn_cust_read.configure(state=tk.NORMAL) if self.winfo_exists() else None)

        threading.Thread(target=worker, daemon=True).start()

    def on_edit_selected(self):
        """Open a modal dialog to modify and write the selected customization parameter."""
        is_en = get_language() == "en"
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo(
                "Select Setting" if is_en else "Επιλογή Ρύθμισης",
                "Select a customization row first." if is_en else "Επιλέξτε πρώτα μια παράμετρο από τη λίστα.",
                parent=self
            )
            return

        conn = self.get_connection_cb()
        if not conn or conn == "DISCONNECTED":
            messagebox.showwarning(
                "Warning" if is_en else "Προσοχή",
                "Connect to the vehicle first." if is_en else "Συνδεθείτε πρώτα στο όχημα.",
                parent=self
            )
            return

        row_id = sel[0]
        tags = self.tree.item(row_id, "tags")
        itm = self._item_by_id.get(str(tags[0])) if tags else None
        if not itm:
            return

        choices = itm.get("choices") or [{"value": 0, "name": "OFF (0)"}, {"value": 1, "name": "ON (1)"}]

        dlg = tk.Toplevel(self.winfo_toplevel())
        dlg.title("✏️ Edit Customization" if is_en else "✏️ Επεξεργασία Προσαρμογής")
        dlg.configure(bg="#0f172a")
        dlg.geometry("440x240")
        dlg.resizable(False, False)
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()

        body = tk.Frame(dlg, bg="#0f172a", padx=18, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(body, text=itm["item_name"], font=("Segoe UI", 11, "bold"), fg="#38bdf8", bg="#0f172a", wraplength=400, justify=tk.LEFT).pack(anchor="w")
        tk.Label(body, text=f"ECU: {itm.get('ecu_name', '')}", font=("Segoe UI", 8), fg="#94a3b8", bg="#0f172a").pack(anchor="w", pady=(2, 12))

        tk.Label(body, text="New Value:" if is_en else "Νέα Τιμή:", font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#0f172a").pack(anchor="w")
        labels = [f"{c['name']} ({c['value']})" for c in choices]
        cmb = ttk.Combobox(body, values=labels, state="readonly", font=("Segoe UI", 9), width=42)
        cmb.pack(fill=tk.X, pady=(4, 16))
        cur_vals = self.tree.item(row_id, "values")
        cur_label = str(cur_vals[2]) if cur_vals and len(cur_vals) > 2 else ""
        pre_idx = next((i for i, c in enumerate(choices) if str(c["name"]) == cur_label), 0)
        cmb.current(pre_idx)

        btns = tk.Frame(body, bg="#0f172a")
        btns.pack(fill=tk.X, side=tk.BOTTOM)
        btn_write = tk.Button(btns, text="💾 Write to ECU" if is_en else "💾 Εγγραφή στον ECU", font=("Segoe UI", 9, "bold"),
                              bg="#059669", fg="#ffffff", padx=14, pady=5, relief="flat", cursor="hand2")
        btn_write.pack(side=tk.RIGHT, padx=(6, 0))
        btn_cancel = tk.Button(btns, text="Cancel" if is_en else "Ακύρωση", font=("Segoe UI", 9),
                               bg="#334155", fg="#f8fafc", padx=12, pady=5, relief="flat", cursor="hand2", command=dlg.destroy)
        btn_cancel.pack(side=tk.RIGHT)

        def on_write():
            idx = cmb.current()
            if idx < 0:
                return
            chosen = choices[idx]
            new_val = chosen["value"]
            new_name = chosen["name"]

            v = self.get_active_vehicle_cb()
            adapter_type = v.get("adapter_preference", ADAPTER_XHORSE)
            btn_write.configure(state=tk.DISABLED, text="⏳ Writing..." if is_en else "⏳ Εγγραφή...")
            btn_cancel.configure(state=tk.DISABLED)

            def _open_can():
                if self.open_can_session_cb:
                    return self.open_can_session_cb(adapter_type)
                from contextlib import contextmanager
                from toyota_adapter import get_adapter
                from toyota_can import ToyotaCANClient

                @contextmanager
                def _standalone():
                    ad = get_adapter(adapter_type)
                    ok_c, err_c = ad.connect("CAN")
                    if not ok_c:
                        yield None, err_c
                        return
                    try:
                        yield ToyotaCANClient(ad), None
                    finally:
                        ad.disconnect()
                return _standalone()

            def write_worker():
                ok_w = False
                msg_w = ""
                err_conn = None
                try:
                    with _open_can() as (client, err_c):
                        if client is None:
                            err_conn = str(err_c or "CAN connection failed")
                        else:
                            tx_id = self._resolve_tx_id(itm)
                            ok_w, msg_w = self.cust_mgr.write_item_value(client, tx_id, itm, new_val)
                except Exception as ex:
                    msg_w = str(ex)

                def finish(ok_res=ok_w, msg_res=msg_w, conn_err=err_conn):
                    if not dlg.winfo_exists():
                        return
                    btn_write.configure(state=tk.NORMAL, text="💾 Write to ECU" if is_en else "💾 Εγγραφή στον ECU")
                    btn_cancel.configure(state=tk.NORMAL)
                    if conn_err:
                        messagebox.showerror("CAN Error" if is_en else "Σφάλμα CAN", conn_err, parent=dlg)
                        return
                    if ok_res is not False:
                        if self.winfo_exists() and self.tree.exists(row_id):
                            vals = list(self.tree.item(row_id, "values"))
                            vals[2] = new_name if ok_res else "—"
                            vals[4] = t("cust_verified" if ok_res else "cust_unverified")
                            self.tree.item(row_id, values=vals)
                        if ok_res:
                            messagebox.showinfo("Success" if is_en else "Επιτυχία", msg_res, parent=dlg)
                        else:
                            messagebox.showwarning(t("cust_unverified"), t("cust_read_again"), parent=dlg)
                        dlg.destroy()
                    else:
                        messagebox.showerror("Write Failed" if is_en else "Αποτυχία Εγγραφής", msg_res, parent=dlg)

                self.after(0, finish)

            threading.Thread(target=write_worker, daemon=True).start()

        btn_write.configure(command=on_write)


# ─────────────────────────────────────────────────────────────────────────────
# 5. GITHUB RELEASES AUTO-UPDATER DIALOG
# ─────────────────────────────────────────────────────────────────────────────

class UpdateDialog(tk.Toplevel):
    """Checks GitHub Releases (Public or Private via .env GITHUB_TOKEN) and installs updates."""

    def __init__(self, parent, current_version: str = "0.5.1", on_close_app_cb=None):
        super().__init__(parent)
        self.current_version = current_version
        self.on_close_app_cb = on_close_app_cb
        self.release_info = None
        self.selected_asset = None
        self.cancel_event = threading.Event()
        self.is_downloading = False

        is_en = get_language() == "en"
        self.title("🔄 Check for Updates (GitHub Releases)" if is_en else "🔄 Έλεγχος για Ενημερώσεις (GitHub Releases)")
        self.geometry("600x480")
        self.resizable(False, False)
        self.configure(bg="#0f172a")
        self.transient(parent)
        self.grab_set()

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 600) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 480) // 2
            self.geometry(f"+{max(10, x)}+{max(10, y)}")
        except Exception:
            pass

        self.build_ui()
        self.after(150, self.start_check)

    def build_ui(self):
        import toyota_updater
        is_en = get_language() == "en"

        hdr = tk.Frame(self, bg="#1e293b", padx=16, pady=12)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="🚀 Toyota Diagnostic Suite — Software Update" if is_en else "🚀 Ενημέρωση Λογισμικού (GitHub)",
                 font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w")
        tk.Label(hdr, text=f"{'Installed version' if is_en else 'Εγκατεστημένη έκδοση'}: v{self.current_version}  |  Repo: {toyota_updater.GITHUB_REPO}",
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(2, 0))

        body = tk.Frame(self, bg="#0f172a", padx=16, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        self.lbl_status = tk.Label(body, text="⏳ Checking GitHub Releases..." if is_en else "⏳ Έλεγχος στο GitHub Releases...",
                                   font=("Segoe UI", 10, "bold"), fg="#fbbf24", bg="#0f172a", wraplength=560, justify=tk.LEFT)
        self.lbl_status.pack(anchor="w", pady=(0, 8))

        # Release notes box
        self.txt_notes = tk.Text(body, height=10, font=("Consolas", 8), bg="#1e293b", fg="#cbd5e1",
                                 relief="flat", highlightthickness=1, highlightbackground="#334155", wrap=tk.WORD)
        self.txt_notes.pack(fill=tk.BOTH, expand=True, pady=(0, 8))
        self.txt_notes.configure(state=tk.DISABLED)

        # Optional Private Repo GitHub Token row (.env)
        f_tok = tk.Frame(body, bg="#1e293b", padx=10, pady=6, highlightthickness=1, highlightbackground="#334155")
        f_tok.pack(fill=tk.X, pady=(0, 8))
        tk.Label(f_tok, text="GitHub Token (Private Repo, optional):" if is_en else "GitHub Token (Private Repo, προαιρετικό):",
                 font=("Segoe UI", 8, "bold"), fg="#94a3b8", bg="#1e293b").pack(side=tk.LEFT)
        self.ent_token = tk.Entry(f_tok, font=("Consolas", 8), bg="#090d16", fg="#38bdf8", relief="flat", show="*", width=26)
        self.ent_token.pack(side=tk.LEFT, padx=8)
        saved_tok = toyota_updater.get_github_token()
        if saved_tok:
            self.ent_token.insert(0, saved_tok)
        tk.Button(f_tok, text="🔄 Save & Recheck" if is_en else "🔄 Αποθήκευση & Έλεγχος",
                  font=("Segoe UI", 8, "bold"), bg="#334155", fg="#f8fafc", relief="flat", cursor="hand2",
                  padx=8, pady=2, command=self.on_save_token_recheck).pack(side=tk.RIGHT)

        # Download progress
        self.progress = ttk.Progressbar(body, orient="horizontal", mode="determinate", length=560)
        self.progress.pack(fill=tk.X, pady=(0, 4))
        self.lbl_dl = tk.Label(body, text="", font=("Segoe UI", 8), fg="#64748b", bg="#0f172a")
        self.lbl_dl.pack(anchor="w", pady=(0, 8))

        # Action bar
        foot = tk.Frame(body, bg="#0f172a")
        foot.pack(fill=tk.X)
        self.btn_install = tk.Button(foot, text="⬇️ Download & Install Update" if is_en else "⬇️ Λήψη & Εγκατάσταση",
                                     font=("Segoe UI", 9, "bold"), bg="#059669", fg="#ffffff", relief="flat",
                                     cursor="hand2", padx=14, pady=5, state=tk.DISABLED, command=self.start_download)
        self.btn_install.pack(side=tk.LEFT)
        self.btn_browser = tk.Button(foot, text="🌐 GitHub Releases", font=("Segoe UI", 9), bg="#1e293b", fg="#38bdf8",
                                     relief="flat", cursor="hand2", padx=10, pady=5, command=self.on_open_releases)
        self.btn_browser.pack(side=tk.LEFT, padx=8)
        self.btn_close = tk.Button(foot, text="Close" if is_en else "Κλείσιμο", font=("Segoe UI", 9),
                                   bg="#334155", fg="#f8fafc", relief="flat", cursor="hand2", padx=12, pady=5,
                                   command=self.on_close)
        self.btn_close.pack(side=tk.RIGHT)

    def _set_notes(self, text: str):
        self.txt_notes.configure(state=tk.NORMAL)
        self.txt_notes.delete("1.0", tk.END)
        self.txt_notes.insert("1.0", text or "")
        self.txt_notes.configure(state=tk.DISABLED)

    def on_save_token_recheck(self):
        import toyota_updater
        tok = self.ent_token.get().strip()
        toyota_updater.save_github_token(tok)
        self.start_check()

    def on_open_releases(self):
        import webbrowser, toyota_updater
        webbrowser.open(f"https://github.com/{toyota_updater.GITHUB_REPO}/releases")

    def on_close(self):
        if self.is_downloading:
            self.cancel_event.set()
        self.destroy()

    def start_check(self):
        import toyota_updater
        is_en = get_language() == "en"
        self.btn_install.configure(state=tk.DISABLED)
        self.lbl_status.configure(text="⏳ Checking GitHub Releases..." if is_en else "⏳ Έλεγχος στο GitHub Releases...", fg="#fbbf24")
        tok = self.ent_token.get().strip()

        def worker():
            rel, err = toyota_updater.fetch_latest_release(token=tok)
            def done():
                if not self.winfo_exists():
                    return
                if err == "PRIVATE_AUTH_REQUIRED":
                    self.lbl_status.configure(
                        text="🔒 Private repository: enter a GitHub Token above (saved in .env) or download manually from GitHub Releases."
                        if is_en else
                        "🔒 Ιδιωτικό αποθετήριο: εισάγετε GitHub Token παραπάνω (αποθηκεύεται στο .env) ή κατεβάστε από το GitHub Releases.",
                        fg="#fbbf24"
                    )
                    self._set_notes("")
                    return
                if err or not rel:
                    self.lbl_status.configure(text=f"❌ {err or 'Update check failed'}", fg="#f87171")
                    return

                self.release_info = rel
                latest_tag = rel.get("tag_name") or rel.get("version") or ""
                self._set_notes(rel.get("body") or "(No release notes)")
                newer = toyota_updater.is_newer_version(latest_tag, self.current_version)
                asset = toyota_updater.pick_release_asset(rel.get("assets", []), prefer_setup=True)
                self.selected_asset = asset

                if newer and asset:
                    mb = asset["size"] / (1024 * 1024) if asset.get("size") else 0.0
                    self.lbl_status.configure(
                        text=f"✨ New version available: {latest_tag} ({asset['name']}, {mb:.1f} MB)"
                        if is_en else
                        f"✨ Διαθέσιμη νέα έκδοση: {latest_tag} ({asset['name']}, {mb:.1f} MB)",
                        fg="#34d399"
                    )
                    self.btn_install.configure(state=tk.NORMAL)
                elif newer and not asset:
                    self.lbl_status.configure(
                        text=f"✨ New release {latest_tag} found, but no .exe asset is attached."
                        if is_en else
                        f"✨ Βρέθηκε νέα έκδοση {latest_tag}, αλλά δεν υπάρχει επισυναπτόμενο .exe asset.",
                        fg="#fbbf24"
                    )
                else:
                    self.lbl_status.configure(
                        text=f"✅ You are up to date! (Latest: {latest_tag})"
                        if is_en else
                        f"✅ Έχετε ήδη την πιο πρόσφατη έκδοση! ({latest_tag})",
                        fg="#34d399"
                    )
            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def start_download(self):
        import tempfile, toyota_updater
        if self.is_downloading or not self.selected_asset:
            return
        is_en = get_language() == "en"
        self.is_downloading = True
        self.cancel_event.clear()
        self.btn_install.configure(state=tk.DISABLED)
        tok = self.ent_token.get().strip()
        asset = self.selected_asset
        dest = os.path.join(tempfile.gettempdir(), asset["name"])

        def on_prog(done, total, speed):
            pct = min(100.0, (done / total) * 100.0) if total > 0 else 0.0
            d_mb = done / (1024 * 1024)
            t_mb = total / (1024 * 1024) if total > 0 else 0.0
            def upd():
                if self.winfo_exists():
                    self.progress["value"] = pct
                    self.lbl_dl.configure(text=f"{d_mb:.1f} / {t_mb:.1f} MB ({pct:.0f}%) | {speed:.2f} MB/s")
            self.after(0, upd)

        def worker():
            ok, err = toyota_updater.download_asset(asset, dest, token=tok, progress_cb=on_prog, cancel_event=self.cancel_event)
            if ok:
                verified, ver_msg = toyota_updater.verify_downloaded_asset(self.release_info, asset, dest, token=tok)
                if not verified:
                    ok = False
                    err = ver_msg or "SHA-256 verification failed."
                    try:
                        if os.path.exists(dest):
                            os.remove(dest)
                    except Exception:
                        pass
            def done():
                if not self.winfo_exists():
                    return
                self.is_downloading = False
                if not ok:
                    self.lbl_status.configure(text=f"❌ {err}", fg="#f87171")
                    self.btn_install.configure(state=tk.NORMAL)
                    return

                self.progress["value"] = 100
                launched, mode_or_err = toyota_updater.launch_downloaded_update(dest, sys.executable)
                if not launched:
                    messagebox.showerror("Update Error" if is_en else "Σφάλμα Ενημέρωσης", mode_or_err, parent=self)
                    self.btn_install.configure(state=tk.NORMAL)
                    return

                self.destroy()
                if self.on_close_app_cb:
                    self.on_close_app_cb()
            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()
