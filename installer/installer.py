r"""
Toyota Diagnostic Studio - Standalone Modern Setup Wizard & Installer
=====================================================================
Installs the complete diagnostic suite to C:\ToyotaDiagnosticStudio\
and creates Windows Desktop & Start Menu shortcuts, PassThru Registry entries,
and an official Uninstaller (uninstall.exe).
Supports Bilingual UI: English (Primary / Default) and Greek (Secondary).
"""

import sys
import os
import json
import shutil
import zipfile
import threading
import subprocess
from datetime import datetime
import winreg
import tkinter as tk
from tkinter import ttk, messagebox, filedialog


INSTALLER_I18N = {
    "en": {
        "app_title": "Toyota Diagnostic Studio - Setup Wizard",
        "brand_title": "DIAGNOSTIC STUDIO",
        "header_subtitle": "Setup Wizard",
        "lang_btn": "🌐 English",
        "welcome_desc": (
            "Welcome to the Toyota Diagnostic Studio Setup Wizard.\n"
            "This software includes full diagnostics, live telemetry, 5-ECU Health Check,\n"
            "active actuator testing, GPS/telemetry analyzer, and an official uninstaller."
        ),
        "card_dest_title": "📁 Destination Folder:",
        "btn_browse": "Browse...",
        "browse_dialog_title": "Select Installation Directory",
        "card_opts_title": "⚙️ Installation Options:",
        "opt_desktop": "Create Desktop Shortcut",
        "opt_startmenu": "Create Start Menu Entry",
        "opt_registry": "Register OBD Drivers",
        "opt_launch": "Launch Toyota Diagnostic Studio",
        "btn_install": "🚀 Install",
        "btn_cancel": "Cancel",
        "status_ready": "Ready to begin installation.",
        "status_creating_dir": "Creating directory: {dir}...",
        "status_extracting": "Extracting application package...",
        "status_extract_file": "Extracting: {name}...",
        "status_copying_file": "Copying: {name}...",
        "status_registry": "Configuring Windows Registry (J2534 PassThru & Uninstaller)...",
        "status_shortcuts": "Creating Windows shortcuts...",
        "status_complete": "Installation completed successfully!",
        "err_no_dir": "Please specify a destination folder.",
        "err_title": "Installation Error",
        "err_body": "An error occurred during installation:\n{error}",
        "success_title": "Success",
        "success_body": (
            "Toyota Diagnostic Studio was successfully installed in:\n{dir}\n\n"
            "Shortcuts have been created on your Desktop and Start Menu."
        ),
        "uninst_shortcut_name": "Uninstall Toyota Diagnostic Studio.lnk",
    },
    "el": {
        "app_title": "Toyota Diagnostic Studio - Οδηγός Εγκατάστασης",
        "brand_title": "DIAGNOSTIC STUDIO",
        "header_subtitle": "Οδηγός Εγκατάστασης",
        "lang_btn": "🌐 Ελληνικά",
        "welcome_desc": (
            "Καλώς ήρθατε στον οδηγό εγκατάστασης του Toyota Diagnostic Studio.\n"
            "Η εφαρμογή περιλαμβάνει πλήρη διαγνωστικά, ζωντανή τηλεμετρία, 5-ECU Health Check,\n"
            "ενεργούς ελέγχους actuators, αναλυτή GPS και επίσημο uninstaller."
        ),
        "card_dest_title": "📁 Φάκελος Προορισμού:",
        "btn_browse": "Αναζήτηση...",
        "browse_dialog_title": "Επιλογή φακέλου εγκατάστασης",
        "card_opts_title": "⚙️ Επιλογές Εγκατάστασης:",
        "opt_desktop": "Δημιουργία συντόμευσης στην Επιφάνεια Εργασίας",
        "opt_startmenu": "Δημιουργία καταχώρισης στο Μενού Έναρξης",
        "opt_registry": "Εγγραφή OBD Drivers στο Windows Registry",
        "opt_launch": "Εκκίνηση του Toyota Diagnostic Studio",
        "btn_install": "🚀 Εγκατάσταση",
        "btn_cancel": "Ακύρωση",
        "status_ready": "Έτοιμο για εκκίνηση εγκατάστασης.",
        "status_creating_dir": "Δημιουργία φακέλου: {dir}...",
        "status_extracting": "Αποσυμπίεση αρχείων εφαρμογής...",
        "status_extract_file": "Εξαγωγή: {name}...",
        "status_copying_file": "Αντιγραφή: {name}...",
        "status_registry": "Ρύθμιση Windows Registry (J2534 PassThru & Uninstaller)...",
        "status_shortcuts": "Δημιουργία συντομεύσεων...",
        "status_complete": "Η εγκατάσταση ολοκληρώθηκε επιτυχώς!",
        "err_no_dir": "Παρακαλώ ορίστε φάκελο προορισμού.",
        "err_title": "Σφάλμα Εγκατάστασης",
        "err_body": "Παρουσιάστηκε σφάλμα κατά την εγκατάσταση:\n{error}",
        "success_title": "Επιτυχία",
        "success_body": (
            "Η εγκατάσταση ολοκληρώθηκε επιτυχώς στον φάκελο:\n{dir}\n\n"
            "Δημιουργήθηκε συντόμευση στην Επιφάνεια Εργασίας και στο Μενού Έναρξης."
        ),
        "uninst_shortcut_name": "Απεγκατάσταση Toyota Diagnostic Studio.lnk",
    }
}


