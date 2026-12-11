"""
Toyota Diagnostic Suite (J2534 PassThru)
========================================
Unified All-in-One Professional Desktop Diagnostic & Telemetry Application.
Integrates:
  - 1. Live Telemetry & Gauges (Dual Oscilloscopes, V_batt, RPM, Trims, MAF, VVT)
  - 2. Techstream 5-ECU Health Check (EFI, EMPS, ABS, SRS, Immobiliser) & DTC Clear
  - 3. Techstream Active Actuator Tests (Fuel Pump, Cylinder Cut, VVT OCV, Fans, A/C, MIL)
  - 4. Telemetry & GPS Analyzer (Electrical Sags, Fuel Trims, Speedo Cal, HTML Reports)
  - 5. Hardware Diagnostics, Vehicle Profile, Driver 1-Click Installer & Mode 21/22 Scanners
"""

import sys
import os
import time
import csv
import queue
import logging
import threading
import contextlib
import re
import webbrowser
import subprocess
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

# Add current directory to path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

APP_VERSION = "0.5.2"


def get_bundle_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def get_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_repo_root():
    """Return OBD root folder when running from desktop/src/."""
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    grandparent = os.path.dirname(parent)
    if os.path.basename(here).lower() == "src" and os.path.basename(parent).lower() == "desktop":
        return grandparent
    return here


def get_data_subdir(sub: str) -> str:
    """Resolve runtime data subdirs (logs, gps, reports, templates) across installed & repo layouts."""
    if getattr(sys, "frozen", False):
        return os.path.join(get_base_dir(), sub)
    repo_data = os.path.join(get_repo_root(), "data", sub)
    if os.path.exists(repo_data):
        return repo_data
    for root in (r"C:\ToyotaDiagnosticStudio", r"C:\OBD"):
        cand = os.path.join(root, sub)
        if os.path.exists(cand):
            return cand
    return os.path.join(get_base_dir(), sub)

# Internal suite modules
from toyota_i18n import t, get_language, set_language, get_app_pref, set_app_pref
from toyota_logger import (
    find_mvci_dll, load_j2534_dll, query_pid, SmartVoltageReader,
    ISO9141, PASS_FILTER, FIVE_BAUD_INIT, CLEAR_RX_BUFFER, PASSTHRU_MSG, SBYTE_ARRAY,
    trace_kline_exchange,
)
from toyota_dtc import (
    DTC_DATABASE, ECU_TARGETS, FAST_INIT_TARGETS, decode_dtc,
    parse_mode03_dtcs, parse_kwp13_dtcs, send_raw_command, scan_single_ecu,
    scan_fastinit_ecu, clear_fastinit_ecu,
)
from toyota_active_tests import (
    E12_ACTIVE_TESTS, E12_ENGINE_REQ_KEYS, E12_ACTUATOR_STATUS_PID, e12_test_label, run_e12_active_test,
    query_supported_active_tests, stop_all_active_tests, EFI_TESTER_ADDR,
    read_e12_actuator_status, decode_e12_pid_ef, format_e12_pid_ef,
)
import toyota_analyzer
import toyota_gps_api
import toyota_catalog
from toyota_vehicles import get_vehicle_registry, get_profile_fuel_specs
from toyota_adapter import (
    get_adapter, check_xhorse_driver, is_xhorse_cable_connected,
    check_panda_driver, install_panda_driver,
    scan_xhorse_cable, load_cable_info,
    ADAPTER_XHORSE, ADAPTER_PANDA, ADAPTER_LABELS,
)
from toyota_gui_extensions import (
    CatalogDownloadDialog, VehicleManagerDialog, VehicleSetupDialog,
    CustomizationsTabFrame, UpdateDialog
)
from toyota_probe import get_active_enhanced_config, open_enhanced_channel, _stop_kwp_comm, ISO14230
from toyota_app_log import setup_app_logging, get_logger, GuiCallbackHandler, LOG_NAME, get_app_log_path

log = get_logger("studio")


@contextlib.contextmanager
def open_studio_enhanced_session(worker, target="efi"):
    """
    Pause OBD-II polling and provide a K-Line J2534 channel for Enhanced diagnostics
    or Mode 0x30 Active Tests.

    Tracks the active J2534 user via worker._external_dev_users without holding worker.lock
    across long sleeps/scans so Disconnect stays immediate and PassThruClose never races
    an in-flight operation. Reuses worker.ch_id directly (0x6A / ISO9141) when EFI uses
    ISO 9141-2 with 5-Baud Init 0x33.
    """
    cfg = get_active_enhanced_config()
    was_paused = worker.paused
    worker.paused = True
    enh_ch = None
    ecu_addr = cfg["emps_addr"] if target == "emps" else cfg["efi_addr"]
    proto_id = cfg["proto_id"]
    drv = None
    dev = None
    had_obd_ch = False
    registered_user = False

    can_reuse_live = (
        target != "emps"
        and cfg["proto_id"] == ISO9141
        and cfg["init_addr"] == 0x33
    )

    reused_ch = None
    with worker.lock:
        drv, dev = worker.j2534, worker.dev_id
        had_obd_ch = bool(worker.ch_id and getattr(worker.ch_id, "value", 0))
        has_valid_dev = bool(dev and getattr(dev, "value", 0))
        if drv and has_valid_dev and worker.running:
            worker._external_dev_users += 1
            registered_user = True
            if can_reuse_live and had_obd_ch:
                reused_ch = worker.ch_id
            elif had_obd_ch:
                try:
                    drv.PassThruDisconnect(worker.ch_id)
                except Exception:
                    pass
                worker.ch_id = None

    def _release_external_user():
        if registered_user:
            with worker.lock:
                worker._external_dev_users = max(0, worker._external_dev_users - 1)
                if not worker.running and worker._external_dev_users == 0 and not worker.adapter:
                    worker._close_j2534_handles_locked()

    if reused_ch is not None:
        try:
            try:
                drv.PassThruIoctl(reused_ch, CLEAR_RX_BUFFER, None, None)
            except Exception:
                pass
            yield drv, reused_ch, 0x6A, ISO9141
        finally:
            if worker.running:
                try:
                    drv.PassThruIoctl(reused_ch, CLEAR_RX_BUFFER, None, None)
                except Exception:
                    pass
            _release_external_user()
            worker.paused = was_paused
        return

    # Wait 5.5s bus silence outside worker.lock so Disconnect stays non-blocking
    if had_obd_ch and registered_user:
        for _ in range(22):
            if not worker.running:
                break
            time.sleep(0.25)

    try:
        if registered_user and drv and dev and worker.running:
            enh_ch, ecu_addr, proto_id = open_enhanced_channel(drv, dev, cfg, target=target)
        yield drv, enh_ch, ecu_addr, proto_id
    finally:
        if enh_ch and getattr(enh_ch, "value", 0) and drv:
            if worker.running and proto_id == ISO14230:
                stop_tester = 0xF0 if (target == "emps" and cfg.get("emps_baud") == 9600) else 0xF1
                try:
                    _stop_kwp_comm(drv, enh_ch, ecu_addr, tester_addr=stop_tester)
                except TypeError:
                    _stop_kwp_comm(drv, enh_ch, ecu_addr)
            try:
                drv.PassThruDisconnect(enh_ch)
            except Exception:
                pass
            time.sleep(0.2)
        if registered_user and drv and (worker.dev_id or dev) and worker.running:
            use_dev = worker.dev_id if worker.dev_id and getattr(worker.dev_id, "value", 0) else dev
            new_obd_ch, _ = worker._connect_kline_channel(drv, use_dev, attempts=3, idle_first=True)
            with worker.lock:
                if worker.running and worker.j2534 is drv and new_obd_ch:
                    worker.ch_id = new_obd_ch
        _release_external_user()
        worker.paused = was_paused


# ─────────────────────────────────────────────────────────────────────────────
# Telemetry Worker Thread (Manages K-Line PassThru connection & live polling)
# ─────────────────────────────────────────────────────────────────────────────
class TelemetryWorker(threading.Thread):
    def __init__(self, data_queue, fast_mode=False,
                 adapter_type=ADAPTER_XHORSE, protocol_pref="AUTO",
                 needs_probe=False):
        super().__init__(daemon=True)
        self.data_queue = data_queue
        self.fast_mode = fast_mode
        self.adapter_type = adapter_type
        self.protocol_pref = protocol_pref or "AUTO"
        self.needs_probe = needs_probe
        self.running = True
        self.paused = False
        self.is_logging = False
        self.log_file = None
        self.csv_writer = None
        self.adapter = None
        self.can_client = None
        self.j2534 = None
        self.dev_id = None
        self.ch_id = None
        self.lock = threading.Lock()
        self._external_dev_users = 0

    def set_fast_mode(self, fast):
        with self.lock:
            if self.is_logging:
                # A log file keeps the mode it was started with
                return False
            self.fast_mode = fast
            return True

    def start_logging(self, filename, append=False):
        with self.lock:
            mode = "a" if (append and os.path.exists(filename)) else "w"
            self.log_file = open(filename, mode, newline="", encoding="utf-8")
            self.csv_writer = csv.writer(self.log_file)
            if mode == "w":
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

    def _close_j2534_handles_locked(self):
        """Disconnect active channel and close J2534 device handle while holding self.lock."""
        if self.j2534 and self.ch_id and getattr(self.ch_id, "value", 0):
            try:
                self.j2534.PassThruDisconnect(self.ch_id)
            except Exception:
                pass
        if self.j2534 and self.dev_id and getattr(self.dev_id, "value", 0):
            try:
                self.j2534.PassThruClose(self.dev_id)
            except Exception:
                pass
        self.j2534 = None
        self.ch_id = None
        self.dev_id = None

    def stop(self):
        self.running = False
        self.stop_logging()
        acquired = self.lock.acquire(timeout=1.0)
        try:
            if self.adapter:
                try:
                    self.adapter.disconnect()
                except Exception:
                    pass
                self.adapter = None
                self.can_client = None
                self.j2534 = None
                self.ch_id = None
                self.dev_id = None
            elif acquired and self._external_dev_users == 0:
                self._close_j2534_handles_locked()
        finally:
            if acquired:
                self.lock.release()

    def run(self):
        self.run_hardware_loop()

    def _query_can_mode01(self, pid: int):
        """Send an OBD-II Mode 01 request over CAN (ISO-TP) and return payload data bytes after 0x41 PID."""
        if not self.can_client:
            return None
        from toyota_can import CAN_ADDR_ENGINE, CAN_RESPONSE_OFFSET
        if not self.can_client.send_raw_isotp(CAN_ADDR_ENGINE, bytes([0x01, pid])):
            return None
        rx = self.can_client.recv_raw_isotp(CAN_ADDR_ENGINE + CAN_RESPONSE_OFFSET, timeout_ms=150)
        if rx and len(rx) >= 3 and rx[0] == 0x41 and rx[1] == pid:
            return list(rx[2:])
        return None

    # Bus silence before a 5-Baud Init. Toyota ISO 9141-2 ECUs ignore new 5-Baud inits
    # until the prior session's P3max (~5.0s) bus-silence timer expires.
    KLINE_INIT_IDLE_S = 5.5

    def _reset_j2534_device(self, drv, current_dev):
        """Close a wedged/stale J2534 device handle and reopen via PassThruOpen."""
        import ctypes

        old_dev = self.dev_id if self.dev_id and getattr(self.dev_id, "value", 0) else current_dev
        if old_dev and getattr(old_dev, "value", 0):
            try:
                drv.PassThruClose(old_dev)
            except Exception:
                pass
        time.sleep(0.2)
        new_dev = ctypes.c_ulong(0)
        open_ret = drv.PassThruOpen(None, ctypes.byref(new_dev))
        if open_ret == 0 and getattr(new_dev, "value", 0):
            self.dev_id = new_dev
            log.info("K-Line connect: PassThruOpen device reset succeeded (dev=%s)", new_dev.value)
            return new_dev, 0
        # Keep dev_id as a truthy c_ulong(0) so TelemetryWorker stays in RECONNECTING
        # and can recover when the cable/PC wakes up.
        self.dev_id = ctypes.c_ulong(0)
        return self.dev_id, open_ret

    def _connect_kline_channel(self, drv, dev, attempts=1, idle_first=False):
        """Open (or reopen) the ISO 9141-2 channel and perform 5-Baud Init (0x33).

        `attempts` > 1 retries the init after a full 5.5s P3 bus-silence pause; `idle_first`
        also pauses before the first attempt. Resets the J2534 device via PassThruClose +
        PassThruOpen whenever PassThruConnect returns ret=7/8/20.
        """
        import ctypes

        if self.ch_id and getattr(self.ch_id, "value", 0):
            try:
                drv.PassThruDisconnect(self.ch_id)
            except Exception:
                pass
            self.ch_id = None

        err = "Αποτυχία 5-Baud Init (0x33). Είναι ο διακόπτης του αυτοκινήτου στο ON;"
        for attempt in range(1, max(1, attempts) + 1):
            if attempt > 1 or idle_first:
                # Stay responsive to Disconnect while the ECU P3 timer clears
                for _ in range(int(self.KLINE_INIT_IDLE_S / 0.1)):
                    if not self.running:
                        return None, err
                    time.sleep(0.1)

            if not dev or getattr(dev, "value", 0) == 0:
                dev, open_ret = self._reset_j2534_device(drv, dev)
                if open_ret != 0 or getattr(dev, "value", 0) == 0:
                    log.warning(
                        "K-Line connect: PassThruOpen failed ret=%s (attempt %d/%d)",
                        open_ret, attempt, attempts,
                    )
                    err = "Αποτυχία επανασύνδεσης καλωδίου J2534 (USB/PassThruOpen)."
                    continue

            ch = ctypes.c_ulong(0)
            c_ret = drv.PassThruConnect(dev, ISO9141, 0, 10400, ctypes.byref(ch))
            if c_ret in (7, 8, 20):  # ERR_FAILED / ERR_DEVICE_NOT_CONNECTED / ERR_CHANNEL_IN_USE
                log.warning(
                    "K-Line connect: PassThruConnect ISO9141/10400 failed ret=%s — resetting J2534 device (attempt %d/%d)",
                    c_ret, attempt, attempts,
                )
                dev, open_ret = self._reset_j2534_device(drv, dev)
                if open_ret == 0 and getattr(dev, "value", 0):
                    ch = ctypes.c_ulong(0)
                    c_ret = drv.PassThruConnect(dev, ISO9141, 0, 10400, ctypes.byref(ch))
                else:
                    log.warning("K-Line connect: J2534 reset PassThruOpen failed ret=%s", open_ret)
                    err = "Αποτυχία σύνδεσης ISO 9141-2 (10400 baud)."
                    continue

            if c_ret != 0:
                log.warning("K-Line connect: PassThruConnect ISO9141/10400 failed ret=%s (attempt %d/%d)",
                            c_ret, attempt, attempts)
                err = "Αποτυχία σύνδεσης ISO 9141-2 (10400 baud)."
                continue

            mask = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
            pattern = PASSTHRU_MSG(ProtocolID=ISO9141, DataSize=1)
            filter_id = ctypes.c_ulong(0)
            drv.PassThruStartMsgFilter(
                ch, PASS_FILTER, ctypes.byref(mask), ctypes.byref(pattern), None, ctypes.byref(filter_id)
            )

            in_bytes = (ctypes.c_ubyte * 1)(0x33)
            out_bytes = (ctypes.c_ubyte * 2)()
            in_arr = SBYTE_ARRAY(1, in_bytes)
            out_arr = SBYTE_ARRAY(2, out_bytes)

            i_ret = drv.PassThruIoctl(ch, FIVE_BAUD_INIT, ctypes.byref(in_arr), ctypes.byref(out_arr))
            log.log(
                logging.INFO if (i_ret == 0 or attempts > 1) else logging.DEBUG,
                "K-Line connect: 5-Baud 0x33 ret=%s KB=[%02X %02X] (attempt %d/%d)",
                i_ret, out_bytes[0], out_bytes[1], attempt, attempts,
            )
            if i_ret == 0:
                drv.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                return ch, None

            try:
                drv.PassThruDisconnect(ch)
            except Exception:
                pass
            err = "Αποτυχία 5-Baud Init (0x33). Είναι ο διακόπτης του αυτοκινήτου στο ON;"

        return None, err

    def run_hardware_loop(self):
        try:
            import ctypes
            from toyota_can import ToyotaCANClient

            use_panda = (self.adapter_type == ADAPTER_PANDA)
            proto_upper = (self.protocol_pref or "AUTO").upper()
            use_can = use_panda or ("CAN" in proto_upper)

            if use_can:
                adapter = get_adapter(self.adapter_type)
                ok, msg = adapter.connect(proto_upper)
                if not ok:
                    self.data_queue.put({"error": msg})
                    return
                with self.lock:
                    self.adapter = adapter
                    self.can_client = ToyotaCANClient(adapter)
                    if hasattr(adapter, "j2534"):
                        self.j2534 = adapter.j2534
                        self.dev_id = adapter.dev_id
                        self.ch_id = adapter.ch_id

                mode_label = "PANDA CAN" if use_panda else "J2534 CAN"
                self.data_queue.put({"status": "CONNECTED", "mode": mode_label})
                read_m01 = lambda pid: self._query_can_mode01(pid)
                v_reader = SmartVoltageReader(
                    getattr(adapter, "j2534", None),
                    getattr(adapter, "dev_id", None),
                    getattr(adapter, "ch_id", None),
                    read_m01_fn=read_m01,
                    is_can=True,
                )
            else:
                dll_path = find_mvci_dll()
                if not dll_path or not os.path.exists(dll_path):
                    self.data_queue.put({"error": "ℹ️ Δεν εντοπίστηκε ο driver του καλωδίου Xhorse (MVCI32.dll).\n\n"
                                                  "Για σύνδεση στο αυτοκίνητο:\n"
                                                  "1. Μεταβείτε στην καρτέλα «⚙️ Ρυθμίσεις & Driver».\n"
                                                  "2. Πατήστε «⚡ Αυτόματη Εγκατάσταση Driver Xhorse (1-Click)»."})
                    return

                try:
                    self.j2534 = load_j2534_dll(dll_path)
                    if not self.j2534:
                        raise RuntimeError("Αδυναμία αρχικοποίησης του MVCI32.dll.")
                except Exception as e:
                    self.data_queue.put({"error": f"Σφάλμα φόρτωσης βιβλιοθήκης Xhorse: {e}\n\n"
                                                  "Δοκιμάστε να εκτελέσετε ξανά την εγκατάσταση από την καρτέλα «Ρυθμίσεις & Driver»."})
                    return

                self.dev_id = ctypes.c_ulong()
                self.ch_id = ctypes.c_ulong()

                if self.j2534.PassThruOpen(None, ctypes.byref(self.dev_id)) != 0:
                    self.data_queue.put({"error": "Δεν εντοπίστηκε συνδεδεμένο καλώδιο Xhorse USB.\n\n"
                                                  "Βεβαιωθείτε ότι:\n"
                                                  "• Το καλώδιο USB είναι καλά συνδεδεμένο στο PC.\n"
                                                  "• Το καλώδιο είναι κουμπωμένο στην υποδοχή OBD-II του αυτοκινήτου.\n"
                                                  "• Ο διακόπτης του αυτοκινήτου βρίσκεται στη θέση ON (ή ο κινητήρας σε λειτουργία)."})
                    return

                # First connection for this vehicle/VIN: probe KWP2000 / Mode 21 / Mode 30
                if self.needs_probe:
                    self.data_queue.put({"status": "PROBING", "mode": "PROBING"})
                    try:
                        from toyota_probe import probe_vehicle_capabilities
                        caps = probe_vehicle_capabilities(self.j2534, self.dev_id, wait_silence_sec=0.0)
                        self.data_queue.put({"capabilities": caps})
                    except Exception as probe_err:
                        self.data_queue.put({
                            "capabilities": {
                                "error": str(probe_err),
                                "mode21_supported": False,
                                "mode30_supported": False,
                            }
                        })
                    if not self.running:
                        return

                # K-Line first; in AUTO mode fall back to ISO15765 CAN only if a CAN ECU really answers
                log.info("Connecting: protocol=%s probe_ran=%s", proto_upper, bool(self.needs_probe))
                ch, init_err = self._connect_kline_channel(
                    self.j2534, self.dev_id, attempts=3, idle_first=bool(self.needs_probe)
                )
                if not ch and not self.running:
                    return
                if not ch:
                    if proto_upper == "AUTO":
                        # Fallback to CAN (ISO15765) when AUTO is selected on a CAN-only vehicle
                        try:
                            self.j2534.PassThruClose(self.dev_id)
                        except Exception:
                            pass
                        adapter = get_adapter(self.adapter_type)
                        ok, msg = adapter.connect("CAN", require_ecu_reply=True)
                        log.info("K-Line init failed; CAN fallback: ok=%s (%s)", ok, msg)
                        if ok:
                            with self.lock:
                                self.adapter = adapter
                                self.can_client = ToyotaCANClient(adapter)
                                self.j2534 = adapter.j2534
                                self.dev_id = adapter.dev_id
                                self.ch_id = adapter.ch_id
                            self.data_queue.put({"status": "CONNECTED", "mode": "J2534 CAN"})
                            read_m01 = lambda pid: self._query_can_mode01(pid)
                            v_reader = SmartVoltageReader(
                                adapter.j2534, adapter.dev_id, adapter.ch_id, read_m01_fn=read_m01, is_can=True
                            )
                            use_can = True
                        else:
                            try:
                                adapter.disconnect()
                            except Exception:
                                pass
                            self.data_queue.put({"error": "Το ECU δεν απάντησε ούτε σε K-Line (5-Baud Init 0x33, 3 προσπάθειες) ούτε σε CAN.\n\n"
                                                          "Ελέγξτε ότι ο διακόπτης είναι στο ON και ότι το καλώδιο είναι κουμπωμένο στην υποδοχή OBD-II.\n"
                                                          "Λεπτομέρειες στο logs/studio_app.log."})
                            return
                    else:
                        self.data_queue.put({"error": init_err})
                        return

                if not use_can:
                    self.ch_id = ch
                    log.info("Connected over K-Line (ISO 9141-2, 0x33)")
                    self.data_queue.put({"status": "CONNECTED", "mode": "HARDWARE"})
                    read_m01 = lambda pid: query_pid(self.j2534, self.ch_id, pid)
                    v_reader = SmartVoltageReader(
                        self.j2534, self.dev_id, self.ch_id, read_m01_fn=read_m01
                    )

            # Poll slow-changing PIDs (Coolant 0x05 & LTFT 0x07) at start and every 4s in FAST mode
            cached_ect = ""
            cached_ltft = ""
            r_ect_init = read_m01(0x05)
            if r_ect_init and len(r_ect_init) >= 1:
                cached_ect = r_ect_init[0] - 40
            r_ltft_init = read_m01(0x07)
            if r_ltft_init and len(r_ltft_init) >= 1:
                cached_ltft = round((r_ltft_init[0] - 128) * 100.0 / 128.0, 1)
            # Toyota PID 01 EF (A/C, fuel pump, EVAP VSV outputs): asked once here with the Techstream
            # tester address. Only an ECU that answers gets it added to the rotating slow slot below.
            cached_ef = None
            ef_supported = False
            if not use_can:
                r_ef_init = read_e12_actuator_status(self.j2534, self.ch_id, timeout_ms=180, pid=E12_ACTUATOR_STATUS_PID)
                if r_ef_init and len(r_ef_init) >= 2:
                    cached_ef = list(r_ef_init)
                    ef_supported = True
            last_slow_poll = time.monotonic()
            log.info("First Mode 01 reads: PID05=%s PID07=%s PID_EF=%s", r_ect_init, r_ltft_init, cached_ef)
            if not use_can and r_ect_init is None and r_ltft_init is None:
                # The ECU accepted the init but the first requests got no usable answer:
                # record exactly what the adapter returns so the framing can be checked.
                w_stat, frames = trace_kline_exchange(self.j2534, self.ch_id, [0x68, 0x6A, 0xF1, 0x01, 0x05])
                log.warning(
                    "No answer to Mode 01 after init. Raw exchange for 68 6A F1 01 05: write=%s frames=%s",
                    w_stat,
                    [f"status=0x{st:02X} [{' '.join(f'{b:02X}' for b in data)}]" for st, data in frames] or "none",
                )

            # FAST mode: TPS on every cycle, plus one slow PID per cycle taken in turn (LTFT, coolant and,
            # when the ECU has it, PID 01 EF): always 6 requests per sample.
            FAST_ROTATING_PIDS = (0x07, 0x05, E12_ACTUATOR_STATUS_PID) if ef_supported else (0x07, 0x05)
            # FULL mode on an ECU with PID 01 EF: coolant, LTFT and EF share one slot (9 requests per
            # sample instead of 10 + 1); the cached coolant / LTFT still fill every CSV row.
            FULL_ROTATING_PIDS = (0x05, 0x07, E12_ACTUATOR_STATUS_PID)
            fast_slot = 0
            full_slot = 0

            consecutive_misses = 0
            MISS_THRESHOLD = 3          # 3 consecutive empty cycles -> K-Line lost
            RECONNECT_INTERVAL = 5.5    # Full ISO 9141 P3 bus silence before next 5-Baud Init

            while self.running:
                if self.paused:
                    time.sleep(0.08)
                    continue

                reconnecting = False
                skip_sample = False
                sample = None
                with self.lock:
                    if not self.running or self.paused:
                        continue
                    fast = self.fast_mode
                    if not use_can and (not self.j2534 or not self.dev_id):
                        break
                    if use_can and (not self.adapter or not self.adapter.connected):
                        break
                    if not use_can:
                        v_reader.dev_id = self.dev_id
                        v_reader.channel_id = self.ch_id

                    if not use_can and consecutive_misses >= MISS_THRESHOLD:
                        new_ch, _ = self._connect_kline_channel(self.j2534, self.dev_id)
                        v_reader.dev_id = self.dev_id
                        if new_ch:
                            self.ch_id = new_ch
                            v_reader.channel_id = new_ch
                            consecutive_misses = 0
                            r_ect_init = read_m01(0x05)
                            cached_ect = (r_ect_init[0] - 40) if r_ect_init and len(r_ect_init) >= 1 else ""
                            r_ltft_init = read_m01(0x07)
                            cached_ltft = round((r_ltft_init[0] - 128) * 100.0 / 128.0, 1) if r_ltft_init and len(r_ltft_init) >= 1 else ""
                            last_slow_poll = time.monotonic()
                            log.info("K-Line 5-Baud reconnect succeeded")
                            self.data_queue.put({"status": "CONNECTED", "mode": "HARDWARE"})
                        else:
                            reconnecting = True
                    elif not use_can and not self.ch_id:
                        # Channel was dropped (e.g. after an active test/scan) and the
                        # reconnect attempt above has not run yet. Flag it for the next
                        # cycle instead of `continue`-ing past the loop's sleep.
                        consecutive_misses = MISS_THRESHOLD
                        reconnecting = True
                        skip_sample = True
                        self.data_queue.put({"status": "RECONNECTING", "mode": "RECONNECTING"})
                    else:
                        try:
                            r_rpm = read_m01(0x0C)
                            r_stft = read_m01(0x06)
                            r_maf = read_m01(0x10)
                            r_adv = read_m01(0x0E)

                            if use_can and r_rpm is None and r_stft is None and r_maf is None and r_adv is None:
                                # A dead/unplugged Panda swallows USB errors in the adapter;
                                # surface them here instead of recording empty samples forever.
                                panda_err = ""
                                try:
                                    panda_err = self.adapter.last_error() if self.adapter else ""
                                except Exception:
                                    panda_err = ""
                                if panda_err:
                                    raise RuntimeError(panda_err)
                                consecutive_misses += 1
                                if consecutive_misses == MISS_THRESHOLD:
                                    log.warning("Panda CAN silent (%d empty cycles): no ISO-TP reply", MISS_THRESHOLD)
                                    self.data_queue.put({"status": "RECONNECTING", "mode": "RECONNECTING"})
                                skip_sample = True
                            elif not use_can and r_rpm is None and r_stft is None and r_maf is None and r_adv is None:
                                consecutive_misses += 1
                                if consecutive_misses == MISS_THRESHOLD:
                                    log.warning("K-Line lost (%d empty cycles), entering RECONNECTING", MISS_THRESHOLD)
                                    self.data_queue.put({"status": "RECONNECTING", "mode": "RECONNECTING"})
                                reconnecting = consecutive_misses >= MISS_THRESHOLD
                                skip_sample = True
                            else:
                                consecutive_misses = 0
                                rpm = int(round(((r_rpm[0] * 256) + r_rpm[1]) / 4.0)) if r_rpm and len(r_rpm) >= 2 else ""

                                volt = v_reader.read(rpm)

                                now_m = time.monotonic()
                                if not fast:
                                    r_spd = read_m01(0x0D)
                                    r_load = read_m01(0x04)
                                    r_tps = read_m01(0x11)
                                    if ef_supported:
                                        slow_pid = FULL_ROTATING_PIDS[full_slot % len(FULL_ROTATING_PIDS)]
                                        full_slot += 1
                                        if slow_pid == E12_ACTUATOR_STATUS_PID:
                                            r_ef = read_e12_actuator_status(self.j2534, self.ch_id, timeout_ms=180,
                                                                            pid=E12_ACTUATOR_STATUS_PID)
                                            if r_ef and len(r_ef) >= 2:
                                                cached_ef = list(r_ef)
                                        else:
                                            r_slow = read_m01(slow_pid)
                                            if r_slow and len(r_slow) >= 1:
                                                if slow_pid == 0x05:
                                                    cached_ect = r_slow[0] - 40
                                                else:
                                                    cached_ltft = round((r_slow[0] - 128) * 100.0 / 128.0, 1)
                                    else:
                                        r_ect = read_m01(0x05)
                                        r_ltft = read_m01(0x07)
                                        if r_ect and len(r_ect) >= 1:
                                            cached_ect = r_ect[0] - 40
                                        if r_ltft and len(r_ltft) >= 1:
                                            cached_ltft = round((r_ltft[0] - 128) * 100.0 / 128.0, 1)
                                    r_fsys = read_m01(0x03)
                                    last_slow_poll = now_m
                                else:
                                    # FAST: RPM, STFT, MAF, advance (above) + TPS every cycle, and LTFT, coolant
                                    # or PID 01 EF in turn. Speed, load and fuel system are not polled.
                                    r_spd = r_load = r_fsys = None
                                    r_tps = read_m01(0x11)
                                    slow_pid = FAST_ROTATING_PIDS[fast_slot % len(FAST_ROTATING_PIDS)]
                                    fast_slot += 1
                                    if slow_pid == E12_ACTUATOR_STATUS_PID:
                                        r_ef = read_e12_actuator_status(self.j2534, self.ch_id, timeout_ms=180,
                                                                        pid=E12_ACTUATOR_STATUS_PID)
                                        if r_ef and len(r_ef) >= 2:
                                            cached_ef = list(r_ef)
                                    else:
                                        r_slow = read_m01(slow_pid)
                                        if r_slow and len(r_slow) >= 1:
                                            if slow_pid == 0x05:
                                                cached_ect = r_slow[0] - 40
                                            else:
                                                cached_ltft = round((r_slow[0] - 128) * 100.0 / 128.0, 1)
                                    last_slow_poll = now_m
                                spd = r_spd[0] if r_spd and len(r_spd) >= 1 else ""
                                load = round((r_load[0] * 100.0) / 255.0, 1) if r_load and len(r_load) >= 1 else ""
                                tps = round((r_tps[0] * 100.0) / 255.0, 1) if r_tps and len(r_tps) >= 1 else ""
                                ect = cached_ect
                                stft = round((r_stft[0] - 128) * 100.0 / 128.0, 1) if r_stft and len(r_stft) >= 1 else ""
                                ltft = cached_ltft
                                maf = round(((r_maf[0] * 256) + r_maf[1]) / 100.0, 2) if r_maf and len(r_maf) >= 2 else ""
                                adv = round((r_adv[0] / 2.0) - 64.0, 1) if r_adv and len(r_adv) >= 1 else ""
                                fsys = r_fsys[0] if r_fsys and len(r_fsys) >= 1 else ""

                                if maf == 655.35 or (rpm == 0 and isinstance(maf, float) and maf > 200.0):
                                    maf = 0.0

                                ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                                sample = {
                                    "timestamp": ts, "ecu_volt": volt, "rpm": rpm, "speed_kmh": spd,
                                    "load_pct": load, "tps_pct": tps, "coolant_c": ect,
                                    "stft_pct": stft, "ltft_pct": ltft, "maf_gs": maf,
                                    "ign_adv": adv, "fuel_sys": fsys,
                                    "pid_ef": list(cached_ef) if cached_ef else None,   # GUI only, not in the CSV
                                }
                        except OSError as os_err:
                            if not self.running:
                                break
                            if use_can:
                                raise
                            log.warning("J2534 driver OSError (%s); resetting device handle and entering RECONNECTING", os_err)
                            self.ch_id = None
                            self.dev_id = ctypes.c_ulong(0)
                            consecutive_misses = MISS_THRESHOLD
                            reconnecting = True
                            skip_sample = True
                            sample = None
                            self.data_queue.put({"status": "RECONNECTING", "mode": "RECONNECTING"})

                        if not skip_sample and sample is not None and self.is_logging and self.csv_writer:
                            try:
                                self.csv_writer.writerow([ts, volt, rpm, spd, load, tps, ect, stft, ltft, maf, adv, fsys])
                                self.log_file.flush()
                            except (OSError, ValueError) as log_err:
                                # A disk-full/permission error must not be mistaken for a
                                # J2534 failure: stop CSV logging but keep telemetry alive.
                                # (We already hold self.lock, so reset the fields directly.)
                                log.warning("CSV logging failed (%s); disabling CSV logging", log_err)
                                self.is_logging = False
                                try:
                                    if self.log_file:
                                        self.log_file.close()
                                except Exception:
                                    pass
                                self.log_file = None
                                self.csv_writer = None
                                self.data_queue.put({"log_error": str(log_err)})

                if not skip_sample and sample is not None:
                    self.data_queue.put(sample)

                if reconnecting:
                    for _ in range(int(RECONNECT_INTERVAL / 0.1)):
                        if not self.running or self.paused:
                            break
                        time.sleep(0.1)
                else:
                    time.sleep(0.015 if fast else 0.035)

        except Exception as e:
            if not self.running:
                log.debug("TelemetryWorker stopped during driver call: %s", e)
            else:
                log.exception("TelemetryWorker hardware error")
                self.data_queue.put({"error": f"Σφάλμα hardware: {str(e)}"})
                # A dead worker must release the J2534/Panda handle and the CSV log;
                # otherwise the next Connect opens a second device while this one leaks.
                try:
                    self.stop()
                except Exception:
                    log.exception("TelemetryWorker cleanup after hardware error failed")
        finally:
            if not self.running:
                acquired = self.lock.acquire(timeout=0.5)
                try:
                    if acquired and not self.adapter and self._external_dev_users == 0:
                        self._close_j2534_handles_locked()
                finally:
                    if acquired:
                        self.lock.release()


