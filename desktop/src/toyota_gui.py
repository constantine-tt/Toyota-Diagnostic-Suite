import sys
import os
import time
import csv
import queue
import threading
import ctypes
from datetime import datetime
import tkinter as tk
from tkinter import messagebox

# Εισαγωγή ρουτινών από το logger & DTC
from toyota_logger import (
    find_mvci_dll,
    load_j2534_dll,
    query_pid,
    SmartVoltageReader,
    ISO9141,
    PASS_FILTER,
    FIVE_BAUD_INIT,
    CLEAR_RX_BUFFER,
    PASSTHRU_MSG,
    SBYTE_ARRAY,
)
from toyota_dtc import (
    DTC_DATABASE,
    parse_mode03_dtcs, parse_kwp13_dtcs, send_raw_command
)


class TelemetryThread(threading.Thread):
    def __init__(self, data_queue, fast_mode=False):
        super().__init__(daemon=True)
        self.data_queue = data_queue
        self.fast_mode = fast_mode
        self.running = True
        self.is_logging = False
        self.log_file = None
        self.csv_writer = None
        self.j2534 = None
        self.dev_id = None
        self.ch_id = None
        self.lock = threading.Lock()

    def set_fast_mode(self, fast):
        with self.lock:
            self.fast_mode = fast

    def start_logging(self, filename):
        with self.lock:
            self.log_file = open(filename, "w", newline="", encoding="utf-8")
            self.csv_writer = csv.writer(self.log_file)
            headers = [
                "timestamp", "ecu_volt", "rpm", "speed_kmh", "load_pct",
                "tps_pct", "coolant_c", "stft_pct", "ltft_pct", "maf_gs",
                "ign_adv", "fuel_sys"
            ]
            self.csv_writer.writerow(headers)
            self.log_file.flush()
            self.is_logging = True

    def stop_logging(self):
        with self.lock:
            self.is_logging = False
            if self.log_file:
                try:
                    self.log_file.close()
                except Exception:
                    pass
                self.log_file = None
                self.csv_writer = None

    def stop(self):
        self.running = False
        self.stop_logging()

    def run(self):
        self.run_hardware_loop()

    def run_hardware_loop(self):
        try:
            dll_path = find_mvci_dll()
            if not dll_path:
                self.data_queue.put({"error": "Δεν βρέθηκε το MVCI32.dll. Ελέγξτε την εγκατάσταση του driver."})
                return
            self.j2534 = load_j2534_dll(dll_path)
            if not self.j2534:
                self.data_queue.put({"error": "Αποτυχία φόρτωσης του MVCI32.dll."})
                return

            self.dev_id = ctypes.c_ulong()
            self.ch_id = ctypes.c_ulong()

            if self.j2534.PassThruOpen(None, ctypes.byref(self.dev_id)) != 0:
                self.data_queue.put({"error": "Αποτυχία PassThruOpen. Ελέγξτε το καλώδιο Xhorse USB."})
                return

            if self.j2534.PassThruConnect(self.dev_id, ISO9141, 0, 10400, ctypes.byref(self.ch_id)) != 0:
                self.data_queue.put({"error": "Αποτυχία σύνδεσης ISO 9141-2."})
                return

            mask = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
            pattern = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
            filter_id = ctypes.c_ulong()
            self.j2534.PassThruStartMsgFilter(
                self.ch_id, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pattern), None, ctypes.byref(filter_id)
            )

            in_bytes = (ctypes.c_ubyte * 1)(0x33)
            out_bytes = (ctypes.c_ubyte * 2)()
            in_arr = SBYTE_ARRAY(1, in_bytes)
            out_arr = SBYTE_ARRAY(2, out_bytes)

            if self.j2534.PassThruIoctl(self.ch_id, FIVE_BAUD_INIT, ctypes.byref(in_arr), ctypes.byref(out_arr)) != 0:
                self.data_queue.put({"error": "Αποτυχία 5-Baud Init. Διακόπτης στο ON;"})
                return

            self.j2534.PassThruIoctl(self.ch_id, CLEAR_RX_BUFFER, None, None)
            self.data_queue.put({"status": "CONNECTED"})

            # Αρχική ανάγνωση LTFT & Coolant & περιοδική ανανέωση ανά 4s στο FAST MODE
            with self.lock:
                init_ect = query_pid(self.j2534, self.ch_id, 0x05)
                init_ltft = query_pid(self.j2534, self.ch_id, 0x07)
            cached_ect = (init_ect[0] - 40) if init_ect and len(init_ect) >= 1 else ""
            cached_ltft = round((init_ltft[0] - 128) * 100.0 / 128.0, 2) if init_ltft and len(init_ltft) >= 1 else ""
            last_slow_poll = time.monotonic()
            v_reader = SmartVoltageReader(self.j2534, self.dev_id, self.ch_id)

            while self.running:
                with self.lock:
                    fast = self.fast_mode

                    # 1. Ανάγνωση βασικών PIDs
                    r_rpm = query_pid(self.j2534, self.ch_id, 0x0C)
                    r_stft = query_pid(self.j2534, self.ch_id, 0x06)
                    r_maf = query_pid(self.j2534, self.ch_id, 0x10)
                    r_adv = query_pid(self.j2534, self.ch_id, 0x0E)
                    rpm = int(round(((r_rpm[0] * 256) + r_rpm[1]) / 4.0)) if r_rpm and len(r_rpm) >= 2 else ""

                    # 2. Ταχύτατη ανάγνωση τάσης (με αποφυγή ψευδούς 12.0V stub)
                    volt = v_reader.read(rpm)

                    now_m = time.monotonic()
                    if not fast:
                        r_spd = query_pid(self.j2534, self.ch_id, 0x0D)
                        r_load = query_pid(self.j2534, self.ch_id, 0x04)
                        r_tps = query_pid(self.j2534, self.ch_id, 0x11)
                        r_ect = query_pid(self.j2534, self.ch_id, 0x05)
                        r_ltft = query_pid(self.j2534, self.ch_id, 0x07)
                        r_fsys = query_pid(self.j2534, self.ch_id, 0x03)
                        last_slow_poll = now_m
                    elif now_m - last_slow_poll >= 4.0:
                        r_spd = r_load = r_tps = r_fsys = None
                        r_ect = query_pid(self.j2534, self.ch_id, 0x05)
                        r_ltft = query_pid(self.j2534, self.ch_id, 0x07)
                        last_slow_poll = now_m
                    else:
                        r_spd = r_load = r_tps = r_ect = r_ltft = r_fsys = None

                spd = r_spd[0] if r_spd and len(r_spd) >= 1 else ""
                load = round((r_load[0] * 100.0) / 255.0, 1) if r_load and len(r_load) >= 1 else ""
                tps = round((r_tps[0] * 100.0) / 255.0, 1) if r_tps and len(r_tps) >= 1 else ""
                ect = (r_ect[0] - 40) if r_ect and len(r_ect) >= 1 else cached_ect
                if isinstance(ect, (int, float)):
                    cached_ect = ect
                stft = round((r_stft[0] - 128) * 100.0 / 128.0, 2) if r_stft and len(r_stft) >= 1 else ""
                ltft = round((r_ltft[0] - 128) * 100.0 / 128.0, 2) if r_ltft and len(r_ltft) >= 1 else cached_ltft
                if isinstance(ltft, (int, float)):
                    cached_ltft = ltft
                maf = round(((r_maf[0] * 256) + r_maf[1]) / 100.0, 2) if r_maf and len(r_maf) >= 2 else ""
                adv = round((r_adv[0] / 2.0) - 64.0, 1) if r_adv and len(r_adv) >= 1 else ""
                fsys = r_fsys[0] if r_fsys and len(r_fsys) >= 1 else ""

                # Φιλτράρισμα 655.35 g/s (0xFFFF) όταν σβήνει ο κινητήρας (RPM == 0)
                if maf == 655.35 or (rpm == 0 and isinstance(maf, float) and maf > 200.0):
                    maf = 0.0

                ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                sample = {
                    "timestamp": ts, "ecu_volt": volt, "rpm": rpm, "speed_kmh": spd,
                    "load_pct": load, "tps_pct": tps, "coolant_c": ect,
                    "stft_pct": stft, "ltft_pct": ltft, "maf_gs": maf,
                    "ign_adv": adv, "fuel_sys": fsys
                }

                with self.lock:
                    if self.is_logging and self.csv_writer:
                        self.csv_writer.writerow([ts, volt, rpm, spd, load, tps, ect, stft, ltft, maf, adv, fsys])
                        self.log_file.flush()

                self.data_queue.put(sample)
                time.sleep(0.01 if fast else 0.03)

        except Exception as e:
            self.data_queue.put({"error": str(e)})
        finally:
            try:
                if self.j2534 and self.ch_id:
                    self.j2534.PassThruDisconnect(self.ch_id)
                if self.j2534 and self.dev_id:
                    self.j2534.PassThruClose(self.dev_id)
            except Exception:
                pass


