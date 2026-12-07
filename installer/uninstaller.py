r"""
Toyota Diagnostic Suite - Standalone GUI Uninstaller
===================================================
Completely removes Toyota Diagnostic Suite from the system,
including Desktop and Start Menu shortcuts and Registry entries.
Supports Bilingual UI: English (Primary / Default) and Greek (Secondary).
"""

import sys
import os
import json
import shutil
import subprocess
import tempfile
import winreg
import tkinter as tk
from tkinter import messagebox


UNINSTALLER_I18N = {
    "en": {
        "app_title": "Toyota Diagnostic Suite - Uninstaller",
        "brand_title": "DIAGNOSTIC SUITE",
        "header_subtitle": "Uninstallation Wizard",
        "lang_btn": "🌐 English",
        "confirm_msg": (
            "Are you sure you want to uninstall Toyota Diagnostic Suite?\n\n"
            "All application files in the directory:\n{dir}\n"
            "as well as Desktop and Start Menu shortcuts will be removed."
        ),
        "keep_logs": "Preserve data logs (logs/) and HTML reports (reports/)",
        "status_ready": "Click 'Uninstall' to proceed.",
        "status_removing": "Removing files and shortcuts...",
        "btn_uninstall": "🗑️ Uninstall",
        "btn_cancel": "Cancel",
        "success_title": "Success",
        "success_msg": "Toyota Diagnostic Suite has been successfully uninstalled from your computer.",
        "err_title": "Error",
        "err_msg": "An error occurred during uninstallation:\n{error}",
    },
    "el": {
        "app_title": "Toyota Diagnostic Suite - Απεγκατάσταση",
        "brand_title": "DIAGNOSTIC SUITE",
        "header_subtitle": "Οδηγός Απεγκατάστασης",
        "lang_btn": "🌐 Ελληνικά",
        "confirm_msg": (
            "Είστε βέβαιοι ότι θέλετε να απεγκαταστήσετε το Toyota Diagnostic Suite;\n\n"
            "Όλα τα αρχεία του προγράμματος στον φάκελο:\n{dir}\n"
            "καθώς και οι συντομεύσεις θα διαγραφούν οριστικά."
        ),
        "keep_logs": "Διατήρηση φακέλου καταγραφών (logs/) και εκθέσεων (reports/)",
        "status_ready": "Πατήστε «Απεγκατάσταση» για να προχωρήσετε.",
        "status_removing": "Διαγραφή αρχείων και συντομεύσεων...",
        "btn_uninstall": "🗑️ Απεγκατάσταση",
        "btn_cancel": "Ακύρωση",
        "success_title": "Επιτυχία",
        "success_msg": "Το Toyota Diagnostic Suite απεγκαταστάθηκε επιτυχώς από τον υπολογιστή σας.",
        "err_title": "Σφάλμα",
        "err_msg": "Παρουσιάστηκε σφάλμα κατά την απεγκατάσταση:\n{error}",
    }
}


def get_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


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


def remove_registry_keys():
    """Removes uninstall entries from Windows Registry."""
    reg_paths = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ToyotaDiagnosticStudio"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\ToyotaDiagnosticStudio"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\ToyotaDiagnosticStudio"),
    ]
    for root_key, subkey in reg_paths:
        try:
            winreg.DeleteKey(root_key, subkey)
        except Exception:
            pass


MANIFEST_FILENAME = "install_manifest.json"
LEGACY_SUITE_FILES = (
    "Toyota Diagnostic Studio.exe",
    "ToyotaDiagnosticStudio.exe",
    "ToyotaDiagnosticSuite.exe",
    "toyota_logo.ico",
    "toyota_logo.png",
    ".env",
    MANIFEST_FILENAME,
)
LEGACY_SUITE_SUBDIRS = ("templates", "xhorse_driver", "gps", "tests", "catalog")
# Legacy installs (no manifest) may not own everything inside these folders:
# `templates` holds vehicle profiles/registry and `gps` holds downloaded tracks.
# Only delete the folders that are pure suite code, and remove user-data folders
# just when they are already empty.
LEGACY_CODE_SUBDIRS = ("xhorse_driver", "tests", "catalog")
LEGACY_USERDATA_SUBDIRS = ("templates", "gps")
RUNTIME_DATA_SUBDIRS = ("logs", "reports")
RUNTIME_CONFIG_FILES = (
    "templates/vehicles_registry.json",
    "templates/gps_api_config.json",
    "templates/cable_info.json",
    "templates/vehicle_profile.json",
    ".env",
)