def get_bundle_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


APP_EXE_NAME = "Toyota Diagnostic Studio.exe"
LEGACY_EXE_NAMES = ("ToyotaDiagnosticSuite.exe",)


def remove_legacy_executables(target_dir):
    """Delete application executables left behind by installs that used an older file name."""
    for name in LEGACY_EXE_NAMES:
        try:
            os.remove(os.path.join(target_dir, name))
        except OSError:
            pass


def _safe_extract_member(zf, member, target_dir):
    """Extract a zip member only if its resolved path stays inside target_dir."""
    dest_root = os.path.abspath(target_dir)
    dest_path = os.path.abspath(os.path.join(dest_root, member))
    if not (dest_path == dest_root or dest_path.startswith(dest_root + os.sep)):
        raise ValueError(f"Unsafe zip member path: {member}")
    zf.extract(member, target_dir)


def get_payload_path():
    candidates = [
        os.path.join(get_bundle_dir(), "app_payload.zip"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_payload.zip"),
        r"C:\OBD\app_payload.zip"
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


SUITE_DIRS = ["logs", "reports", "gps", "tests", "templates", "xhorse_driver"]


def write_install_manifest(target_dir, installed_rel_files, suite_dirs=None):
    """Write install_manifest.json so the uninstaller removes only suite-owned files.

    Used by both the GUI installer and the silent (/S) path — a silent install
    without a manifest made the uninstaller fall back to legacy mode.
    """
    manifest = {
        "version": 1,
        "app": "Toyota Diagnostic Studio",
        "installed_at": datetime.now().isoformat(timespec="seconds"),
        "files": sorted(set(installed_rel_files + ["install_manifest.json"])),
        "dirs": list(suite_dirs or SUITE_DIRS),
    }
    manifest_path = os.path.join(target_dir, "install_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2, ensure_ascii=False)
    return manifest_path


def register_j2534_registry(target_dir):
    """Registers Xhorse MVCI PassThru dll in Windows Registry (both 32-bit and 64-bit nodes)."""
    mvci_dll = os.path.join(target_dir, "xhorse_driver", "MVCI32.dll")
    if not os.path.exists(mvci_dll):
        mvci_dll = os.path.join(target_dir, "MVCI32.dll")

    reg_paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\PassThruSupport.04.04\XHorse - MVCI"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\PassThruSupport.04.04\XHorse - MVCI"),
        (winreg.HKEY_CURRENT_USER, r"Software\PassThruSupport.04.04\XHorse - MVCI")
    ]

    for root_key, subkey in reg_paths:
        try:
            key = winreg.CreateKey(root_key, subkey)
            winreg.SetValueEx(key, "Vendor", 0, winreg.REG_SZ, "XHorse")
            winreg.SetValueEx(key, "Name", 0, winreg.REG_SZ, "XHorse - MVCI")
            winreg.SetValueEx(key, "FunctionLibrary", 0, winreg.REG_SZ, mvci_dll)
            winreg.SetValueEx(key, "ConfigURL", 0, winreg.REG_SZ, "")
            winreg.SetValueEx(key, "ISO9141", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "ISO14230", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "CAN", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "ISO15765", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "J1850VPW", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "J1850PWM", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "SCI_A_ENGINE", 0, winreg.REG_DWORD, 0)
            winreg.SetValueEx(key, "SCI_A_TRANS", 0, winreg.REG_DWORD, 0)
            winreg.SetValueEx(key, "SCI_B_ENGINE", 0, winreg.REG_DWORD, 0)
            winreg.SetValueEx(key, "SCI_B_TRANS", 0, winreg.REG_DWORD, 0)
            winreg.CloseKey(key)
        except Exception:
            pass


def register_uninstaller(target_dir):
    """Registers uninstaller in Windows Registry (Add or Remove Programs / Apps & Features)."""
    uninst_exe = os.path.join(target_dir, "uninstall.exe")
    icon_path = os.path.join(target_dir, "toyota_logo.ico") + ",0"
    reg_key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ToyotaDiagnosticStudio"

    try:
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, reg_key_path)
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "Toyota Diagnostic Suite")
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, icon_path)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "0.5.2")
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "Toyota Diagnostics")
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, target_dir)
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{uninst_exe}"')
        winreg.SetValueEx(key, "QuietUninstallString", 0, winreg.REG_SZ, f'"{uninst_exe}" /S')
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.CloseKey(key)
    except Exception:
        pass


