r"""
Toyota Diagnostic Suite - Standalone GUI Uninstaller
===================================================
Completely removes Toyota Diagnostic Suite from the system,
including Desktop and Start Menu shortcuts and Registry entries.
Supports Bilingual UI: English (Primary / Default) and Greek (Secondary).
"""

import sys
import os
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


def perform_uninstall(target_dir, keep_logs=True):
    """Removes all files, shortcuts, and registry entries."""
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

    # 4. Schedule directory removal
    if keep_logs:
        # Delete everything except logs and reports; schedule self-delete of uninstall.exe
        if os.path.exists(target_dir):
            for item in os.listdir(target_dir):
                if item.lower() in ("logs", "reports"):
                    continue
                p = os.path.join(target_dir, item)
                try:
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        os.remove(p)
                except Exception:
                    pass
        uninst_self = os.path.join(target_dir, "uninstall.exe")
        if os.path.exists(uninst_self):
            cleanup_bat = os.path.join(tempfile.gettempdir(), "toyota_cleanup.bat")
            with open(cleanup_bat, "w", encoding="utf-8") as f:
                f.write('@echo off\n')
                f.write('chcp 65001 >nul\n')
                f.write('ping 127.0.0.1 -n 3 >nul\n')
                f.write(f'del /f /q "{uninst_self}" >nul 2>&1\n')
                f.write('del "%~f0" >nul 2>&1\n')
            subprocess.Popen(["cmd.exe", "/c", cleanup_bat], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        # Full deletion via self-deleting cmd
        cleanup_bat = os.path.join(tempfile.gettempdir(), "toyota_cleanup.bat")
        with open(cleanup_bat, "w", encoding="utf-8") as f:
            f.write('@echo off\n')
            f.write('chcp 65001 >nul\n')
            f.write('ping 127.0.0.1 -n 3 >nul\n')
            f.write(f'rmdir /s /q "{target_dir}" >nul 2>&1\n')
            f.write('del "%~f0" >nul 2>&1\n')
        subprocess.Popen(["cmd.exe", "/c", cleanup_bat], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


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