def _safe_join_under(base_dir: str, rel_path: str):
    """Resolve `rel_path` under `base_dir`, rejecting traversal outside `base_dir`."""
    base_abs = os.path.abspath(base_dir)
    cand_abs = os.path.abspath(os.path.join(base_abs, rel_path.replace("/", os.sep)))
    if cand_abs == base_abs:
        return None
    if not cand_abs.startswith(base_abs + os.sep):
        return None
    return cand_abs


def _remove_empty_dir_tree(path: str, stop_at: str) -> None:
    """Walk upward from `path` removing empty directories until `stop_at`."""
    stop_abs = os.path.abspath(stop_at)
    cur = os.path.abspath(path)
    while cur.startswith(stop_abs + os.sep):
        try:
            if os.path.isdir(cur) and not os.listdir(cur):
                os.rmdir(cur)
                cur = os.path.dirname(cur)
                continue
        except Exception:
            pass
        break


def perform_uninstall(target_dir, keep_logs=True, _spawn_cleanup=True):
    """Remove suite files listed in the manifest (never unrelated user files)."""
    # 1. Remove Desktop Shortcut
    dt_shortcut = os.path.join(get_desktop_dir(), "Toyota Diagnostic Suite.lnk")
    if os.path.exists(dt_shortcut):
        try:
            os.remove(dt_shortcut)
        except Exception:
            pass

    # 2. Remove Start Menu folder
    sm_folder = os.path.join(get_start_menu_dir(), "Toyota Diagnostic Suite")
    if os.path.exists(sm_folder):
        try:
            shutil.rmtree(sm_folder, ignore_errors=True)
        except Exception:
            pass

    # 3. Remove Registry
    remove_registry_keys()

    if not os.path.isdir(target_dir):
        return

    manifest_path = os.path.join(target_dir, MANIFEST_FILENAME)
    manifest = None
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as mf:
                parsed = json.load(mf)
            if isinstance(parsed, dict) and isinstance(parsed.get("files"), list):
                manifest = parsed
        except Exception:
            manifest = None

    # 4. Delete ONLY suite-owned files — never arbitrary contents of target_dir
    if manifest is not None:
        files_to_remove = list(manifest.get("files", []))
        if not keep_logs:
            files_to_remove.extend(RUNTIME_CONFIG_FILES)
        for rel in files_to_remove:
            norm_rel = str(rel).replace("\\", "/").lstrip("/")
            if norm_rel in ("uninstall.exe", MANIFEST_FILENAME):
                continue
            if keep_logs and norm_rel == "templates/vehicle_profile.json":
                continue
            full_path = _safe_join_under(target_dir, norm_rel)
            if full_path and os.path.isfile(full_path):
                try:
                    os.remove(full_path)
                    _remove_empty_dir_tree(os.path.dirname(full_path), target_dir)
                except Exception:
                    pass

        for sub in manifest.get("dirs", LEGACY_SUITE_SUBDIRS):
            norm_sub = str(sub).strip("/\\")
            if keep_logs and norm_sub.lower() in RUNTIME_DATA_SUBDIRS:
                continue
            sub_path = _safe_join_under(target_dir, norm_sub)
            if sub_path and os.path.isdir(sub_path):
                if not keep_logs and norm_sub.lower() in RUNTIME_DATA_SUBDIRS:
                    shutil.rmtree(sub_path, ignore_errors=True)
                else:
                    try:
                        if not os.listdir(sub_path):
                            os.rmdir(sub_path)
                    except Exception:
                        pass
    else:
        # Legacy installation without manifest: delete ONLY known suite paths
        for fn in LEGACY_SUITE_FILES:
            if fn == MANIFEST_FILENAME:
                continue
            p = _safe_join_under(target_dir, fn)
            if p and os.path.isfile(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        for sub in LEGACY_CODE_SUBDIRS:
            sub_p = _safe_join_under(target_dir, sub)
            if sub_p and os.path.isdir(sub_p):
                shutil.rmtree(sub_p, ignore_errors=True)
        for sub in LEGACY_USERDATA_SUBDIRS:
            sub_p = _safe_join_under(target_dir, sub)
            if sub_p and os.path.isdir(sub_p):
                try:
                    if not os.listdir(sub_p):
                        os.rmdir(sub_p)
                except Exception:
                    pass
        if not keep_logs:
            for sub in RUNTIME_DATA_SUBDIRS:
                sub_p = _safe_join_under(target_dir, sub)
                if sub_p and os.path.isdir(sub_p):
                    shutil.rmtree(sub_p, ignore_errors=True)

    # Remove manifest itself
    if os.path.isfile(manifest_path):
        try:
            os.remove(manifest_path)
        except Exception:
            pass

    # Clean up remaining logs/reports if requested even when absent from manifest["dirs"]
    if not keep_logs:
        for sub in RUNTIME_DATA_SUBDIRS:
            sub_p = _safe_join_under(target_dir, sub)
            if sub_p and os.path.isdir(sub_p):
                shutil.rmtree(sub_p, ignore_errors=True)

    # Schedule removal of uninstall.exe and remove target_dir ONLY if completely empty (rmdir without /s)
    uninst_self = os.path.join(target_dir, "uninstall.exe")
    if _spawn_cleanup:
        cleanup_bat = os.path.join(tempfile.gettempdir(), "toyota_cleanup.bat")
        with open(cleanup_bat, "w", encoding="utf-8") as f:
            f.write('@echo off\n')
            f.write('chcp 65001 >nul\n')
            f.write('ping 127.0.0.1 -n 3 >nul\n')
            if os.path.exists(uninst_self):
                f.write(f'del /f /q "{uninst_self}" >nul 2>&1\n')
            f.write(f'rmdir "{target_dir}" >nul 2>&1\n')
            f.write('del "%~f0" >nul 2>&1\n')
        subprocess.Popen(["cmd.exe", "/c", cleanup_bat], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        if os.path.isfile(uninst_self):
            try:
                os.remove(uninst_self)
            except Exception:
                pass
        try:
            if os.path.isdir(target_dir) and not os.listdir(target_dir):
                os.rmdir(target_dir)
        except Exception:
            pass


class UninstallerApp(tk.Tk):
    def __init__(self, target_dir):
        super().__init__()
        self.target_dir = target_dir
        self.current_lang = "en"  # Primary language English by default

        self.title(self.t("app_title"))
        self.geometry("560x380")
        self.minsize(520, 360)
        self.configure(bg="#0b1120")
        self.resizable(True, True)

        self.center_window()
        self.set_icons()
        self.build_ui()
        self.apply_language()

    def t(self, key, **kwargs):
        lang = getattr(self, "current_lang", "en")
        text = UNINSTALLER_I18N.get(lang, {}).get(key, UNINSTALLER_I18N["en"].get(key, key))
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
        w = 560
        h = 380
        x = max(10, (self.winfo_screenwidth() // 2) - (w // 2))
        y = max(10, (self.winfo_screenheight() // 2) - (h // 2) - 30)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def set_icons(self):
        ico_candidates = [
            os.path.join(self.target_dir, "toyota_logo.ico"),
            r"C:\ToyotaDiagnosticStudio\toyota_logo.ico",
            r"C:\OBD\toyota_logo.ico"
        ]
        for ico in ico_candidates:
            if ico and os.path.exists(ico):
                try:
                    self.iconbitmap(ico)
                    break
                except Exception:
                    pass

    def build_ui(self):
        # 1. Header banner
        hdr = tk.Frame(self, bg="#0f172a", height=66, padx=20, pady=10)
        hdr.pack(fill=tk.X, side=tk.TOP)

        title_box = tk.Frame(hdr, bg="#0f172a")
        title_box.pack(side=tk.LEFT)

        lbl_logo = tk.Label(title_box, text="TOYOTA", font=("Segoe UI", 15, "bold"), fg="#f43f5e", bg="#0f172a")
        lbl_logo.pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_title = tk.Label(title_box, text=self.t("brand_title"), font=("Segoe UI", 13, "bold"), fg="#38bdf8", bg="#0f172a")
        self.lbl_title.pack(side=tk.LEFT)

        hdr_right = tk.Frame(hdr, bg="#0f172a")
        hdr_right.pack(side=tk.RIGHT)

        self.btn_lang = tk.Button(hdr_right, text=self.t("lang_btn"), font=("Segoe UI", 9, "bold"),
                                  bg="#1e293b", fg="#38bdf8", activebackground="#334155", activeforeground="#ffffff",
                                  padx=10, pady=2, relief="flat", cursor="hand2", command=self.toggle_language)
        self.btn_lang.pack(side=tk.RIGHT, padx=(10, 0))

        self.lbl_sub = tk.Label(hdr_right, text=self.t("header_subtitle"), font=("Segoe UI", 9), fg="#94a3b8", bg="#0f172a")
        self.lbl_sub.pack(side=tk.RIGHT, pady=2)

        # 2. Bottom Bar (Packed FIRST with side=tk.BOTTOM to guarantee full visibility)
        bar = tk.Frame(self, bg="#0f172a", height=54, padx=20, pady=12)
        bar.pack(fill=tk.X, side=tk.BOTTOM)

        self.btn_cancel = tk.Button(bar, text=self.t("btn_cancel"), font=("Segoe UI", 9),
                                    bg="#334155", fg="#cbd5e1", activebackground="#475569",
                                    padx=16, pady=5, relief="flat", cursor="hand2", command=self.destroy)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(8, 0))

        self.btn_uninstall = tk.Button(bar, text=self.t("btn_uninstall"), font=("Segoe UI", 10, "bold"),
                                       bg="#b91c1c", fg="#ffffff", activebackground="#dc2626",
                                       padx=18, pady=5, relief="flat", cursor="hand2", command=self.on_uninstall)
        self.btn_uninstall.pack(side=tk.RIGHT)

        # 3. Body container
        body = tk.Frame(self, bg="#0b1120", padx=20, pady=14)
        body.pack(fill=tk.BOTH, expand=True)

        self.lbl_msg = tk.Label(body, text=self.t("confirm_msg", dir=self.target_dir),
                                font=("Segoe UI", 9), fg="#e2e8f0", bg="#0b1120", justify=tk.LEFT)
        self.lbl_msg.pack(anchor="w", pady=(0, 14))

        # Checkbox to preserve logs
        self.var_keep_logs = tk.BooleanVar(value=True)
        self.chk_logs = tk.Checkbutton(body, text=self.t("keep_logs"),
                                      variable=self.var_keep_logs, bg="#0b1120", fg="#34d399", selectcolor="#0f172a",
                                      activebackground="#0b1120", activeforeground="#34d399", font=("Segoe UI", 9, "bold"))
        self.chk_logs.pack(anchor="w", pady=4)

        self.lbl_status = tk.Label(body, text=self.t("status_ready"),
                                   font=("Segoe UI", 8), fg="#94a3b8", bg="#0b1120")
        self.lbl_status.pack(anchor="w", pady=(10, 0))

    def apply_language(self):
        self.title(self.t("app_title"))
        if hasattr(self, "lbl_title"):
            self.lbl_title.configure(text=self.t("brand_title"))
        if hasattr(self, "btn_lang"):
            self.btn_lang.configure(text=self.t("lang_btn"))
        if hasattr(self, "lbl_sub"):
            self.lbl_sub.configure(text=self.t("header_subtitle"))
        if hasattr(self, "lbl_msg"):
            self.lbl_msg.configure(text=self.t("confirm_msg", dir=self.target_dir))
        if hasattr(self, "chk_logs"):
            self.chk_logs.configure(text=self.t("keep_logs"))
        if hasattr(self, "btn_uninstall"):
            self.btn_uninstall.configure(text=self.t("btn_uninstall"))
        if hasattr(self, "btn_cancel"):
            self.btn_cancel.configure(text=self.t("btn_cancel"))
        if hasattr(self, "lbl_status"):
            self.lbl_status.configure(text=self.t("status_ready"))

    def on_uninstall(self):
        self.btn_uninstall.configure(state=tk.DISABLED, bg="#1e293b")
        self.btn_cancel.configure(state=tk.DISABLED)
        self.lbl_status.configure(text=self.t("status_removing"), fg="#fbbf24")
        self.update_idletasks()

        try:
            perform_uninstall(self.target_dir, keep_logs=self.var_keep_logs.get())
            messagebox.showinfo(self.t("success_title"), self.t("success_msg"))
        except Exception as e:
            messagebox.showerror(self.t("err_title"), self.t("err_msg", error=str(e)))
        self.destroy()


if __name__ == "__main__":
    t_dir = get_base_dir() if getattr(sys, "frozen", False) else (
        r"C:\ToyotaDiagnosticStudio" if os.path.exists(r"C:\ToyotaDiagnosticStudio") else get_base_dir()
    )
    if any(arg.lower() in ("/s", "/silent", "-s", "--silent") for arg in sys.argv):
        perform_uninstall(t_dir, keep_logs=True)
        sys.exit(0)

    app = UninstallerApp(t_dir)
    app.mainloop()