class ToyotaDashboard(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Toyota Diagnostic & Telemetry Dashboard (K-Line / VVT-i)")
        self.geometry("1100x780")
        self.minsize(950, 700)
        self.configure(bg="#0b1120")

        self.data_queue = queue.Queue()
        self.worker = None

        # Στατιστικά περιόδου
        self.v_min = 99.0
        self.v_max = 0.0
        self.rpm_max = 0
        self.maf_max = 0.0
        self.sample_count = 0
        self.active_log_name = ""
        self.last_known_ltft = 0.0

        # Ιστορικό για γραφήματα
        self.history_volt = []
        self.history_rpm = []
        self.history_trim = []
        self.max_history = 120

        self.build_ui()
        self.start_worker()
        self.after(50, self.update_telemetry)

    def build_ui(self):
        # 1. Header Bar
        hdr = tk.Frame(self, bg="#0f172a", height=50, padx=16, pady=8)
        hdr.pack(fill=tk.X, side=tk.TOP)

        self.lbl_title = tk.Label(
            hdr, text="TOYOTA DIAGNOSTIC & TELEMETRY",
            font=("Segoe UI", 13, "bold"), fg="#38bdf8", bg="#0f172a"
        )
        self.lbl_title.pack(side=tk.LEFT)

        self.lbl_status = tk.Label(
            hdr, text="● HARDWARE J2534 (READ_VBATT)", font=("Segoe UI", 10, "bold"), fg="#34d399", bg="#0f172a"
        )
        self.lbl_status.pack(side=tk.LEFT, padx=16)

        self.fast_var = tk.BooleanVar(value=False)
        self.chk_fast = tk.Checkbutton(
            hdr, text="FAST MODE (5 PIDs)", variable=self.fast_var,
            font=("Segoe UI", 9, "bold"), fg="#e2e8f0", bg="#0f172a", selectcolor="#1e293b",
            activebackground="#0f172a", activeforeground="#38bdf8",
            command=self.toggle_fast_mode
        )
        self.chk_fast.pack(side=tk.LEFT, padx=10)

        self.lbl_log_status = tk.Label(
            hdr, text="Καταγραφή: ΑΝΕΝΕΡΓΗ", font=("Segoe UI", 9), fg="#94a3b8", bg="#0f172a"
        )
        self.lbl_log_status.pack(side=tk.RIGHT)

        # 2. Alert Banner (EMPS Sag / Alternator Spike Warning)
        self.alert_frame = tk.Frame(self, bg="#7f1d1d", height=28)
        self.lbl_alert = tk.Label(
            self.alert_frame,
            text="⚠️ ΠΡΟΣΟΧΗ: ΒΥΘΙΣΗ ΤΑΣΗΣ (< 12.0 V) Ή ΥΠΕΡΤΑΣΗ ΔΥΝΑΜΟ (> 14.8 V)!",
            font=("Segoe UI", 10, "bold"), fg="#fef2f2", bg="#7f1d1d"
        )
        self.lbl_alert.pack(pady=4)

        # 3. Main Dashboard Cards
        cards_frame = tk.Frame(self, bg="#0b1120", padx=16, pady=12)
        cards_frame.pack(fill=tk.X)

        for c in range(4):
            cards_frame.columnconfigure(c, weight=1)

        # Κάρτα 1: Τάση OBD-II / Εγκεφάλου (Pin 16 READ_VBATT)
        self.card_volt = tk.Frame(cards_frame, bg="#1e293b", bd=1, relief=tk.SOLID, padx=12, pady=10)
        self.card_volt.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        tk.Label(
            self.card_volt, text="ΤΑΣΗ ΚΥΚΛΩΜΑΤΟΣ (OBD V)",
            font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w")
        self.val_volt = tk.Label(
            self.card_volt, text="--.- V", font=("Segoe UI", 28, "bold"), fg="#22c55e", bg="#1e293b"
        )
        self.val_volt.pack(anchor="w", pady=2)
        self.sub_volt = tk.Label(
            self.card_volt, text="Vmin: --.- | Vmax: --.-", font=("Segoe UI", 9), fg="#64748b", bg="#1e293b"
        )
        self.sub_volt.pack(anchor="w")

        # Κάρτα 2: Στροφές (RPM)
        self.card_rpm = tk.Frame(cards_frame, bg="#1e293b", bd=1, relief=tk.SOLID, padx=12, pady=10)
        self.card_rpm.grid(row=0, column=1, sticky="nsew", padx=6, pady=6)
        tk.Label(
            self.card_rpm, text="ΣΤΡΟΦΕΣ (RPM)", font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w")
        self.val_rpm = tk.Label(
            self.card_rpm, text="----", font=("Segoe UI", 28, "bold"), fg="#38bdf8", bg="#1e293b"
        )
        self.val_rpm.pack(anchor="w", pady=2)
        self.sub_rpm = tk.Label(
            self.card_rpm, text="Max RPM: ----", font=("Segoe UI", 9), fg="#64748b", bg="#1e293b"
        )
        self.sub_rpm.pack(anchor="w")

        # Κάρτα 3: Fuel Trims & Total Trim
        self.card_trim = tk.Frame(cards_frame, bg="#1e293b", bd=1, relief=tk.SOLID, padx=12, pady=10)
        self.card_trim.grid(row=0, column=2, sticky="nsew", padx=6, pady=6)
        tk.Label(
            self.card_trim, text="TOTAL FUEL TRIM", font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w")
        self.val_trim = tk.Label(
            self.card_trim, text="--.- %", font=("Segoe UI", 28, "bold"), fg="#f59e0b", bg="#1e293b"
        )
        self.val_trim.pack(anchor="w", pady=2)
        self.sub_trim = tk.Label(
            self.card_trim, text="STFT: --% | LTFT: --%", font=("Segoe UI", 9), fg="#64748b", bg="#1e293b"
        )
        self.sub_trim.pack(anchor="w")

        # Κάρτα 4: MAF, Αβάνς & Εκτιμώμενη Ισχύς
        self.card_maf = tk.Frame(cards_frame, bg="#1e293b", bd=1, relief=tk.SOLID, padx=12, pady=10)
        self.card_maf.grid(row=0, column=3, sticky="nsew", padx=6, pady=6)
        tk.Label(
            self.card_maf, text="MAF ΡΟΗ & ΑΒΑΝΣ", font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w")
        self.val_maf = tk.Label(
            self.card_maf, text="--.- g/s", font=("Segoe UI", 24, "bold"), fg="#a78bfa", bg="#1e293b"
        )
        self.val_maf.pack(anchor="w")
        self.sub_maf = tk.Label(
            self.card_maf, text="Adv: --° | Peak: -- g/s (~-- PS)", font=("Segoe UI", 9), fg="#64748b", bg="#1e293b"
        )
        self.sub_maf.pack(anchor="w")

        # 4. Secondary Data Bar
        sec_bar = tk.Frame(self, bg="#111827", padx=16, pady=6)
        sec_bar.pack(fill=tk.X, padx=16)

        self.lbl_sec_spd = tk.Label(sec_bar, text="Ταχύτητα: -- km/h", font=("Segoe UI", 10), fg="#94a3b8", bg="#111827")
        self.lbl_sec_spd.pack(side=tk.LEFT, padx=12)

        self.lbl_sec_load = tk.Label(sec_bar, text="Φορτίο: -- %", font=("Segoe UI", 10), fg="#94a3b8", bg="#111827")
        self.lbl_sec_load.pack(side=tk.LEFT, padx=12)

        self.lbl_sec_tps = tk.Label(sec_bar, text="Πεταλούδα: -- %", font=("Segoe UI", 10), fg="#94a3b8", bg="#111827")
        self.lbl_sec_tps.pack(side=tk.LEFT, padx=12)

        self.lbl_sec_ect = tk.Label(sec_bar, text="Θερμ. Ψυκτικού: -- °C", font=("Segoe UI", 10), fg="#94a3b8", bg="#111827")
        self.lbl_sec_ect.pack(side=tk.LEFT, padx=12)

        self.lbl_sec_loop = tk.Label(sec_bar, text="Loop: --", font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#111827")
        self.lbl_sec_loop.pack(side=tk.RIGHT, padx=12)

        # 5. Live Graph Canvas (Oscilloscope Strip Chart)
        graph_box = tk.Frame(self, bg="#1e293b", padx=12, pady=10)
        graph_box.pack(fill=tk.BOTH, expand=True, padx=16, pady=10)

        legend = tk.Frame(graph_box, bg="#1e293b")
        legend.pack(fill=tk.X, pady=(0, 6))
        tk.Label(
            legend, text="ΖΩΝΤΑΝΗ ΚΥΜΑΤΟΜΟΡΦΗ ΤΗΛΕΜΕΤΡΙΑΣ:", font=("Segoe UI", 9, "bold"), fg="#e2e8f0", bg="#1e293b"
        ).pack(side=tk.LEFT)
        tk.Label(legend, text="■ Τάση (10-16V)", font=("Segoe UI", 9, "bold"), fg="#22c55e", bg="#1e293b").pack(side=tk.LEFT, padx=10)
        tk.Label(legend, text="■ RPM (0-7000)", font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#1e293b").pack(side=tk.LEFT, padx=10)
        tk.Label(legend, text="■ Total Trim (-25 έως +25%)", font=("Segoe UI", 9, "bold"), fg="#f59e0b", bg="#1e293b").pack(side=tk.LEFT, padx=10)
        tk.Label(legend, text="-- Όριο 12.0V EMPS", font=("Segoe UI", 9), fg="#ef4444", bg="#1e293b").pack(side=tk.RIGHT, padx=10)

        self.canvas = tk.Canvas(graph_box, bg="#0f172a", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # 6. Bottom Controls Bar
        ctrl_bar = tk.Frame(self, bg="#0f172a", height=60, padx=16, pady=10)
        ctrl_bar.pack(fill=tk.X, side=tk.BOTTOM)

        self.btn_log = tk.Button(
            ctrl_bar, text="▶ ΕΝΑΡΞΗ ΚΑΤΑΓΡΑΦΗΣ CSV", font=("Segoe UI", 10, "bold"),
            bg="#0284c7", fg="#ffffff", activebackground="#0369a1", padx=14, pady=6,
            command=self.toggle_logging
        )
        self.btn_log.pack(side=tk.LEFT, padx=6)

        self.btn_dtc = tk.Button(
            ctrl_bar, text="🔍 ΕΛΕΓΧΟΣ DTCs", font=("Segoe UI", 10, "bold"),
            bg="#334155", fg="#f8fafc", activebackground="#475569", padx=12, pady=6,
            command=self.open_dtc_dialog
        )
        self.btn_dtc.pack(side=tk.LEFT, padx=6)

        self.btn_analyzer = tk.Button(
            ctrl_bar, text="📊 ΑΝΟΙΓΜΑ ANALYZER", font=("Segoe UI", 10),
            bg="#1e293b", fg="#94a3b8", activebackground="#334155", padx=10, pady=6,
            command=self.launch_analyzer
        )
        self.btn_analyzer.pack(side=tk.LEFT, padx=6)

        self.btn_reset = tk.Button(
            ctrl_bar, text="ΜΗΔΕΝΙΣΜΟΣ MIN/MAX", font=("Segoe UI", 9),
            bg="#1e293b", fg="#64748b", activebackground="#334155", padx=8, pady=6,
            command=self.reset_stats
        )
        self.btn_reset.pack(side=tk.RIGHT, padx=6)

    def start_worker(self):
        self.worker = TelemetryThread(self.data_queue, fast_mode=self.fast_var.get())
        self.worker.start()

    def toggle_fast_mode(self):
        if self.worker:
            self.worker.set_fast_mode(self.fast_var.get())

    def toggle_logging(self):
        if not self.worker:
            return
        if not self.worker.is_logging:
            now_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            mode_tag = "FAST" if self.fast_var.get() else "FULL"
            base_dir = r"C:\OBD" if os.path.exists(r"C:\OBD") else "."
            log_dir = os.path.join(base_dir, "logs")
            os.makedirs(log_dir, exist_ok=True)
            self.active_log_name = os.path.join(log_dir, f"toyota_gui_{mode_tag}_{now_str}.csv")
            try:
                self.worker.start_logging(self.active_log_name)
                self.btn_log.configure(text="■ ΔΙΑΚΟΠΗ ΚΑΤΑΓΡΑΦΗΣ", bg="#dc2626", activebackground="#b91c1c")
                self.lbl_log_status.configure(text=f"Καταγραφή: {os.path.basename(self.active_log_name)}", fg="#34d399")
            except Exception as e:
                messagebox.showerror("Σφάλμα Καταγραφής", f"Αποτυχία ανοίγματος αρχείου CSV: {e}")
        else:
            self.worker.stop_logging()
            self.btn_log.configure(text="▶ ΕΝΑΡΞΗ ΚΑΤΑΓΡΑΦΗΣ CSV", bg="#0284c7", activebackground="#0369a1")
            self.lbl_log_status.configure(text="Καταγραφή: ΟΛΟΚΛΗΡΩΘΗΚΕ", fg="#94a3b8")
            messagebox.showinfo("Καταγραφή", f"Το αρχείο αποθηκεύτηκε επιτυχώς:\n{self.active_log_name}")

    def reset_stats(self):
        self.v_min = 99.0
        self.v_max = 0.0
        self.rpm_max = 0
        self.maf_max = 0.0

    def launch_analyzer(self):
        import subprocess
        log_to_run = self.active_log_name if self.active_log_name and os.path.exists(self.active_log_name) else ""
        py_exe = sys.executable
        local_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toyota_analyzer.py")
        script = local_script if os.path.isfile(local_script) else os.path.join(r"C:\OBD", "toyota_analyzer.py")
        cmd = [py_exe, script]
        if log_to_run:
            cmd.append(log_to_run)
        cmd.append("--open")
        try:
            subprocess.Popen(cmd)
        except Exception as e:
            messagebox.showerror("Σφάλμα", f"Αποτυχία εκκίνησης analyzer: {e}")

    def open_dtc_dialog(self):
        """Εμφάνιση παραθύρου ανάγνωσης κωδικών βλάβης πάνω στο ενεργό J2534 κανάλι."""
        dlg = tk.Toplevel(self)
        dlg.title("Έλεγχος Βλαβών (DTC Scan)")
        dlg.geometry("600x440")
        dlg.configure(bg="#0f172a")

        tk.Label(dlg, text="ΚΩΔΙΚΟΙ ΒΛΑΒΩΝ (OBD-II DTCs)", font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#0f172a").pack(pady=10)

        txt = tk.Text(dlg, bg="#1e293b", fg="#f8fafc", font=("Consolas", 10), padx=8, pady=8)
        txt.pack(fill=tk.BOTH, expand=True, padx=12, pady=6)

        if not self.worker or not self.worker.j2534 or not self.worker.ch_id:
            txt.insert(tk.END, "[ΣΦΑΛΜΑ] Δεν υπάρχει ενεργή σύνδεση J2534 με τον εγκέφαλο.\n")
        else:
            txt.insert(tk.END, "Ανάγνωση από τον εγκέφαλο Denso & EMPS...\n\n")
            dlg.update()
            with self.worker.lock:
                j = self.worker.j2534
                ch = self.worker.ch_id
                stored_raw = send_raw_command(j, ch, [0x68, 0x6A, 0xF1, 0x03], [0x43])
                pending_raw = send_raw_command(j, ch, [0x68, 0x6A, 0xF1, 0x07], [0x47])
                emps_raw_13 = send_raw_command(j, ch, [0x68, 0x40, 0xF1, 0x13, 0x00], [0x53])
                emps_raw_03 = None
                if emps_raw_13 is None:
                    emps_raw_03 = send_raw_command(j, ch, [0x68, 0x40, 0xF1, 0x03], [0x43])

            stored = parse_mode03_dtcs(stored_raw)
            pending = parse_mode03_dtcs(pending_raw)
            emps_dtcs = parse_kwp13_dtcs(emps_raw_13) if emps_raw_13 is not None else parse_mode03_dtcs(emps_raw_03)

            if not stored and not pending and not emps_dtcs:
                txt.insert(tk.END, "[OK] Δεν βρέθηκαν αποθηκευμένες ή εκκρεμείς βλάβες (No DTCs)!\n")
            else:
                if stored:
                    txt.insert(tk.END, "=== ΕΓΚΕΦΑΛΟΣ ΚΙΝΗΤΗΡΑ (CONFIRMED) ===\n")
                    for c in stored:
                        title, desc = DTC_DATABASE.get(c, ("Βλάβη OBD-II", ""))
                        txt.insert(tk.END, f"[CONFIRMED] {c} - {title}\n  {desc}\n\n")
                if pending:
                    txt.insert(tk.END, "=== ΕΓΚΕΦΑΛΟΣ ΚΙΝΗΤΗΡΑ (PENDING) ===\n")
                    for c in pending:
                        title, desc = DTC_DATABASE.get(c, ("Βλάβη OBD-II", ""))
                        txt.insert(tk.END, f"[PENDING]   {c} - {title}\n  {desc}\n\n")
                if emps_dtcs:
                    txt.insert(tk.END, "=== ΗΛΕΚΤΡΙΚΟ ΤΙΜΟΝΙ (EMPS @ 0x40) ===\n")
                    for c in emps_dtcs:
                        title, desc = DTC_DATABASE.get(c, ("Βλάβη EMPS", ""))
                        txt.insert(tk.END, f"[EMPS]      {c} - {title}\n  {desc}\n\n")

        txt.configure(state=tk.DISABLED)

    def update_telemetry(self):
        """Ενημέρωση των γραφικών στοιχείων από την ουρά επικοινωνίας."""
        while not self.data_queue.empty():
            sample = self.data_queue.get_nowait()
            if "error" in sample:
                messagebox.showerror("Σφάλμα OBD J2534", sample["error"])
                break
            if "status" in sample:
                continue

            self.sample_count += 1
            v = sample.get("ecu_volt")
            rpm = sample.get("rpm")
            stft = sample.get("stft_pct")
            ltft = sample.get("ltft_pct")
            maf = sample.get("maf_gs")
            adv = sample.get("ign_adv")

            # 1. Τάση OBD-II / ECU
            if isinstance(v, (int, float)) and v > 0:
                self.v_min = min(self.v_min, v)
                self.v_max = max(self.v_max, v)
                self.val_volt.configure(text=f"{v:.2f} V")
                self.sub_volt.configure(text=f"Vmin: {self.v_min:.2f}V | Vmax: {self.v_max:.2f}V")

                if v < 12.0 or v > 14.8:
                    self.val_volt.configure(fg="#ef4444")
                    if not self.alert_frame.winfo_ismapped():
                        self.alert_frame.pack(fill=tk.X, after=self.lbl_title.master)
                elif v < 13.3 or v > 14.5:
                    self.val_volt.configure(fg="#f59e0b")
                    if self.alert_frame.winfo_ismapped():
                        self.alert_frame.pack_forget()
                else:
                    self.val_volt.configure(fg="#22c55e")
                    if self.alert_frame.winfo_ismapped():
                        self.alert_frame.pack_forget()

                self.history_volt.append(v)
                if len(self.history_volt) > self.max_history:
                    self.history_volt.pop(0)

            # 2. RPM (keep synchronized with voltage strip chart even at 0 RPM / ignition ON)
            if isinstance(rpm, (int, float)) and rpm >= 0:
                if rpm > 0:
                    self.rpm_max = max(self.rpm_max, int(rpm))
                self.val_rpm.configure(text=f"{int(rpm)}")
                self.sub_rpm.configure(text=f"Max RPM: {self.rpm_max}")
                self.history_rpm.append(rpm)
                if len(self.history_rpm) > self.max_history:
                    self.history_rpm.pop(0)
            elif isinstance(v, (int, float)) and v > 0:
                self.history_rpm.append(self.history_rpm[-1] if self.history_rpm else 0)
                if len(self.history_rpm) > self.max_history:
                    self.history_rpm.pop(0)

            # 3. Fuel Trims
            if isinstance(stft, (int, float)):
                if isinstance(ltft, (int, float)):
                    self.last_known_ltft = ltft
                    ltft_val = ltft
                    ltft_note = f"{ltft:+.2f}%"
                else:
                    ltft_val = self.last_known_ltft
                    ltft_note = f"{self.last_known_ltft:+.2f}% (FAST)"
                total_trim = stft + ltft_val
                self.val_trim.configure(text=f"{total_trim:+.2f} %")
                self.sub_trim.configure(text=f"STFT: {stft:+.2f}% | LTFT: {ltft_note}")

                if total_trim > 20.0:
                    self.val_trim.configure(fg="#ef4444")
                elif total_trim > 12.0:
                    self.val_trim.configure(fg="#f59e0b")
                else:
                    self.val_trim.configure(fg="#34d399")

                self.history_trim.append(total_trim)
                if len(self.history_trim) > self.max_history:
                    self.history_trim.pop(0)

            # 4. MAF, Αβάνς & Εκτιμώμενη Ιπποδύναμη (PS)
            if isinstance(maf, (int, float)) and maf >= 0:
                self.maf_max = max(self.maf_max, maf)
                peak_ps = round(self.maf_max * 1.30, 1)
                self.val_maf.configure(text=f"{maf:.2f} g/s")
                adv_str = f"{adv:.1f}°" if isinstance(adv, (int, float)) else "--°"
                self.sub_maf.configure(text=f"Adv: {adv_str} | Peak: {self.maf_max:.1f} g/s (~{peak_ps} PS)")

            # Δευτερεύουσες ενδείξεις
            spd = sample.get("speed_kmh")
            if spd != "":
                self.lbl_sec_spd.configure(text=f"Ταχύτητα: {spd} km/h")
            load = sample.get("load_pct")
            if load != "":
                self.lbl_sec_load.configure(text=f"Φορτίο: {load}%")
            tps = sample.get("tps_pct")
            if tps != "":
                self.lbl_sec_tps.configure(text=f"Πεταλούδα: {tps}%")
            ect = sample.get("coolant_c")
            if ect != "":
                self.lbl_sec_ect.configure(text=f"Θερμ. Ψυκτικού: {ect} °C")
            fsys = sample.get("fuel_sys")
            if fsys != "":
                loop_str = "CLOSED LOOP" if fsys == 2 else ("OPEN LOOP (WOT)" if fsys == 4 else f"Loop: {fsys}")
                self.lbl_sec_loop.configure(text=loop_str, fg="#38bdf8" if fsys == 2 else "#f43f5e")

        self.draw_strip_chart()
        self.after(35, self.update_telemetry)

    def draw_strip_chart(self):
        """Σχεδίαση κυματομορφών σε πραγματικό χρόνο στον καμβά."""
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 50 or h < 50:
            return

        self.canvas.delete("all")

        # Οριζόντια πλέγματα
        self.canvas.create_line(0, h * 0.25, w, h * 0.25, fill="#1e293b", dash=(2, 4))
        self.canvas.create_line(0, h * 0.50, w, h * 0.50, fill="#1e293b", dash=(2, 4))
        self.canvas.create_line(0, h * 0.75, w, h * 0.75, fill="#1e293b", dash=(2, 4))

        # Κλίμακα τάσης: 10V (κάτω = h) έως 16V (πάνω = 0)
        y_12v = h - ((12.0 - 10.0) / 6.0) * h
        self.canvas.create_line(0, y_12v, w, y_12v, fill="#ef4444", dash=(4, 4), width=1)
        self.canvas.create_text(w - 60, y_12v - 8, text="12.0V LIMIT", fill="#ef4444", font=("Segoe UI", 8, "bold"))

        y_148v = h - ((14.8 - 10.0) / 6.0) * h
        self.canvas.create_line(0, y_148v, w, y_148v, fill="#f59e0b", dash=(2, 4), width=1)
        self.canvas.create_text(w - 65, y_148v - 8, text="14.8V SPIKE", fill="#f59e0b", font=("Segoe UI", 8))

        if max(len(self.history_volt), len(self.history_rpm), len(self.history_trim)) < 2:
            return

        dx = w / float(self.max_history - 1)

        # 1. Σχεδίαση Τάσης (Πράσινο)
        volt_coords = []
        for i, val in enumerate(self.history_volt):
            x = i * dx
            norm = (val - 10.0) / 6.0  # 10V -> 0, 16V -> 1
            norm = max(0.0, min(1.0, norm))
            y = h - (norm * h)
            volt_coords.extend([x, y])
        if len(volt_coords) >= 4:
            self.canvas.create_line(volt_coords, fill="#22c55e", width=2, smooth=True)

        # 2. Σχεδίαση RPM (Κυανό)
        rpm_coords = []
        for i, val in enumerate(self.history_rpm):
            x = i * dx
            norm = val / 7000.0
            norm = max(0.0, min(1.0, norm))
            y = h - (norm * h)
            rpm_coords.extend([x, y])
        if len(rpm_coords) >= 4:
            self.canvas.create_line(rpm_coords, fill="#38bdf8", width=1, dash=(3, 2))

        # 3. Σχεδίαση Total Trim (Πορτοκαλί)
        trim_coords = []
        for i, val in enumerate(self.history_trim):
            x = i * dx
            norm = (val + 25.0) / 50.0
            norm = max(0.0, min(1.0, norm))
            y = h - (norm * h)
            trim_coords.extend([x, y])
        if len(trim_coords) >= 4:
            self.canvas.create_line(trim_coords, fill="#f59e0b", width=1.5)

    def destroy(self):
        if self.worker:
            self.worker.stop()
        super().destroy()


def main():
    app = ToyotaDashboard()
    app.mainloop()


if __name__ == "__main__":
    main()