# ─────────────────────────────────────────────────────────────────────────────
# About Modal Window (Toyota Diagnostic Suite Pro - tsavman)
# ─────────────────────────────────────────────────────────────────────────────
class AboutDialog(tk.Toplevel):
    """Application & credits modal dialog."""

    def __init__(self, parent):
        super().__init__(parent)
        self.title(t("about_title"))
        self.geometry("620x560")
        self.resizable(False, False)
        self.configure(bg="#090d16")
        self.transient(parent)
        self.grab_set()

        try:
            x = parent.winfo_x() + (parent.winfo_width() - 620) // 2
            y = parent.winfo_y() + (parent.winfo_height() - 560) // 2
            self.geometry(f"+{max(10, x)}+{max(10, y)}")
        except Exception:
            pass

        self.build_ui()

    def build_ui(self):
        # 1. Header Banner
        hdr = tk.Frame(self, bg="#0d1527", padx=20, pady=16, highlightbackground="#1e293b", highlightthickness=1)
        hdr.pack(fill=tk.X)

        top_row = tk.Frame(hdr, bg="#0d1527")
        top_row.pack(fill=tk.X)

        tk.Label(top_row, text=" TOYOTA ", font=("Segoe UI", 12, "bold"), fg="#ffffff", bg="#e11d48", padx=8, pady=2).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(top_row, text="DIAGNOSTIC SUITE", font=("Segoe UI", 13, "bold"), fg="#38bdf8", bg="#0d1527").pack(side=tk.LEFT)
        tk.Label(top_row, text=" PRO ", font=("Segoe UI", 9, "bold"), fg="#ffffff", bg="#2563eb", padx=6, pady=2).pack(side=tk.LEFT, padx=(8, 0))
        tk.Label(top_row, text=f"v{APP_VERSION} Pro", font=("Segoe UI", 9, "bold"), fg="#10b981", bg="#064e3b", padx=8, pady=2).pack(side=tk.RIGHT)

        tk.Label(hdr, text="Advanced J2534 PassThru & OBD-II Automotive Telemetry & Diagnostics",
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#0d1527").pack(anchor="w", pady=(8, 0))

        # 2. Main Body
        body = tk.Frame(self, bg="#090d16", padx=20, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        # Highlight credit card
        credit_box = tk.Frame(body, bg="#131e32", padx=16, pady=12, highlightbackground="#f43f5e", highlightthickness=1)
        credit_box.pack(fill=tk.X, pady=(0, 10))

        tk.Label(credit_box, text="made with ❤️ by tsavman", font=("Segoe UI", 13, "bold"), fg="#f43f5e", bg="#131e32").pack(anchor="center")
        tk.Label(credit_box, text=t("about_sub"),
                 font=("Segoe UI", 9), fg="#cbd5e1", bg="#131e32").pack(anchor="center", pady=(4, 0))
        tk.Label(credit_box, text="catalog.sqlite database credit: @kaikozlov (github.com/kaikozlov/toyota-diagnostics)",
                 font=("Segoe UI", 8), fg="#94a3b8", bg="#131e32").pack(anchor="center", pady=(3, 0))

        # Features Card
        feat_box = tk.Frame(body, bg="#131e32", padx=16, pady=10, highlightbackground="#223554", highlightthickness=1)
        feat_box.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        tk.Label(feat_box, text=t("about_subsys"), font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#131e32").pack(anchor="w", pady=(0, 6))

        features = [
            ("📊", t("about_f1")),
            ("🔍", t("about_f2")),
            ("⚡", t("about_f3")),
            ("⚙️", t("about_f4")),
            ("📈", t("about_f5")),
            ("🚗", t("about_f6")),
        ]
        for icon, txt in features:
            r = tk.Frame(feat_box, bg="#131e32")
            r.pack(fill=tk.X, pady=2)
            tk.Label(r, text=icon, font=("Segoe UI", 9), bg="#131e32", width=3).pack(side=tk.LEFT)
            tk.Label(r, text=txt, font=("Segoe UI", 8), fg="#cbd5e1", bg="#131e32", justify=tk.LEFT).pack(side=tk.LEFT)

        # Hardware badges
        hw_box = tk.Frame(body, bg="#090d16")
        hw_box.pack(fill=tk.X, pady=(0, 8))

        hw_items = [("OBD", "#0284c7"), ("OBD/CAN", "#059669"), ("J2534 PassThru", "#7c3aed"), ("Teltonika FMB920", "#d97706")]
        for name, col in hw_items:
            tk.Label(hw_box, text=f"• {name}", font=("Segoe UI", 8, "bold"), fg="#ffffff", bg=col, padx=8, pady=2).pack(side=tk.LEFT, padx=3)

        # Footer Buttons
        ab_foot = tk.Frame(self, bg="#090d16")
        ab_foot.pack(pady=(0, 14))
        btn_upd = tk.Button(ab_foot, text=t("upd_btn"), font=("Segoe UI", 9, "bold"), bg="#0284c7", fg="#ffffff",
                            activebackground="#0ea5e9", activeforeground="#ffffff", relief="flat", cursor="hand2",
                            padx=14, pady=5, command=self._open_updates)
        btn_upd.pack(side=tk.LEFT, padx=(0, 10))

        btn_close = tk.Button(ab_foot, text=t("about_close"), font=("Segoe UI", 9, "bold"), bg="#1e293b", fg="#f8fafc",
                              activebackground="#334155", activeforeground="#ffffff", relief="flat", cursor="hand2",
                              padx=24, pady=5, command=self.destroy)
        btn_close.pack(side=tk.LEFT)
        btn_close.bind("<Enter>", lambda e: btn_close.configure(bg="#334155"))
        btn_close.bind("<Leave>", lambda e: btn_close.configure(bg="#1e293b"))

    def _open_updates(self):
        parent_app = self.master
        self.destroy()
        if hasattr(parent_app, "on_check_updates"):
            parent_app.on_check_updates()


# ─────────────────────────────────────────────────────────────────────────────
# Main Application Window: Toyota Diagnostic Suite
# ─────────────────────────────────────────────────────────────────────────────
class ToyotaStudioApp(tk.Tk):
    def __init__(self):
        super().__init__()
        setup_app_logging(get_data_subdir("logs"))
        self._gui_log_handler = None
        self.title("Toyota Diagnostic Suite Pro")
        self.geometry("1220x860")
        self.minsize(1050, 720)
        self.configure(bg="#090d16")

        # Set Window Icons
        self.set_app_icons()

        self.data_queue = queue.Queue()
        self.worker = None
        self.connection_state = "DISCONNECTED" # DISCONNECTED, CONNECTING, CONNECTED
        self._diag_busy = False

        # Statistics & telemetry history
        self.v_min = 99.0
        self.v_max = 0.0
        self.rpm_max = 0
        self.maf_max = 0.0
        self.adv_min = 99.0
        self.adv_max = -99.0
        self.last_adv = None
        self.sample_count = 0
        self.last_known_ltft = 0.0
        self.active_log_name = ""

        # Oscilloscope points history
        self.history_volt = []
        self.history_rpm = []
        self.history_trim = []
        self.max_history = 130

        # UI Cross-thread safe queue
        self.ui_queue = queue.Queue()
        self.after(30, self.poll_ui_queue)

        # Internationalization registry: list of (widget, key, fmt_fn_or_None)
        self._i18n_bindings = []
        self._tree_heading_bindings = []
        self.lang = get_language()

        # Multi-Vehicle Registry & Hardware Selection
        self.vehicle_registry = get_vehicle_registry()
        self.active_vehicle = self.vehicle_registry.get_active()
        self.selected_adapter_type = self.active_vehicle.get("adapter_preference", ADAPTER_XHORSE)

        # Style & UI Setup
        self.setup_styles()
        self.build_header()
        self.build_notebook()
        self.build_statusbar()

        # Window close must stop the worker/device/log before Tcl destroys the window.
        self.protocol("WM_DELETE_WINDOW", self.on_close_app)

        # Telemetry loop timer
        self.after(50, self.poll_telemetry)

        # Check Catalog & Vehicle Setup on startup
        self.after(450, self.check_startup_wizards)

    def report_callback_exception(self, exc, val, tb):
        log.error("Tkinter callback exception", exc_info=(exc, val, tb))
        super().report_callback_exception(exc, val, tb)

    def destroy(self):
        handler = getattr(self, "_gui_log_handler", None)
        if handler is not None:
            try:
                logging.getLogger(LOG_NAME).removeHandler(handler)
            except Exception:
                pass
            self._gui_log_handler = None
        super().destroy()

    def bind_i18n(self, widget, key: str, fmt_fn=None):
        """Register a widget's text property for live language updates."""
        self._i18n_bindings.append((widget, key, fmt_fn))
        return widget

    def bind_tree_heading(self, tree, col: str, key: str):
        """Register a Treeview column heading for live language updates."""
        self._tree_heading_bindings.append((tree, col, key))

    def on_language_changed(self, event=None):
        """Handle selection change in Settings language dropdown."""
        if not hasattr(self, "cmb_language"):
            return
        sel = self.cmb_language.get()
        new_lang = "el" if "Ελληνικά" in sel or "(EL)" in sel else "en"
        if new_lang == self.lang:
            return
        self.lang = set_language(new_lang)
        self.apply_language()
        self.lbl_status_msg.configure(text=t("lang_switched_status"))

    def apply_language(self):
        """Apply active language immediately across all tabs, widgets, and headings."""
        self.lang = get_language()
        self.title(t("app_title"))

        # Update Notebook tab labels
        if hasattr(self, "notebook"):
            self.notebook.tab(self.tab_telemetry, text=t("tab_telemetry"))
            self.notebook.tab(self.tab_dtc, text=t("tab_dtc"))
            self.notebook.tab(self.tab_active, text=t("tab_active"))
            self.notebook.tab(self.tab_customize, text=t("tab_customize"))
            self.notebook.tab(self.tab_analyzer, text=t("tab_analyzer"))
            self.notebook.tab(self.tab_setup, text=t("tab_setup"))

        # Update bound widgets
        for widget, key, fmt_fn in self._i18n_bindings:
            try:
                if widget.winfo_exists():
                    kw = fmt_fn() if fmt_fn else {}
                    widget.configure(text=t(key, **kw))
            except Exception:
                pass

        # Update Treeview column headings
        for tree, col, key in self._tree_heading_bindings:
            try:
                if tree.winfo_exists():
                    tree.heading(col, text=t(key))
            except Exception:
                pass

        # Update dynamic states
        if self.worker and self.worker.is_logging:
            if hasattr(self, "btn_log") and self.btn_log.winfo_exists():
                self.btn_log.configure(text=t("btn_log_stop"), bg="#b91c1c")
            if hasattr(self, "lbl_log_state") and self.lbl_log_state.winfo_exists():
                self.lbl_log_state.configure(
                    text=t("log_active", name=os.path.basename(self.active_log_name)),
                    fg="#34d399"
                )
        self.update_connection_ui(self.connection_state)
        if hasattr(self, "tab_customize"):
            self.tab_customize.apply_language()
        if hasattr(self, "_e12_ef_badges"):
            self._update_e12_ef_badges(getattr(self, "_last_e12_ef_raw", None))
        if hasattr(self, "cmb_active_vehicle") and not self.vehicle_registry.has_configured_vehicle():
            disp = self._active_vehicle_display_name()
            self.cmb_active_vehicle.set(disp)
            if hasattr(self, "lbl_active_veh_card") and self.lbl_active_veh_card.winfo_exists():
                self.lbl_active_veh_card.configure(
                    text=t("fleet_active", name=disp, proto=self.active_vehicle.get('protocol', 'AUTO'), vin=self.active_vehicle.get('vin') or t("fleet_no_vin"))
                )
        self.refresh_driver_status()
        if hasattr(self, "f_cable_info"):
            self.render_cable_info()
        if hasattr(self, "cmb_language"):
            self.cmb_language.set("English (EN)" if self.lang == "en" else "Ελληνικά (EL)")

    def poll_ui_queue(self):
        while not self.ui_queue.empty():
            try:
                item = self.ui_queue.get_nowait()
                if callable(item):
                    item()
                elif isinstance(item, tuple) and len(item) == 3:
                    fn, args, kwargs = item
                    fn(*args, **kwargs)
            except Exception:
                log.exception("UI queue callback failed")
        self.after(30, self.poll_ui_queue)

    def call_in_main(self, fn, *args, **kwargs):
        if not args and not kwargs and callable(fn):
            self.ui_queue.put(fn)
        else:
            self.ui_queue.put((fn, args, kwargs))

    def apply_hover(self, widget, normal_bg, hover_bg, normal_fg=None, hover_fg=None):
        """Προσθήκη μοντέρνου διαδραστικού hover εφέ σε κουμπιά και διαδραστικά στοιχεία."""
        def on_enter(e):
            try:
                if str(widget.cget("state")) != str(tk.DISABLED):
                    bg = hover_bg() if callable(hover_bg) else hover_bg
                    widget.configure(bg=bg)
                    if hover_fg:
                        fg = hover_fg() if callable(hover_fg) else hover_fg
                        widget.configure(fg=fg)
            except Exception:
                pass
        def on_leave(e):
            try:
                if str(widget.cget("state")) != str(tk.DISABLED):
                    bg = normal_bg() if callable(normal_bg) else normal_bg
                    widget.configure(bg=bg)
                    if normal_fg:
                        fg = normal_fg() if callable(normal_fg) else normal_fg
                        widget.configure(fg=fg)
            except Exception:
                pass
        widget.bind("<Enter>", on_enter)
        widget.bind("<Leave>", on_leave)
        return widget

    def show_about_dialog(self):
        """Εμφάνιση παραθύρου πληροφοριών εφαρμογής και δημιουργού (tsavman)."""
        AboutDialog(self)

    def on_check_updates(self):
        UpdateDialog(self, current_version=APP_VERSION, on_close_app_cb=self.on_closing_for_update)

    def on_close_app(self):
        """Close the window without freezing Tk while the cable is released.

        ``worker.stop()`` can block for seconds on a wedged J2534/Panda handle, so it
        runs on a daemon thread. ``stop()`` closes the CSV first, then releases the
        device; the window is destroyed shortly after so the UI never hangs.
        """
        if getattr(self, "_closing", False):
            return
        self._closing = True
        try:
            self._e12_stop_requested = True
            self._release_diag_busy()
        except Exception:
            pass

        worker = self.worker
        self.worker = None
        if worker is not None:
            threading.Thread(target=self._stop_worker_quietly, args=(worker,), daemon=True).start()
            try:
                # Let the daemon thread flush/close the CSV before Tk goes away.
                self.after(60, self.destroy)
            except tk.TclError:
                self.destroy()
        else:
            self.destroy()

    @staticmethod
    def _stop_worker_quietly(worker):
        try:
            worker.stop()
            worker.join(timeout=2.0)
        except Exception:
            log.exception("Error while stopping telemetry worker during shutdown")

    def on_closing_for_update(self):
        self.on_close_app()

    def set_app_icons(self):
        # 1. Windows Window icon (.ico)
        ico_candidates = [
            os.path.join(get_bundle_dir(), "toyota_logo.ico"),
            os.path.join(get_repo_root(), "desktop", "assets", "toyota_logo.ico"),
            os.path.join(get_base_dir(), "toyota_logo.ico"),
            r"C:\OBD\toyota_logo.ico",
        ]
        for ico in ico_candidates:
            if ico and os.path.exists(ico):
                try:
                    self.iconbitmap(ico)
                    break
                except Exception:
                    pass

        # 2. Tkinter photo image icon (.png)
        png_candidates = [
            os.path.join(get_bundle_dir(), "toyota_logo.png"),
            os.path.join(get_repo_root(), "desktop", "assets", "toyota_logo.png"),
            os.path.join(get_base_dir(), "toyota_logo.png"),
            r"C:\OBD\toyota_logo.png",
        ]
        for png in png_candidates:
            if png and os.path.exists(png):
                try:
                    self._app_icon_img = tk.PhotoImage(file=png)
                    self.iconphoto(True, self._app_icon_img)
                    break
                except Exception:
                    pass

    # ─────────────────────────────────────────────────────────────────────────
    # VEHICLE PROFILE & CATALOG HELPERS
    # ─────────────────────────────────────────────────────────────────────────
    def check_startup_wizards(self):
        """On first boot: ensure catalog if missing, then ask user for vehicle model / VIN if none configured."""
        if not toyota_catalog.is_catalog_available():
            dlg_cat = CatalogDownloadDialog(self, on_complete_callback=self.on_catalog_downloaded)
            self.wait_window(dlg_cat)
            if not self.winfo_exists():
                return
        if not self.vehicle_registry.has_configured_vehicle():
            dlg_veh = VehicleSetupDialog(
                self,
                on_vehicle_saved=self.on_vehicle_switched,
                read_vin_cb=self.read_live_vin
            )
            self.wait_window(dlg_veh)

    def check_catalog_first_boot(self):
        """Ελέγχει αν ο επίσημος κατάλογος λείπει και προτείνει αυτόματη λήψη."""
        if not toyota_catalog.is_catalog_available():
            CatalogDownloadDialog(self, on_complete_callback=self.on_catalog_downloaded)

    def read_live_vin(self):
        """Attempt to read 17-char VIN from the connected vehicle over CAN."""
        try:
            with self.open_can_session(self.selected_adapter_type) as (client, err):
                if client is None:
                    return None, err
                vin = client.read_vin(timeout_ms=600)
                if vin:
                    return vin, None
                return None, "No VIN response received from ECU." if get_language() == "en" else "Δεν ελήφθη VIN από τον εγκέφαλο."
        except Exception as e:
            return None, str(e)

    def on_open_vin_decoder(self):
        VehicleSetupDialog(
            self,
            on_vehicle_saved=self.on_vehicle_switched,
            read_vin_cb=self.read_live_vin,
            initial_vin=self.active_vehicle.get("vin", "")
        )

    def _verify_catalog_async(self, path: str, callback):
        """Verify a catalog SHA-256 off the Tk thread, then run `callback(ok)` on the UI thread."""
        def worker():
            ok = toyota_catalog.verify_catalog_sha256(path)
            self.call_in_main(lambda: callback(ok))

        threading.Thread(target=worker, daemon=True).start()

    def _on_catalog_checked(self, cat_file: str, sz_mb: float, ok: bool):
        if ok:
            self.on_catalog_downloaded()
            messagebox.showinfo(t("cat_already_t"), t("cat_already_m", path=cat_file, mb=sz_mb))
        else:
            messagebox.showinfo(t("cat_already_t"), t("cat_invalid_m", path=cat_file, mb=sz_mb))

    def _on_catalog_checked_for_download(self, cat_file: str, sz_mb: float, ok: bool):
        if ok:
            messagebox.showinfo(t("cat_already_t"), t("cat_already_m", path=cat_file, mb=sz_mb))
            self.on_catalog_downloaded()
            return
        if messagebox.askyesno(t("cat_already_t"), t("cat_recheck_m", path=cat_file, mb=sz_mb)):
            CatalogDownloadDialog(self, on_complete_callback=self.on_catalog_downloaded)

    def on_check_catalog_locally(self):
        """Check the installation directory for an existing catalog.sqlite file."""
        cat_file = toyota_catalog.find_catalog_db()
        if cat_file:
            sz_mb = os.path.getsize(cat_file) / (1024 * 1024)
            if hasattr(self, "lbl_status_msg"):
                self.lbl_status_msg.configure(text=t("cat_verifying"))
            self._verify_catalog_async(
                cat_file, lambda ok: self._on_catalog_checked(cat_file, sz_mb, ok)
            )
            return

        self.refresh_driver_status()
        base_dir = toyota_catalog.get_base_dir()
        checked = "\n".join(f"• {p}" for p in (
            os.path.join(base_dir, "catalog", "catalog.sqlite"),
            os.path.join(base_dir, "catalog.sqlite"),
        ))
        messagebox.showinfo(t("cat_already_t"), t("cat_local_missing_m", dirs=checked))

    def on_download_catalog(self):
        """Check if catalog.sqlite is already installed before opening the downloader."""
        cat_file = toyota_catalog.find_catalog_db()
        if cat_file:
            sz_mb = os.path.getsize(cat_file) / (1024 * 1024)
            if hasattr(self, "lbl_status_msg"):
                self.lbl_status_msg.configure(text=t("cat_verifying"))
            self._verify_catalog_async(
                cat_file, lambda ok: self._on_catalog_checked_for_download(cat_file, sz_mb, ok)
            )
            return
        CatalogDownloadDialog(self, on_complete_callback=self.on_catalog_downloaded)

    def on_catalog_downloaded(self):
        toyota_catalog.get_catalog().reload()
        if hasattr(self, "tab_customize"):
            self.tab_customize.reload_items()
        self.refresh_driver_status()
        self.lbl_status_msg.configure(text=t("status_catalog_loaded"))

    def _adapter_badge_text(self) -> str:
        """Return the short header badge label ('🔌 OBD' or '🔌 OBD/CAN')."""
        return f"🔌 {ADAPTER_LABELS.get(self.selected_adapter_type, 'OBD')}"

    def on_show_adapter_info(self):
        """Show which physical cable each adapter label ('OBD' vs 'OBD/CAN') refers to."""
        messagebox.showinfo(t("adap_info_title"), t("adap_info_body"))

    def on_show_scanner_info(self):
        """Explain Mode 01, Mode 21, Mode 22 (UDS), and Mode 30 PID/DID scans."""
        messagebox.showinfo(t("scan_info_title"), t("scan_info_body"))

    def on_header_vehicle_changed(self, event=None):
        sel_name = self.cmb_active_vehicle.get()
        for v in self.vehicle_registry.get_all():
            if v["name"] == sel_name:
                self.vehicle_registry.set_active(v["id"])
                self.on_vehicle_switched(v)
                break

    def on_open_vehicle_manager(self):
        VehicleManagerDialog(self, on_vehicle_changed=self.on_vehicle_switched, read_vin_cb=self.read_live_vin)

    def _active_vehicle_display_name(self) -> str:
        if self.vehicle_registry.has_configured_vehicle() and self.active_vehicle.get("name"):
            return self.active_vehicle.get("name")
        return "-- Select Model --" if get_language() == "en" else "-- Επιλογή Μοντέλου --"

    def on_vehicle_switched(self, vehicle: dict):
        self.active_vehicle = vehicle
        self.selected_adapter_type = vehicle.get("adapter_preference", ADAPTER_XHORSE)

        # Update header combobox
        veh_names = [v["name"] for v in self.vehicle_registry.get_all()]
        self.cmb_active_vehicle.configure(values=veh_names)
        disp_name = self._active_vehicle_display_name()
        self.cmb_active_vehicle.set(disp_name)

        # Update protocol & adapter badges
        proto_txt = vehicle.get("protocol", "AUTO")
        self.lbl_proto_badge.configure(text=f"[{proto_txt}]")

        self.btn_adapter_badge.configure(text=self._adapter_badge_text())

        if hasattr(self, "lbl_active_veh_card") and self.lbl_active_veh_card.winfo_exists():
            self.lbl_active_veh_card.configure(
                text=t("fleet_active", name=disp_name, proto=proto_txt, vin=vehicle.get('vin') or t("fleet_no_vin"))
            )

        # Reload customizations for new vehicle
        if hasattr(self, "tab_customize"):
            self.tab_customize.reload_items()
        self._reset_e12_active_tests_ui()

        self.lbl_status_msg.configure(text=t("status_active_vehicle", name=disp_name))

    def on_toggle_adapter_type(self):
        """Εναλλαγή μεταξύ Xhorse Mini VCI και Comma Panda."""
        if self.selected_adapter_type == ADAPTER_XHORSE:
            self.selected_adapter_type = ADAPTER_PANDA
        else:
            self.selected_adapter_type = ADAPTER_XHORSE

        if self.vehicle_registry.has_configured_vehicle():
            act = self.vehicle_registry.get_active()
            act["adapter_preference"] = self.selected_adapter_type
            self.active_vehicle = act
            self.vehicle_registry.save()

        self.btn_adapter_badge.configure(text=self._adapter_badge_text())
        lbl = ADAPTER_LABELS.get(self.selected_adapter_type, "OBD")
        messagebox.showinfo(t("adap_toggle_title"), t("adap_toggle_msg", label=lbl))

    def load_vehicle_profile(self):
        return self.vehicle_registry.get_active()

    def save_vehicle_profile(self, name=None, engine=None, gearbox=None):
        act = self.vehicle_registry.get_active()
        if name:
            act["name"] = name.strip()
        if engine:
            act["engine"] = engine.strip()
        self.vehicle_registry.save()

    def get_vehicle_name(self):
        if hasattr(self, "active_vehicle") and self.active_vehicle.get("name"):
            return self.active_vehicle.get("name")
        return "Toyota"

    def get_vehicle_slug(self):
        name = self.get_vehicle_name()
        slug = re.sub(r'[^a-zA-Z0-9_-]', '_', name).strip('_').lower()
        return slug or "toyota"

    def setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")

        # Configure modern dark notebook
        style.configure("TNotebook", background="#090d16", borderwidth=0)
        style.configure("TNotebook.Tab", background="#111c2e", foreground="#94a3b8",
                        padding=[18, 9], font=("Segoe UI", 10, "bold"), borderwidth=0)
        style.map("TNotebook.Tab",
                  background=[("selected", "#0284c7"), ("active", "#1e2d48")],
                  foreground=[("selected", "#ffffff"), ("active", "#f8fafc")])

        # Configure dark Treeview for DTCs
        style.configure("Treeview", background="#111b2b", foreground="#f8fafc",
                        fieldbackground="#111b2b", font=("Segoe UI", 9), rowheight=28)
        style.configure("Treeview.Heading", background="#0d1527", foreground="#38bdf8",
                        font=("Segoe UI", 9, "bold"), relief="flat")
        style.map("Treeview", background=[("selected", "#0369a1")])

        # Progressbar & Combobox styles
        style.configure("TProgressbar", thickness=6, troughcolor="#0d1527", background="#38bdf8", borderwidth=0)

        # Dark, clearly visible vertical scrollbar
        style.configure("Vertical.TScrollbar", background="#334155", troughcolor="#0d1527",
                        bordercolor="#0d1527", arrowcolor="#94a3b8", width=12)
        style.map("Vertical.TScrollbar",
                  background=[("active", "#475569"), ("pressed", "#475569")])

    def build_header(self):
        hdr = tk.Frame(self, bg="#0d1527", padx=12, pady=6, highlightbackground="#1e293b", highlightthickness=1)
        hdr.pack(fill=tk.X, side=tk.TOP)

        # Row 1: App Brand on left + Connection Status & Actions on right (never clips on non-fullscreen)
        top_row = tk.Frame(hdr, bg="#0d1527")
        top_row.pack(fill=tk.X, side=tk.TOP)

        title_box = tk.Frame(top_row, bg="#0d1527")
        title_box.pack(side=tk.LEFT)

        lbl_brand_badge = tk.Label(title_box, text=" TOYOTA ", font=("Segoe UI", 10, "bold"), fg="#ffffff", bg="#e11d48", padx=6, pady=2)
        lbl_brand_badge.pack(side=tk.LEFT, padx=(0, 6))

        lbl_title = tk.Label(title_box, text="DIAGNOSTIC SUITE", font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#0d1527")
        lbl_title.pack(side=tk.LEFT)

        lbl_pro = tk.Label(title_box, text="PRO", font=("Segoe UI", 8, "bold"), fg="#ffffff", bg="#2563eb", padx=5, pady=1)
        lbl_pro.pack(side=tk.LEFT, padx=(5, 0))

        ctrl_box = tk.Frame(top_row, bg="#0d1527")
        ctrl_box.pack(side=tk.RIGHT)

        self.lbl_status_pill = tk.Label(ctrl_box, text=t("status_disconnected"), font=("Segoe UI", 9, "bold"),
                                        fg="#f87171", bg="#331010", padx=9, pady=3, relief="flat")
        self.lbl_status_pill.pack(side=tk.LEFT, padx=4)

        self.btn_connect = self.bind_i18n(tk.Button(ctrl_box, text=t("btn_connect"), font=("Segoe UI", 9, "bold"),
                                     bg="#065f46", fg="#ecfdf5", activebackground="#047857", activeforeground="#ffffff",
                                     padx=9, pady=2, relief="flat", cursor="hand2", command=self.on_connect_j2534), "btn_connect")
        self.btn_connect.pack(side=tk.LEFT, padx=2)
        self.apply_hover(self.btn_connect, "#065f46", "#059669")

        self.btn_disconnect = self.bind_i18n(tk.Button(ctrl_box, text=t("btn_disconnect"), font=("Segoe UI", 9, "bold"),
                                        bg="#334155", fg="#cbd5e1", activebackground="#475569", activeforeground="#ffffff",
                                        padx=9, pady=2, relief="flat", state=tk.DISABLED, cursor="hand2", command=self.on_disconnect), "btn_disconnect")
        self.btn_disconnect.pack(side=tk.LEFT, padx=2)
        self.apply_hover(self.btn_disconnect, "#334155", "#475569")

        self.btn_about = self.bind_i18n(tk.Button(ctrl_box, text=t("btn_about"), font=("Segoe UI", 9, "bold"),
                                   bg="#1e293b", fg="#94a3b8", activebackground="#334155", activeforeground="#ffffff",
                                   padx=8, pady=2, relief="flat", cursor="hand2", command=self.show_about_dialog), "btn_about")
        self.btn_about.pack(side=tk.LEFT, padx=(4, 0))
        self.apply_hover(self.btn_about, "#1e293b", "#334155", "#94a3b8", "#ffffff")

        # Row 2: Active Vehicle selector, VIN decoder, Protocol & Hardware adapter badges
        v_box = tk.Frame(hdr, bg="#131e32", padx=8, pady=3, highlightbackground="#223554", highlightthickness=1)
        v_box.pack(fill=tk.X, side=tk.TOP, pady=(5, 0))

        lbl_veh = self.bind_i18n(tk.Label(v_box, text=t("hdr_vehicle"), font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#131e32"), "hdr_vehicle")
        lbl_veh.pack(side=tk.LEFT, padx=(0, 4))

        veh_names = [v["name"] for v in self.vehicle_registry.get_all()]
        self.cmb_active_vehicle = ttk.Combobox(v_box, values=veh_names, font=("Segoe UI", 9, "bold"),
                                               state="readonly", width=28)
        self.cmb_active_vehicle.pack(side=tk.LEFT, padx=(0, 4))
        self.cmb_active_vehicle.set(self._active_vehicle_display_name())
        self.cmb_active_vehicle.bind("<<ComboboxSelected>>", self.on_header_vehicle_changed)

        btn_veh_mgr = tk.Button(v_box, text="➕", font=("Segoe UI", 8, "bold"), bg="#1e293b", fg="#38bdf8",
                                activebackground="#334155", activeforeground="#ffffff", relief="flat", cursor="hand2",
                                padx=6, pady=1, command=self.on_open_vehicle_manager)
        btn_veh_mgr.pack(side=tk.LEFT, padx=(0, 4))
        self.apply_hover(btn_veh_mgr, "#1e293b", "#334155")

        btn_vin_dec = tk.Button(v_box, text="🔍 VIN", font=("Segoe UI", 8, "bold"), bg="#1e293b", fg="#10b981",
                                activebackground="#334155", activeforeground="#ffffff", relief="flat", cursor="hand2",
                                padx=6, pady=1, command=self.on_open_vin_decoder)
        btn_vin_dec.pack(side=tk.LEFT, padx=(0, 4))
        self.apply_hover(btn_vin_dec, "#1e293b", "#334155")

        # Hardware Adapter & Protocol Badges on right of Row 2
        self.btn_adapter_info = tk.Button(v_box, text="ⓘ", font=("Segoe UI", 9, "bold"),
                                          fg="#38bdf8", bg="#1e293b", activebackground="#334155", activeforeground="#ffffff",
                                          padx=6, pady=1, relief="flat", cursor="hand2", command=self.on_show_adapter_info)
        self.btn_adapter_info.pack(side=tk.RIGHT, padx=(4, 0))
        self.apply_hover(self.btn_adapter_info, "#1e293b", "#334155")

        self.btn_adapter_badge = tk.Button(v_box, text=self._adapter_badge_text(), font=("Segoe UI", 8, "bold"),
                                           fg="#34d399", bg="#064e3b", activebackground="#047857", activeforeground="#ffffff",
                                           padx=8, pady=1, relief="flat", cursor="hand2", command=self.on_toggle_adapter_type)
        self.btn_adapter_badge.pack(side=tk.RIGHT)
        self.apply_hover(self.btn_adapter_badge, "#064e3b", "#047857")

        proto_txt = self.active_vehicle.get("protocol", "AUTO")
        self.lbl_proto_badge = tk.Label(v_box, text=f"[{proto_txt}]", font=("Segoe UI", 8, "bold"),
                                        fg="#c084fc", bg="#1e1b4b", padx=8, pady=1, relief="flat")
        self.lbl_proto_badge.pack(side=tk.RIGHT, padx=(0, 6))

    def build_notebook(self):
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=12, pady=(8, 0))

        # Create the tab containers (Including Tab 6: Customizations)
        self.tab_telemetry = tk.Frame(self.notebook, bg="#090d16")
        self.tab_dtc = tk.Frame(self.notebook, bg="#090d16")
        self.tab_active = tk.Frame(self.notebook, bg="#090d16")
        self.tab_analyzer = tk.Frame(self.notebook, bg="#090d16")
        self.tab_customize = CustomizationsTabFrame(
            self.notebook,
            get_active_vehicle_cb=lambda: self.vehicle_registry.get_active(),
            get_connection_cb=lambda: self.connection_state,
            open_can_session_cb=self.open_can_session,
            on_select_vehicle_cb=self.on_open_vin_decoder
        )
        self.tab_setup = tk.Frame(self.notebook, bg="#090d16")

        self.notebook.add(self.tab_telemetry, text=t("tab_telemetry"))
        self.notebook.add(self.tab_dtc, text=t("tab_dtc"))
        self.notebook.add(self.tab_active, text=t("tab_active"))
        self.notebook.add(self.tab_customize, text=t("tab_customize"))
        self.notebook.add(self.tab_analyzer, text=t("tab_analyzer"))
        self.notebook.add(self.tab_setup, text=t("tab_setup"))

        # Initialize content of each tab
        self.init_tab_telemetry()
        self.init_tab_dtc()
        self.init_tab_active()
        self.init_tab_analyzer()
        self.init_tab_setup()

    def build_statusbar(self):
        self.statusbar = tk.Frame(self, bg="#0d1527", height=30, padx=14, pady=5, highlightbackground="#1e293b", highlightthickness=1)
        self.statusbar.pack(fill=tk.X, side=tk.BOTTOM)

        self.lbl_status_msg = self.bind_i18n(tk.Label(self.statusbar, text=t("status_ready"),
                                       font=("Segoe UI", 9), fg="#94a3b8", bg="#0d1527"), "status_ready")
        self.lbl_status_msg.pack(side=tk.LEFT)

        # Center tsavman signature (Clickable -> Opens About)
        self.lbl_about_credit = tk.Label(
            self.statusbar,
            text="made with <3 by tsavman",
            font=("Segoe UI", 9, "bold"),
            fg="#f43f5e",
            bg="#0d1527",
            cursor="hand2"
        )
        self.lbl_about_credit.pack(side=tk.LEFT, expand=True)
        self.lbl_about_credit.bind("<Button-1>", lambda e: self.show_about_dialog())
        self.lbl_about_credit.bind("<Enter>", lambda e: self.lbl_about_credit.configure(fg="#fb7185", text="made with ❤️ by tsavman"))
        self.lbl_about_credit.bind("<Leave>", lambda e: self.lbl_about_credit.configure(fg="#f43f5e", text="made with <3 by tsavman"))

        self.lbl_samples_stat = tk.Label(self.statusbar, text=t("samples_init"),
                                         font=("Segoe UI", 9), fg="#64748b", bg="#0d1527")
        self.lbl_samples_stat.pack(side=tk.RIGHT)

    # ─────────────────────────────────────────────────────────────────────────
    # TAB 1: LIVE TELEMETRY & GAUGES
    # ─────────────────────────────────────────────────────────────────────────
    def init_tab_telemetry(self):
        # 1. Top Controls Bar (Logging & Fast mode)
        bar = tk.Frame(self.tab_telemetry, bg="#131e32", padx=14, pady=8, highlightbackground="#223554", highlightthickness=1)
        bar.pack(fill=tk.X, padx=8, pady=(8, 4))

        self.fast_var = tk.BooleanVar(value=False)
        chk_fast = self.bind_i18n(tk.Checkbutton(bar, text=t("chk_fast"),
                                  variable=self.fast_var, command=self.toggle_fast_mode,
                                  bg="#131e32", fg="#f8fafc", selectcolor="#0d1527",
                                  activebackground="#131e32", activeforeground="#38bdf8",
                                  font=("Segoe UI", 9, "bold"), takefocus=0), "chk_fast")
        chk_fast.pack(side=tk.LEFT, padx=6)
        # No keyboard focus: a stray Space/Enter must never flip the polling mode
        self.chk_fast = chk_fast

        self.always_log_var = tk.BooleanVar(value=bool(get_app_pref("always_log_when_connected", False)))
        self.chk_always_log = self.bind_i18n(tk.Checkbutton(
            bar, text=t("chk_always_log"), variable=self.always_log_var,
            command=self.on_toggle_always_log,
            bg="#131e32", fg="#cbd5e1", selectcolor="#0d1527",
            activebackground="#131e32", activeforeground="#34d399",
            font=("Segoe UI", 9), takefocus=0
        ), "chk_always_log")
        self.chk_always_log.pack(side=tk.LEFT, padx=(6, 2))

        self.btn_log = self.bind_i18n(tk.Button(bar, text=t("btn_log_start"), font=("Segoe UI", 9, "bold"),
                                 bg="#0284c7", fg="#ffffff", padx=12, pady=4, relief="flat",
                                 cursor="hand2", command=self.toggle_logging), "btn_log_start")
        self.btn_log.pack(side=tk.LEFT, padx=12)
        self.apply_hover(
            self.btn_log,
            lambda: "#b91c1c" if (self.worker and self.worker.is_logging) else "#0284c7",
            lambda: "#dc2626" if (self.worker and self.worker.is_logging) else "#0ea5e9",
        )

        self.lbl_log_state = self.bind_i18n(tk.Label(bar, text=t("log_idle"), font=("Segoe UI", 9),
                                      fg="#94a3b8", bg="#131e32"), "log_idle")
        self.lbl_log_state.pack(side=tk.LEFT)

        btn_reset_stats = self.bind_i18n(tk.Button(bar, text=t("btn_reset_stats"), font=("Segoe UI", 8),
                                    bg="#334155", fg="#cbd5e1", padx=8, pady=3, relief="flat",
                                    cursor="hand2", command=self.reset_stats), "btn_reset_stats")
        btn_reset_stats.pack(side=tk.RIGHT, padx=6)
        self.apply_hover(btn_reset_stats, "#334155", "#475569")

        # Live PID 01 EF outputs (A/C, fuel pump, EVAP VSV); shown once the ECU answers 01 EF
        self._tel_ef_box = tk.Frame(bar, bg="#131e32")
        self._tel_ef_badges = {}
        for k, i18n_k in (("ac_clutch", "act_e12_ef_ac"), ("fuel_pump", "act_e12_ef_fp"), ("evap_vsv", "act_e12_ef_evap")):
            pill = tk.Label(self._tel_ef_box, text=f"{t(i18n_k)}: --", font=("Segoe UI", 8, "bold"),
                            fg="#94a3b8", bg="#1e293b", padx=6, pady=2, relief="flat")
            pill.pack(side=tk.LEFT, padx=2)
            self._tel_ef_badges[k] = (pill, i18n_k)

        # 1b. FAST / FULL mode explainer (always visible, so the user knows what to pick)
        hint_row = tk.Frame(self.tab_telemetry, bg="#0d1527")
        hint_row.pack(fill=tk.X, padx=8, pady=(0, 2))

        self.lbl_mode_hint = self.bind_i18n(tk.Label(hint_row, text=t("mode_info_hint"), font=("Segoe UI", 8),
                                      fg="#94a3b8", bg="#0d1527", anchor="w", justify=tk.LEFT), "mode_info_hint")
        self.lbl_mode_hint.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.btn_mode_info = self.bind_i18n(tk.Button(hint_row, text=t("mode_info_btn"), font=("Segoe UI", 8, "bold"),
                                          bg="#1e293b", fg="#38bdf8", activebackground="#334155", activeforeground="#ffffff",
                                          padx=8, pady=1, relief="flat", cursor="hand2",
                                          command=self.show_mode_info_dialog), "mode_info_btn")
        self.btn_mode_info.pack(side=tk.RIGHT, padx=(8, 0))
        self.apply_hover(self.btn_mode_info, "#1e293b", "#334155")

        # 2. Key Metrics Cards Grid (7 cards including Ignition Advance, uniform width to fit non-fullscreen)
        grid_frame = tk.Frame(self.tab_telemetry, bg="#090d16")
        grid_frame.pack(fill=tk.X, padx=8, pady=4)
        for c in range(7):
            grid_frame.columnconfigure(c, weight=1, uniform="kpi")

        self.card_volt = self.create_metric_card(grid_frame, 0, t("card_volt_t"), "-- V", "Min: -- | Max: --", "#38bdf8", title_key="card_volt_t")
        self.card_rpm = self.create_metric_card(grid_frame, 1, t("card_rpm_t"), "---", "Max: ---", "#34d399", title_key="card_rpm_t")
        self.card_spd = self.create_metric_card(grid_frame, 2, t("card_spd_t"), "---", t("card_spd_s"), "#60a5fa", title_key="card_spd_t", sub_key="card_spd_s")
        self.card_trim = self.create_metric_card(grid_frame, 3, t("card_trim_t"), "--- %", "STFT: -- | LTFT: --", "#fbbf24", title_key="card_trim_t")
        self.card_maf = self.create_metric_card(grid_frame, 4, t("card_maf_t"), "-- g/s", "Max: -- g/s", "#c084fc", title_key="card_maf_t")
        self.card_ect = self.create_metric_card(grid_frame, 5, t("card_ect_t"), "-- °C", t("card_ect_s"), "#f43f5e", title_key="card_ect_t", sub_key="card_ect_s")
        self.card_adv = self.create_metric_card(grid_frame, 6, t("card_adv_t"), "-- °", "Min: -- | Max: --", "#f59e0b", title_key="card_adv_t")

        # Values that are not always available (clone cable without real voltage, speed in FAST
        # mode). Their cards are shown only while the value is actually arriving.
        self._kpi_grid = grid_frame
        self._optional_kpis = {
            "ecu_volt": {"card": self.card_volt, "col": 0, "missing": 0, "visible": True},
            "speed_kmh": {"card": self.card_spd, "col": 2, "missing": 0, "visible": True},
        }

        # 3. Dual Oscilloscope Canvas (grid rows share the remaining height, so both
        #    charts stay visible in non-fullscreen windows instead of clipping)
        charts_frame = tk.Frame(self.tab_telemetry, bg="#090d16")
        charts_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 8))
        charts_frame.rowconfigure(0, weight=1)
        charts_frame.rowconfigure(1, weight=1)
        charts_frame.columnconfigure(0, weight=1)

        # Chart 1: Voltage Waveform with 12V sag threshold
        c1_box = tk.Frame(charts_frame, bg="#131e32", padx=8, pady=8, highlightbackground="#223554", highlightthickness=1)
        c1_box.grid(row=0, column=0, sticky="nsew", pady=(0, 4))
        self._charts_frame = charts_frame
        self._volt_chart_box = c1_box

        lbl_c1 = self.bind_i18n(tk.Label(c1_box, text=t("osc_volt"),
                          font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#131e32"), "osc_volt")
        lbl_c1.pack(anchor="w", padx=4, pady=(0, 4))

        self.cv_volt = tk.Canvas(c1_box, bg="#080d19", height=90, highlightthickness=0)
        self.cv_volt.pack(fill=tk.BOTH, expand=True)

        # Chart 2: RPM vs Total Trim Waveform
        c2_box = tk.Frame(charts_frame, bg="#131e32", padx=8, pady=8, highlightbackground="#223554", highlightthickness=1)
        c2_box.grid(row=1, column=0, sticky="nsew", pady=(4, 0))

        lbl_c2 = self.bind_i18n(tk.Label(c2_box, text=t("osc_dyn"),
                          font=("Segoe UI", 9, "bold"), fg="#34d399", bg="#131e32"), "osc_dyn")
        lbl_c2.pack(anchor="w", padx=4, pady=(0, 4))

        self.cv_dyn = tk.Canvas(c2_box, bg="#080d19", height=90, highlightthickness=0)
        self.cv_dyn.pack(fill=tk.BOTH, expand=True)

    KPI_HIDE_AFTER_MISSING = 3   # consecutive samples without a value before its card is hidden

    def _set_optional_kpi_visible(self, key, visible):
        info = self._optional_kpis.get(key)
        if not info or info["visible"] == visible:
            return
        info["visible"] = visible
        frame, col = info["card"]["frame"], info["col"]
        if visible:
            frame.grid()
            self._kpi_grid.columnconfigure(col, weight=1, uniform="kpi")
        else:
            frame.grid_remove()
            self._kpi_grid.columnconfigure(col, weight=0, uniform="")
        if key == "ecu_volt":
            # The voltage strip chart follows its card
            if visible:
                self._volt_chart_box.grid()
                self._charts_frame.rowconfigure(0, weight=1)
            else:
                self._volt_chart_box.grid_remove()
                self._charts_frame.rowconfigure(0, weight=0)

    def _track_optional_kpis(self, sample):
        for key, info in self._optional_kpis.items():
            if isinstance(sample.get(key), (int, float)):
                info["missing"] = 0
                self._set_optional_kpi_visible(key, True)
            else:
                info["missing"] += 1
                if info["missing"] >= self.KPI_HIDE_AFTER_MISSING:
                    self._set_optional_kpi_visible(key, False)

    def _reset_optional_kpis(self):
        for key, info in self._optional_kpis.items():
            info["missing"] = 0
            self._set_optional_kpi_visible(key, True)

    def create_metric_card(self, parent, col, title, val, sub, color, title_key=None, sub_key=None):
        f = tk.Frame(parent, bg="#131e32", padx=7, pady=6, highlightbackground="#223554", highlightthickness=1)
        f.grid(row=0, column=col, sticky="nsew", padx=2, pady=2)

        # Sleek top colored accent stripe
        accent = tk.Frame(f, bg=color, height=3)
        accent.pack(fill=tk.X, side=tk.TOP, pady=(0, 5))

        lbl_t = tk.Label(f, text=title, font=("Segoe UI", 8, "bold"), fg="#94a3b8", bg="#131e32")
        lbl_t.pack(anchor="w")
        if title_key:
            self.bind_i18n(lbl_t, title_key)

        lbl_v = tk.Label(f, text=val, font=("Consolas", 15, "bold"), fg=color, bg="#131e32")
        lbl_v.pack(anchor="center", pady=2)

        lbl_s = tk.Label(f, text=sub, font=("Segoe UI", 8), fg="#64748b", bg="#131e32")
        lbl_s.pack(anchor="w")
        if sub_key:
            self.bind_i18n(lbl_s, sub_key)

        return {"frame": f, "accent": accent, "val": lbl_v, "sub": lbl_s, "color": color, "title": lbl_t}

    # ─────────────────────────────────────────────────────────────────────────
    # TAB 2: 5-ECU HEALTH CHECK & DTCS
    # ─────────────────────────────────────────────────────────────────────────
    def init_tab_dtc(self):
        # Action Toolbar
        tb = tk.Frame(self.tab_dtc, bg="#131e32", padx=14, pady=10, highlightbackground="#223554", highlightthickness=1)
        tb.pack(fill=tk.X, padx=8, pady=(8, 4))

        self.btn_scan_dtc = self.bind_i18n(tk.Button(tb, text=t("btn_scan_dtc"),
                                      font=("Segoe UI", 10, "bold"), bg="#0284c7", fg="#ffffff",
                                      padx=14, pady=5, relief="flat", cursor="hand2", command=self.on_run_dtc_scan), "btn_scan_dtc")
        self.btn_scan_dtc.pack(side=tk.LEFT, padx=4)
        self.apply_hover(self.btn_scan_dtc, "#0284c7", "#0ea5e9")

        self.btn_clear_dtc = self.bind_i18n(tk.Button(tb, text=t("btn_clear_dtc"),
                                       font=("Segoe UI", 10, "bold"), bg="#b91c1c", fg="#fee2e2",
                                       padx=14, pady=5, relief="flat", cursor="hand2", command=self.on_run_dtc_clear), "btn_clear_dtc")
        self.btn_clear_dtc.pack(side=tk.LEFT, padx=12)
        self.apply_hover(self.btn_clear_dtc, "#b91c1c", "#dc2626")

        self.btn_export_dtc = self.bind_i18n(tk.Button(tb, text=t("btn_export_dtc"), font=("Segoe UI", 9),
                                        bg="#334155", fg="#cbd5e1", padx=10, pady=4, relief="flat",
                                        cursor="hand2", command=self.on_export_dtc_report), "btn_export_dtc")
        self.btn_export_dtc.pack(side=tk.RIGHT, padx=4)
        self.apply_hover(self.btn_export_dtc, "#334155", "#475569")

        # ECU Status Cards Overview (Horizontal 5-cards layout)
        cards_box = tk.Frame(self.tab_dtc, bg="#090d16")
        cards_box.pack(fill=tk.X, padx=8, pady=4)
        for i in range(5):
            cards_box.columnconfigure(i, weight=1)

        self.ecu_cards = {}
        ecu_meta = [
            ("EFI", "ecu_efi"),
            ("EMPS", "ecu_emps"),
            ("ABS", "ecu_abs"),
            ("SRS", "ecu_srs"),
            ("IMMO", "ecu_immo"),
        ]
        for col, (k, title_key) in enumerate(ecu_meta):
            f = tk.Frame(cards_box, bg="#131e32", padx=8, pady=8, highlightbackground="#223554", highlightthickness=1)
            f.grid(row=0, column=col, sticky="nsew", padx=3, pady=2)

            accent = tk.Frame(f, bg="#475569", height=3)
            accent.pack(fill=tk.X, side=tk.TOP, pady=(0, 4))

            lbl_t = self.bind_i18n(tk.Label(f, text=t(title_key), font=("Segoe UI", 8, "bold"), fg="#94a3b8", bg="#131e32"), title_key)
            lbl_t.pack(anchor="w")

            lbl_st = self.bind_i18n(tk.Label(f, text=t("ecu_standby"), font=("Segoe UI", 11, "bold"), fg="#94a3b8", bg="#131e32"), "ecu_standby")
            lbl_st.pack(anchor="center", pady=3)

            lbl_cnt = self.bind_i18n(tk.Label(f, text=t("ecu_cnt_zero"), font=("Segoe UI", 8), fg="#64748b", bg="#131e32"), "ecu_cnt_zero")
            lbl_cnt.pack(anchor="w")

            self.ecu_cards[k] = {"frame": f, "accent": accent, "status": lbl_st, "count": lbl_cnt}

        # Split pane: Left = Treeview of detected DTCs, Right = Detailed Toyota Guideline
        split = tk.Frame(self.tab_dtc, bg="#090d16")
        split.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 8))

        # Left: Treeview
        left_f = tk.Frame(split, bg="#131e32", highlightbackground="#223554", highlightthickness=1)
        left_f.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))

        cols = ("ecu", "code", "desc")
        self.tree_dtc = ttk.Treeview(left_f, columns=cols, show="headings", selectmode="browse")
        self.tree_dtc.heading("ecu", text=t("col_ecu"))
        self.tree_dtc.heading("code", text=t("col_code"))
        self.tree_dtc.heading("desc", text=t("col_desc"))
        self.bind_tree_heading(self.tree_dtc, "ecu", "col_ecu")
        self.bind_tree_heading(self.tree_dtc, "code", "col_code")
        self.bind_tree_heading(self.tree_dtc, "desc", "col_desc")
        self.tree_dtc.column("ecu", width=140, anchor="w")
        self.tree_dtc.column("code", width=100, anchor="center")
        self.tree_dtc.column("desc", width=340, anchor="w")

        self.tree_dtc.tag_configure("even", background="#111b2b")
        self.tree_dtc.tag_configure("odd", background="#152238")

        tree_scroll = ttk.Scrollbar(left_f, orient="vertical", command=self.tree_dtc.yview)
        self.tree_dtc.configure(yscrollcommand=tree_scroll.set)
        self.tree_dtc.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree_dtc.bind("<<TreeviewSelect>>", self.on_dtc_selected)

        # Right: Detail & Explanation box
        right_f = tk.Frame(split, bg="#131e32", width=380, padx=12, pady=10, highlightbackground="#223554", highlightthickness=1)
        right_f.pack(side=tk.RIGHT, fill=tk.BOTH, padx=(4, 0))
        right_f.pack_propagate(False)

        lbl_det_title = self.bind_i18n(tk.Label(right_f, text=t("dtc_guide_title"),
                                 font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#131e32"), "dtc_guide_title")
        lbl_det_title.pack(anchor="w", pady=(0, 8))

        self.txt_dtc_details = tk.Text(right_f, bg="#0d1527", fg="#f8fafc", font=("Segoe UI", 9),
                                       wrap=tk.WORD, padx=8, pady=8, relief="flat")
        self.txt_dtc_details.pack(fill=tk.BOTH, expand=True)
        self.txt_dtc_details.insert(tk.END, t("dtc_guide_hint"))
        self.txt_dtc_details.configure(state=tk.DISABLED)

    # ─────────────────────────────────────────────────────────────────────────
    # TAB 3: TECHSTREAM ACTIVE ACTUATOR TESTS
    # ─────────────────────────────────────────────────────────────────────────
    def init_tab_active(self):
        # Safety Info Header
        info_bar = tk.Frame(self.tab_active, bg="#270e14", padx=14, pady=8, highlightbackground="#f43f5e", highlightthickness=1)
        info_bar.pack(fill=tk.X, padx=8, pady=(8, 6))

        self.bind_i18n(tk.Label(info_bar, text=t("act_warn_title"),
                 font=("Segoe UI", 9, "bold"), fg="#f87171", bg="#270e14"), "act_warn_title").pack(side=tk.LEFT, padx=(0, 6))
        self.bind_i18n(tk.Label(info_bar, text=t("act_warn_desc"),
                 font=("Segoe UI", 9), fg="#fecaca", bg="#270e14"), "act_warn_desc").pack(side=tk.LEFT)

        # Main Tests Container
        body = tk.Frame(self.tab_active, bg="#090d16")
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        # Left: tests replayed from the Techstream capture; a button is enabled only when the
        # ECU itself lists the test id in its Mode 0x30 bitmap. The list scrolls, so it fits any window size.
        left_host = tk.Frame(body, bg="#090d16")
        left_host.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))
        left_canvas = tk.Canvas(left_host, bg="#090d16", highlightthickness=0, bd=0, takefocus=0)
        left_bar = ttk.Scrollbar(left_host, orient="vertical", command=left_canvas.yview)
        left_canvas.configure(yscrollcommand=left_bar.set)
        left_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left_bar.pack(side=tk.RIGHT, fill=tk.Y)
        left_body = tk.Frame(left_canvas, bg="#090d16")
        left_win = left_canvas.create_window((0, 0), window=left_body, anchor="nw")
        left_body.bind("<Configure>", lambda _e: left_canvas.configure(scrollregion=left_canvas.bbox("all")))
        left_canvas.bind("<Configure>", lambda e: left_canvas.itemconfigure(left_win, width=e.width))
        self._e12_tests_canvas = left_canvas
        self._e12_test_buttons = {}
        self._e12_supported_ids = None
        self._e12_stop_requested = False

        def _test_card(title_key, desc_key, color, tests, btn_bg, btn_hover, per_row):
            card = tk.Frame(left_body, bg="#131e32", padx=14, pady=10, highlightbackground="#223554", highlightthickness=1)
            card.pack(fill=tk.X, pady=(0, 6))
            tk.Frame(card, bg=color, height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))
            self.bind_i18n(tk.Label(card, text=t(title_key), font=("Segoe UI", 10, "bold"), fg=color, bg="#131e32"), title_key).pack(anchor="w")
            self.bind_i18n(tk.Label(card, text=t(desc_key), font=("Segoe UI", 9), fg="#94a3b8", bg="#131e32",
                                    wraplength=640, justify=tk.LEFT), desc_key).pack(anchor="w", pady=(2, 6))
            # one row per function: its button(s) on the left, engine state and what to expect on the right
            groups = []
            for test in tests:
                if groups and groups[-1][0].get("name_key") == test.get("name_key"):
                    groups[-1].append(test)
                else:
                    groups.append([test])
            for group in groups:
                row = tk.Frame(card, bg="#131e32")
                row.pack(fill=tk.X, pady=(0, 6))
                btns = tk.Frame(row, bg="#131e32")
                btns.pack(side=tk.LEFT, anchor="n")
                for test in group:
                    btn = tk.Button(btns, text=self._e12_button_text(test), font=("Segoe UI", 9, "bold"), bg=btn_bg, fg="#ffffff",
                                    padx=8, pady=3, relief="flat", cursor="hand2", takefocus=0,
                                    width=btn_chars, wraplength=btn_wrap_px,
                                    command=lambda tt=test: self.run_e12_test_action(tt))
                    if test.get("name_key"):
                        self.bind_i18n(btn, "act_e12_btn_named",
                                       lambda tt=test: {"name": t(tt["name_key"]), "code": e12_test_label(tt)})
                    btn.pack(side=tk.LEFT, padx=(0, 6))
                    self.apply_hover(btn, btn_bg, btn_hover)
                    self._e12_test_buttons[test["key"]] = btn
                info = tk.Frame(row, bg="#131e32")
                info.pack(side=tk.LEFT, fill=tk.X, expand=True, anchor="n")
                lead = group[0]
                req_key = E12_ENGINE_REQ_KEYS.get(lead.get("engine"))
                if req_key:
                    color = "#34d399" if lead.get("engine") == "off" else "#fbbf24"
                    self.bind_i18n(tk.Label(info, text=t(req_key), font=("Segoe UI", 9, "bold"), fg=color, bg="#131e32"),
                                   req_key).pack(anchor="w")
                if lead.get("desc_key"):
                    desc = self.bind_i18n(tk.Label(info, text=t(lead["desc_key"]), font=("Segoe UI", 9), fg="#cbd5e1", bg="#131e32",
                                                   wraplength=410, justify=tk.LEFT), lead["desc_key"])
                    desc.pack(anchor="w")
                    # wrap the description to the room left of the buttons, whatever the window width
                    row.bind("<Configure>", lambda e, d=desc, b=btns: d.configure(
                        wraplength=max(160, e.width - b.winfo_width() - 12)), add="+")

        btn_chars, btn_wrap_px = 30, 220
        _test_card("act_e12_bits_title", "act_e12_bits_desc", "#38bdf8",
                   [x for x in E12_ACTIVE_TESTS if x["kind"] == "mask"], "#0284c7", "#0ea5e9", 3)
        btn_chars, btn_wrap_px = 14, 110
        _test_card("act_e12_vals_title", "act_e12_vals_desc", "#fbbf24",
                   [x for x in E12_ACTIVE_TESTS if x["kind"] == "byte"], "#b45309", "#d97706", 4)
        self.bind_wheel_scroll(left_canvas, left_canvas)
        self.bind_wheel_scroll(left_body, left_canvas)

        # Right: ECU test list + Stop (always visible), then the real-time feedback console
        right_body = tk.Frame(body, bg="#131e32", width=360, padx=14, pady=12, highlightbackground="#223554", highlightthickness=1)
        right_body.pack(side=tk.RIGHT, fill=tk.BOTH, padx=(4, 0))
        right_body.pack_propagate(False)

        tk.Frame(right_body, bg="#c084fc", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))
        self.bind_i18n(tk.Label(right_body, text=t("act_e12_tools_title"), font=("Segoe UI", 10, "bold"), fg="#c084fc", bg="#131e32"), "act_e12_tools_title").pack(anchor="w")
        self.lbl_e12_supported = tk.Label(right_body, text=t("act_e12_supported_unknown"), font=("Consolas", 9), fg="#94a3b8", bg="#131e32",
                                          wraplength=320, justify=tk.LEFT)
        self.lbl_e12_supported.pack(anchor="w", pady=(2, 6))
        btn_read = self.bind_i18n(tk.Button(right_body, text=t("act_e12_read_btn"), font=("Segoe UI", 9, "bold"), bg="#1e293b", fg="#f8fafc",
                                            padx=10, pady=4, relief="flat", cursor="hand2", takefocus=0,
                                            command=self.on_e12_read_supported), "act_e12_read_btn")
        btn_read.pack(fill=tk.X, pady=(0, 4))
        self.apply_hover(btn_read, "#1e293b", "#334155")
        btn_stop = self.bind_i18n(tk.Button(right_body, text=t("act_e12_stop_btn"), font=("Segoe UI", 9, "bold"), bg="#b91c1c", fg="#ffffff",
                                            padx=10, pady=4, relief="flat", cursor="hand2", takefocus=0,
                                            command=self.on_e12_stop), "act_e12_stop_btn")
        btn_stop.pack(fill=tk.X, pady=(0, 10))
        self.apply_hover(btn_stop, "#b91c1c", "#dc2626")
        self.btn_e12_stop = btn_stop

        self.bind_i18n(tk.Label(right_body, text=t("act_console_title"), font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#131e32"), "act_console_title").pack(anchor="w")

        self.lbl_active_status = self.bind_i18n(tk.Label(right_body, text=t("act_ready"), font=("Segoe UI", 11, "bold"), fg="#34d399", bg="#131e32"), "act_ready")
        self.lbl_active_status.pack(anchor="w", pady=(6, 4))

        self.prog_active = ttk.Progressbar(right_body, mode="indeterminate", length=200)
        self.prog_active.pack(fill=tk.X, pady=(0, 6))

        # Live PID 01 EF outputs, updated by telemetry and by every test (before / during / after)
        ef_card = tk.Frame(right_body, bg="#090d16", padx=8, pady=6, highlightbackground="#223554", highlightthickness=1)
        ef_card.pack(fill=tk.X, pady=(0, 6))
        ef_hdr = tk.Frame(ef_card, bg="#090d16")
        ef_hdr.pack(fill=tk.X, pady=(0, 4))
        self.bind_i18n(tk.Label(ef_hdr, text=t("act_e12_ef_title"), font=("Segoe UI", 8, "bold"), fg="#94a3b8", bg="#090d16"),
                       "act_e12_ef_title").pack(side=tk.LEFT)
        self.lbl_e12_ef_raw = tk.Label(ef_hdr, text="[-- -- --]", font=("Consolas", 8, "bold"), fg="#64748b", bg="#090d16")
        self.lbl_e12_ef_raw.pack(side=tk.RIGHT)
        ef_pills = tk.Frame(ef_card, bg="#090d16")
        ef_pills.pack(fill=tk.X)
        self._e12_ef_badges = {}
        for idx, (k, i18n_k) in enumerate((("ac_clutch", "act_e12_ef_ac"), ("fuel_pump", "act_e12_ef_fp"), ("evap_vsv", "act_e12_ef_evap"))):
            ef_pills.columnconfigure(idx, weight=1, uniform="ef")
            pill = tk.Label(ef_pills, text=f"{t(i18n_k)}: --", font=("Segoe UI", 8, "bold"),
                            fg="#94a3b8", bg="#1e293b", padx=5, pady=3, relief="flat")
            pill.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 0))
            self._e12_ef_badges[k] = (pill, i18n_k)
        self._last_e12_ef_raw = None

        self.txt_active_log = tk.Text(right_body, bg="#090d16", fg="#94a3b8", font=("Consolas", 9), wrap=tk.WORD, padx=8, pady=8, relief="flat")
        self.txt_active_log.pack(fill=tk.BOTH, expand=True)
        self.txt_active_log.tag_configure("info", foreground="#38bdf8")
        self.txt_active_log.tag_configure("ok", foreground="#34d399")
        self.txt_active_log.tag_configure("err", foreground="#f87171")
        self.txt_active_log.tag_configure("warn", foreground="#fbbf24")
        self.txt_active_log.insert(tk.END, t("act_sys_init"), "info")

    # ─────────────────────────────────────────────────────────────────────────
    # TAB 4: LOG & GPS ANALYZER
    # ─────────────────────────────────────────────────────────────────────────
    def init_tab_analyzer(self):
        # Top Files Selection Bar
        top = tk.Frame(self.tab_analyzer, bg="#131e32", padx=14, pady=10, highlightbackground="#223554", highlightthickness=1)
        top.pack(fill=tk.X, padx=8, pady=(8, 4))

        # OBD Log Row
        r1 = tk.Frame(top, bg="#131e32")
        r1.pack(fill=tk.X, pady=2)
        self.bind_i18n(tk.Label(r1, text=t("lbl_obd_csv"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131e32", width=14, anchor="w"), "lbl_obd_csv").pack(side=tk.LEFT)
        self.ent_obd_file = tk.Entry(r1, font=("Segoe UI", 9), bg="#090d16", fg="#38bdf8", relief="flat", insertbackground="#38bdf8")
        self.ent_obd_file.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        btn_b_obd = self.bind_i18n(tk.Button(r1, text=t("btn_browse"), font=("Segoe UI", 8), bg="#1e293b", fg="#f8fafc", relief="flat", cursor="hand2", command=self.browse_obd_file), "btn_browse")
        btn_b_obd.pack(side=tk.LEFT, padx=3)
        self.apply_hover(btn_b_obd, "#1e293b", "#334155")
        btn_l_obd = self.bind_i18n(tk.Button(r1, text=t("btn_latest"), font=("Segoe UI", 8, "bold"), bg="#0369a1", fg="#ffffff", relief="flat", cursor="hand2", command=self.load_latest_obd_file), "btn_latest")
        btn_l_obd.pack(side=tk.LEFT, padx=3)
        self.apply_hover(btn_l_obd, "#0369a1", "#0284c7")

        # GPS Log Row
        r2 = tk.Frame(top, bg="#131e32")
        r2.pack(fill=tk.X, pady=(6, 2))
        self.bind_i18n(tk.Label(r2, text=t("lbl_gps_csv"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131e32", width=14, anchor="w"), "lbl_gps_csv").pack(side=tk.LEFT)
        self.ent_gps_file = tk.Entry(r2, font=("Segoe UI", 9), bg="#090d16", fg="#10b981", relief="flat", insertbackground="#10b981")
        self.ent_gps_file.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        btn_b_gps = self.bind_i18n(tk.Button(r2, text=t("btn_browse"), font=("Segoe UI", 8), bg="#1e293b", fg="#f8fafc", relief="flat", cursor="hand2", command=self.browse_gps_file), "btn_browse")
        btn_b_gps.pack(side=tk.LEFT, padx=3)
        self.apply_hover(btn_b_gps, "#1e293b", "#334155")
        btn_a_gps = self.bind_i18n(tk.Button(r2, text=t("btn_auto"), font=("Segoe UI", 8, "bold"), bg="#047857", fg="#ffffff", relief="flat", cursor="hand2", command=self.auto_detect_gps_file), "btn_auto")
        btn_a_gps.pack(side=tk.LEFT, padx=3)
        self.apply_hover(btn_a_gps, "#047857", "#059669")
        btn_s_gps = self.bind_i18n(tk.Button(r2, text=t("btn_sync_obd"), font=("Segoe UI", 8, "bold"), bg="#0284c7", fg="#ffffff", relief="flat", cursor="hand2", command=self.on_download_gps_from_api), "btn_sync_obd")
        btn_s_gps.pack(side=tk.LEFT, padx=3)
        self.apply_hover(btn_s_gps, "#0284c7", "#0ea5e9")
        btn_d_gps = self.bind_i18n(tk.Button(r2, text=t("btn_dl_gps_range"), font=("Segoe UI", 8, "bold"), bg="#4f46e5", fg="#ffffff", relief="flat", cursor="hand2", command=self.on_show_gps_download_dialog), "btn_dl_gps_range")
        btn_d_gps.pack(side=tk.LEFT, padx=3)
        self.apply_hover(btn_d_gps, "#4f46e5", "#6366f1")

        # Action Buttons
        act_box = tk.Frame(top, bg="#131e32")
        act_box.pack(fill=tk.X, pady=(8, 0))
        btn_run_an = self.bind_i18n(tk.Button(act_box, text=t("btn_run_an"), font=("Segoe UI", 10, "bold"), bg="#0284c7", fg="#ffffff",
                               padx=14, pady=5, relief="flat", cursor="hand2", command=self.on_run_analysis), "btn_run_an")
        btn_run_an.pack(side=tk.LEFT)
        self.apply_hover(btn_run_an, "#0284c7", "#0ea5e9")

        self.btn_popout_report = self.bind_i18n(tk.Button(act_box, text=t("btn_popout"), font=("Segoe UI", 10, "bold"),
                                           bg="#059669", fg="#ffffff", padx=14, pady=5, relief="flat", cursor="hand2",
                                           state=tk.DISABLED, command=self.on_open_report_window), "btn_popout")
        self.btn_popout_report.pack(side=tk.LEFT, padx=10)
        self.apply_hover(self.btn_popout_report, "#059669", "#10b981")

        self.btn_export_rep = self.bind_i18n(tk.Button(act_box, text=t("btn_export_txt"), font=("Segoe UI", 9, "bold"),
                                        bg="#1e293b", fg="#f8fafc", padx=10, pady=5, relief="flat", cursor="hand2",
                                        state=tk.DISABLED, command=self.on_export_report_txt), "btn_export_txt")
        self.btn_export_rep.pack(side=tk.LEFT, padx=4)
        self.apply_hover(self.btn_export_rep, "#1e293b", "#334155")

        self.btn_copy_rep = self.bind_i18n(tk.Button(act_box, text=t("btn_copy_txt"), font=("Segoe UI", 9, "bold"),
                                      bg="#1e293b", fg="#f8fafc", padx=10, pady=5, relief="flat", cursor="hand2",
                                      state=tk.DISABLED, command=self.on_copy_report_txt), "btn_copy_txt")
        self.btn_copy_rep.pack(side=tk.LEFT, padx=4)
        self.apply_hover(self.btn_copy_rep, "#1e293b", "#334155")

        # Analysis Summary Cards (4 Cards)
        res_grid = tk.Frame(self.tab_analyzer, bg="#090d16")
        res_grid.pack(fill=tk.X, padx=8, pady=4)
        for c in range(4):
            res_grid.columnconfigure(c, weight=1)

        self.an_c_elec = self.create_metric_card(res_grid, 0, t("an_elec_t"), "-- V", t("an_elec_s"), "#38bdf8", title_key="an_elec_t", sub_key="an_elec_s")
        self.an_c_drop = self.create_metric_card(res_grid, 1, t("an_drop_t"), "-- V", t("an_drop_s"), "#60a5fa", title_key="an_drop_t", sub_key="an_drop_s")
        self.an_c_fuel = self.create_metric_card(res_grid, 2, t("an_fuel_t"), "-- %", t("an_fuel_s"), "#fbbf24", title_key="an_fuel_t", sub_key="an_fuel_s")
        self.an_c_speed = self.create_metric_card(res_grid, 3, t("an_spd_t"), "-- km/h", t("an_spd_s"), "#34d399", title_key="an_spd_t", sub_key="an_spd_s")

        # In-App Report Container Frame
        self.report_container = tk.Frame(self.tab_analyzer, bg="#090d16")
        self.report_container.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 8))

        # Initial placeholder inside container
        self.report_placeholder = tk.Frame(self.report_container, bg="#131e32", padx=16, pady=20, highlightbackground="#223554", highlightthickness=1)
        self.report_placeholder.pack(fill=tk.BOTH, expand=True)
        self.bind_i18n(tk.Label(self.report_placeholder, text=t("rep_ph_title"),
                 font=("Segoe UI", 11, "bold"), fg="#38bdf8", bg="#131e32"), "rep_ph_title").pack(pady=(20, 8))
        self.bind_i18n(tk.Label(self.report_placeholder, text=t("rep_ph_desc"),
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#131e32", justify=tk.CENTER), "rep_ph_desc").pack(pady=4)

        self.embedded_viewer = None

        # Automatically fill with default files if present
        self.load_latest_obd_file()
        self.auto_detect_gps_file()

    # ─────────────────────────────────────────────────────────────────────────
    # TAB 5: SETUP, VEHICLE PROFILE & DRIVER
    # ─────────────────────────────────────────────────────────────────────────
    def make_scrollable_tab(self, parent, bg="#090d16"):
        """Wrap tab content in a vertical scroll area so it fits any window size."""
        host = tk.Frame(parent, bg=bg)
        host.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(host, bg=bg, highlightthickness=0, bd=0, takefocus=0)
        vbar = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vbar.pack(side=tk.RIGHT, fill=tk.Y)

        inner = tk.Frame(canvas, bg=bg)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")

        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))

        self._scroll_canvas = canvas
        if not getattr(self, "_setup_wheel_bound", False):
            self._setup_wheel_bound = True
            self.bind_all("<MouseWheel>", self._on_setup_mousewheel, add="+")
        return inner

    def _on_setup_mousewheel(self, event):
        """Fallback wheel handler: works even when Tk delivers the wheel to the focused widget."""
        canvas = getattr(self, "_scroll_canvas", None)
        if canvas is None or not canvas.winfo_ismapped():
            return
        try:
            if self.notebook.select() != str(self.tab_setup):
                return
        except Exception:
            return
        px, py = self.winfo_pointerxy()
        if not (canvas.winfo_rootx() <= px <= canvas.winfo_rootx() + canvas.winfo_width()
                and canvas.winfo_rooty() <= py <= canvas.winfo_rooty() + canvas.winfo_height()):
            return
        bbox = canvas.bbox("all")
        if bbox and canvas.winfo_height() < bbox[3]:
            step = int(-event.delta / 120) * 3 if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
            canvas.yview_scroll(step, "units")

    def bind_wheel_scroll(self, widget, canvas):
        """Route mouse-wheel events from any child widget to the scroll canvas."""
        def _on_wheel(event):
            bbox = canvas.bbox("all")
            if not bbox or canvas.winfo_height() >= bbox[3]:
                return "break"
            canvas.yview_scroll(int(-event.delta / 120) * 3, "units")
            return "break"

        widget.bind("<MouseWheel>", _on_wheel, add="+")
        for child in widget.winfo_children():
            # Text widgets keep their own wheel scrolling
            if isinstance(child, tk.Text):
                continue
            self.bind_wheel_scroll(child, canvas)

    def init_tab_setup(self):
        scroll_host = self.make_scrollable_tab(self.tab_setup)
        container = tk.Frame(scroll_host, bg="#090d16", padx=12, pady=10)
        container.pack(fill=tk.BOTH, expand=True)

        # Card 0: Language Selection
        f_lang = tk.Frame(container, bg="#131e32", padx=16, pady=8, highlightbackground="#223554", highlightthickness=1)
        f_lang.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(f_lang, bg="#38bdf8", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))

        lang_row = tk.Frame(f_lang, bg="#131e32")
        lang_row.pack(fill=tk.X)

        self.bind_i18n(tk.Label(lang_row, text=t("lang_card_title"), font=("Segoe UI", 10, "bold"), fg="#38bdf8", bg="#131e32"), "lang_card_title").pack(side=tk.LEFT)

        self.cmb_language = ttk.Combobox(lang_row, values=["English (EN)", "Ελληνικά (EL)"],
                                         font=("Segoe UI", 9, "bold"), state="readonly", width=18)
        self.cmb_language.pack(side=tk.RIGHT, padx=(8, 0))
        self.cmb_language.set("English (EN)" if self.lang == "en" else "Ελληνικά (EL)")
        self.cmb_language.bind("<<ComboboxSelected>>", self.on_language_changed)

        btn_chk_upd = self.bind_i18n(tk.Button(lang_row, text=t("upd_btn"), font=("Segoe UI", 8, "bold"),
                                               bg="#0284c7", fg="#ffffff", padx=10, pady=2, relief="flat", cursor="hand2",
                                               command=self.on_check_updates), "upd_btn")
        btn_chk_upd.pack(side=tk.RIGHT, padx=(8, 8))
        self.apply_hover(btn_chk_upd, "#0284c7", "#0ea5e9")

        self.bind_i18n(tk.Label(lang_row, text=t("lang_label"), font=("Segoe UI", 9), fg="#cbd5e1", bg="#131e32"), "lang_label").pack(side=tk.RIGHT)
        self.bind_i18n(tk.Label(f_lang, text=t("lang_hint"), font=("Segoe UI", 8), fg="#64748b", bg="#131e32"), "lang_hint").pack(anchor="w", pady=(2, 0))

        # Card 1: Multi-Vehicle Management
        f_prof = tk.Frame(container, bg="#131e32", padx=16, pady=10, highlightbackground="#223554", highlightthickness=1)
        f_prof.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(f_prof, bg="#38bdf8", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))

        self.bind_i18n(tk.Label(f_prof, text=t("fleet_title"), font=("Segoe UI", 11, "bold"), fg="#38bdf8", bg="#131e32"), "fleet_title").pack(anchor="w")
        self.bind_i18n(tk.Label(f_prof, text=t("fleet_desc"),
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#131e32"), "fleet_desc").pack(anchor="w", pady=(2, 4))

        p_info_f = tk.Frame(f_prof, bg="#131e32")
        p_info_f.pack(fill=tk.X, pady=2)

        self.lbl_active_veh_card = tk.Label(
            p_info_f,
            text=t("fleet_active", name=self._active_vehicle_display_name(), proto=self.active_vehicle.get('protocol', 'AUTO'), vin=self.active_vehicle.get('vin') or t("fleet_no_vin")),
            font=("Segoe UI", 9, "bold"), fg="#10b981", bg="#131e32"
        )
        self.lbl_active_veh_card.pack(side=tk.LEFT)

        f_veh_btns = tk.Frame(f_prof, bg="#131e32")
        f_veh_btns.pack(anchor="w", pady=(4, 2))
        btn_open_vm = self.bind_i18n(tk.Button(f_veh_btns, text=t("fleet_btn"), font=("Segoe UI", 9, "bold"),
                                bg="#0284c7", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2",
                                command=self.on_open_vehicle_manager), "fleet_btn")
        btn_open_vm.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(btn_open_vm, "#0284c7", "#0ea5e9")

        btn_vin_set = tk.Button(f_veh_btns, text="🔍 VIN Decode / Model", font=("Segoe UI", 9, "bold"),
                                bg="#059669", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2",
                                command=self.on_open_vin_decoder)
        btn_vin_set.pack(side=tk.LEFT)
        self.apply_hover(btn_vin_set, "#059669", "#10b981")

        # Card 1B: Hardware Adapter Selection (Xhorse Mini VCI vs Comma Panda)
        f_adap = tk.Frame(container, bg="#131e32", padx=16, pady=10, highlightbackground="#223554", highlightthickness=1)
        f_adap.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(f_adap, bg="#10b981", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))

        adap_hdr = tk.Frame(f_adap, bg="#131e32")
        adap_hdr.pack(fill=tk.X)
        self.bind_i18n(tk.Label(adap_hdr, text=t("adap_title"), font=("Segoe UI", 11, "bold"), fg="#10b981", bg="#131e32"), "adap_title").pack(side=tk.LEFT)
        btn_adap_info = tk.Button(adap_hdr, text="ⓘ", font=("Segoe UI", 9, "bold"),
                                  fg="#38bdf8", bg="#1e293b", activebackground="#334155", activeforeground="#ffffff",
                                  padx=6, pady=0, relief="flat", cursor="hand2", command=self.on_show_adapter_info)
        btn_adap_info.pack(side=tk.LEFT, padx=(8, 0))
        self.apply_hover(btn_adap_info, "#1e293b", "#334155")
        btn_adap_refresh = self.bind_i18n(tk.Button(
            adap_hdr, text=t("adap_refresh_btn"), font=("Segoe UI", 8, "bold"),
            fg="#cbd5e1", bg="#1e293b", activebackground="#334155", activeforeground="#ffffff",
            padx=8, pady=2, relief="flat", cursor="hand2", command=self.refresh_driver_status
        ), "adap_refresh_btn")
        btn_adap_refresh.pack(side=tk.RIGHT)
        self.apply_hover(btn_adap_refresh, "#1e293b", "#334155")
        self.bind_i18n(tk.Label(f_adap, text=t("adap_desc"),
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#131e32"), "adap_desc").pack(anchor="w", pady=(2, 6))

        adap_box = tk.Frame(f_adap, bg="#131e32")
        adap_box.pack(fill=tk.X, pady=2)

        # Xhorse Status & Installer
        xh_ok, xh_path, xh_msg = check_xhorse_driver()
        xh_conn = is_xhorse_cable_connected()
        f_xh = tk.Frame(adap_box, bg="#0d1527", padx=12, pady=8, highlightthickness=1, highlightbackground="#1e293b")
        f_xh.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        self.bind_i18n(tk.Label(f_xh, text=t("xh_title"), font=("Segoe UI", 9, "bold"), fg="#38bdf8", bg="#0d1527"), "xh_title").pack(anchor="w")
        xh_stat_row = tk.Frame(f_xh, bg="#0d1527")
        xh_stat_row.pack(anchor="w", pady=(2, 4))
        self.lbl_xh_status = tk.Label(xh_stat_row, text=t("xh_ok") if xh_ok else t("xh_missing"), font=("Segoe UI", 8),
                                      fg="#34d399" if xh_ok else "#f87171", bg="#0d1527")
        self.lbl_xh_status.pack(side=tk.LEFT)
        tk.Label(xh_stat_row, text="  |  ", font=("Segoe UI", 8), fg="#334155", bg="#0d1527").pack(side=tk.LEFT)
        self.lbl_xh_conn = tk.Label(xh_stat_row, text=t("cable_conn_ok") if xh_conn else t("cable_conn_no"),
                                    font=("Segoe UI", 8, "bold"), fg="#34d399" if xh_conn else "#f87171", bg="#0d1527")
        self.lbl_xh_conn.pack(side=tk.LEFT)
        xh_btn_row = tk.Frame(f_xh, bg="#0d1527")
        xh_btn_row.pack(anchor="w")
        btn_inst_xh = self.bind_i18n(tk.Button(xh_btn_row, text=t("xh_btn"), font=("Segoe UI", 8, "bold"),
                                bg="#0284c7", fg="#ffffff", padx=8, pady=3, relief="flat", cursor="hand2",
                                command=self.on_install_driver), "xh_btn")
        btn_inst_xh.pack(side=tk.LEFT, padx=(0, 6))
        self.apply_hover(btn_inst_xh, "#0284c7", "#0ea5e9")

        self.btn_scan_cable = self.bind_i18n(tk.Button(xh_btn_row, text=t("xh_scan_btn"), font=("Segoe UI", 8, "bold"),
                                             bg="#0f766e", fg="#ffffff", padx=8, pady=3, relief="flat", cursor="hand2",
                                             command=self.on_scan_cable), "xh_scan_btn")
        self.btn_scan_cable.pack(side=tk.LEFT)
        self.apply_hover(self.btn_scan_cable, "#0f766e", "#14b8a6")

        # Comma Panda Status & Installer (USB PNP probe runs asynchronously so startup stays snappy)
        pd_ok, pd_pkg, pd_dev, pd_msg = check_panda_driver(probe_usb=False)
        f_pd = tk.Frame(adap_box, bg="#0d1527", padx=12, pady=8, highlightthickness=1, highlightbackground="#1e293b")
        f_pd.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(6, 0))

        self.bind_i18n(tk.Label(f_pd, text=t("pd_title"), font=("Segoe UI", 9, "bold"), fg="#10b981", bg="#0d1527"), "pd_title").pack(anchor="w")
        pd_stat_row = tk.Frame(f_pd, bg="#0d1527")
        pd_stat_row.pack(anchor="w", pady=(2, 4))
        self.lbl_pd_status = tk.Label(pd_stat_row, text=t("pd_ok") if pd_ok else (t("pd_pkg") if pd_pkg else t("pd_missing")),
                                      font=("Segoe UI", 8), fg="#34d399" if pd_ok else "#fbbf24", bg="#0d1527")
        self.lbl_pd_status.pack(side=tk.LEFT)
        tk.Label(pd_stat_row, text="  |  ", font=("Segoe UI", 8), fg="#334155", bg="#0d1527").pack(side=tk.LEFT)
        self.lbl_pd_conn = tk.Label(pd_stat_row, text=t("cable_conn_ok") if pd_dev else t("cable_conn_no"),
                                    font=("Segoe UI", 8, "bold"), fg="#34d399" if pd_dev else "#f87171", bg="#0d1527")
        self.lbl_pd_conn.pack(side=tk.LEFT)
        self.after(150, self._probe_panda_async)
        btn_inst_pd = self.bind_i18n(tk.Button(f_pd, text=t("pd_btn"), font=("Segoe UI", 8, "bold"),
                                bg="#059669", fg="#ffffff", padx=8, pady=3, relief="flat", cursor="hand2",
                                command=self.on_install_panda_driver_click), "pd_btn")
        btn_inst_pd.pack(anchor="w")
        self.apply_hover(btn_inst_pd, "#059669", "#10b981")

        # Saved J2534 Cable Hardware & Protocol Capabilities Info
        self.cable_info = load_cable_info()
        self.f_cable_info = tk.Frame(f_adap, bg="#0d1527", padx=12, pady=8, highlightthickness=1, highlightbackground="#1e293b")
        self.f_cable_info.pack(fill=tk.X, pady=(8, 0))
        self.render_cable_info(self.cable_info)

        # Card 1C: Factory Toyota Database (catalog.sqlite)
        f_cat = tk.Frame(container, bg="#131e32", padx=16, pady=10, highlightbackground="#223554", highlightthickness=1)
        f_cat.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(f_cat, bg="#818cf8", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))

        self.bind_i18n(tk.Label(f_cat, text=t("cat_title"), font=("Segoe UI", 11, "bold"), fg="#818cf8", bg="#131e32"), "cat_title").pack(anchor="w")
        cat_avail = toyota_catalog.is_catalog_available()
        cat_file = toyota_catalog.find_catalog_db()
        sz_mb = (os.path.getsize(cat_file) / (1024*1024)) if cat_avail else 0.0

        cat_txt = t("cat_ok", mb=sz_mb) if cat_avail else t("cat_missing")
        self.lbl_cat_info = tk.Label(f_cat, text=cat_txt, font=("Segoe UI", 9),
                                     fg="#34d399" if cat_avail else "#f87171", bg="#131e32")
        self.lbl_cat_info.pack(anchor="w", pady=(2, 4))

        f_cat_btns = tk.Frame(f_cat, bg="#131e32")
        f_cat_btns.pack(anchor="w")

        btn_dl_cat = self.bind_i18n(tk.Button(f_cat_btns, text=t("cat_btn"), font=("Segoe UI", 9, "bold"),
                               bg="#4f46e5", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2",
                               command=self.on_download_catalog), "cat_btn")
        btn_dl_cat.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(btn_dl_cat, "#4f46e5", "#6366f1")

        btn_chk_cat = self.bind_i18n(tk.Button(f_cat_btns, text=t("cat_check_btn"), font=("Segoe UI", 9, "bold"),
                                bg="#0f766e", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2",
                                command=self.on_check_catalog_locally), "cat_check_btn")
        btn_chk_cat.pack(side=tk.LEFT)
        self.apply_hover(btn_chk_cat, "#0f766e", "#14b8a6")

        # Card 1D: Generic GPS Tracking Platform Integration
        gps_cfg = toyota_gps_api.load_gps_config()
        f_gps_api = tk.Frame(container, bg="#131e32", padx=16, pady=10, highlightbackground="#223554", highlightthickness=1)
        f_gps_api.pack(fill=tk.X, pady=(0, 8))
        tk.Frame(f_gps_api, bg="#fbbf24", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))

        self.bind_i18n(tk.Label(f_gps_api, text=t("gps_card_title"),
                 font=("Segoe UI", 11, "bold"), fg="#fbbf24", bg="#131e32"), "gps_card_title").pack(anchor="w")

        g_grid = tk.Frame(f_gps_api, bg="#131e32")
        g_grid.pack(fill=tk.X, pady=4)

        self.bind_i18n(tk.Label(g_grid, text=t("gps_lbl_url"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131e32"), "gps_lbl_url").grid(row=0, column=0, sticky="w", pady=3)
        self.ent_gps_url = tk.Entry(g_grid, font=("Segoe UI", 9), bg="#090d16", fg="#38bdf8", relief="flat", width=44, insertbackground="#38bdf8")
        self.ent_gps_url.grid(row=0, column=1, columnspan=3, sticky="we", padx=8, pady=3)
        self.ent_gps_url.insert(0, gps_cfg.get("base_url", "https://gprs.gr"))

        self.bind_i18n(tk.Label(g_grid, text=t("gps_lbl_imei"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131e32"), "gps_lbl_imei").grid(row=0, column=4, sticky="w", padx=(12, 0), pady=3)
        self.ent_gps_imei = tk.Entry(g_grid, font=("Segoe UI", 9), bg="#090d16", fg="#10b981", relief="flat", width=18, insertbackground="#10b981")
        self.ent_gps_imei.grid(row=0, column=5, sticky="w", padx=8, pady=3)
        self.ent_gps_imei.insert(0, gps_cfg.get("imei") or gps_cfg.get("object_name", ""))

        self.bind_i18n(tk.Label(g_grid, text=t("gps_lbl_user"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131e32"), "gps_lbl_user").grid(row=1, column=0, sticky="w", pady=3)
        self.ent_gps_user = tk.Entry(g_grid, font=("Segoe UI", 9), bg="#090d16", fg="#38bdf8", relief="flat", width=22, insertbackground="#38bdf8")
        self.ent_gps_user.grid(row=1, column=1, sticky="w", padx=8, pady=3)
        self.ent_gps_user.insert(0, gps_cfg.get("username", ""))

        self.bind_i18n(tk.Label(g_grid, text=t("gps_lbl_pass"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#131e32"), "gps_lbl_pass").grid(row=1, column=2, sticky="w", padx=(12, 0), pady=3)
        self.ent_gps_pass = tk.Entry(g_grid, font=("Segoe UI", 9), bg="#090d16", fg="#38bdf8", relief="flat", width=22, show="*", insertbackground="#38bdf8")
        self.ent_gps_pass.grid(row=1, column=3, sticky="w", padx=8, pady=3)
        self.ent_gps_pass.insert(0, gps_cfg.get("password", ""))

        self.bind_i18n(tk.Label(g_grid, text=t("gps_lbl_token"), font=("Segoe UI", 9, "bold"), fg="#fbbf24", bg="#131e32"), "gps_lbl_token").grid(row=2, column=0, sticky="w", pady=3)
        self.ent_gps_token = tk.Entry(g_grid, font=("Segoe UI", 9), bg="#090d16", fg="#fbbf24", relief="flat", width=48, insertbackground="#fbbf24")
        self.ent_gps_token.grid(row=2, column=1, columnspan=3, sticky="we", padx=8, pady=3)
        self._set_gps_token_display(gps_cfg.get("api_token", ""))

        btn_gps_box = tk.Frame(f_gps_api, bg="#131e32")
        btn_gps_box.pack(anchor="w", pady=(4, 0))

        btn_s_api = self.bind_i18n(tk.Button(btn_gps_box, text=t("gps_btn_save"), font=("Segoe UI", 9, "bold"),
                              bg="#059669", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2", command=self.on_save_gps_api_config), "gps_btn_save")
        btn_s_api.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(btn_s_api, "#059669", "#10b981")

        btn_login_dlg = self.bind_i18n(tk.Button(btn_gps_box, text=t("gps_btn_creds"), font=("Segoe UI", 9, "bold"),
                                  bg="#b45309", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2",
                                  command=self.on_open_gps_login_dialog), "gps_btn_creds")
        btn_login_dlg.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(btn_login_dlg, "#b45309", "#d97706")

        btn_t_api = self.bind_i18n(tk.Button(btn_gps_box, text=t("gps_btn_test"), font=("Segoe UI", 9, "bold"),
                              bg="#0284c7", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2", command=self.on_test_gps_api), "gps_btn_test")
        btn_t_api.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(btn_t_api, "#0284c7", "#0ea5e9")

        btn_m_gps = self.bind_i18n(tk.Button(btn_gps_box, text=t("gps_btn_dl"), font=("Segoe UI", 9, "bold"),
                              bg="#4f46e5", fg="#ffffff", padx=12, pady=4, relief="flat", cursor="hand2", command=self.on_show_gps_download_dialog), "gps_btn_dl")
        btn_m_gps.pack(side=tk.LEFT)
        self.apply_hover(btn_m_gps, "#4f46e5", "#6366f1")

        # Card 3: Mode 21 / 22 PID Scanners
        f_scan = tk.Frame(container, bg="#131e32", padx=16, pady=10, highlightbackground="#223554", highlightthickness=1)
        f_scan.pack(fill=tk.X)
        tk.Frame(f_scan, bg="#f43f5e", height=3).pack(fill=tk.X, side=tk.TOP, pady=(0, 6))

        scan_hdr = tk.Frame(f_scan, bg="#131e32")
        scan_hdr.pack(fill=tk.X)
        self.bind_i18n(tk.Label(scan_hdr, text=t("scan_title"), font=("Segoe UI", 11, "bold"), fg="#f43f5e", bg="#131e32"), "scan_title").pack(side=tk.LEFT)
        btn_scan_info = tk.Button(scan_hdr, text="ⓘ", font=("Segoe UI", 9, "bold"),
                                  fg="#38bdf8", bg="#1e293b", activebackground="#334155", activeforeground="#ffffff",
                                  padx=6, pady=0, relief="flat", cursor="hand2", command=self.on_show_scanner_info)
        btn_scan_info.pack(side=tk.LEFT, padx=(8, 0))
        self.apply_hover(btn_scan_info, "#1e293b", "#334155")
        self.bind_i18n(tk.Label(f_scan, text=t("scan_desc"),
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#131e32"), "scan_desc").pack(anchor="w", pady=(2, 6))

        b_scan_box = tk.Frame(f_scan, bg="#131e32")
        b_scan_box.pack(anchor="w", pady=(0, 4))

        self.btn_s21 = self.bind_i18n(tk.Button(b_scan_box, text=t("scan_btn_21"), font=("Segoe UI", 9, "bold"), bg="#1e293b", fg="#f8fafc",
                            padx=10, pady=4, relief="flat", cursor="hand2", command=self.on_scan_mode21), "scan_btn_21")
        self.btn_s21.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(self.btn_s21, "#1e293b", "#334155")

        self.btn_s22 = self.bind_i18n(tk.Button(b_scan_box, text=t("scan_btn_22"), font=("Segoe UI", 9, "bold"), bg="#1e293b", fg="#f8fafc",
                            padx=10, pady=4, relief="flat", cursor="hand2", command=self.on_scan_mode22), "scan_btn_22")
        self.btn_s22.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(self.btn_s22, "#1e293b", "#334155")

        self.btn_s01_ext = self.bind_i18n(tk.Button(
            b_scan_box, text=t("scan_btn_01_30"), font=("Segoe UI", 9, "bold"),
            bg="#1d4ed8", fg="#ffffff", padx=10, pady=4, relief="flat",
            cursor="hand2", command=self.on_scan_mode01_ext_and_mode30
        ), "scan_btn_01_30")
        self.btn_s01_ext.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(self.btn_s01_ext, "#1d4ed8", "#2563eb")

        b_scan_box2 = tk.Frame(f_scan, bg="#131e32")
        b_scan_box2.pack(anchor="w", pady=(0, 6))

        self.btn_reprobe = self.bind_i18n(tk.Button(
            b_scan_box2, text=t("scan_btn_reprobe"), font=("Segoe UI", 9, "bold"),
            bg="#0f766e", fg="#ffffff", padx=10, pady=4, relief="flat",
            cursor="hand2", command=self.on_reprobe_ecu
        ), "scan_btn_reprobe")
        self.btn_reprobe.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(self.btn_reprobe, "#0f766e", "#14b8a6")

        self.btn_open_app_log = self.bind_i18n(tk.Button(
            b_scan_box2, text=t("scan_btn_open_log"), font=("Segoe UI", 9, "bold"),
            bg="#334155", fg="#f8fafc", padx=10, pady=4, relief="flat",
            cursor="hand2", command=self.on_open_app_log
        ), "scan_btn_open_log")
        self.btn_open_app_log.pack(side=tk.LEFT, padx=(0, 8))
        self.apply_hover(self.btn_open_app_log, "#334155", "#475569")

        always_dbg = bool(get_app_pref("always_debug", False))
        self._gui_debug_var = tk.BooleanVar(value=always_dbg)
        chk_debug = self.bind_i18n(tk.Checkbutton(
            b_scan_box2, text=t("scan_chk_debug"), variable=self._gui_debug_var,
            command=self.on_toggle_debug_log,
            bg="#131e32", fg="#94a3b8", selectcolor="#090d16",
            activebackground="#131e32", activeforeground="#38bdf8",
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        ), "scan_chk_debug")
        chk_debug.pack(side=tk.LEFT)

        self._gui_always_debug_var = tk.BooleanVar(value=always_dbg)
        chk_always_debug = self.bind_i18n(tk.Checkbutton(
            b_scan_box2, text=t("scan_chk_always_debug"), variable=self._gui_always_debug_var,
            command=self.on_toggle_always_debug,
            bg="#131e32", fg="#94a3b8", selectcolor="#090d16",
            activebackground="#131e32", activeforeground="#34d399",
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        ), "scan_chk_always_debug")
        chk_always_debug.pack(side=tk.LEFT, padx=(10, 0))

        self.txt_setup_log = tk.Text(f_scan, bg="#090d16", fg="#94a3b8", font=("Consolas", 9), wrap=tk.WORD,
                                     padx=8, pady=6, relief="flat", height=10)
        self.txt_setup_log.pack(fill=tk.BOTH, expand=True)
        self.txt_setup_log.insert(tk.END, t("scan_init_log"))

        if self._gui_log_handler is None:
            init_lvl = logging.DEBUG if always_dbg else logging.INFO
            self._gui_log_handler = GuiCallbackHandler(self._log_setup, level=init_lvl)
            logging.getLogger(LOG_NAME).addHandler(self._gui_log_handler)

        # Mouse-wheel scrolling for the whole settings tab
        self.bind_wheel_scroll(container, self._scroll_canvas)

    # ─────────────────────────────────────────────────────────────────────────
    # CONNECTION CONTROLS & TELEMETRY DISPATCHER
    # ─────────────────────────────────────────────────────────────────────────
    def on_connect_j2534(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("Ενημέρωση", "Υπάρχει ήδη ενεργή σύνδεση με τον εγκέφαλο.")
            return

        # Έλεγχος οδηγού βάσει επιλεγμένου τύπου hardware adapter
        if self.selected_adapter_type == ADAPTER_PANDA:
            pd_ok, pd_pkg, pd_dev, pd_msg = check_panda_driver()
            if not pd_pkg:
                messagebox.showerror(
                    "Comma Panda",
                    "ℹ️ Δεν εντοπίστηκε η βιβλιοθήκη Python panda.\n\n"
                    "Μεταβείτε στην καρτέλα «🛠️ Ρυθμίσεις & Drivers» και πατήστε\n"
                    "«⚡ 1-Click Install Panda Lib / Driver»."
                )
                return
            self.lbl_status_msg.configure(text=t("status_connecting_panda"))
        else:
            dll = find_mvci_dll()
            if not dll or not os.path.exists(dll):
                messagebox.showinfo(
                    "Xhorse Driver (J2534)" if get_language() == "en" else "Οδηγός Xhorse (J2534)",
                    "ℹ️ Xhorse cable driver not detected.\n\nGo to «🛠️ Settings» and click «⚡ 1-Click Install Xhorse Driver»."
                    if get_language() == "en" else
                    "ℹ️ Δεν εντοπίστηκε ο driver του καλωδίου Xhorse στο σύστημα.\n\n"
                    "Για να συνδεθείτε στο αυτοκίνητο:\n"
                    "1. Μεταβείτε στην καρτέλα «🛠️ Ρυθμίσεις».\n"
                    "2. Πατήστε το κουμπί «⚡ Αυτόματη Εγκατάσταση Driver Xhorse (1-Click)»."
                )
                return
            proto_name = self.active_vehicle.get("protocol", "AUTO")
            self.lbl_status_msg.configure(text=t("status_connecting_xhorse", proto=proto_name))

        vin_cur = self.active_vehicle.get("vin", "")
        proto_pref = self.active_vehicle.get("protocol", "AUTO") or "AUTO"
        # Connect first so live data appears within seconds. The enhanced-protocol probe takes
        # close to a minute of init attempts, so it runs on demand (Settings > Re-Probe ECU)
        # instead of delaying the first connection.
        needs_probe = False
        self._probe_hint_pending = (
            self.selected_adapter_type == ADAPTER_XHORSE
            and "CAN" not in proto_pref.upper()
            and self.vehicle_registry.get_capabilities(vin_cur) is None
        )

        self.worker = TelemetryWorker(
            self.data_queue,
            fast_mode=self.fast_var.get(),
            adapter_type=self.selected_adapter_type,
            protocol_pref=proto_pref,
            needs_probe=needs_probe,
        )
        self._reset_optional_kpis()
        self.worker.start()
        self.update_connection_ui("CONNECTING")

    def on_disconnect(self):
        if self.worker:
            self.worker.stop()
            self.worker = None
        # A manual disconnect ends the logging session: the next connection
        # should create a fresh CSV instead of appending to the old one.
        self.active_log_name = ""
        self._sync_logging_controls()
        if hasattr(self, "lbl_log_state"):
            self.lbl_log_state.configure(text=t("log_idle"), fg="#94a3b8")
        self._reset_optional_kpis()
        self._reset_e12_active_tests_ui()
        self.update_connection_ui("DISCONNECTED")
        self.lbl_status_msg.configure(text=t("status_disconnected_msg"))

    @contextlib.contextmanager
    def open_can_session(self, adapter_type: str = ADAPTER_XHORSE):
        """
        Safely provide a ToyotaCANClient for Customizations Read/Write without
        opening a second conflicting handle while TelemetryWorker holds the cable.
        """
        from toyota_can import ToyotaCANClient

        worker = self.worker
        if worker and worker.is_alive():
            if (
                worker.can_client
                and worker.adapter
                and worker.adapter.connected
                and worker.adapter_type == adapter_type
            ):
                worker.paused = True
                try:
                    with worker.lock:
                        yield worker.can_client, None
                finally:
                    worker.paused = False
                return

            prev_fast = worker.fast_mode
            prev_adapter = worker.adapter_type
            prev_proto = worker.protocol_pref
            was_logging = worker.is_logging
            log_path = self.active_log_name
            worker.stop()
            worker.join(timeout=1.5)
            self.worker = None

            def _restore_worker():
                new_w = TelemetryWorker(
                    self.data_queue,
                    fast_mode=prev_fast,
                    adapter_type=prev_adapter,
                    protocol_pref=prev_proto,
                )
                if was_logging and log_path:
                    try:
                        new_w.start_logging(log_path, append=True)
                    except Exception:
                        pass
                self.worker = new_w
                new_w.start()

            adapter = get_adapter(adapter_type)
            ok, err = adapter.connect("CAN")
            if not ok:
                _restore_worker()
                yield None, err
                return
            try:
                yield ToyotaCANClient(adapter), None
            finally:
                adapter.disconnect()
                _restore_worker()
            return

        adapter = get_adapter(adapter_type)
        ok, err = adapter.connect("CAN")
        if not ok:
            yield None, err
            return
        try:
            yield ToyotaCANClient(adapter), None
        finally:
            adapter.disconnect()

    def update_connection_ui(self, state):
        self.connection_state = state
        if state == "CONNECTING":
            self.lbl_status_pill.configure(text=t("status_connecting"), fg="#60a5fa", bg="#172554")
            self.btn_connect.configure(state=tk.DISABLED)
            self.btn_disconnect.configure(state=tk.NORMAL)
        elif state == "PROBING":
            self.lbl_status_pill.configure(text=t("status_probing"), fg="#a78bfa", bg="#2e1065")
            self.btn_connect.configure(state=tk.DISABLED)
            self.btn_disconnect.configure(state=tk.NORMAL)
        elif state == "RECONNECTING":
            self.lbl_status_pill.configure(text=t("status_reconnecting"), fg="#fbbf24", bg="#451a03")
            self.btn_connect.configure(state=tk.DISABLED)
            self.btn_disconnect.configure(state=tk.NORMAL)
        elif state == "DISCONNECTED" or not state:
            self.lbl_status_pill.configure(text=t("status_disconnected"), fg="#f87171", bg="#331010")
            self.btn_connect.configure(state=tk.NORMAL)
            self.btn_disconnect.configure(state=tk.DISABLED)
            self._update_adapter_status_ui()
        else:
            self.lbl_status_pill.configure(text=t("status_hardware"), fg="#34d399", bg="#064e3b")
            self.btn_connect.configure(state=tk.DISABLED)
            self.btn_disconnect.configure(state=tk.NORMAL)
            self._update_adapter_status_ui()

    def toggle_fast_mode(self):
        fast = bool(self.fast_var.get())
        worker = self.worker
        if worker and worker.is_logging:
            # One log file, one mode: the checkbox is disabled while logging, this is the backstop
            self.fast_var.set(bool(worker.fast_mode))
            return
        log.info("Polling mode set to %s", "FAST" if fast else "FULL")
        if worker:
            worker.set_fast_mode(fast)
        if fast:
            # Speed is not polled in FAST mode: drop its card right away
            self._optional_kpis["speed_kmh"]["missing"] = self.KPI_HIDE_AFTER_MISSING
            self._set_optional_kpi_visible("speed_kmh", False)

    def _sync_logging_controls(self):
        """Log button text and FAST checkbox state follow the worker's logging state."""
        logging_now = bool(self.worker and self.worker.is_logging)
        self.btn_log.configure(text=t("btn_log_stop") if logging_now else t("btn_log_start"),
                               bg="#b91c1c" if logging_now else "#0284c7")
        self.chk_fast.configure(state=tk.DISABLED if logging_now else tk.NORMAL)

    def show_mode_info_dialog(self):
        """Explain FAST vs FULL logging mode so the user can pick deliberately."""
        dlg = tk.Toplevel(self)
        dlg.title(t("mode_info_title"))
        dlg.configure(bg="#090d16")
        dlg.transient(self)
        dlg.resizable(False, False)

        body = tk.Frame(dlg, bg="#090d16", padx=16, pady=14)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(body, text=t("mode_info_title"), font=("Segoe UI", 13, "bold"),
                 fg="#38bdf8", bg="#090d16", anchor="w").pack(fill=tk.X)
        tk.Label(body, text=t("mode_info_intro"), font=("Segoe UI", 9), fg="#cbd5e1", bg="#090d16",
                 wraplength=780, justify=tk.LEFT, anchor="w").pack(fill=tk.X, pady=(6, 12))

        table = tk.Frame(body, bg="#131e32", padx=1, pady=1)
        table.pack(fill=tk.BOTH, expand=True)
        table.columnconfigure(0, weight=0, minsize=170)
        table.columnconfigure(1, weight=1, uniform="mode")
        table.columnconfigure(2, weight=1, uniform="mode")

        headers = (t("mode_info_col_feat"), t("mode_info_col_fast"), t("mode_info_col_full"))
        header_colors = ("#94a3b8", "#34d399", "#60a5fa")
        for col, (txt, colr) in enumerate(zip(headers, header_colors)):
            tk.Label(table, text=txt, font=("Segoe UI", 9, "bold"), fg=colr, bg="#0d1527",
                     padx=8, pady=6, anchor="w").grid(row=0, column=col, sticky="nsew", padx=1, pady=1)

        rows = (
            ("mode_info_r_rate", "mode_info_v_rate_fast", "mode_info_v_rate_full"),
            ("mode_info_r_logged", "mode_info_v_logged_fast", "mode_info_v_logged_full"),
            ("mode_info_r_ect", "mode_info_v_ect_fast", "mode_info_v_ect_full"),
            ("mode_info_r_enh", "mode_info_v_enh_fast", "mode_info_v_enh_full"),
            ("mode_info_r_best", "mode_info_v_best_fast", "mode_info_v_best_full"),
        )
        for r, (k_feat, k_fast, k_full) in enumerate(rows, start=1):
            row_bg = "#131e32" if r % 2 else "#0f1a2b"
            tk.Label(table, text=t(k_feat), font=("Segoe UI", 9, "bold"), fg="#e2e8f0", bg=row_bg,
                     padx=8, pady=5, anchor="w", justify=tk.LEFT).grid(row=r, column=0, sticky="nsew", padx=1, pady=1)
            tk.Label(table, text=t(k_fast), font=("Segoe UI", 9), fg="#a7f3d0", bg=row_bg,
                     padx=8, pady=5, anchor="w", justify=tk.LEFT, wraplength=280).grid(
                         row=r, column=1, sticky="nsew", padx=1, pady=1)
            tk.Label(table, text=t(k_full), font=("Segoe UI", 9), fg="#bfdbfe", bg=row_bg,
                     padx=8, pady=5, anchor="w", justify=tk.LEFT, wraplength=280).grid(
                         row=r, column=2, sticky="nsew", padx=1, pady=1)

        btn_close = tk.Button(body, text=t("mode_info_close"), font=("Segoe UI", 9, "bold"),
                              bg="#0284c7", fg="#ffffff", activebackground="#0ea5e9", activeforeground="#ffffff",
                              padx=18, pady=4, relief="flat", cursor="hand2", command=dlg.destroy)
        btn_close.pack(anchor="e", pady=(12, 0))
        self.apply_hover(btn_close, "#0284c7", "#0ea5e9")

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        px = self.winfo_rootx() + max(0, (self.winfo_width() - w) // 2)
        py = self.winfo_rooty() + max(0, (self.winfo_height() - h) // 3)
        dlg.geometry(f"{w}x{h}+{px}+{py}")
        dlg.grab_set()
        dlg.focus_set()

    def _is_ready_for_logging(self, state=None) -> bool:
        """Return True when hardware telemetry is online (K-Line or CAN) and ready to log."""
        cur = getattr(self, "connection_state", None) if state is None else state
        return bool(self.worker and self.worker.is_alive()) and cur not in (
            None, "", "CONNECTING", "PROBING", "RECONNECTING", "DISCONNECTED"
        )

    def _start_logging_session(self, resume: bool = False):
        """Start CSV logging for the active worker and update UI controls.

        ``resume=True`` (used by "always log") appends to the previous file after
        a reconnect instead of creating a brand-new CSV for every reconnect.
        """
        if not self.worker or not self.worker.is_alive() or self.worker.is_logging:
            return
        prefix = "FAST" if self.fast_var.get() else "FULL"
        out_dir = get_data_subdir("logs")
        v_slug = self.get_vehicle_slug()
        prev_name = getattr(self, "active_log_name", "") or ""
        append = bool(resume and prev_name and os.path.isfile(prev_name))
        if append:
            fname = prev_name
        else:
            ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            fname = os.path.join(out_dir, f"{v_slug}_{prefix}_{ts_str}.csv")
        try:
            os.makedirs(out_dir, exist_ok=True)
            self.worker.start_logging(fname, append=append)
        except (OSError, ValueError) as err:
            log.error("Could not start CSV logging (%s): %s", fname, err)
            messagebox.showerror(t("log_error_title"), t("log_error_start", err=str(err)))
            return
        self.active_log_name = fname
        log.info("Logging started: %s (mode=%s, append=%s)", os.path.basename(fname), prefix, append)
        self._sync_logging_controls()
        self.lbl_log_state.configure(text=t("log_active", name=os.path.basename(fname)), fg="#34d399")

    def on_toggle_always_log(self):
        """Persist 'always log when connected' preference and start immediately if already online."""
        always_log = bool(getattr(self, "always_log_var", None) and self.always_log_var.get())
        set_app_pref("always_log_when_connected", always_log)
        log.info("Always log when connected set to %s", always_log)
        if always_log and not getattr(self.worker, "is_logging", False) and self._is_ready_for_logging():
            self._start_logging_session()

    def toggle_logging(self):
        if not self.worker or not self.worker.is_alive():
            messagebox.showwarning("Warning" if get_language() == "en" else "Προειδοποίηση",
                                   "Connect to hardware before starting logging." if get_language() == "en" else "Συνδεθείτε πρώτα με το καλώδιο πριν ξεκινήσετε καταγραφή.")
            return

        if not self.worker.is_logging:
            if not self._is_ready_for_logging():
                messagebox.showinfo("Info" if get_language() == "en" else "Πληροφορία", t("log_need_connection"))
                return
            self._start_logging_session()
        else:
            self.worker.stop_logging()
            log.info("Logging stopped: %s", os.path.basename(getattr(self, "active_log_name", "") or ""))
            self._sync_logging_controls()
            self.lbl_log_state.configure(text=t("log_saved"), fg="#94a3b8")

    def reset_stats(self):
        self.v_min = 99.0
        self.v_max = 0.0
        self.rpm_max = 0
        self.maf_max = 0.0
        self.adv_min = 99.0
        self.adv_max = -99.0
        self.last_adv = None
        self.sample_count = 0
        self.history_volt.clear()
        self.history_rpm.clear()
        self.history_trim.clear()

    # ─────────────────────────────────────────────────────────────────────────
    # PERIODIC TELEMETRY CONSUMPTION & OSCILLOSCOPE DRAWING
    # ─────────────────────────────────────────────────────────────────────────
    def poll_telemetry(self):
        try:
            self._drain_telemetry_queue()
            self.draw_oscilloscopes()
        except Exception:
            # Never let one bad sample kill the UI loop for the rest of the session.
            log.exception("Telemetry UI update failed")
        finally:
            try:
                self.after(40, self.poll_telemetry)
            except tk.TclError:
                pass  # Window is being destroyed

    def _drain_telemetry_queue(self):
        while not self.data_queue.empty():
            msg = self.data_queue.get_nowait()
            if "status" in msg:
                mode = msg.get("mode", "CONNECTED")
                self.update_connection_ui(mode)
                if mode == "RECONNECTING":
                    self.lbl_status_msg.configure(text=t("status_reconnecting_msg"))
                elif mode == "PROBING":
                    self.lbl_status_msg.configure(text=t("status_probing_msg"))
                else:
                    hint = t("status_probe_hint") if (mode == "HARDWARE" and getattr(self, "_probe_hint_pending", False)) else ""
                    self.lbl_status_msg.configure(text=t("status_connected", mode=mode) + hint)
                    if (self._is_ready_for_logging(mode)
                            and getattr(self, "always_log_var", None) and self.always_log_var.get()):
                        self._start_logging_session(resume=True)
            elif "capabilities" in msg:
                caps = msg["capabilities"]
                self._probe_hint_pending = False
                vin_cur = self.active_vehicle.get("vin", "")
                self.vehicle_registry.save_capabilities(caps, vin=vin_cur)
                self.active_vehicle = self.vehicle_registry.get_active()

                proto = caps.get("enhanced_protocol") or "OBD-II only"
                m21 = "OK" if caps.get("mode21_supported") else "N/A"
                m30 = "OK" if caps.get("mode30_supported") else "N/A"
                self.lbl_status_msg.configure(
                    text=t("status_probe_done", veh=self.get_vehicle_name(), proto=proto, m21=m21, m30=m30)
                )
            elif "log_error" in msg:
                self._sync_logging_controls()
                if hasattr(self, "lbl_log_state"):
                    self.lbl_log_state.configure(text=t("log_error", err=msg["log_error"]), fg="#f87171")
            elif "error" in msg:
                worker = self.worker
                if worker:
                    try:
                        worker.stop_logging()
                    except Exception:
                        log.exception("Could not close log after worker error")
                self._sync_logging_controls()
                self.update_connection_ui("DISCONNECTED")
                self.lbl_status_msg.configure(text=msg["error"])
                messagebox.showerror("Σφάλμα J2534", msg["error"])
            else:
                self.process_sample(msg)

    def process_sample(self, s):
        self.sample_count += 1
        self._track_optional_kpis(s)
        pid_ef = s.get("pid_ef")
        if pid_ef and pid_ef != getattr(self, "_last_e12_ef_raw", None):
            self._update_e12_ef_badges(pid_ef)

        # 1. Voltage
        volt = s.get("ecu_volt")
        if isinstance(volt, (int, float)):
            self.v_min = min(self.v_min, volt)
            self.v_max = max(self.v_max, volt)
            if volt < 12.0:
                col = "#f87171"
                sub_txt = t("volt_sag_sub")
                self.card_volt["frame"].configure(highlightbackground="#ef4444")
                self.card_volt["accent"].configure(bg="#ef4444")
            elif volt < 13.2:
                col = "#fbbf24"
                sub_txt = f"Min: {self.v_min:.2f}V | Max: {self.v_max:.2f}V"
                self.card_volt["frame"].configure(highlightbackground="#223554")
                self.card_volt["accent"].configure(bg="#fbbf24")
            else:
                col = "#38bdf8"
                sub_txt = f"Min: {self.v_min:.2f}V | Max: {self.v_max:.2f}V"
                self.card_volt["frame"].configure(highlightbackground="#223554")
                self.card_volt["accent"].configure(bg="#38bdf8")

            if self.v_min == 12.0 and self.v_max == 12.0:
                # Only the exact 12.0 V has been seen so far: clone cables report this fixed value
                sub_txt = t("volt_stub_sub")
            self.card_volt["val"].configure(text=f"{volt:.2f} V", fg=col)
            self.card_volt["sub"].configure(text=sub_txt, fg="#f87171" if volt < 12.0 else "#64748b")
            self.history_volt.append(volt)
            if len(self.history_volt) > self.max_history:
                self.history_volt.pop(0)
        elif self.v_min == 12.0 and self.v_max == 12.0 and volt == "":
            self.card_volt["val"].configure(text="N/A", fg="#94a3b8")
            self.card_volt["sub"].configure(text="Clone READ_VBATT (12.0V stub)", fg="#94a3b8")
            self.card_volt["frame"].configure(highlightbackground="#223554")
            self.card_volt["accent"].configure(bg="#475569")

        # 2. RPM
        rpm = s.get("rpm")
        if isinstance(rpm, (int, float)):
            self.rpm_max = max(self.rpm_max, int(rpm))
            if int(rpm) > 6000:
                r_col = "#ef4444"
                self.card_rpm["frame"].configure(highlightbackground="#ef4444")
                self.card_rpm["accent"].configure(bg="#ef4444")
            elif int(rpm) > 4500:
                r_col = "#fbbf24"
                self.card_rpm["frame"].configure(highlightbackground="#223554")
                self.card_rpm["accent"].configure(bg="#fbbf24")
            else:
                r_col = "#34d399"
                self.card_rpm["frame"].configure(highlightbackground="#223554")
                self.card_rpm["accent"].configure(bg="#34d399")

            self.card_rpm["val"].configure(text=f"{int(rpm):,}", fg=r_col)
            self.card_rpm["sub"].configure(text=f"Max: {self.rpm_max:,} RPM")
            self.history_rpm.append(int(rpm))
            if len(self.history_rpm) > self.max_history:
                self.history_rpm.pop(0)

        # 3. Speed
        spd = s.get("speed_kmh")
        if isinstance(spd, (int, float)):
            self.card_spd["val"].configure(text=f"{int(spd)} km/h")

        # 4. Fuel Trims
        stft = s.get("stft_pct")
        ltft = s.get("ltft_pct")
        if isinstance(ltft, (int, float)):
            self.last_known_ltft = ltft
        ltft_val = ltft if isinstance(ltft, (int, float)) else self.last_known_ltft

        if isinstance(stft, (int, float)):
            total_trim = round(stft + (ltft_val if isinstance(ltft_val, (int, float)) else 0.0), 1)
            if abs(total_trim) >= 15.0:
                t_col = "#f87171"
                self.card_trim["frame"].configure(highlightbackground="#ef4444")
                self.card_trim["accent"].configure(bg="#ef4444")
            elif abs(total_trim) >= 10.0:
                t_col = "#fbbf24"
                self.card_trim["frame"].configure(highlightbackground="#223554")
                self.card_trim["accent"].configure(bg="#fbbf24")
            else:
                t_col = "#34d399"
                self.card_trim["frame"].configure(highlightbackground="#223554")
                self.card_trim["accent"].configure(bg="#34d399")

            self.card_trim["val"].configure(text=f"{total_trim:+.1f} %", fg=t_col)
            self.card_trim["sub"].configure(text=f"STFT: {stft:+.1f}% | LTFT: {ltft_val:+.1f}%")
            self.history_trim.append(total_trim)
            if len(self.history_trim) > self.max_history:
                self.history_trim.pop(0)

        # 5. MAF
        maf = s.get("maf_gs")
        if isinstance(maf, (int, float)):
            self.maf_max = max(self.maf_max, maf)
            self.card_maf["val"].configure(text=f"{maf:.2f} g/s")
            self.card_maf["sub"].configure(text=f"Max: {self.maf_max:.2f} g/s")

        # 6. Coolant (ECT)
        ect = s.get("coolant_c")
        if isinstance(ect, (int, float)):
            if ect > 98:
                e_col = "#f87171"
                self.card_ect["frame"].configure(highlightbackground="#ef4444")
                self.card_ect["accent"].configure(bg="#ef4444")
            elif ect < 70:
                e_col = "#60a5fa"
                self.card_ect["frame"].configure(highlightbackground="#223554")
                self.card_ect["accent"].configure(bg="#60a5fa")
            else:
                e_col = "#34d399"
                self.card_ect["frame"].configure(highlightbackground="#223554")
                self.card_ect["accent"].configure(bg="#34d399")

            self.card_ect["val"].configure(text=f"{int(ect)} °C", fg=e_col)

        # 7. Ignition Advance (0x0E)
        adv = s.get("ign_adv")
        if isinstance(adv, (int, float)):
            self.last_adv = adv
            self.adv_min = min(self.adv_min, adv)
            self.adv_max = max(self.adv_max, adv)
            if adv < 0:
                a_col = "#f87171"
                self.card_adv["frame"].configure(highlightbackground="#ef4444")
                self.card_adv["accent"].configure(bg="#ef4444")
            else:
                a_col = "#fbbf24"
                self.card_adv["frame"].configure(highlightbackground="#223554")
                self.card_adv["accent"].configure(bg="#f59e0b")
            self.card_adv["val"].configure(text=f"{adv:+.1f} °", fg=a_col)
            self.card_adv["sub"].configure(text=f"Min: {self.adv_min:.1f} | Max: {self.adv_max:.1f}°")

        self.lbl_samples_stat.configure(text=t("samples_count", count=self.sample_count))

    def draw_oscilloscopes(self):
        # 1. Voltage Strip Chart
        w = self.cv_volt.winfo_width()
        h = self.cv_volt.winfo_height()
        if w > 20 and h > 20:
            self.cv_volt.delete("all")

            # Grid lines
            for grid_v in (11.0, 12.0, 13.0, 13.5, 14.0, 15.0):
                y = h - int(((grid_v - 10.0) / 6.0) * h)
                if grid_v == 12.0:
                    col = "#ef4444"
                    dash = (3, 3)
                    txt = "12.0V Low Voltage"
                elif grid_v == 13.5:
                    col = "#0284c7"
                    dash = (2, 4)
                    txt = "13.5V Alternator Charge"
                else:
                    col = "#142036"
                    dash = ()
                    txt = f"{grid_v:.1f}V"

                self.cv_volt.create_line(0, y, w, y, fill=col, dash=dash)
                self.cv_volt.create_text(w - 70 if grid_v in (12.0, 13.5) else w - 30, y - 6,
                                         text=txt, fill="#ef4444" if grid_v == 12.0 else ("#38bdf8" if grid_v == 13.5 else "#64748b"),
                                         font=("Segoe UI", 7, "bold" if grid_v in (12.0, 13.5) else "normal"))

            # Voltage curve
            if len(self.history_volt) > 1:
                pts = []
                dx = w / max(len(self.history_volt) - 1, 1)
                for i, v in enumerate(self.history_volt):
                    x = int(i * dx)
                    y = h - int(((v - 10.0) / 6.0) * h)
                    y = max(2, min(h - 2, y))
                    pts.extend([x, y])
                self.cv_volt.create_line(pts, fill="#38bdf8", width=2, smooth=True)

                # Glowing head point
                lx, ly = pts[-2], pts[-1]
                self.cv_volt.create_oval(lx - 4, ly - 4, lx + 4, ly + 4, fill="#38bdf8", outline="#ffffff", width=1)

            # Top HUD readout box
            latest_v = self.history_volt[-1] if self.history_volt else 0.0
            v_hud_txt = f"VOLTAGE HUD  |  LIVE: {latest_v:.2f}V  |  MIN: {self.v_min:.2f}V  |  MAX: {self.v_max:.2f}V"
            self.cv_volt.create_rectangle(8, 6, 290, 24, fill="#0d1527", outline="#1e293b")
            self.cv_volt.create_text(12, 15, text=v_hud_txt, fill="#38bdf8", font=("Consolas", 8, "bold"), anchor="w")

        # 2. RPM & Trim Dynamic Chart
        w2 = self.cv_dyn.winfo_width()
        h2 = self.cv_dyn.winfo_height()
        if w2 > 20 and h2 > 20:
            self.cv_dyn.delete("all")

            # Center zero line for Fuel Trim
            y_zero = int(h2 / 2)
            self.cv_dyn.create_line(0, y_zero, w2, y_zero, fill="#334155")
            self.cv_dyn.create_text(w2 - 35, y_zero - 6, text="Trim 0%", fill="#64748b", font=("Segoe UI", 7))

            # Fuel Trim warning lines (+15% / -15%)
            y_p15 = y_zero - int((15.0 / 30.0) * (h2 / 2))
            y_m15 = y_zero - int((-15.0 / 30.0) * (h2 / 2))
            self.cv_dyn.create_line(0, y_p15, w2, y_p15, fill="#f59e0b", dash=(2, 4))
            self.cv_dyn.create_line(0, y_m15, w2, y_m15, fill="#f59e0b", dash=(2, 4))
            self.cv_dyn.create_text(w2 - 40, y_p15 - 6, text="+15%", fill="#fbbf24", font=("Segoe UI", 7))
            self.cv_dyn.create_text(w2 - 40, y_m15 - 6, text="-15%", fill="#fbbf24", font=("Segoe UI", 7))

            # Redline 6000 RPM marker
            y_red = h2 - int((6000.0 / 7000.0) * h2)
            self.cv_dyn.create_line(0, y_red, w2, y_red, fill="#ef4444", dash=(3, 3))
            self.cv_dyn.create_text(w2 - 60, y_red - 6, text="6000 RPM Redline", fill="#ef4444", font=("Segoe UI", 7, "bold"))

            # RPM Line (Scaled to 7000 RPM max)
            if len(self.history_rpm) > 1:
                pts_rpm = []
                dx2 = w2 / max(len(self.history_rpm) - 1, 1)
                for i, r in enumerate(self.history_rpm):
                    x = int(i * dx2)
                    y = h2 - int((r / 7000.0) * h2)
                    pts_rpm.extend([x, max(2, min(h2 - 2, y))])
                self.cv_dyn.create_line(pts_rpm, fill="#10b981", width=2, smooth=True)
                lrx, lry = pts_rpm[-2], pts_rpm[-1]
                self.cv_dyn.create_oval(lrx - 4, lry - 4, lrx + 4, lry + 4, fill="#10b981", outline="#ffffff", width=1)

            # Trim Line (±30% scale around center)
            if len(self.history_trim) > 1:
                pts_trim = []
                dx2 = w2 / max(len(self.history_trim) - 1, 1)
                for i, tr in enumerate(self.history_trim):
                    x = int(i * dx2)
                    y = y_zero - int((tr / 30.0) * (h2 / 2))
                    pts_trim.extend([x, max(2, min(h2 - 2, y))])
                self.cv_dyn.create_line(pts_trim, fill="#fbbf24", width=2, smooth=True)
                ltx, lty = pts_trim[-2], pts_trim[-1]
                self.cv_dyn.create_oval(ltx - 4, lty - 4, ltx + 4, lty + 4, fill="#fbbf24", outline="#ffffff", width=1)

            # Top HUD readout box
            latest_rpm = self.history_rpm[-1] if self.history_rpm else 0
            latest_trim = self.history_trim[-1] if self.history_trim else 0.0
            adv_hud = f"{self.last_adv:+.1f}°" if isinstance(self.last_adv, (int, float)) else "--°"
            dyn_hud_txt = f"RPM & TRIM HUD  |  RPM: {latest_rpm:,}  |  TRIM: {latest_trim:+.1f}%  |  ADV: {adv_hud}"
            self.cv_dyn.create_rectangle(8, 6, 375, 24, fill="#0d1527", outline="#1e293b")
            self.cv_dyn.create_text(12, 15, text=dyn_hud_txt, fill="#34d399", font=("Consolas", 8, "bold"), anchor="w")

    # ─────────────────────────────────────────────────────────────────────────
    # HEALTH CHECK (DTCS) LOGIC (Συμβατό με το ECU_TARGETS του toyota_dtc.py)
    # ─────────────────────────────────────────────────────────────────────────
    def _check_diag_busy(self) -> bool:
        """Prevent concurrent DTC scans, active tests, or Mode 21/22 scans from piling up on worker.lock."""
        if self._diag_busy:
            # A failed/never-completed diagnostic task must not block every later
            # diagnostic until restart: clear the flag if no hardware worker is alive.
            if self.worker is None or not self.worker.is_alive():
                log.warning("Clearing stale _diag_busy flag (hardware worker is not running)")
                self._diag_busy = False
                return False
            is_en = get_language() == "en"
            messagebox.showwarning(
                "Busy" if is_en else "Απασχολημένο",
                "A diagnostic command is already running. Please wait for it to finish."
                if is_en else
                "Εκτελείται ήδη διαγνωστική εντολή. Περιμένετε να ολοκληρωθεί."
            )
            return True
        return False

    def _release_diag_busy(self):
        """Idempotently clear the diagnostic-busy flag (safe to call from the UI thread)."""
        self._diag_busy = False

    @staticmethod
    def _parse_uds19_dtcs(payload: bytes) -> list:
        """Decode UDS 0x19 0x02 response [0x59, 0x02, mask, b1, b2, b3, status, ...]."""
        dtcs = []
        if not payload or len(payload) < 7 or payload[0] != 0x59 or payload[1] != 0x02:
            return dtcs
        body = payload[3:]
        for i in range(0, len(body) - 3, 4):
            code = decode_dtc(body[i], body[i + 1])
            if code and code not in dtcs:
                dtcs.append(code)
        return dtcs

    def _scan_can_dtcs(self, can_client) -> dict:
        """Scan 5 Toyota ECUs over CAN using OBD Mode 03/07 and UDS 0x19 0x02."""
        from toyota_can import (
            CAN_ADDR_ENGINE, CAN_ADDR_EPS_EMPS, CAN_ADDR_ABS_VSC,
            CAN_ADDR_AIRBAG_SRS, CAN_RESPONSE_OFFSET,
        )
        results = {"EFI": None, "EMPS": None, "ABS": None, "SRS": None, "IMMO": None}
        targets = [
            ("EFI", CAN_ADDR_ENGINE, True),
            ("EMPS", CAN_ADDR_EPS_EMPS, False),
            ("ABS", CAN_ADDR_ABS_VSC, False),
            ("SRS", CAN_ADDR_AIRBAG_SRS, False),
        ]
        for key, tx_id, is_obd in targets:
            found = []
            responded = False
            rx_id = tx_id + CAN_RESPONSE_OFFSET
            if is_obd:
                for sid, pos in ((0x03, 0x43), (0x07, 0x47)):
                    if can_client.send_raw_isotp(tx_id, bytes([sid])):
                        rx = can_client.recv_raw_isotp(rx_id, timeout_ms=250)
                        if rx and len(rx) >= 2 and rx[0] == pos and len(rx) >= 2 + 2 * rx[1]:
                            responded = True
                            for c in parse_mode03_dtcs(rx[2:2 + 2 * rx[1]]):
                                if c not in found:
                                    found.append(c)
            if can_client.send_raw_isotp(tx_id, bytes([0x19, 0x02, 0xFF])):
                rx = can_client.recv_raw_isotp(rx_id, timeout_ms=250)
                if rx and rx[0] == 0x59:
                    responded = True
                    for c in self._parse_uds19_dtcs(rx):
                        if c not in found:
                            found.append(c)
            if not found and can_client.send_raw_isotp(tx_id, bytes([0x13, 0x00])):
                rx = can_client.recv_raw_isotp(rx_id, timeout_ms=200)
                if rx and rx[0] == 0x53:
                    responded = True
                    for c in parse_kwp13_dtcs(list(rx[1:])):
                        if c not in found:
                            found.append(c)
            results[key] = found if responded else None
        return results

    def _clear_can_dtcs(self, can_client, results):
        """Clear DTCs across CAN ECUs using OBD Mode 04 and UDS 0x14."""
        from toyota_can import (
            CAN_ADDR_ENGINE, CAN_ADDR_EPS_EMPS, CAN_ADDR_ABS_VSC,
            CAN_ADDR_AIRBAG_SRS, CAN_RESPONSE_OFFSET,
        )
        clear_group = bytes.fromhex("14 FF FF FF")
        for key, tx_id, requests in (
            ("ENGINE", CAN_ADDR_ENGINE, (b"\x04", clear_group)),
            ("EMPS", CAN_ADDR_EPS_EMPS, (clear_group,)),
            ("ABS", CAN_ADDR_ABS_VSC, (clear_group,)),
            ("SRS", CAN_ADDR_AIRBAG_SRS, (clear_group,)),
        ):
            results[key] = "unconfirmed"
            for request in requests:
                if not can_client.send_raw_isotp(tx_id, request):
                    continue
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    reply = can_client.recv_raw_isotp(tx_id + CAN_RESPONSE_OFFSET, timeout_ms=250)
                    if not reply:
                        break
                    if reply[0] == request[0] + 0x40:
                        results[key] = "ack"
                        break
                    if len(reply) >= 3 and reply[:2] == bytes([0x7F, request[0]]):
                        if reply[2] == 0x78:
                            continue
                        if results[key] != "ack":
                            results[key] = "rejected"
                        break

    def on_run_dtc_scan(self):
        is_en = get_language() == "en"
        if not self.worker or not self.worker.is_alive():
            messagebox.showwarning(
                "Hardware Required" if is_en else "Απαιτείται Σύνδεση Hardware",
                "Connect to the vehicle hardware first before running a Health Check."
                if is_en else
                "Συνδεθείτε πρώτα με το καλώδιο στο όχημα πριν εκτελέσετε Health Check."
            )
            return
        if self._check_diag_busy():
            return
        self._diag_busy = True

        self.btn_scan_dtc.configure(state=tk.DISABLED)
        self.lbl_status_msg.configure(text=t("dtc_scanning_status"))

        for item in self.tree_dtc.get_children():
            self.tree_dtc.delete(item)

        def task():
            key_map = {
                "ENGINE": "EFI",
                "EMPS": "EMPS",
                "ABS": "ABS",
                "SRS": "SRS",
                "IMMOBILISER": "IMMO",
            }

            results = {"EFI": None, "EMPS": None, "ABS": None, "SRS": None, "IMMO": None}
            worker = self.worker
            was_paused = getattr(worker, "paused", False)
            if worker is not None:
                worker.paused = True
            registered_user = False
            dropped_obd_ch = False
            drv = None
            dev = None
            ch = None
            try:
                can_client = None
                with worker.lock:
                    can_client = worker.can_client
                    if can_client is not None:
                        results = self._scan_can_dtcs(can_client)
                    else:
                        ch = worker.ch_id
                        drv = worker.j2534
                        dev = worker.dev_id
                        if drv and dev and getattr(dev, "value", 0) and worker.running:
                            worker._external_dev_users += 1
                            registered_user = True

                if can_client is None and registered_user and worker.running:
                    if ch and getattr(ch, "value", 0):
                        try:
                            drv.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                        except Exception:
                            pass
                        # 1. MIL / readiness status on Engine (10400 baud / 5-Baud Init)
                        mil_resp = send_raw_command(
                            drv, ch, [0x68, 0x6A, 0xF1, 0x01, 0x01], [0x41, 0x01], retries=2
                        )
                        if mil_resp and len(mil_resp) >= 4:
                            mil_on = bool(mil_resp[0] & 0x80)
                            dtc_count = mil_resp[0] & 0x7F
                            log.info("Health Check MIL status: on=%s, EFI DTC count=%d", mil_on, dtc_count)

                        # 2. ISO 9141-2 targets (EFI 0x6A/0xEA, IMMO 0x54/0xA5, fallbacks)
                        claimed_addrs = set()
                        for ecu_name, addrs, desc in ECU_TARGETS:
                            if not worker.running:
                                break
                            short_k = next((v for prefix, v in key_map.items() if ecu_name.startswith(prefix)), ecu_name[:4])
                            dtcs = scan_single_ecu(drv, ch, ecu_name, addrs, claimed_addrs=claimed_addrs)
                            results[short_k] = dtcs
                        try:
                            drv.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                        except Exception:
                            pass

                    # 3. KWP2000 9600-baud FastInit ECUs (EMPS 0x32, ABS 0x29, SRS 0x58) that did not answer on ISO9141
                    pending_fast = [(sk, addr, baud) for sk, addr, baud in FAST_INIT_TARGETS if results.get(sk) is None]
                    if pending_fast and worker.running:
                        if ch and getattr(ch, "value", 0):
                            try:
                                send_raw_command(drv, ch, [0x68, 0x6A, 0xF1, 0x82], [0xC2], retries=1, timeout_ms=150)
                            except Exception:
                                pass
                            try:
                                drv.PassThruDisconnect(ch)
                            except Exception:
                                pass
                            with worker.lock:
                                if worker.j2534 is drv:
                                    worker.ch_id = None
                            dropped_obd_ch = True
                            time.sleep(0.15)

                        for sk, addr, baud in pending_fast:
                            if not worker.running:
                                break
                            codes = scan_fastinit_ecu(
                                drv, dev, sk, addr, baud=baud, stop_fn=lambda: not worker.running,
                            )
                            if codes is None:
                                if results.get(sk) is None:
                                    results[sk] = None
                            elif results.get(sk) is None:
                                results[sk] = list(codes)
                            else:
                                for c in codes:
                                    if c not in results[sk]:
                                        results[sk].append(c)
                            time.sleep(0.12)
            except Exception:
                log.exception("DTC scan failed")
            finally:
                try:
                    if dropped_obd_ch and drv and (worker.dev_id or dev) and worker.running:
                        use_dev = worker.dev_id if worker.dev_id and getattr(worker.dev_id, "value", 0) else dev
                        try:
                            new_ch, _ = worker._connect_kline_channel(drv, use_dev, attempts=3, idle_first=False)
                            with worker.lock:
                                if worker.running and worker.j2534 is drv and new_ch:
                                    worker.ch_id = new_ch
                        except Exception:
                            log.exception("Failed to reconnect K-Line after DTC scan")
                    if registered_user:
                        with worker.lock:
                            worker._external_dev_users = max(0, worker._external_dev_users - 1)
                            if not worker.running and worker._external_dev_users == 0 and not worker.adapter:
                                worker._close_j2534_handles_locked()
                    if worker is not None:
                        worker.paused = was_paused
                finally:
                    # Always report back (and clear the busy flag), even if cleanup failed.
                    self.call_in_main(lambda: self.finish_dtc_scan(results))

        threading.Thread(target=task, daemon=True).start()

    def finish_dtc_scan(self, results):
        self._release_diag_busy()
        self.btn_scan_dtc.configure(state=tk.NORMAL)
        total_dtcs = 0
        responded_ecus = 0

        for k, card in self.ecu_cards.items():
            dtcs = results.get(k)
            if dtcs is None:
                card["status"].configure(text=t("ecu_no_resp"), fg="#94a3b8")
                card["count"].configure(text=t("ecu_no_resp_sub"), fg="#64748b")
                card["frame"].configure(highlightbackground="#223554")
                if "accent" in card:
                    card["accent"].configure(bg="#475569")
            elif dtcs:
                responded_ecus += 1
                total_dtcs += len(dtcs)
                card["status"].configure(text=t("ecu_fault"), fg="#f87171")
                card["count"].configure(text=t("ecu_cnt_n", n=len(dtcs)), fg="#f87171")
                card["frame"].configure(highlightbackground="#ef4444")
                if "accent" in card:
                    card["accent"].configure(bg="#ef4444")
                for d in dtcs:
                    desc_tuple = DTC_DATABASE.get(d, ("Unknown Toyota DTC", "No guideline available"))
                    tag = "odd" if len(self.tree_dtc.get_children()) % 2 == 1 else "even"
                    self.tree_dtc.insert("", tk.END, values=(k, d, desc_tuple[0]), tags=(tag,))
            else:
                responded_ecus += 1
                card["status"].configure(text=t("ecu_ok"), fg="#34d399")
                card["count"].configure(text=t("ecu_cnt_zero"), fg="#64748b")
                card["frame"].configure(highlightbackground="#223554")
                if "accent" in card:
                    card["accent"].configure(bg="#10b981")

        if total_dtcs > 0:
            self.lbl_status_msg.configure(text=t("dtc_done_faults", n=total_dtcs))
        elif responded_ecus == 0:
            self.lbl_status_msg.configure(text=t("dtc_done_no_resp"))
        else:
            self.lbl_status_msg.configure(text=t("dtc_done_clean"))

    def on_dtc_selected(self, event):
        sel = self.tree_dtc.selection()
        if not sel:
            return
        item = self.tree_dtc.item(sel[0])
        code = item["values"][1]
        ecu = item["values"][0]

        entry = DTC_DATABASE.get(code, ("Unknown DTC", "Δεν υπάρχουν πρόσθετες πληροφορίες."))
        details = f"ΚΩΔΙΚΟΣ ΒΛΑΒΗΣ: {code}\n"
        details += f"ΕΓΚΕΦΑΛΟΣ: {ecu}\n"
        details += f"ΠΕΡΙΓΡΑΦΗ: {entry[0]}\n"
        details += "=" * 46 + "\n\n"
        details += f"ΤΕΧΝΙΚΗ ΟΔΗΓΙΑ TOYOTA:\n{entry[1]}\n"

        self.txt_dtc_details.configure(state=tk.NORMAL)
        self.txt_dtc_details.delete("1.0", tk.END)
        self.txt_dtc_details.insert(tk.END, details)
        self.txt_dtc_details.configure(state=tk.DISABLED)

    def on_run_dtc_clear(self):
        is_en = get_language() == "en"
        worker = self.worker
        if not worker or not worker.is_alive():
            messagebox.showwarning(
                "Hardware Required" if is_en else "Απαιτείται Σύνδεση Hardware",
                "Connect to the vehicle hardware first before clearing DTCs."
                if is_en else
                "Συνδεθείτε πρώτα με το καλώδιο στο όχημα πριν διαγράψετε βλάβες."
            )
            return

        if not messagebox.askyesno(t("dtc_clear_confirm_t"), t("dtc_clear_confirm_m")):
            return
        if self._check_diag_busy():
            return
        self._diag_busy = True

        self.btn_clear_dtc.configure(state=tk.DISABLED)
        self.lbl_status_msg.configure(text=t("dtc_clearing_status"))

        def task():
            # Same pattern as on_run_dtc_scan: the J2534 calls run outside worker.lock (registered as an
            # external device user), so the GUI never waits on the lock while ECUs time out.
            was_paused = worker.paused
            worker.paused = True
            registered_user = False
            dropped_obd_ch = False
            claimed_addrs = set()
            drv = dev = ch = None
            results = {name.split()[0]: "skipped" for name, _, _ in ECU_TARGETS}
            try:
                can_client = None
                with worker.lock:
                    can_client = worker.can_client
                    if can_client is not None:
                        self._clear_can_dtcs(can_client, results)
                    else:
                        ch, drv, dev = worker.ch_id, worker.j2534, worker.dev_id
                        if drv and dev and getattr(dev, "value", 0) and worker.running:
                            worker._external_dev_users += 1
                            registered_user = True

                if can_client is None and registered_user and worker.running:
                    log.info("DTC Clear: start")
                    # 1. ISO 9141-2 ECUs on the live 0x33 session (Mode 04 and KWP 14 00 00)
                    if ch and getattr(ch, "value", 0):
                        try:
                            drv.PassThruIoctl(ch, CLEAR_RX_BUFFER, None, None)
                        except Exception:
                            pass
                        for ecu_name, addrs, _ in ECU_TARGETS:
                            if not worker.running:
                                break
                            key = ecu_name.split()[0]
                            results[key] = "unconfirmed"
                            for addr in addrs:
                                if addr in claimed_addrs:
                                    continue
                                rejections = []
                                for payload in ([0x04], [0x14, 0x00, 0x00]):
                                    answer = send_raw_command(drv, ch, [0x68, addr, 0xF1, *payload],
                                                              [payload[0] + 0x40], retries=1, timeout_ms=180,
                                                              on_rejection=rejections.append)
                                    if answer is not None:
                                        results[key] = "ack"
                                    elif rejections and results[key] != "ack":
                                        results[key] = "rejected"
                                if results[key] == "ack":
                                    claimed_addrs.add(addr)
                                    log.info("DTC Clear: %s acknowledged @ 0x%02X", ecu_name, addr)
                                    break

                    # 2. KWP2000 9600-baud FastInit ECUs (EMPS 0x32, ABS 0x29, SRS 0x58)
                    pending_fast = [(sk, addr, baud) for sk, addr, baud in FAST_INIT_TARGETS if results[sk] != "ack"]
                    if pending_fast and worker.running:
                        if ch and getattr(ch, "value", 0):
                            try:
                                send_raw_command(drv, ch, [0x68, 0x6A, 0xF1, 0x82], [0xC2], retries=1, timeout_ms=150)
                            except Exception:
                                pass
                            try:
                                drv.PassThruDisconnect(ch)
                            except Exception:
                                pass
                            with worker.lock:
                                if worker.j2534 is drv:
                                    worker.ch_id = None
                            dropped_obd_ch = True
                            time.sleep(0.15)
                        for sk, addr, baud in pending_fast:
                            if not worker.running:
                                break
                            rejections = []
                            if results[sk] == "skipped":
                                results[sk] = "unconfirmed"
                            if clear_fastinit_ecu(drv, dev, sk, addr, baud=baud, stop_fn=lambda: not worker.running,
                                                  on_rejection=rejections.append):
                                results[sk] = "ack"
                            elif rejections:
                                results[sk] = "rejected"
                            time.sleep(0.12)
            except Exception:
                log.exception("DTC clear failed")
            finally:
                try:
                    if dropped_obd_ch and drv and (worker.dev_id or dev) and worker.running:
                        use_dev = worker.dev_id if worker.dev_id and getattr(worker.dev_id, "value", 0) else dev
                        try:
                            new_ch, _ = worker._connect_kline_channel(drv, use_dev, attempts=3, idle_first=False)
                            with worker.lock:
                                if worker.running and worker.j2534 is drv and new_ch:
                                    worker.ch_id = new_ch
                        except Exception:
                            log.exception("Failed to reconnect K-Line after DTC clear")
                    if registered_user:
                        with worker.lock:
                            worker._external_dev_users = max(0, worker._external_dev_users - 1)
                            if not worker.running and worker._external_dev_users == 0 and not worker.adapter:
                                worker._close_j2534_handles_locked()
                    worker.paused = was_paused
                finally:
                    log.info("DTC clear results: %s", results)
                    # Always report back (and clear the busy flag), even if cleanup failed.
                    self.call_in_main(self.finish_dtc_clear, results)

        threading.Thread(target=task, daemon=True).start()

    def finish_dtc_clear(self, results):
        self._release_diag_busy()
        self.btn_clear_dtc.configure(state=tk.NORMAL)
        confirmed = sum(status == "ack" for status in results.values())
        attempted = sum(status != "skipped" for status in results.values())
        summary = t("dtc_clear_summary", confirmed=confirmed, attempted=attempted)
        self.lbl_status_msg.configure(text=summary)
        lines = [f"{ecu} — {t('dtc_clear_' + status)}" for ecu, status in results.items()]
        show = messagebox.showinfo if confirmed and confirmed == attempted else messagebox.showwarning
        show(t("dtc_clear_done_t"), summary + "\n\n" + "\n".join(lines))

    def on_export_dtc_report(self):
        items = self.tree_dtc.get_children()
        if not items:
            messagebox.showinfo("Ενημέρωση", "Δεν υπάρχουν καταγεγραμμένες βλάβες για εξαγωγή.")
            return

        out_path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text files", "*.txt")])
        if not out_path:
            return

        v_name = self.get_vehicle_name().upper()
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(f"{v_name} - ΔΙΑΓΝΩΣΤΙΚΗ ΕΚΘΕΣΗ HEALTH CHECK\n")
            f.write(f"Ημερομηνία: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("=" * 60 + "\n\n")
            for it in items:
                v = self.tree_dtc.item(it)["values"]
                entry = DTC_DATABASE.get(v[1], ("Unknown", "No details"))
                f.write(f"[{v[0]}] {v[1]} - {v[2]}\n")
                f.write(f"Οδηγία: {entry[1]}\n\n")
        messagebox.showinfo("Εξαγωγή", f"Η έκθεση αποθηκεύτηκε στο:\n{out_path}")

    # ─────────────────────────────────────────────────────────────────────────
    # ACTIVE TESTS LOGIC
    # ─────────────────────────────────────────────────────────────────────────
    def _active_tests_worker(self):
        """Return the worker if Active Tests can run on the current connection, else explain and return None."""
        is_en = get_language() == "en"
        worker = self.worker
        if not worker or not worker.is_alive():
            messagebox.showwarning(
                "Hardware Required" if is_en else "Απαιτείται Σύνδεση Hardware",
                "Connect to the vehicle hardware first before running active tests."
                if is_en else
                "Συνδεθείτε πρώτα με το καλώδιο στο όχημα πριν εκτελέσετε ενεργά τεστ."
            )
            return None
        if getattr(self, "connection_state", None) in ("CONNECTING", "PROBING", "RECONNECTING"):
            messagebox.showwarning(
                "Reconnecting" if is_en else "Επανασύνδεση K-Line",
                "K-Line is currently connecting or reconnecting. Wait until it shows Connected before running active tests."
                if is_en else
                "Η σύνδεση K-Line βρίσκεται σε εξέλιξη ή επανασύνδεση. Περιμένετε να συνδεθεί πριν τρέξετε ενεργά τεστ."
            )
            return None
        if worker.can_client is not None or not worker.j2534 or not getattr(worker.dev_id, "value", 0):
            messagebox.showinfo(
                "J2534 K-Line Required" if is_en else "Απαιτείται J2534 K-Line",
                "Active actuator tests (Mode 0x30) require a J2534 K-Line connection."
                if is_en else
                "Τα ενεργά τεστ (Mode 0x30) απαιτούν σύνδεση J2534 K-Line."
            )
            return None
        return worker

    def _act_log(self, msg, tag="info"):
        self.txt_active_log.insert(tk.END, f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n", tag)
        self.txt_active_log.see(tk.END)

    def _apply_e12_supported(self, ids):
        """Show the ECU's test list and enable only the buttons whose id it contains."""
        if not ids:
            return
        self._e12_supported_ids = list(ids)
        self.lbl_e12_supported.configure(
            text=t("act_e12_supported", ids=", ".join(f"0x{i:02X}" for i in ids)), fg="#34d399")
        for test in E12_ACTIVE_TESTS:
            btn = self._e12_test_buttons.get(test["key"])
            if btn is not None:
                btn.configure(state=tk.NORMAL if test["id"] in ids else tk.DISABLED)

    def _reset_e12_active_tests_ui(self):
        """Forget the ECU test list (disconnect / vehicle switch): label back to unknown, buttons enabled.

        Safe because every test reads the ECU list again before sending anything.
        """
        self._e12_supported_ids = None
        self._e12_stop_requested = False
        lbl = getattr(self, "lbl_e12_supported", None)
        if lbl is not None and lbl.winfo_exists():
            lbl.configure(text=t("act_e12_supported_unknown"), fg="#94a3b8")
        for btn in getattr(self, "_e12_test_buttons", {}).values():
            if btn is not None and btn.winfo_exists():
                btn.configure(state=tk.NORMAL)
        self._update_e12_ef_badges(None)

    def _update_e12_ef_badges(self, raw_bytes):
        """Show PID 01 EF (A/C, fuel pump, EVAP VSV) on the Active Tests card and the Telemetry toolbar.

        None clears the badges and hides the Telemetry ones (disconnect, or an ECU without 01 EF).
        """
        self._last_e12_ef_raw = list(raw_bytes) if raw_bytes else None
        decoded = decode_e12_pid_ef(raw_bytes)
        lbl_raw = getattr(self, "lbl_e12_ef_raw", None)
        if lbl_raw is not None and lbl_raw.winfo_exists():
            if decoded:
                lbl_raw.configure(text="[" + " ".join(f"{b:02X}" for b in decoded["raw"]) + "]", fg="#38bdf8")
            else:
                lbl_raw.configure(text="[-- -- --]", fg="#64748b")

        tel_box = getattr(self, "_tel_ef_box", None)
        if tel_box is not None and tel_box.winfo_exists():
            if decoded and not tel_box.winfo_manager():
                tel_box.pack(side=tk.RIGHT, padx=(6, 4))
            elif not decoded and tel_box.winfo_manager():
                tel_box.pack_forget()

        for badges in (getattr(self, "_e12_ef_badges", {}), getattr(self, "_tel_ef_badges", {})):
            for key, (pill, i18n_k) in badges.items():
                if pill is None or not pill.winfo_exists():
                    continue
                name = t(i18n_k)
                if not decoded:
                    pill.configure(text=f"{name}: --", fg="#94a3b8", bg="#1e293b")
                elif decoded[key]:
                    pill.configure(text=f"{name}: ON", fg="#34d399", bg="#064e3b")
                else:
                    pill.configure(text=f"{name}: OFF", fg="#94a3b8", bg="#1e293b")

    def _run_e12_session(self, action_name, body_fn, done_fn):
        """Run body_fn(drv, ch) inside an enhanced session on a background thread, then done_fn(result, error)."""
        worker = self._active_tests_worker()
        if not worker:
            return False
        if self._check_diag_busy():
            return False
        self._diag_busy = True
        self._e12_stop_requested = False
        self.lbl_active_status.configure(text=t("act_running", name=action_name), fg="#fbbf24")
        self._act_log(f"▶️ {action_name}")
        self.prog_active.start(12)
        log.info("[ACTIVE TEST] start: %s", action_name)

        def task():
            result, error = None, None
            try:
                with open_studio_enhanced_session(worker, target="efi") as (drv, ch, ecu_addr, proto_id):
                    if not ch or proto_id != ISO9141 or ecu_addr != 0x6A:
                        error = "wrong_ecu"
                    else:
                        result = body_fn(drv, ch, worker)
            except Exception as exc:
                log.exception("[ACTIVE TEST] %s failed", action_name)
                error = str(exc) or exc.__class__.__name__

            def done():
                try:
                    self.prog_active.stop()
                    done_fn(result, error)
                finally:
                    self._release_diag_busy()
                    log.info("[ACTIVE TEST] end: %s (error=%s)", action_name, error)

            self.call_in_main(done)

        threading.Thread(target=task, daemon=True).start()
        return True

    @staticmethod
    def _e12_button_text(test):
        """Identified tests show their function above the frame code; the others only the code."""
        if test.get("name_key"):
            return t("act_e12_btn_named", name=t(test["name_key"]), code=e12_test_label(test))
        return e12_test_label(test)

    def run_e12_test_action(self, test):
        label = e12_test_label(test)
        if test.get("name_key"):
            label = f"{t(test['name_key'])} ({label})"
        req_key = E12_ENGINE_REQ_KEYS.get(test.get("engine"))
        req_txt = t(req_key) if req_key else ""
        if test["kind"] == "byte" and not messagebox.askyesno(
                t("act_e12_confirm_title"),
                t("act_e12_confirm_value", label=label, desc=t(test.get("desc_key", "")), req=req_txt),
                icon="warning"):
            return
        if req_txt:
            self._act_log(f"{label} — {req_txt}", "warn")

        def on_watch(pid, raw):
            if pid == E12_ACTUATOR_STATUS_PID:
                self.call_in_main(self._update_e12_ef_badges, list(raw))

        def body(drv, ch, worker):
            return run_e12_active_test(
                drv, ch, test, hold_s=3.0,
                status_cb=lambda m: self.call_in_main(self._act_log, m),
                stop_fn=lambda: self._e12_stop_requested or not worker.running,
                watch_cb=on_watch,
            )

        def done(result, error):
            if error == "wrong_ecu":
                res_txt, ok = t("act_e12_wrong_ecu"), False
            elif error or not result:
                res_txt, ok = f"{t('act_fail')} ({error})", False
            else:
                self._apply_e12_supported(result.get("supported"))
                ok = bool(result.get("ok"))
                reason_key = {
                    "ok": "act_ok", "stopped": "act_e12_stopped", "no_bitmap": "act_e12_no_bitmap",
                    "not_declared": "act_e12_not_declared", "no_reply": "act_e12_no_reply",
                    "engine_running": "act_e12_engine_running", "no_rpm": "act_e12_no_rpm",
                }.get(result.get("reason"), "act_fail")
                res_txt = t(reason_key)
            self.lbl_active_status.configure(text=f"{label}: {res_txt}", fg="#34d399" if ok else "#f87171")
            self._act_log(f"{'✔️' if ok else '❌'} {label}: {res_txt}", "ok" if ok else "err")

        self._run_e12_session(label, body, done)

    def on_e12_read_supported(self):
        name = t("act_e12_read_btn")

        def body(drv, ch, worker):
            ids = query_supported_active_tests(drv, ch)
            ef_raw = read_e12_actuator_status(drv, ch, pid=E12_ACTUATOR_STATUS_PID) if ids else None
            return ids, ef_raw

        def done(payload, error):
            ids, ef_raw = payload if isinstance(payload, tuple) else (payload, None)
            if error == "wrong_ecu":
                txt, ok = t("act_e12_wrong_ecu"), False
            elif error or not ids:
                txt, ok = t("act_e12_no_bitmap"), False
            else:
                self._apply_e12_supported(ids)
                if ef_raw:
                    self._update_e12_ef_badges(ef_raw)
                    self._act_log(f"PID 01 EF = [{' '.join(f'{b:02X}' for b in ef_raw)}] ({format_e12_pid_ef(ef_raw)})", "info")
                txt, ok = t("act_e12_supported", ids=", ".join(f"0x{i:02X}" for i in ids)), True
            self.lbl_active_status.configure(text=txt, fg="#34d399" if ok else "#f87171")
            self._act_log(txt, "ok" if ok else "err")

        self._run_e12_session(name, body, done)

    def on_e12_stop(self):
        """Stop a running test early, or (when idle) just tell the ECU to take back control."""
        if self._diag_busy:
            self._e12_stop_requested = True
            self._act_log(t("act_e12_stop_requested"), "warn")
            return
        name = t("act_e12_stop_btn")

        def body(drv, ch, worker):
            return stop_all_active_tests(drv, ch)

        def done(acked, error):
            ok = bool(acked) and not error
            txt = t("act_e12_returned") if ok else (t("act_e12_wrong_ecu") if error == "wrong_ecu" else t("act_e12_no_reply"))
            self.lbl_active_status.configure(text=txt, fg="#34d399" if ok else "#f87171")
            self._act_log(txt, "ok" if ok else "err")

        self._run_e12_session(name, body, done)

    # ─────────────────────────────────────────────────────────────────────────
    # LOG & GPS ANALYZER LOGIC
    # ─────────────────────────────────────────────────────────────────────────
    def browse_obd_file(self):
        init_dir = get_data_subdir("logs")
        if not os.path.exists(init_dir):
            init_dir = get_base_dir()
        f = filedialog.askopenfilename(initialdir=init_dir, filetypes=[("CSV files", "*.csv")])
        if f:
            self.ent_obd_file.delete(0, tk.END)
            self.ent_obd_file.insert(0, f)

    def load_latest_obd_file(self):
        latest = toyota_analyzer.find_latest_log()
        if latest:
            self.ent_obd_file.delete(0, tk.END)
            self.ent_obd_file.insert(0, latest)

    def browse_gps_file(self):
        init_dir = get_data_subdir("gps")
        if not os.path.exists(init_dir):
            init_dir = get_base_dir()
        f = filedialog.askopenfilename(initialdir=init_dir, filetypes=[("CSV files", "*.csv")])
        if f:
            self.ent_gps_file.delete(0, tk.END)
            self.ent_gps_file.insert(0, f)

    def auto_detect_gps_file(self):
        obd = self.ent_obd_file.get().strip()
        gps = toyota_analyzer.find_matching_gps_log(obd)
        if gps:
            self.ent_gps_file.delete(0, tk.END)
            self.ent_gps_file.insert(0, gps)

    def on_run_analysis(self):
        obd_path = self.ent_obd_file.get().strip()
        gps_path = self.ent_gps_file.get().strip()

        has_obd = bool(obd_path and os.path.exists(obd_path))
        has_gps = bool(gps_path and os.path.exists(gps_path))

        if not has_obd and not has_gps:
            messagebox.showerror("Σφάλμα Επιλογής Αρχείου", "Παρακαλώ επιλέξτε ένα αρχείο OBD CSV ή ένα αρχείο GPS CSV για ανάλυση.")
            return

        v_name = self.get_vehicle_name()
        self.lbl_status_msg.configure(text=t("an_running"))

        def task():
            # ΠΕΡΙΠΤΩΣΗ 1: Μόνο GPS Log (Ανεξάρτητη λήψη GPS χωρίς OBD)
            if not has_obd and has_gps:
                gps_records = toyota_analyzer.load_fmb920_csv(gps_path)
                if not gps_records:
                    self.call_in_main(lambda: messagebox.showerror("Σφάλμα", "Δεν βρέθηκαν έγκυρα δεδομένα στο αρχείο GPS CSV."))
                    return
                gps_stats = toyota_analyzer.analyze_gps_only(gps_records)
                html_path = toyota_analyzer.generate_gps_only_html_report(gps_path, gps_records, vehicle_name=v_name)
                self.last_html_report = html_path

                def update_gps_only_ui():
                    self.last_obd_records = None
                    self.last_obd_path = None
                    self.btn_popout_report.configure(state=tk.DISABLED)
                    self.an_c_elec["val"].configure(text=f"{gps_stats['v_avg']:.2f} V")
                    self.an_c_elec["sub"].configure(text=f"Min: {gps_stats['v_min']:.2f}V | Max: {gps_stats['v_max']:.2f}V")
                    self.an_c_drop["val"].configure(text=f"{gps_stats['total_dist_km']:.2f} km")
                    self.an_c_drop["sub"].configure(text=f"Χρόνος: {gps_stats['duration_str']}")
                    self.an_c_speed["val"].configure(text=f"{gps_stats['max_speed']:.1f} km/h")
                    self.an_c_speed["sub"].configure(text=f"Μέση: {gps_stats['avg_speed']:.1f} km/h")
                    self.an_c_fuel["val"].configure(text=f"{gps_stats['total_samples']} Pts")
                    self.an_c_fuel["sub"].configure(text=f"Δορυφόροι: {gps_stats['avg_sats']} | FMB920")

                    log_txt = f"======================================================================\n"
                    log_txt += f" ΕΚΘΕΣΗ GPS TRACKING & ΔΙΑΔΡΟΜΗΣ: {os.path.basename(gps_path)} [{v_name}]\n"
                    log_txt += f"======================================================================\n"
                    log_txt += f"• Σύνολο Στιγμάτων GPS: {gps_stats['total_samples']}\n"
                    log_txt += f"• Χρονικό Διάστημα: {gps_stats['t_start']} έως {gps_stats['t_end']} ({gps_stats['duration_str']})\n"
                    log_txt += f"• Συνολική Απόσταση Διαδρομής: {gps_stats['total_dist_km']:.2f} km\n"
                    log_txt += f"• Ταχύτητα GPS: Μέγιστη = {gps_stats['max_speed']:.1f} km/h | Μέση = {gps_stats['avg_speed']:.1f} km/h\n"
                    log_txt += f"• Τάση Μπαταρίας (FMB920): Vmin = {gps_stats['v_min']:.2f}V | Vavg = {gps_stats['v_avg']:.2f}V | Vmax = {gps_stats['v_max']:.2f}V\n"
                    log_txt += f"• Μέσος Αριθμός Δορυφόρων: {gps_stats['avg_sats']} Sats\n"

                    self.show_text_report_in_container(f"🛰️ GPS TRACKING REPORT: {os.path.basename(gps_path)}", log_txt)
                    self.btn_export_rep.configure(state=tk.NORMAL)
                    self.btn_copy_rep.configure(state=tk.NORMAL)
                    self.lbl_status_msg.configure(text=t("an_gps_done"))

                self.call_in_main(update_gps_only_ui)
                return

            # ΠΕΡΙΠΤΩΣΗ 2: Υπάρχει OBD Log (και προαιρετικά GPS)
            obd_records = toyota_analyzer.load_obd_csv(obd_path)
            if not obd_records:
                self.call_in_main(lambda: messagebox.showerror("Σφάλμα", "Δεν βρέθηκαν έγκυρα δεδομένα στο αρχείο OBD CSV."))
                return

            gps_summary = None
            gps_records = None
            if has_gps:
                gps_records = toyota_analyzer.load_fmb920_csv(gps_path)
                corr_res = toyota_analyzer.correlate_obd_and_gps(obd_records, gps_records)
                if isinstance(corr_res, tuple):
                    obd_records, gps_summary = corr_res
                else:
                    gps_summary = corr_res

            # ΠΕΡΙΠΤΩΣΗ 3: Κανονική Ανάλυση OBD (με ή χωρίς GPS)
            eng_cc, inj_cc = get_profile_fuel_specs(self.active_vehicle)
            elec = toyota_analyzer.analyze_electrical(obd_records, gps_summary)
            fuel = toyota_analyzer.analyze_fuel_and_timing(obd_records, engine_cc=eng_cc, injector_cc=inj_cc) or {
                "idle": None, "cruise": None, "wot": None,
                "lean_danger_samples": 0, "lean_warn_samples": 0, "wot_pulls": [],
                "engine_cc": eng_cc, "injector_cc": inj_cc,
            }
            html_path = toyota_analyzer.generate_html_report(obd_path, obd_records, elec, fuel, gps_summary, gps_path, vehicle_name=v_name, lang=get_language())
            self.last_html_report = html_path

            def update_ui():
                self.last_obd_path = obd_path
                self.last_obd_records = obd_records
                self.last_elec = elec
                self.last_fuel = fuel
                self.last_gps_summary = gps_summary
                self.last_gps_path = gps_path

                vmin_val = elec['v_min']
                self.an_c_elec["val"].configure(text=f"{vmin_val:.2f} V" if vmin_val > 0 else "N/A")
                self.an_c_elec["sub"].configure(text=f"Πτώσεις <13.3V: {elec['sag_count']} | Spikes: {elec.get('spike_count', 0)}")

                if gps_summary and gps_summary.get("matched_count", 0) > 0:
                    self.an_c_drop["val"].configure(text=f"+{gps_summary['max_v_harness_drop']:.2f} V")
                    self.an_c_drop["sub"].configure(text=f"Συγχρονισμένα: {gps_summary['matched_count']}")
                    self.an_c_speed["val"].configure(text=f"{gps_summary['avg_speed_diff']:+.1f} km/h")
                    self.an_c_speed["sub"].configure(text=f"WOT Pulls: {len(fuel['wot_pulls'])}")
                else:
                    self.an_c_drop["val"].configure(text="N/A")
                    self.an_c_drop["sub"].configure(text="Χωρίς GPS")
                    self.an_c_speed["val"].configure(text=f"{len(fuel['wot_pulls'])} WOT")
                    self.an_c_speed["sub"].configure(text="Πατήματα γκαζιού")

                cr_trim = fuel['cruise']['avg_total'] if fuel['cruise'] else (fuel['idle']['avg_total'] if fuel['idle'] else 0.0)
                self.an_c_fuel["val"].configure(text=f"{cr_trim:+.2f} %")
                self.an_c_fuel["sub"].configure(text=f"Lean Samples: {fuel['lean_warn_samples']}")

                # Ενσωμάτωση In-App Report Viewer εντός της εφαρμογής (Tab 4)
                if hasattr(self, "report_placeholder") and self.report_placeholder and self.report_placeholder.winfo_exists():
                    self.report_placeholder.destroy()
                if hasattr(self, "embedded_viewer") and self.embedded_viewer and self.embedded_viewer.winfo_exists():
                    self.embedded_viewer.destroy()

                self.embedded_viewer = toyota_analyzer.InAppReportViewer(
                    self.report_container, obd_path, obd_records, elec, fuel, gps_summary, gps_path, vehicle_name=v_name
                )
                self.embedded_viewer.pack(fill=tk.BOTH, expand=True)

                self.btn_popout_report.configure(state=tk.NORMAL)
                self.btn_export_rep.configure(state=tk.NORMAL)
                self.btn_copy_rep.configure(state=tk.NORMAL)
                self.lbl_status_msg.configure(text=t("an_done"))

            self.call_in_main(update_ui)

        def _safe_task():
            try:
                task()
            except Exception as exc:
                err_text = str(exc)
                log.exception("Analysis task failed")
                is_en = get_language() == "en"

                def show_error():
                    self.lbl_status_msg.configure(
                        text="Analysis failed" if is_en else "Η ανάλυση απέτυχε"
                    )
                    messagebox.showerror(
                        "Analysis Error" if is_en else "Σφάλμα Ανάλυσης",
                        ("Could not analyse the selected file:\n{0}" if is_en
                         else "Δεν ήταν δυνατή η ανάλυση του αρχείου:\n{0}").format(err_text),
                    )

                self.call_in_main(show_error)

        threading.Thread(target=_safe_task, daemon=True).start()

    def show_text_report_in_container(self, title, text_content):
        if hasattr(self, "report_placeholder") and self.report_placeholder and self.report_placeholder.winfo_exists():
            self.report_placeholder.destroy()
        if hasattr(self, "embedded_viewer") and self.embedded_viewer and self.embedded_viewer.winfo_exists():
            self.embedded_viewer.destroy()

        self.last_text_report = text_content
        f = tk.Frame(self.report_container, bg="#1e293b", padx=12, pady=10)
        self.embedded_viewer = f
        f.pack(fill=tk.BOTH, expand=True)

        tk.Label(f, text=title, font=("Segoe UI", 11, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w", pady=(0, 6))
        txt = tk.Text(f, bg="#0f172a", fg="#f8fafc", font=("Consolas", 9), wrap=tk.WORD, relief="flat", padx=8, pady=8)
        sb = ttk.Scrollbar(f, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        txt.insert(tk.END, text_content)
        txt.configure(state=tk.DISABLED)

    def on_open_report_window(self):
        if hasattr(self, "last_obd_records") and self.last_obd_records:
            v_name = self.get_vehicle_name()
            return toyota_analyzer.show_in_app_report_window(
                self.last_obd_path, self.last_obd_records, self.last_elec, self.last_fuel,
                self.last_gps_summary, self.last_gps_path, vehicle_name=v_name, parent=self
            )
        else:
            messagebox.showinfo("Ενημέρωση", "Εκτελέστε πρώτα ανάλυση.")
            return None

    def on_export_report_txt(self):
        if hasattr(self, "embedded_viewer") and hasattr(self.embedded_viewer, "on_export_txt"):
            self.embedded_viewer.on_export_txt()
        elif hasattr(self, "last_text_report") and self.last_text_report:
            default_name = f"toyota_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
            out = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=default_name,
                                               filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")])
            if out:
                with open(out, "w", encoding="utf-8") as f:
                    f.write(self.last_text_report)
                messagebox.showinfo("Εξαγωγή", f"Η αναφορά αποθηκεύτηκε επιτυχώς στο:\n{out}")
        else:
            messagebox.showinfo("Ενημέρωση", "Δεν υπάρχει διαθέσιμη αναφορά για εξαγωγή.")

    def on_copy_report_txt(self):
        if hasattr(self, "embedded_viewer") and hasattr(self.embedded_viewer, "on_copy_txt"):
            self.embedded_viewer.on_copy_txt()
        elif hasattr(self, "last_text_report") and self.last_text_report:
            self.clipboard_clear()
            self.clipboard_append(self.last_text_report)
            messagebox.showinfo("Αντιγραφή", "Η αναφορά αντιγράφηκε στο Πρόχειρο (Clipboard)!")
        else:
            messagebox.showinfo("Ενημέρωση", "Δεν υπάρχει διαθέσιμη αναφορά για αντιγραφή.")

    def on_open_html_report(self):
        self.on_open_report_window()

    # ─────────────────────────────────────────────────────────────────────────
    # SETUP & ADVANCED LOGIC
    # ─────────────────────────────────────────────────────────────────────────
    def _set_gps_token_display(self, raw_key: str):
        """Cache raw API key and display its middle-masked form in Settings."""
        self._gps_raw_token = (raw_key or "").strip()
        self._gps_masked_token = toyota_gps_api.mask_api_key(self._gps_raw_token)
        if hasattr(self, "ent_gps_token"):
            self.ent_gps_token.delete(0, tk.END)
            self.ent_gps_token.insert(0, self._gps_masked_token)

    def _resolve_gps_token_entry(self) -> str:
        """Return actual API key, preserving hidden chars if masked text is unchanged."""
        val = self.ent_gps_token.get().strip() if hasattr(self, "ent_gps_token") else ""
        raw_key = getattr(self, "_gps_raw_token", "")
        masked_key = getattr(self, "_gps_masked_token", "")
        if "*" in val:
            # The field still contains (or was partially edited from) the masked
            # placeholder: never persist asterisks as the real API key.
            return raw_key
        if raw_key and val == masked_key:
            return raw_key
        return val

    def on_save_gps_api_config(self, silent: bool = False):
        val_imei_or_name = self.ent_gps_imei.get().strip()
        is_imei = val_imei_or_name.isdigit() and len(val_imei_or_name) >= 10
        raw_url = self.ent_gps_url.get().strip() if hasattr(self, "ent_gps_url") else ""
        base_url = toyota_gps_api.normalize_base_url(raw_url)
        if hasattr(self, "ent_gps_url"):
            self.ent_gps_url.delete(0, tk.END)
            self.ent_gps_url.insert(0, base_url)
        api_key = self._resolve_gps_token_entry()
        cfg = {
            "base_url": base_url,
            "username": self.ent_gps_user.get().strip(),
            "password": self.ent_gps_pass.get(),
            "api_token": api_key,
            "imei": val_imei_or_name if is_imei else "",
            "object_name": "" if is_imei else val_imei_or_name
        }
        # Credentials go to .env; non-secret prefs go to JSON config
        toyota_gps_api.save_gps_config(cfg)
        self._set_gps_token_display(api_key)
        if not silent:
            messagebox.showinfo(
                "GPS Platform API",
                "Τα στοιχεία σύνδεσης αποθηκεύτηκαν επιτυχώς!\n"
                "(API URL/Credentials -> .env  |  Προτιμήσεις -> gps_api_config.json)"
            )

    def on_open_gps_login_dialog(self):
        """Open the GPS credentials dialog from the Settings tab."""
        current_cfg = toyota_gps_api.load_gps_config()
        dlg = GpsLoginDialog(self, prefill_cfg=current_cfg)
        self.wait_window(dlg)
        if dlg.result:
            # Refresh the Settings-tab entries so they reflect the new values
            cfg = dlg.result
            if hasattr(self, "ent_gps_url"):
                self.ent_gps_url.delete(0, tk.END)
                self.ent_gps_url.insert(0, cfg.get("base_url", "https://gprs.gr"))
            self.ent_gps_user.delete(0, tk.END)
            self.ent_gps_user.insert(0, cfg.get("username", ""))
            self.ent_gps_pass.delete(0, tk.END)
            self.ent_gps_pass.insert(0, cfg.get("password", ""))
            self._set_gps_token_display(cfg.get("api_token", ""))
            imei_val = cfg.get("imei") or cfg.get("object_name", "")
            self.ent_gps_imei.delete(0, tk.END)
            self.ent_gps_imei.insert(0, imei_val)
            self.lbl_status_msg.configure(text=t("gps_creds_updated"))

    def on_test_gps_api(self):
        self.on_save_gps_api_config(silent=True)
        cfg = toyota_gps_api.load_gps_config()
        client = toyota_gps_api.GprsGrClient(
            cfg["base_url"], cfg["username"], cfg["password"], cfg["api_token"]
        )
        host = client.host_label
        try:
            devs = client.fetch_objects()
            if not devs:
                messagebox.showwarning("GPS Platform API", "Η σύνδεση πέτυχε, αλλά δεν βρέθηκαν συσκευές.")
                return
            msg = f"Σύνδεση επιτυχής ({host})! Βρέθηκαν οι εξής συσκευές:\n\n"
            for d in devs:
                msg += f"• {d['name']} (IMEI: {d['imei']})\n"
            best_imei = client.resolve_imei(cfg.get("imei", ""), cfg.get("object_name", ""))
            self.ent_gps_imei.delete(0, tk.END)
            self.ent_gps_imei.insert(0, best_imei)
            self.on_save_gps_api_config(silent=True)
            messagebox.showinfo("GPS Platform API OK", msg)
        except Exception as e:
            messagebox.showerror("Σφάλμα GPS API", f"Αποτυχία επικοινωνίας με {host}:\n{e}")

    def on_download_gps_from_api(self):
        obd_path = self.ent_obd_file.get().strip()
        if not obd_path or not os.path.exists(obd_path):
            messagebox.showwarning("Επιλογή OBD Log", "Επιλέξτε πρώτα ένα αρχείο OBD CSV ώστε να συγχρονιστεί αυτόματα η ημερομηνία και ώρα λήψης!")
            return

        cfg = _ensure_gps_credentials(self)
        if not cfg:
            return  # User cancelled the login dialog

        def task():
            client = toyota_gps_api.GprsGrClient(
                cfg["base_url"], cfg["username"], cfg["password"], cfg["api_token"]
            )
            host = client.host_label
            try:
                start_dt, end_dt = toyota_gps_api.get_obd_log_time_window(obd_path, margin_minutes=5)
                s_str, e_str = start_dt.strftime('%H:%M'), end_dt.strftime('%H:%M')
                self.call_in_main(
                    lambda s=s_str, e=e_str, h=host: self.lbl_status_msg.configure(
                        text=f"Λήψη ιστορικού GPS από {h} ({s} - {e})..."
                    )
                )
                csv_out, count = client.download_history_to_csv(
                    start_dt, end_dt, imei=cfg.get("imei", ""), object_name=cfg.get("object_name", "")
                )

                def done_ok(path_out=csv_out, pts=count, h=host):
                    self.ent_gps_file.delete(0, tk.END)
                    self.ent_gps_file.insert(0, path_out)
                    self.lbl_status_msg.configure(text=f"Κατέβηκαν {pts} στίγματα GPS από {h}!")
                    if messagebox.askyesno("Λήψη Ολοκληρώθηκε", f"Κατέβηκαν {pts} εγγραφές GPS στο:\n{path_out}\n\nΘέλετε να εκτελεστεί αμέσως η ανάλυση και να εμφανιστεί η αναφορά;"):
                        self.on_run_analysis()

                self.call_in_main(done_ok)
            except Exception as e:
                err_msg = str(e)
                self.call_in_main(lambda msg=err_msg, h=host: messagebox.showerror("Σφάλμα Λήψης GPS", f"Αποτυχία λήψης από {h}:\n{msg}"))

        threading.Thread(target=task, daemon=True).start()

    def on_show_gps_download_dialog(self):
        """Αυτόνομο παράθυρο διαλόγου για λήψη ιστορικού GPS (Σήμερα, Χθες, κ.α.) ανεξάρτητα από OBD log."""
        cfg = _ensure_gps_credentials(self)
        if not cfg:
            return  # User cancelled the login dialog

        dlg = tk.Toplevel(self)
        dlg.title(t("gps_dl_title"))
        dlg.configure(bg="#0f172a")
        dlg.geometry("540x510")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()

        try:
            x = self.winfo_x() + (self.winfo_width() - 540) // 2
            y = self.winfo_y() + (self.winfo_height() - 510) // 2
            dlg.geometry(f"+{max(10, x)}+{max(10, y)}")
        except Exception:
            pass

        # Header Frame
        hdr = tk.Frame(dlg, bg="#1e293b", padx=16, pady=12)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text=t("gps_dl_hdr"), font=("Segoe UI", 12, "bold"), fg="#38bdf8", bg="#1e293b").pack(anchor="w")
        tk.Label(hdr, text=t("gps_dl_sub"),
                 font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(2, 0))

        # Main Body
        body = tk.Frame(dlg, bg="#0f172a", padx=16, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        # Vehicle Info Row
        f_veh = tk.Frame(body, bg="#1e293b", padx=12, pady=8, highlightbackground="#334155", highlightthickness=1)
        f_veh.pack(fill=tk.X, pady=(0, 10))
        tk.Label(f_veh, text=t("gps_dl_veh"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b").pack(side=tk.LEFT)
        lbl_veh = tk.Label(f_veh, text=f"{cfg.get('object_name') or 'Vehicle'} ({cfg.get('imei') or 'auto'})",
                           font=("Segoe UI", 9, "bold"), fg="#10b981", bg="#1e293b")
        lbl_veh.pack(side=tk.LEFT, padx=8)

        # Presets Frame
        f_presets = tk.LabelFrame(body, text=t("gps_dl_range"), font=("Segoe UI", 9, "bold"),
                                  fg="#38bdf8", bg="#1e293b", padx=12, pady=10, relief="groove")
        f_presets.pack(fill=tk.X, pady=(0, 10))

        v_preset = tk.StringVar(value="today")

        # Start & End Inputs Frame
        f_times = tk.Frame(f_presets, bg="#1e293b")

        lbl_s = tk.Label(f_times, text=t("gps_dl_from"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b")
        lbl_s.grid(row=0, column=0, sticky="w", pady=4)
        ent_start = tk.Entry(f_times, font=("Segoe UI", 9), bg="#0f172a", fg="#38bdf8", width=20, insertbackground="#38bdf8")
        ent_start.grid(row=0, column=1, sticky="w", padx=(6, 14), pady=4)

        lbl_e = tk.Label(f_times, text=t("gps_dl_to"), font=("Segoe UI", 9, "bold"), fg="#f8fafc", bg="#1e293b")
        lbl_e.grid(row=0, column=2, sticky="w", pady=4)
        ent_end = tk.Entry(f_times, font=("Segoe UI", 9), bg="#0f172a", fg="#38bdf8", width=20, insertbackground="#38bdf8")
        ent_end.grid(row=0, column=3, sticky="w", padx=6, pady=4)

        def apply_preset(p_val):
            if p_val == "custom":
                return
            s_dt, e_dt = toyota_gps_api.get_preset_time_window(p_val)
            ent_start.delete(0, tk.END)
            ent_start.insert(0, s_dt.strftime("%Y-%m-%d %H:%M:%S"))
            ent_end.delete(0, tk.END)
            ent_end.insert(0, e_dt.strftime("%Y-%m-%d %H:%M:%S"))

        p_btns_frame = tk.Frame(f_presets, bg="#1e293b")
        p_btns_frame.pack(fill=tk.X, pady=(0, 8))

        presets_list = [
            ("today", t("gps_dl_today")),
            ("yesterday", t("gps_dl_yesterday")),
            ("last7days", t("gps_dl_7days")),
            ("this_month", t("gps_dl_month")),
            ("custom", t("gps_dl_custom"))
        ]

        for val, label in presets_list:
            rb = tk.Radiobutton(
                p_btns_frame, text=label, variable=v_preset, value=val,
                font=("Segoe UI", 9, "bold" if val == "today" else "normal"),
                fg="#f8fafc", bg="#1e293b", selectcolor="#0f172a", activebackground="#1e293b",
                activeforeground="#38bdf8", cursor="hand2",
                command=lambda v=val: apply_preset(v)
            )
            rb.pack(side=tk.LEFT, padx=3)

        f_times.pack(fill=tk.X, pady=(4, 0))
        apply_preset("today")

        # Status & Progress Frame
        f_status = tk.Frame(body, bg="#0f172a")
        f_status.pack(fill=tk.X, pady=8)
        lbl_dl_status = tk.Label(f_status, text=t("gps_dl_ready"), font=("Segoe UI", 9), fg="#94a3b8", bg="#0f172a")
        lbl_dl_status.pack(anchor="w")

        # Action Buttons Bottom
        f_actions = tk.Frame(body, bg="#0f172a")
        f_actions.pack(fill=tk.X, pady=(8, 0))

        btn_download = tk.Button(f_actions, text=t("gps_dl_btn"), font=("Segoe UI", 10, "bold"),
                                 bg="#0284c7", fg="#ffffff", padx=16, pady=6, relief="flat", cursor="hand2")
        btn_download.pack(side=tk.LEFT)

        def open_gps_folder():
            gps_dir = os.path.join(toyota_gps_api.get_base_dir(), "gps")
            os.makedirs(gps_dir, exist_ok=True)
            try:
                os.startfile(gps_dir)
            except Exception:
                pass

        btn_open_folder = tk.Button(f_actions, text=t("gps_dl_folder"), font=("Segoe UI", 9),
                                    bg="#334155", fg="#f8fafc", padx=12, pady=6, relief="flat", cursor="hand2",
                                    command=open_gps_folder)
        btn_open_folder.pack(side=tk.LEFT, padx=10)

        tk.Button(f_actions, text=t("gps_dl_close"), font=("Segoe UI", 9),
                  bg="#1e293b", fg="#94a3b8", padx=12, pady=6, relief="flat", cursor="hand2",
                  command=dlg.destroy).pack(side=tk.RIGHT)

        def do_download():
            s_text = ent_start.get().strip()
            e_text = ent_end.get().strip()
            try:
                start_dt = datetime.strptime(s_text, "%Y-%m-%d %H:%M:%S")
                end_dt = datetime.strptime(e_text, "%Y-%m-%d %H:%M:%S")
            except Exception:
                messagebox.showerror("Μη έγκυρη ημερομηνία", "Παρακαλώ χρησιμοποιήστε τη μορφή: YYYY-MM-DD HH:MM:SS (π.χ. 2026-11-17 00:00:00)", parent=dlg)
                return

            if start_dt > end_dt:
                messagebox.showerror("Σφάλμα Διαστήματος", "Η ημερομηνία 'Από' δεν μπορεί να είναι μεταγενέστερη από την 'Έως'!", parent=dlg)
                return

            client = toyota_gps_api.GprsGrClient(
                cfg["base_url"], cfg["username"], cfg["password"], cfg["api_token"]
            )
            host = client.host_label
            btn_download.configure(state=tk.DISABLED, bg="#475569")
            lbl_dl_status.configure(text=f"⏳ Σύνδεση με {host} και λήψη στιγμάτων ({start_dt.strftime('%d/%m %H:%M')} - {end_dt.strftime('%d/%m %H:%M')})...", fg="#38bdf8")

            def worker():
                try:
                    csv_out, count = client.download_history_to_csv(
                        start_dt, end_dt, imei=cfg.get("imei", ""), object_name=cfg.get("object_name", "")
                    )

                    def on_success(path_out=csv_out, pts=count):
                        if not dlg.winfo_exists():
                            return
                        btn_download.configure(state=tk.NORMAL, bg="#0284c7")
                        lbl_dl_status.configure(text=f"✅ Επιτυχία! Κατέβηκαν {pts} στίγματα GPS: {os.path.basename(path_out)}", fg="#10b981")
                        self.ent_gps_file.delete(0, tk.END)
                        self.ent_gps_file.insert(0, path_out)
                        self.lbl_status_msg.configure(text=f"Κατέβηκε αυτόνομα GPS log ({pts} στίγματα): {os.path.basename(path_out)}")

                        prompt = f"Ολοκληρώθηκε η λήψη!\n\nΚαταγράφηκαν {pts} στίγματα στο αρχείο:\n{path_out}\n\nΤο αρχείο ορίστηκε ως ενεργό GPS Tracker CSV στην καρτέλα Ανάλυσης."
                        if pts == 0:
                            prompt += "\n\n(Σημείωση: Δεν βρέθηκαν στίγματα κίνησης για το διάστημα αυτό - πιθανώς το όχημα ήταν ακίνητο/σβηστό)."
                        messagebox.showinfo("Λήψη GPS Ολοκληρώθηκε", prompt, parent=dlg)

                    self.call_in_main(on_success)
                except Exception as ex:
                    err_msg = str(ex)
                    def on_fail(msg=err_msg, h=host):
                        if not dlg.winfo_exists():
                            return
                        btn_download.configure(state=tk.NORMAL, bg="#0284c7")
                        lbl_dl_status.configure(text=f"❌ Σφάλμα λήψης: {msg}", fg="#ef4444")
                        messagebox.showerror("Σφάλμα Λήψης GPS", f"Αποτυχία λήψης από {h}:\n{msg}", parent=dlg)
                    self.call_in_main(on_fail)

            threading.Thread(target=worker, daemon=True).start()

        btn_download.configure(command=do_download)

    def on_install_driver(self):
        candidates = [
            os.path.join(get_bundle_dir(), "xhorse_driver", "INSTALL_XHORSE_DRIVER.bat"),
            os.path.join(get_base_dir(), "xhorse_driver", "INSTALL_XHORSE_DRIVER.bat"),
            r"C:\OBD\xhorse_driver\INSTALL_XHORSE_DRIVER.bat",
        ]
        bat_installer = None
        for c in candidates:
            if c and os.path.exists(c):
                bat_installer = c
                break

        if not bat_installer:
            messagebox.showerror("Σφάλμα", "Δεν βρέθηκε το αρχείο εγκατάστασης xhorse_driver\\INSTALL_XHORSE_DRIVER.bat.")
            return

        if messagebox.askyesno("Εγκατάσταση Driver Xhorse",
                               "Θα εκτελεστεί η αυτόματη εγκατάσταση του driver και των ρυθμίσεων του καλωδίου Xhorse Mini VCI.\n\n"
                               "Θα εμφανιστεί παράθυρο επιβεβαίωσης δικαιωμάτων διαχειριστή (UAC).\nΘέλετε να συνεχίσετε;"):
            try:
                # Run with administrator elevation via powershell Start-Process
                cmd = f'powershell -Command "Start-Process cmd.exe -ArgumentList \'/c \"\"{bat_installer}\"\"\' -Verb RunAs"'
                subprocess.Popen(cmd, shell=True)
                self.after(3500, self.refresh_driver_status)
            except Exception as e:
                messagebox.showerror("Σφάλμα", f"Αποτυχία εκκίνησης εγκατάστασης: {e}")

    def render_cable_info(self, info=None):
        """Render saved J2534 cable identity, firmware/DLL versions, and live protocol table."""
        if info is not None:
            self.cable_info = info
        else:
            info = getattr(self, "cable_info", None)

        container = getattr(self, "f_cable_info", None)
        if not container or not container.winfo_exists():
            return

        for child in container.winfo_children():
            child.destroy()

        hdr = tk.Frame(container, bg="#0d1527")
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text=t("cable_card_title"), font=("Segoe UI", 9, "bold"),
                 fg="#38bdf8", bg="#0d1527", anchor="w").pack(side=tk.LEFT)

        if not info or not info.get("protocols"):
            tk.Label(container, text=t("cable_empty"), font=("Segoe UI", 8),
                     fg="#94a3b8", bg="#0d1527", anchor="w", justify=tk.LEFT).pack(fill=tk.X, pady=(4, 0))
            if hasattr(self, "_scroll_canvas"):
                self.bind_wheel_scroll(container, self._scroll_canvas)
            return

        scanned_at = (info.get("scanned_at") or "").replace("T", " ")
        if scanned_at:
            tk.Label(hdr, text=scanned_at, font=("Consolas", 8), fg="#64748b", bg="#0d1527").pack(side=tk.RIGHT)

        # 1. Hardware Identity & Versions grid
        meta = tk.Frame(container, bg="#0d1527")
        meta.pack(fill=tk.X, pady=(6, 6))
        meta.columnconfigure(1, weight=1)
        meta.columnconfigure(3, weight=1)

        vb_v = info.get("vbatt_v")
        vb_mv = info.get("vbatt_mv")
        if isinstance(vb_v, (int, float)) and vb_mv is not None:
            vb_txt = f"{vb_v:.2f} V ({vb_mv} mV)"
            if vb_mv == 12000:
                vb_txt += f" — {t('cable_vbatt_stub_note')}"
        else:
            vb_txt = "N/A"

        reg_txt = f"{info.get('device_name', 'XHorse - MVCI')} ({info.get('registry_scopes', '')})"
        pairs = [
            (t("cable_lbl_dev"), reg_txt, 0, 0),
            (t("cable_lbl_port"), info.get("usb_port") or "N/A", 0, 2),
            (t("cable_lbl_fw"), info.get("firmware_version") or "N/A", 1, 0),
            (t("cable_lbl_dll"), info.get("dll_version") or "N/A", 1, 2),
            (t("cable_lbl_api"), info.get("api_version") or "N/A", 2, 0),
            (t("cable_lbl_vbatt"), vb_txt, 2, 2),
        ]
        for lbl_txt, val_txt, r, c in pairs:
            tk.Label(meta, text=lbl_txt, font=("Segoe UI", 8, "bold"), fg="#94a3b8", bg="#0d1527",
                     anchor="w").grid(row=r, column=c, sticky="w", padx=(0, 6), pady=1)
            tk.Label(meta, text=val_txt, font=("Segoe UI", 8), fg="#e2e8f0", bg="#0d1527",
                     anchor="w", justify=tk.LEFT).grid(row=r, column=c + 1, sticky="w", padx=(0, 14), pady=1)

        # 2. Protocol Support Table
        tbl = tk.Frame(container, bg="#1e293b", padx=1, pady=1)
        tbl.pack(fill=tk.X, pady=(2, 6))
        tbl.columnconfigure(0, minsize=34)
        tbl.columnconfigure(1, minsize=175)
        tbl.columnconfigure(2, minsize=80)
        tbl.columnconfigure(3, minsize=125)
        tbl.columnconfigure(4, weight=1)

        cols = (t("cable_col_id"), t("cable_col_proto"), t("cable_col_speed"),
                t("cable_col_status"), t("cable_col_usage"))
        for col_idx, col_lbl in enumerate(cols):
            tk.Label(tbl, text=col_lbl, font=("Segoe UI", 8, "bold"), fg="#38bdf8", bg="#090d16",
                     padx=6, pady=3, anchor="w").grid(row=0, column=col_idx, sticky="nsew", padx=1, pady=1)

        for r_idx, pr in enumerate(info.get("protocols", []), start=1):
            row_bg = "#131e32" if r_idx % 2 else "#0f172a"
            sup = bool(pr.get("supported"))
            stat_txt = t("cable_stat_ok") if sup else t("cable_stat_no")
            stat_fg = "#34d399" if sup else "#f87171"
            usage_key = pr.get("usage_key", "sci")
            usage_txt = t(f"cable_use_{usage_key}")

            vals = (
                (str(pr.get("id", "")), "#cbd5e1"),
                (pr.get("name", ""), "#f8fafc"),
                (pr.get("speed", ""), "#cbd5e1"),
                (stat_txt, stat_fg),
                (usage_txt, "#94a3b8"),
            )
            for c_idx, (txt, fg_col) in enumerate(vals):
                tk.Label(tbl, text=txt, font=("Segoe UI", 8), fg=fg_col, bg=row_bg,
                         padx=6, pady=2, anchor="w").grid(row=r_idx, column=c_idx, sticky="nsew", padx=1, pady=1)

        # 3. Summary Banner
        sup_ids = {pr.get("id") for pr in info.get("protocols", []) if pr.get("supported")}
        all_toyota_ok = {3, 4, 5, 6}.issubset(sup_ids)
        sum_txt = t("cable_summary_ok") if all_toyota_ok else t("cable_summary_partial")
        sum_fg = "#34d399" if all_toyota_ok else "#fbbf24"
        tk.Label(container, text=sum_txt, font=("Segoe UI", 8, "bold"), fg=sum_fg, bg="#0d1527",
                 anchor="w", justify=tk.LEFT, wraplength=980).pack(fill=tk.X)

        if hasattr(self, "_scroll_canvas"):
            self.bind_wheel_scroll(container, self._scroll_canvas)

    def on_scan_cable(self):
        """Scan the connected Xhorse Mini VCI cable and save its capabilities to the Settings panel."""
        is_en = get_language() == "en"
        if self.worker and self.worker.is_alive():
            messagebox.showwarning(
                "Disconnect Required" if is_en else "Απαιτείται Αποσύνδεση",
                "Disconnect live telemetry first before scanning the J2534 cable hardware."
                if is_en else
                "Αποσυνδέστε πρώτα τη ζωντανή τηλεμετρία πριν ελέγξετε το καλώδιο J2534."
            )
            return

        xh_ok, _xh_conn = self._refresh_xhorse_badge_ui()
        if not xh_ok:
            msg = t("cable_drv_missing_m")
            self.lbl_status_msg.configure(text=t("xh_missing"))
            messagebox.showwarning(t("xh_title"), msg)
            return

        if not _xh_conn:
            if not messagebox.askyesno(t("cable_not_conn_t"), t("cable_not_conn_confirm_m")):
                self.lbl_status_msg.configure(text=f"{t('cable_not_conn_t')} ({t('cable_conn_no')})")
                return

        if hasattr(self, "btn_scan_cable"):
            self.btn_scan_cable.configure(state=tk.DISABLED)
        self.lbl_status_msg.configure(text=t("cable_scanning"))

        def worker():
            info = scan_xhorse_cable()

            def done():
                if hasattr(self, "btn_scan_cable") and self.btn_scan_cable.winfo_exists():
                    self.btn_scan_cable.configure(state=tk.NORMAL)
                self._refresh_xhorse_badge_ui()
                if info.get("live_ok"):
                    self.render_cable_info(info)
                    fw = info.get("firmware_version") or info.get("device_name") or "J2534"
                    self.lbl_status_msg.configure(text=t("cable_scan_done", fw=fw))
                else:
                    err = info.get("error") or "Cable scan failed."
                    self.lbl_status_msg.configure(text=err)
                    messagebox.showwarning("Scan Cable", err)

            self.call_in_main(done)

        threading.Thread(target=worker, daemon=True).start()

    def on_install_panda_driver_click(self):
        if messagebox.askyesno("Εγκατάσταση Driver / Lib Panda",
                               "Θα εκτελεστεί αυτόματη λήψη και εγκατάσταση των βιβλιοθηκών Python panda & libusb.\n\n"
                               "Θέλετε να ξεκινήσει η εγκατάσταση;"):
            self.lbl_status_msg.configure(text="Εγκατάσταση πακέτου panda μέσω pip...")
            def worker():
                ok, msg = install_panda_driver()
                def done():
                    if ok:
                        messagebox.showinfo("Επιτυχία", "Η βιβλιοθήκη Comma Panda εγκαταστάθηκε επιτυχώς!")
                    else:
                        messagebox.showerror("Σφάλμα Εγκατάστασης", msg)
                    self.refresh_driver_status()
                self.after(0, done)
            threading.Thread(target=worker, daemon=True).start()

    def _is_adapter_session_online(self):
        active_conn = (
            bool(self.worker and self.worker.is_alive())
            and getattr(self, "connection_state", None) not in (None, "", "DISCONNECTED", "CONNECTING")
        )
        return active_conn, getattr(self, "selected_adapter_type", None)

    def _refresh_xhorse_badge_ui(self):
        """Synchronously refresh Xhorse driver & FTDI/VCP Registry status (<1 ms)."""
        active_conn, sel_type = self._is_adapter_session_online()
        xh_ok, _xh_path, _xh_msg = check_xhorse_driver()
        xh_conn = is_xhorse_cable_connected() or (active_conn and sel_type == ADAPTER_XHORSE)
        if hasattr(self, "lbl_xh_status"):
            self.lbl_xh_status.configure(text=t("xh_ok") if xh_ok else t("xh_missing"),
                                         fg="#34d399" if xh_ok else "#f87171")
        if hasattr(self, "lbl_xh_conn"):
            self.lbl_xh_conn.configure(text=t("cable_conn_ok") if xh_conn else t("cable_conn_no"),
                                       fg="#34d399" if xh_conn else "#f87171")
        return xh_ok, xh_conn

    def _apply_panda_status_ui(self, pd_tuple):
        """Apply Panda status tuple to Settings card labels on main thread."""
        pd_ok, pd_pkg, pd_dev, _pd_msg = pd_tuple
        active_conn, sel_type = self._is_adapter_session_online()
        pd_conn = bool(pd_dev) or (active_conn and sel_type == ADAPTER_PANDA)
        if hasattr(self, "lbl_pd_status"):
            self.lbl_pd_status.configure(text=t("pd_ok") if pd_ok else (t("pd_pkg") if pd_pkg else t("pd_missing")),
                                         fg="#34d399" if pd_ok else "#fbbf24")
        if hasattr(self, "lbl_pd_conn"):
            self.lbl_pd_conn.configure(text=t("cable_conn_ok") if pd_conn else t("cable_conn_no"),
                                       fg="#34d399" if pd_conn else "#f87171")

    def _probe_panda_async(self):
        """Probe Comma Panda USB PnP status off the Tk thread."""
        if getattr(self, "_panda_probe_inflight", False):
            return
        self._panda_probe_inflight = True

        def worker():
            try:
                res = check_panda_driver(probe_usb=True)
            except Exception as exc:
                log.warning("Panda probe failed: %s", exc)
                res = (False, False, None, str(exc))
            finally:
                self._panda_probe_inflight = False
            self.call_in_main(lambda r=res: self._apply_panda_status_ui(r))

        threading.Thread(target=worker, daemon=True).start()

    def _update_adapter_status_ui(self):
        """Refresh driver and cable badges without blocking the Tk thread."""
        self._refresh_xhorse_badge_ui()
        self._apply_panda_status_ui(check_panda_driver(probe_usb=False))
        self._probe_panda_async()

    def refresh_driver_status(self):
        self._update_adapter_status_ui()

        cat_avail = toyota_catalog.is_catalog_available()
        cat_file = toyota_catalog.find_catalog_db()
        sz_mb = (os.path.getsize(cat_file) / (1024*1024)) if cat_avail else 0.0
        cat_txt = t("cat_ok", mb=sz_mb) if cat_avail else t("cat_missing")
        if hasattr(self, "lbl_cat_info"):
            self.lbl_cat_info.configure(text=cat_txt, fg="#34d399" if cat_avail else "#f87171")

        if hasattr(self, "lbl_active_veh_card"):
            self.lbl_active_veh_card.configure(
                text=t("fleet_active", name=self._active_vehicle_display_name(), proto=self.active_vehicle.get('protocol', 'AUTO'), vin=self.active_vehicle.get('vin') or t("fleet_no_vin"))
            )

        self.lbl_status_msg.configure(text=t("status_drivers_refreshed"))

    def _log_setup(self, msg: str):
        """Thread-safe logging to the Settings tab scanner console."""
        def _append():
            if hasattr(self, "txt_setup_log") and self.txt_setup_log.winfo_exists():
                self.txt_setup_log.insert(tk.END, msg + "\n")
                self.txt_setup_log.see(tk.END)
        self.call_in_main(_append)

    def _set_scan_buttons_state(self, state):
        def _upd():
            for btn_name in ("btn_s21", "btn_s22", "btn_s01_ext", "btn_reprobe"):
                btn = getattr(self, btn_name, None)
                if btn and btn.winfo_exists():
                    btn.configure(state=state)
        self.call_in_main(_upd)

    def _check_diag_ready(self) -> bool:
        is_en = get_language() == "en"
        if self._check_diag_busy():
            return False
        if not self.worker or not self.worker.is_alive():
            messagebox.showwarning(
                "Hardware Required" if is_en else "Απαιτείται Σύνδεση Hardware",
                "Connect to J2534 hardware first."
                if is_en else
                "Συνδεθείτε πρώτα με το καλώδιο J2534 στο όχημα."
            )
            return False
        if self.worker.can_client is not None or not self.worker.j2534 or not getattr(self.worker.dev_id, "value", 0):
            messagebox.showinfo(
                "K-Line Scanner",
                "Mode 21/22 scan and ECU probe require an active J2534 K-Line device."
                if is_en else
                "Η σάρωση Mode 21/22 και το ECU probe απαιτούν ενεργή συσκευή J2534 K-Line."
            )
            return False
        return True

    def on_open_app_log(self):
        """Open logs/studio_app.log in the default system viewer."""
        log_path = get_app_log_path(get_data_subdir("logs"))
        if not log_path or not os.path.isfile(log_path):
            messagebox.showinfo("App Log", t("scan_log_missing", path=log_path or "logs/studio_app.log"))
            return
        try:
            if hasattr(os, "startfile"):
                os.startfile(log_path)
            else:
                webbrowser.open(f"file://{log_path}")
        except Exception as e:
            log.exception("Failed to open app log")
            messagebox.showerror("App Log", str(e))

    def on_toggle_debug_log(self):
        """Toggle GUI setup console log level between INFO and DEBUG."""
        handler = getattr(self, "_gui_log_handler", None)
        if handler is None:
            return
        is_dbg = bool(getattr(self, "_gui_debug_var", None) and self._gui_debug_var.get())
        handler.setLevel(logging.DEBUG if is_dbg else logging.INFO)
        log.info("Settings console log level set to %s", "DEBUG" if is_dbg else "INFO")

    def on_toggle_always_debug(self):
        """Persist startup DEBUG preference and apply it immediately."""
        always_dbg = bool(getattr(self, "_gui_always_debug_var", None) and self._gui_always_debug_var.get())
        set_app_pref("always_debug", always_dbg)
        if hasattr(self, "_gui_debug_var"):
            self._gui_debug_var.set(always_dbg)
        handler = getattr(self, "_gui_log_handler", None)
        if handler is not None:
            handler.setLevel(logging.DEBUG if always_dbg else logging.INFO)
        log.info("Always debug preference set to %s", always_dbg)

    def on_reprobe_ecu(self):
        """Re-run KWP2000 / Mode 21 / Mode 30 probe and update the active vehicle/VIN profile."""
        if not self._check_diag_ready():
            return

        self._diag_busy = True
        self._set_scan_buttons_state(tk.DISABLED)
        self._log_setup(f"\n[PROBE] Re-probing ECU capabilities for '{self.get_vehicle_name()}'...")
        worker_ref = self.worker

        def task():
            from toyota_probe import probe_vehicle_capabilities
            try:
                was_paused = worker_ref.paused
                worker_ref.paused = True
                drv = None
                dev = None
                had_ch = False
                registered_user = False
                with worker_ref.lock:
                    drv, dev = worker_ref.j2534, worker_ref.dev_id
                    had_ch = bool(worker_ref.ch_id and getattr(worker_ref.ch_id, "value", 0))
                    if had_ch and drv:
                        try:
                            drv.PassThruDisconnect(worker_ref.ch_id)
                        except Exception:
                            pass
                        worker_ref.ch_id = None
                    if drv and dev and getattr(dev, "value", 0):
                        worker_ref._external_dev_users += 1
                        registered_user = True
                try:
                    if registered_user and drv and dev and getattr(dev, "value", 0) and worker_ref.running:
                        dbg_streaming = bool(
                            getattr(self, "_gui_log_handler", None)
                            and self._gui_log_handler.level <= logging.DEBUG
                        )
                        caps = probe_vehicle_capabilities(
                            drv,
                            dev,
                            log_cb=(None if dbg_streaming else self._log_setup),
                            wait_silence_sec=(5.5 if had_ch else 0.0),
                            stop_fn=lambda: not worker_ref.running,
                        )
                    else:
                        caps = {}
                finally:
                    if drv and (worker_ref.dev_id or dev) and worker_ref.running:
                        use_dev = worker_ref.dev_id if worker_ref.dev_id and getattr(worker_ref.dev_id, "value", 0) else dev
                        new_ch, _ = worker_ref._connect_kline_channel(drv, use_dev, attempts=3, idle_first=True)
                        with worker_ref.lock:
                            if worker_ref.running and worker_ref.j2534 is drv and new_ch:
                                worker_ref.ch_id = new_ch
                    if registered_user:
                        with worker_ref.lock:
                            worker_ref._external_dev_users = max(0, worker_ref._external_dev_users - 1)
                            if not worker_ref.running and worker_ref._external_dev_users == 0 and not worker_ref.adapter:
                                worker_ref._close_j2534_handles_locked()
                    worker_ref.paused = was_paused

                if not caps or (not worker_ref.running and not caps.get("enhanced_protocol") and not caps.get("emps_addr")):
                    self._log_setup("[PROBE] Probe aborted before completion; profile unchanged.")
                    return

                def _save_and_report():
                    vin_cur = self.active_vehicle.get("vin", "")
                    self.vehicle_registry.save_capabilities(caps, vin=vin_cur)
                    self.active_vehicle = self.vehicle_registry.get_active()

                    proto = caps.get("enhanced_protocol") or "OBD-II only"
                    init_m = caps.get("enhanced_init") or "-"
                    efi_a = caps.get("efi_addr") or "N/A"
                    emps_a = caps.get("emps_addr") or "N/A"
                    m21 = "YES" if caps.get("mode21_supported") else "NO"
                    m30 = "YES" if caps.get("mode30_supported") else "NO"
                    m22 = "YES" if caps.get("mode22_emps_supported") else "NO"

                    summary = (
                        f"[PROBE] Done -> Protocol: {proto} ({init_m}) | EFI: {efi_a} | EPS: {emps_a}\n"
                        f"        Mode 21: {m21} | Active Tests (Mode 30): {m30} | EPS Mode 22: {m22}"
                    )
                    if hasattr(self, "txt_setup_log") and self.txt_setup_log.winfo_exists():
                        self.txt_setup_log.insert(tk.END, summary + "\n")
                        self.txt_setup_log.see(tk.END)
                    self.lbl_status_msg.configure(
                        text=t("status_probe_done", veh=self.get_vehicle_name(), proto=proto, m21=m21, m30=m30)
                    )

                self.call_in_main(_save_and_report)
            except Exception as e:
                log.exception("Re-Probe ECU failed")
                self._log_setup(f"[PROBE] Error: {e}")
            finally:
                self.call_in_main(lambda: setattr(self, "_diag_busy", False))
                self._set_scan_buttons_state(tk.NORMAL)

        threading.Thread(target=task, daemon=True).start()

    def on_scan_mode01_ext_and_mode30(self):
        """Quick scan of Mode 01 (0xA0-0xFF, bitmaps A0/C0/E0) and safe Mode 0x30 (30 00) on the live session."""
        if not self._check_diag_ready():
            return

        self._diag_busy = True
        self._set_scan_buttons_state(tk.DISABLED)
        log.info("[SCAN] Starting Mode 01 (0xA0-0xFF) & Mode 0x30 (30 00) scan...")
        worker_ref = self.worker

        def task():
            from toyota_enhanced import scan_mode01_extended_and_mode30
            try:
                with open_studio_enhanced_session(worker_ref, target="efi") as (drv, ch, ecu_addr, proto_id):
                    if not ch:
                        log.warning("[SCAN] Failed to open/reuse K-Line session for Mode 01/30 scan.")
                        return
                    proto_lbl = "ISO14230" if proto_id == 4 else "ISO9141"
                    log.info("[SCAN] Session ready: %s @ header 0x%02X", proto_lbl, ecu_addr)

                    res = scan_mode01_extended_and_mode30(
                        drv,
                        ch,
                        ecu_addr=ecu_addr,
                        protocol_id=proto_id,
                        stop_fn=lambda: not worker_ref.running,
                        progress_cb=lambda msg: log.info("%s", msg),
                    )

                    m01 = res.get("mode01")
                    ef_raw = m01.get(E12_ACTUATOR_STATUS_PID) if isinstance(m01, dict) else None
                    if ef_raw:
                        log.info("  [DECODED] Mode 01 PID 0xEF -> %s", format_e12_pid_ef(ef_raw))
                        self.call_in_main(self._update_e12_ef_badges, list(ef_raw))

                    m30 = res["mode30"]
                    req_hex = " ".join(f"{b:02X}" for b in m30["request"])
                    raw_hex = " ".join(f"{b:02X}" for b in m30["raw"][:16]) if m30["raw"] else "EMPTY"
                    pay_hex = " ".join(f"{b:02X}" for b in m30["payload"]) if m30["payload"] else "-"
                    if m30["supported"]:
                        log.info("  [MODE 30] SUPPORTED (req=[%s], payload=[%s], raw=[%s])", req_hex, pay_hex, raw_hex)
                    elif m30["nrc"] is not None:
                        log.info("  [MODE 30] NRC 7F 30 %02X (req=[%s], raw=[%s])", m30["nrc"], req_hex, raw_hex)
                    else:
                        log.info("  [MODE 30] No response (req=[%s])", req_hex)

                    if not worker_ref.running:
                        return
                    m30_ids = query_supported_active_tests(
                        drv, ch, ecu_addr=ecu_addr, tester_addr=EFI_TESTER_ADDR, protocol_id=proto_id,
                    )
                    if m30_ids:
                        log.info(
                            "  [MODE 30 BITMAP] Tester 0x%02X active IDs: %s",
                            EFI_TESTER_ADDR,
                            ", ".join(f"0x{i:02X}" for i in m30_ids),
                        )

                    log.info(
                        "[SCAN] Mode 01 (0xA0-0xFF) & Mode 30 finished: %d Mode 01 PIDs answered, Mode 30 supported=%s.",
                        len(res["mode01"]),
                        m30["supported"] or bool(m30_ids),
                    )
            except Exception as e:
                log.exception("Mode 01 extended & Mode 30 scan failed: %s", e)
            finally:
                self.call_in_main(lambda: setattr(self, "_diag_busy", False))
                self._set_scan_buttons_state(tk.NORMAL)

        threading.Thread(target=task, daemon=True).start()

    def on_scan_mode21(self):
        """Scan Toyota Mode 21 PIDs (0x00-0x7F) using the vehicle's stored protocol."""
        if not self._check_diag_ready():
            return

        self._diag_busy = True
        self._set_scan_buttons_state(tk.DISABLED)
        self._log_setup("\n[SCAN] Starting Mode 21 scan (0x00–0x7F)...")
        worker_ref = self.worker

        def task():
            from toyota_enhanced import query_mode21, MODE21_PIDS
            found_count = 0
            try:
                with open_studio_enhanced_session(worker_ref, target="efi") as (drv, ch, ecu_addr, proto_id):
                    if not ch:
                        self._log_setup("[SCAN] Failed to open Enhanced EFI session. Run Re-Probe ECU first.")
                        return
                    proto_lbl = "ISO14230" if proto_id == 4 else "ISO9141"
                    self._log_setup(f"[SCAN] Session open: {proto_lbl} @ EFI 0x{ecu_addr:02X}")

                    for pid in range(0x00, 0x80):
                        if not worker_ref.running:
                            break
                        raw = query_mode21(drv, ch, pid, ecu_addr=ecu_addr, protocol_id=proto_id)
                        if raw:
                            found_count += 1
                            known = MODE21_PIDS.get(pid)
                            hex_str = " ".join(f"{b:02X}" for b in raw[:8])
                            if known:
                                try:
                                    val = known[4](raw)
                                    self._log_setup(f"  [FOUND] PID 0x{pid:02X} ({known[0]}) = {val} {known[1]} [{hex_str}]")
                                except Exception:
                                    self._log_setup(f"  [FOUND] PID 0x{pid:02X} ({known[0]}) -> [{hex_str}]")
                            else:
                                self._log_setup(f"  [FOUND] PID 0x{pid:02X} (UNKNOWN) -> [{hex_str}]")
                        time.sleep(0.03)

                self._log_setup(f"[SCAN] Mode 21 finished: {found_count} PIDs found.")
            except Exception as e:
                self._log_setup(f"[SCAN] Mode 21 error: {e}")
            finally:
                self.call_in_main(lambda: setattr(self, "_diag_busy", False))
                self._set_scan_buttons_state(tk.NORMAL)

        threading.Thread(target=task, daemon=True).start()

    def on_scan_mode22(self):
        """Scan Mode 22 UDS DIDs on EFI and EMPS using the vehicle's stored profile."""
        if not self._check_diag_ready():
            return

        self._diag_busy = True
        self._set_scan_buttons_state(tk.DISABLED)
        self._log_setup("\n[SCAN] Starting Mode 22 scan (EFI + EPS)...")
        worker_ref = self.worker

        def task():
            from toyota_enhanced import query_mode22, MODE22_DIDS
            efi_found = 0
            emps_found = 0
            try:
                with open_studio_enhanced_session(worker_ref, target="efi") as (drv, ch, ecu_addr, proto_id):
                    if ch:
                        self._log_setup(f"[SCAN] Probing EFI 0x{ecu_addr:02X} (0xF1xx)...")
                        for lo in (0x01, 0x80, 0x90, 0x91, 0x92):
                            if not worker_ref.running:
                                break
                            raw = query_mode22(drv, ch, 0xF1, lo, ecu_addr=ecu_addr, retries=1, timeout_ms=150, protocol_id=proto_id)
                            if raw:
                                efi_found += 1
                                hex_str = " ".join(f"{b:02X}" for b in raw[:12])
                                known = MODE22_DIDS.get((0xEA, 0xF1, lo))
                                lbl = known[0] if known else "UNKNOWN"
                                self._log_setup(f"  [FOUND] EFI  DID 0xF1{lo:02X} ({lbl}) -> [{hex_str}]")
                            time.sleep(0.03)
                    else:
                        self._log_setup("[SCAN] EFI session unavailable for Mode 22.")

                with open_studio_enhanced_session(worker_ref, target="emps") as (drv, ch, emps_addr, proto_id):
                    if ch:
                        self._log_setup(f"[SCAN] Probing EPS 0x{emps_addr:02X} (0x0A00–0x0D0F)...")
                        for hi in (0x0A, 0x0B, 0x0C, 0x0D):
                            for lo in range(0x00, 0x10):
                                if not worker_ref.running:
                                    break
                                raw = query_mode22(drv, ch, hi, lo, ecu_addr=emps_addr, retries=1, timeout_ms=120, protocol_id=proto_id)
                                if raw:
                                    emps_found += 1
                                    hex_str = " ".join(f"{b:02X}" for b in raw[:8])
                                    known = MODE22_DIDS.get((0x40, hi, lo))
                                    lbl = known[0] if known else "UNKNOWN"
                                    self._log_setup(f"  [FOUND] EPS DID 0x{hi:02X}{lo:02X} ({lbl}) -> [{hex_str}]")
                                time.sleep(0.02)
                    else:
                        self._log_setup("[SCAN] EPS session unavailable for Mode 22.")

                self._log_setup(f"[SCAN] Mode 22 finished: {efi_found} EFI + {emps_found} EPS DIDs found.")
            except Exception as e:
                self._log_setup(f"[SCAN] Mode 22 error: {e}")
            finally:
                self.call_in_main(lambda: setattr(self, "_diag_busy", False))
                self._set_scan_buttons_state(tk.NORMAL)

        threading.Thread(target=task, daemon=True).start()


# ─────────────────────────────────────────────────────────────────────────────
# GPS Login Dialog
# ─────────────────────────────────────────────────────────────────────────────
class GpsLoginDialog(tk.Toplevel):
    """
    Modal dialog that asks the user for GPS tracking credentials.
    Saves them to .env (via toyota_gps_api.save_gps_config) and returns
    the populated config dict through self.result (None if cancelled).

    Usage:
        dlg = GpsLoginDialog(parent, prefill_cfg)
        parent.wait_window(dlg)
        if dlg.result:
            use dlg.result
    """

    BG        = "#0f172a"
    BG_CARD   = "#1e293b"
    BG_INPUT  = "#090d16"
    FG        = "#f8fafc"
    FG_MUTED  = "#94a3b8"
    FG_ACCENT = "#38bdf8"
    FG_WARN   = "#fbbf24"
    BTN_OK    = "#059669"
    BTN_CANCEL = "#374151"
    BORDER    = "#334155"

    def __init__(self, parent, prefill_cfg=None):
        super().__init__(parent)
        self.result = None
        self._prefill = prefill_cfg or {}

        self.title(t("gps_dlg_title"))
        self.configure(bg=self.BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._build_ui()
        self._center_on_parent(parent)
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

    def _center_on_parent(self, parent):
        self.update_idletasks()
        w, h = 500, 425
        px = parent.winfo_x() + (parent.winfo_width()  - w) // 2
        py = parent.winfo_y() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(10, px)}+{max(10, py)}")

    def _lbl(self, parent, text, fg=None, **kw):
        return tk.Label(parent, text=text, font=("Segoe UI", 9, "bold"),
                        fg=fg or self.FG, bg=parent.cget("bg"), **kw)

    def _entry(self, parent, show=None, width=28):
        return tk.Entry(parent, font=("Segoe UI", 9), bg=self.BG_INPUT,
                        fg=self.FG_ACCENT, relief="flat", width=width,
                        insertbackground=self.FG_ACCENT,
                        highlightbackground=self.BORDER, highlightthickness=1,
                        **({} if show is None else {"show": show}))

    def _build_ui(self):
        # ── Header ────────────────────────────────────────────────────────────
        hdr = tk.Frame(self, bg="#0c1a2e", padx=18, pady=14)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text=t("gps_dlg_hdr"),
                 font=("Segoe UI", 13, "bold"), fg=self.FG_ACCENT,
                 bg="#0c1a2e").pack(anchor="w")
        tk.Label(hdr,
                 text=t("gps_dlg_sub"),
                 font=("Segoe UI", 9), fg=self.FG_MUTED, bg="#0c1a2e",
                 justify="left").pack(anchor="w", pady=(4, 0))

        # ── Body ──────────────────────────────────────────────────────────────
        body = tk.Frame(self, bg=self.BG, padx=20, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        card = tk.Frame(body, bg=self.BG_CARD, padx=16, pady=14,
                        highlightbackground=self.BORDER, highlightthickness=1)
        card.pack(fill=tk.X, pady=(0, 10))

        g = tk.Frame(card, bg=self.BG_CARD)
        g.pack(fill=tk.X)

        # Row 0: API URL
        self._lbl(g, t("gps_dlg_url_lbl")).grid(row=0, column=0, sticky="w", pady=5)
        self.ent_url = self._entry(g, width=42)
        self.ent_url.grid(row=0, column=1, columnspan=3, sticky="we", padx=(8, 8), pady=5)
        self.ent_url.insert(0, self._prefill.get("base_url") or "https://gprs.gr")

        # Row 1: Username / Password
        self._lbl(g, "Username:").grid(row=1, column=0, sticky="w", pady=5)
        self.ent_user = self._entry(g, width=25)
        self.ent_user.grid(row=1, column=1, sticky="w", padx=(8, 16), pady=5)
        self.ent_user.insert(0, self._prefill.get("username", ""))

        self._lbl(g, "Password:").grid(row=1, column=2, sticky="w", pady=5)
        self.ent_pass = self._entry(g, show="*", width=20)
        self.ent_pass.grid(row=1, column=3, sticky="w", padx=8, pady=5)
        self.ent_pass.insert(0, self._prefill.get("password", ""))

        # Show / hide password toggle
        self._show_pass = tk.BooleanVar(value=False)
        tk.Checkbutton(card, text=t("gps_dlg_show_pass"), variable=self._show_pass,
                       command=self._toggle_pass, bg=self.BG_CARD, fg=self.FG_MUTED,
                       selectcolor=self.BG_INPUT, activebackground=self.BG_CARD,
                       font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 8))

        # Row 1: API Key
        card2 = tk.Frame(body, bg=self.BG_CARD, padx=16, pady=12,
                         highlightbackground=self.BORDER, highlightthickness=1)
        card2.pack(fill=tk.X, pady=(0, 10))
        self._lbl(card2, t("gps_dlg_token_lbl"), fg=self.FG_WARN).pack(anchor="w")
        tk.Label(card2, text=t("gps_dlg_token_hint"),
                 font=("Segoe UI", 8), fg=self.FG_MUTED, bg=self.BG_CARD).pack(anchor="w")
        self.ent_token = self._entry(card2, width=52)
        self.ent_token.configure(fg=self.FG_WARN, insertbackground=self.FG_WARN)
        self.ent_token.pack(fill=tk.X, pady=(6, 0))
        self._raw_token = (self._prefill.get("api_token", "") or "").strip()
        self._masked_token = toyota_gps_api.mask_api_key(self._raw_token)
        self.ent_token.insert(0, self._masked_token)

        # Row 2: IMEI / Vehicle name
        card3 = tk.Frame(body, bg=self.BG_CARD, padx=16, pady=10,
                         highlightbackground=self.BORDER, highlightthickness=1)
        card3.pack(fill=tk.X)
        g3 = tk.Frame(card3, bg=self.BG_CARD)
        g3.pack(fill=tk.X)
        self._lbl(g3, t("gps_dlg_imei_lbl")).grid(row=0, column=0, sticky="w")
        self.ent_imei = self._entry(g3, width=22)
        self.ent_imei.configure(fg="#10b981", insertbackground="#10b981")
        self.ent_imei.grid(row=0, column=1, sticky="w", padx=(8, 0))
        imei_val = self._prefill.get("imei") or self._prefill.get("object_name", "")
        self.ent_imei.insert(0, imei_val)

        # ── Footer buttons ─────────────────────────────────────────────────────
        foot = tk.Frame(self, bg=self.BG, padx=20, pady=10)
        foot.pack(fill=tk.X, side=tk.BOTTOM)

        btn_ok = tk.Button(foot, text=t("gps_dlg_ok"),
                           font=("Segoe UI", 10, "bold"),
                           bg=self.BTN_OK, fg="#ffffff", relief="flat",
                           cursor="hand2", command=self._on_ok)
        btn_ok.pack(side=tk.RIGHT, padx=(8, 0))
        btn_ok.bind("<Enter>", lambda e: btn_ok.configure(bg="#10b981"))
        btn_ok.bind("<Leave>", lambda e: btn_ok.configure(bg=self.BTN_OK))

        btn_cancel = tk.Button(foot, text=t("gps_dlg_cancel"),
                               font=("Segoe UI", 10),
                               bg=self.BTN_CANCEL, fg="#f8fafc", relief="flat",
                               cursor="hand2", command=self._on_cancel)
        btn_cancel.pack(side=tk.RIGHT)
        btn_cancel.bind("<Enter>", lambda e: btn_cancel.configure(bg="#4b5563"))
        btn_cancel.bind("<Leave>", lambda e: btn_cancel.configure(bg=self.BTN_CANCEL))

        tk.Label(foot, text=t("gps_dlg_footer"),
                 font=("Segoe UI", 8), fg=self.FG_MUTED, bg=self.BG).pack(side=tk.LEFT)

    def _toggle_pass(self):
        self.ent_pass.configure(show="" if self._show_pass.get() else "*")

    def _on_ok(self):
        raw_url   = self.ent_url.get().strip()
        username  = self.ent_user.get().strip()
        password  = self.ent_pass.get()
        entered_tok = self.ent_token.get().strip()
        raw_tok = getattr(self, "_raw_token", "")
        masked_tok = getattr(self, "_masked_token", "")
        if "*" in entered_tok:
            # Masked placeholder (possibly partially edited): keep the real key.
            api_token = raw_tok
        else:
            api_token = raw_tok if (raw_tok and entered_tok == masked_tok) else entered_tok
        imei_raw  = self.ent_imei.get().strip()

        if not raw_url or not (api_token or (username and password)):
            messagebox.showwarning(
                t("gps_dlg_warn_t"),
                t("gps_dlg_warn_m"),
                parent=self
            )
            return

        is_imei = imei_raw.isdigit() and len(imei_raw) >= 10
        base_url = toyota_gps_api.normalize_base_url(raw_url)
        cfg = {
            "base_url":    base_url,
            "username":    username,
            "password":    password,
            "api_token":   api_token,
            "imei":        imei_raw if is_imei else "",
            "object_name": "" if is_imei else imei_raw,
        }
        toyota_gps_api.save_gps_config(cfg)
        self.result = cfg
        self.destroy()

    def _on_cancel(self):
        self.result = None
        self.destroy()


def _ensure_gps_credentials(parent_widget):
    """
    Checks whether GPS credentials are available.
    If not, opens GpsLoginDialog and blocks until the user finishes.
    Returns the config dict (with credentials) or None if the user cancelled.
    """
    cfg = toyota_gps_api.load_gps_config()
    has_creds = bool(
        cfg.get("api_token") or (cfg.get("username") and cfg.get("password"))
    )
    if has_creds:
        return cfg

    dlg = GpsLoginDialog(parent_widget, prefill_cfg=cfg)
    parent_widget.wait_window(dlg)
    if dlg.result:
        return dlg.result
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Application Entry Point
# ─────────────────────────────────────────────────────────────────────────────
def main():
    setup_app_logging(get_data_subdir("logs"))
    log.info("Version %s | %s", APP_VERSION, sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    app = ToyotaStudioApp()
    app.mainloop()


if __name__ == "__main__":
    main()