def create_windows_shortcut(target_exe, shortcut_path, working_dir, icon_path):
    """Creates a Windows .lnk shortcut using PowerShell WScript.Shell."""
    try:
        os.makedirs(os.path.dirname(shortcut_path), exist_ok=True)
        esc = lambda p: str(p).replace("'", "''")
        ps_code = f"""
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut('{esc(shortcut_path)}')
$s.TargetPath = '{esc(target_exe)}'
$s.WorkingDirectory = '{esc(working_dir)}'
$s.IconLocation = '{esc(icon_path)},0'
$s.Description = 'Toyota Diagnostic Suite'
$s.Save()
"""
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_code]
        subprocess.run(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        return True
    except Exception:
        return False


def get_desktop_dir():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders")
        val, _ = winreg.QueryValueEx(key, "Desktop")
        winreg.CloseKey(key)
        return os.path.expandvars(val)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Desktop")


def get_start_menu_dir():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders")
        val, _ = winreg.QueryValueEx(key, "Programs")
        winreg.CloseKey(key)
        return os.path.expandvars(val)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "Microsoft", "Windows", "Start Menu", "Programs")


class InstallerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.current_lang = "en"  # Primary language English by default

        self.title(self.t("app_title"))
        self.geometry("660x620")
        self.minsize(620, 560)
        self.configure(bg="#0b1120")
        self.resizable(True, True)

        self.center_window()
        self.set_icons()

        self.payload_zip = get_payload_path()
        self.is_installing = False

        self.build_ui()
        self.apply_language()

    def t(self, key, **kwargs):
        lang = getattr(self, "current_lang", "en")
        text = INSTALLER_I18N.get(lang, {}).get(key, INSTALLER_I18N["en"].get(key, key))
        if kwargs:
            try:
                return text.format(**kwargs)
            except Exception:
                return text
        return text

    def toggle_language(self):
        self.current_lang = "el" if self.current_lang == "en" else "en"
        self.apply_language()

    def center_window(self):
        self.update_idletasks()
        w = 660
        h = 620
        x = max(10, (self.winfo_screenwidth() // 2) - (w // 2))
        y = max(10, (self.winfo_screenheight() // 2) - (h // 2) - 20)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def set_icons(self):
        candidates = [
            os.path.join(get_bundle_dir(), "toyota_logo.ico"),
            r"C:\OBD\toyota_logo.ico"
        ]
        for ico in candidates:
            if ico and os.path.exists(ico):
                try:
                    self.iconbitmap(ico)
                    break
                except Exception:
                    pass

        png_candidates = [
            os.path.join(get_bundle_dir(), "toyota_logo.png"),
            r"C:\OBD\toyota_logo.png"
        ]
        for png in png_candidates:
            if png and os.path.exists(png):
                try:
                    self._logo_photo = tk.PhotoImage(file=png)
                    self.iconphoto(True, self._logo_photo)
                    break
                except Exception:
                    pass

    def build_ui(self):
        # 1. Header banner (Top)
        hdr = tk.Frame(self, bg="#0f172a", height=68, padx=20, pady=10)
        hdr.pack(fill=tk.X, side=tk.TOP)

        title_box = tk.Frame(hdr, bg="#0f172a")
        title_box.pack(side=tk.LEFT)

        lbl_logo = tk.Label(title_box, text="TOYOTA", font=("Segoe UI", 16, "bold"), fg="#f43f5e", bg="#0f172a")
        lbl_logo.pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_title = tk.Label(title_box, text=self.t("brand_title"), font=("Segoe UI", 14, "bold"), fg="#38bdf8", bg="#0f172a")
        self.lbl_title.pack(side=tk.LEFT)

        hdr_right = tk.Frame(hdr, bg="#0f172a")
        hdr_right.pack(side=tk.RIGHT)

        self.btn_lang = tk.Button(hdr_right, text=self.t("lang_btn"), font=("Segoe UI", 9, "bold"),
                                  bg="#1e293b", fg="#38bdf8", activebackground="#334155", activeforeground="#ffffff",
                                  padx=10, pady=2, relief="flat", cursor="hand2", command=self.toggle_language)
        self.btn_lang.pack(side=tk.RIGHT, padx=(10, 0))

        self.lbl_sub = tk.Label(hdr_right, text=self.t("header_subtitle"), font=("Segoe UI", 9), fg="#94a3b8", bg="#0f172a")
        self.lbl_sub.pack(side=tk.RIGHT, pady=2)

        # 2. Bottom Action Bar (Packed FIRST with side=tk.BOTTOM to guarantee 100% VISIBILITY)
        bar = tk.Frame(self, bg="#0f172a", padx=20, pady=12)
        bar.pack(fill=tk.X, side=tk.BOTTOM)

        self.btn_cancel = tk.Button(bar, text=self.t("btn_cancel"), font=("Segoe UI", 10),
                                    bg="#334155", fg="#cbd5e1", activebackground="#475569",
                                    padx=18, pady=5, relief="flat", cursor="hand2", command=self.destroy)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(10, 0))

        self.btn_install = tk.Button(bar, text=self.t("btn_install"), font=("Segoe UI", 11, "bold"),
                                     bg="#0284c7", fg="#ffffff", activebackground="#0369a1",
                                     padx=24, pady=5, relief="flat", cursor="hand2", command=self.start_install)
        self.btn_install.pack(side=tk.RIGHT)

        # 3. Body container (Fills remaining center space)
        body = tk.Frame(self, bg="#0b1120", padx=20, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        self.lbl_desc = tk.Label(body, text=self.t("welcome_desc"),
                                 font=("Segoe UI", 9), fg="#e2e8f0", bg="#0b1120", justify=tk.LEFT)
        self.lbl_desc.pack(anchor="w", pady=(0, 10))

        # Destination Folder Card
        card_dest = tk.Frame(body, bg="#111827", padx=14, pady=8, highlightbackground="#1f2937", highlightthickness=1)
        card_dest.pack(fill=tk.X, pady=(0, 8))

        self.lbl_dest_t = tk.Label(card_dest, text=self.t("card_dest_title"), font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#111827")
        self.lbl_dest_t.pack(anchor="w", pady=(0, 4))

        path_row = tk.Frame(card_dest, bg="#111827")
        path_row.pack(fill=tk.X)

        self.ent_target = tk.Entry(path_row, font=("Segoe UI", 10), bg="#1e293b", fg="#f8fafc",
                                   relief="flat", insertbackground="#38bdf8")
        self.ent_target.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=4, padx=(0, 8))
        self.ent_target.insert(0, r"C:\ToyotaDiagnosticStudio")

        self.btn_browse = tk.Button(path_row, text=self.t("btn_browse"), font=("Segoe UI", 9),
                                    bg="#334155", fg="#f8fafc", activebackground="#475569",
                                    padx=12, pady=3, relief="flat", cursor="hand2", command=self.on_browse)
        self.btn_browse.pack(side=tk.RIGHT)

        # Options Card
        card_opts = tk.Frame(body, bg="#111827", padx=14, pady=8, highlightbackground="#1f2937", highlightthickness=1)
        card_opts.pack(fill=tk.X, pady=(0, 8))

        self.lbl_opts_t = tk.Label(card_opts, text=self.t("card_opts_title"), font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#111827")
        self.lbl_opts_t.pack(anchor="w", pady=(0, 4))

        self.var_desktop = tk.BooleanVar(value=True)
        self.chk_desk = tk.Checkbutton(card_opts, text=self.t("opt_desktop"),
                                       variable=self.var_desktop, bg="#111827", fg="#f8fafc", selectcolor="#0f172a",
                                       activebackground="#111827", activeforeground="#38bdf8", font=("Segoe UI", 9))
        self.chk_desk.pack(anchor="w", pady=2)

        self.var_startmenu = tk.BooleanVar(value=True)
        self.chk_sm = tk.Checkbutton(card_opts, text=self.t("opt_startmenu"),
                                     variable=self.var_startmenu, bg="#111827", fg="#f8fafc", selectcolor="#0f172a",
                                     activebackground="#111827", activeforeground="#38bdf8", font=("Segoe UI", 9))
        self.chk_sm.pack(anchor="w", pady=2)

        self.var_registry = tk.BooleanVar(value=True)
        self.chk_reg = tk.Checkbutton(card_opts, text=self.t("opt_registry"),
                                      variable=self.var_registry, bg="#111827", fg="#f8fafc", selectcolor="#0f172a",
                                      activebackground="#111827", activeforeground="#38bdf8", font=("Segoe UI", 9))
        self.chk_reg.pack(anchor="w", pady=2)

        self.var_launch = tk.BooleanVar(value=True)
        self.chk_run = tk.Checkbutton(card_opts, text=self.t("opt_launch"),
                                      variable=self.var_launch, bg="#111827", fg="#34d399", selectcolor="#0f172a",
                                      activebackground="#111827", activeforeground="#34d399", font=("Segoe UI", 9, "bold"))
        self.chk_run.pack(anchor="w", pady=2)

        # Progress bar & status
        self.progress = ttk.Progressbar(body, orient="horizontal", mode="determinate")
        self.progress.pack(fill=tk.X, pady=(6, 4))

        self.lbl_status = tk.Label(body, text=self.t("status_ready"),
                                   font=("Segoe UI", 8), fg="#94a3b8", bg="#0b1120")
        self.lbl_status.pack(anchor="w")

    def apply_language(self):
        self.title(self.t("app_title"))
        if hasattr(self, "lbl_title"):
            self.lbl_title.configure(text=self.t("brand_title"))
        if hasattr(self, "btn_lang"):
            self.btn_lang.configure(text=self.t("lang_btn"))
        if hasattr(self, "lbl_sub"):
            self.lbl_sub.configure(text=self.t("header_subtitle"))
        if hasattr(self, "lbl_desc"):
            self.lbl_desc.configure(text=self.t("welcome_desc"))
        if hasattr(self, "lbl_dest_t"):
            self.lbl_dest_t.configure(text=self.t("card_dest_title"))
        if hasattr(self, "btn_browse"):
            self.btn_browse.configure(text=self.t("btn_browse"))
        if hasattr(self, "lbl_opts_t"):
            self.lbl_opts_t.configure(text=self.t("card_opts_title"))
        if hasattr(self, "chk_desk"):
            self.chk_desk.configure(text=self.t("opt_desktop"))
        if hasattr(self, "chk_sm"):
            self.chk_sm.configure(text=self.t("opt_startmenu"))
        if hasattr(self, "chk_reg"):
            self.chk_reg.configure(text=self.t("opt_registry"))
        if hasattr(self, "chk_run"):
            self.chk_run.configure(text=self.t("opt_launch"))
        if hasattr(self, "btn_install"):
            self.btn_install.configure(text=self.t("btn_install"))
        if hasattr(self, "btn_cancel"):
            self.btn_cancel.configure(text=self.t("btn_cancel"))
        if hasattr(self, "lbl_status") and not self.is_installing:
            self.lbl_status.configure(text=self.t("status_ready"))

    def on_browse(self):
        d = filedialog.askdirectory(initialdir=r"C:\\", title=self.t("browse_dialog_title"))
        if d:
            self.ent_target.delete(0, tk.END)
            self.ent_target.insert(0, os.path.normpath(d))

    def start_install(self):
        if self.is_installing:
            return
        target_dir = self.ent_target.get().strip()
        if not target_dir:
            messagebox.showerror(self.t("err_title"), self.t("err_no_dir"))
            return

        # Snapshot Tkinter variables on the main thread before spawning worker
        opts = {
            "registry": bool(self.var_registry.get()),
            "desktop": bool(self.var_desktop.get()),
            "startmenu": bool(self.var_startmenu.get()),
        }
        self.is_installing = True
        self.btn_install.configure(state=tk.DISABLED, bg="#1e293b")
        self.btn_cancel.configure(state=tk.DISABLED)

        t = threading.Thread(target=self.run_install_thread, args=(target_dir, opts), daemon=True)
        t.start()

    def update_ui(self, pct, status_text):
        def _apply():
            if not self.winfo_exists():
                return
            self.progress["value"] = pct
            self.lbl_status.configure(text=status_text)
        self.after(0, _apply)

    def run_install_thread(self, target_dir, opts=None):
        opts = opts or {"registry": True, "desktop": True, "startmenu": True}
        try:
            self.update_ui(5, self.t("status_creating_dir", dir=target_dir))
            os.makedirs(target_dir, exist_ok=True)

            # Ensure all required directories
            suite_dirs = list(SUITE_DIRS)
            for sub in suite_dirs:
                os.makedirs(os.path.join(target_dir, sub), exist_ok=True)

            installed_rel_files = []
            self.update_ui(15, self.t("status_extracting"))
            payload = self.payload_zip
            if payload and os.path.exists(payload):
                with zipfile.ZipFile(payload, "r") as zf:
                    total_files = len(zf.namelist())
                    for idx, member in enumerate(zf.namelist()):
                        norm_m = member.replace("\\", "/").lstrip("/")
                        if norm_m == "templates/vehicle_profile.json" and os.path.exists(os.path.join(target_dir, member)):
                            installed_rel_files.append(norm_m)
                            continue
                        _safe_extract_member(zf, member, target_dir)
                        if norm_m and not norm_m.endswith("/"):
                            installed_rel_files.append(norm_m)
                        if idx % 10 == 0:
                            pct = 15 + int((idx / max(total_files, 1)) * 55)
                            self.update_ui(pct, self.t("status_extract_file", name=os.path.basename(member)))
            else:
                source_dir = r"C:\OBD"
                if os.path.exists(source_dir):
                    files_to_copy = os.listdir(source_dir)
                    for idx, f in enumerate(files_to_copy):
                        if f.endswith(('.zip', '.spec', '.log', '.tmp')) or f in ('build', '__pycache__'):
                            continue
                        s = os.path.join(source_dir, f)
                        d = os.path.join(target_dir, f)
                        if os.path.isdir(s):
                            shutil.copytree(s, d, dirs_exist_ok=True)
                            for root, _, files in os.walk(d):
                                for fn in files:
                                    rel = os.path.relpath(os.path.join(root, fn), target_dir).replace(os.sep, "/")
                                    installed_rel_files.append(rel)
                        else:
                            shutil.copy2(s, d)
                            installed_rel_files.append(f.replace(os.sep, "/"))
                        pct = 15 + int((idx / max(len(files_to_copy), 1)) * 55)
                        self.update_ui(pct, self.t("status_copying_file", name=f))

            remove_legacy_executables(target_dir)

            # Ensure uninstall.exe exists in target_dir (also bundled inside app_payload.zip)
            local_uninst = os.path.join(get_bundle_dir(), "uninstall.exe")
            target_uninst = os.path.join(target_dir, "uninstall.exe")
            if os.path.exists(local_uninst):
                shutil.copy2(local_uninst, target_uninst)
            elif os.path.exists(r"C:\OBD\uninstall.exe") and not os.path.exists(target_uninst):
                shutil.copy2(r"C:\OBD\uninstall.exe", target_uninst)
            if os.path.exists(target_uninst) and "uninstall.exe" not in installed_rel_files:
                installed_rel_files.append("uninstall.exe")

            write_install_manifest(target_dir, installed_rel_files, suite_dirs)

            self.update_ui(75, self.t("status_registry"))
            if opts.get("registry", True):
                register_j2534_registry(target_dir)

            # Register Uninstaller in Add/Remove Programs
            register_uninstaller(target_dir)

            self.update_ui(85, self.t("status_shortcuts"))
            target_exe = os.path.join(target_dir, APP_EXE_NAME)
            target_ico = os.path.join(target_dir, "toyota_logo.ico")

            # 1. Desktop Shortcut
            if opts.get("desktop", True):
                dt_path = os.path.join(get_desktop_dir(), "Toyota Diagnostic Suite.lnk")
                create_windows_shortcut(target_exe, dt_path, target_dir, target_ico)

            # 2. Start Menu Shortcuts
            if opts.get("startmenu", True):
                sm_dir = os.path.join(get_start_menu_dir(), "Toyota Diagnostic Suite")
                sm_path = os.path.join(sm_dir, "Toyota Diagnostic Suite.lnk")
                create_windows_shortcut(target_exe, sm_path, target_dir, target_ico)

                # Uninstaller shortcut in Start Menu
                if os.path.exists(target_uninst):
                    uninst_name = self.t("uninst_shortcut_name")
                    sm_uninst = os.path.join(sm_dir, uninst_name)
                    create_windows_shortcut(target_uninst, sm_uninst, target_dir, target_ico)

            self.update_ui(100, self.t("status_complete"))

            # Finalize UI on main thread
            self.after(500, lambda td=target_dir, te=target_exe: self.on_install_completed(td, te))

        except Exception as e:
            err_msg = str(e)
            def _on_err(msg=err_msg):
                if not self.winfo_exists():
                    return
                messagebox.showerror(self.t("err_title"), self.t("err_body", error=msg))
                self.btn_install.configure(state=tk.NORMAL, bg="#0284c7")
                self.btn_cancel.configure(state=tk.NORMAL)
                self.is_installing = False
            self.after(0, _on_err)

    def on_install_completed(self, target_dir, target_exe):
        if self.var_launch.get() and os.path.exists(target_exe):
            try:
                subprocess.Popen([target_exe], cwd=target_dir)
            except Exception:
                pass

        messagebox.showinfo(self.t("success_title"), self.t("success_body", dir=target_dir))
        self.destroy()


def run_silent_install(target_dir=r"C:\ToyotaDiagnosticStudio"):
    """Performs silent installation from command line."""
    os.makedirs(target_dir, exist_ok=True)
    suite_dirs = list(SUITE_DIRS)
    for sub in suite_dirs:
        os.makedirs(os.path.join(target_dir, sub), exist_ok=True)

    installed_rel_files = []
    payload = get_payload_path()
    if payload and os.path.exists(payload):
        with zipfile.ZipFile(payload, "r") as zf:
            for member in zf.namelist():
                norm_m = member.replace("\\", "/").lstrip("/")
                if norm_m == "templates/vehicle_profile.json" and os.path.exists(os.path.join(target_dir, member)):
                    installed_rel_files.append(norm_m)
                    continue
                _safe_extract_member(zf, member, target_dir)
                if norm_m and not norm_m.endswith("/"):
                    installed_rel_files.append(norm_m)

    remove_legacy_executables(target_dir)

    # Ensure uninstall.exe exists (payload normally bundles it) and record it.
    local_uninst = os.path.join(get_bundle_dir(), "uninstall.exe")
    target_uninst = os.path.join(target_dir, "uninstall.exe")
    if os.path.exists(local_uninst) and not os.path.exists(target_uninst):
        shutil.copy2(local_uninst, target_uninst)
    if os.path.exists(target_uninst) and "uninstall.exe" not in installed_rel_files:
        installed_rel_files.append("uninstall.exe")

    write_install_manifest(target_dir, installed_rel_files, suite_dirs)

    register_j2534_registry(target_dir)
    register_uninstaller(target_dir)

    target_exe = os.path.join(target_dir, APP_EXE_NAME)
    target_ico = os.path.join(target_dir, "toyota_logo.ico")
    target_uninst = os.path.join(target_dir, "uninstall.exe")

    dt_path = os.path.join(get_desktop_dir(), "Toyota Diagnostic Suite.lnk")
    create_windows_shortcut(target_exe, dt_path, target_dir, target_ico)

    sm_dir = os.path.join(get_start_menu_dir(), "Toyota Diagnostic Suite")
    sm_path = os.path.join(sm_dir, "Toyota Diagnostic Suite.lnk")
    create_windows_shortcut(target_exe, sm_path, target_dir, target_ico)

    if os.path.exists(target_uninst):
        sm_uninst = os.path.join(sm_dir, "Uninstall Toyota Diagnostic Suite.lnk")
        create_windows_shortcut(target_uninst, sm_uninst, target_dir, target_ico)


if __name__ == "__main__":
    if any(arg.lower() in ("/s", "/silent", "-s", "--silent") for arg in sys.argv):
        run_silent_install()
        sys.exit(0)

    app = InstallerApp()
    app.mainloop()
