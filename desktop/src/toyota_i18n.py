"""
Bilingual Internationalization (i18n) Support for Toyota Diagnostic Suite Pro.
Supports English ('en', default) and Greek ('el').
Persists selected language in vehicle_profile.json.
"""

import os
import sys
import json

SUPPORTED_LANGUAGES = ("en", "el")
DEFAULT_LANGUAGE = "en"

_current_lang = None


def _candidate_profile_paths():
    """Return candidate paths for vehicle_profile.json in priority order."""
    paths = []
    here = os.path.dirname(os.path.abspath(__file__))

    # 1. Repo layout: OBD/desktop/src -> OBD/data/templates/vehicle_profile.json
    repo_root = os.path.dirname(os.path.dirname(here))
    repo_prof = os.path.join(repo_root, "data", "templates", "vehicle_profile.json")
    if os.path.exists(os.path.join(repo_root, "data", "templates")) or os.path.exists(repo_prof):
        paths.append(repo_prof)

    # 2. Installed runtime C:\OBD\templates\vehicle_profile.json
    if os.path.exists(r"C:\OBD"):
        paths.append(os.path.join(r"C:\OBD", "templates", "vehicle_profile.json"))

    # 3. Frozen executable or flat base dir
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else here
    paths.append(os.path.join(base, "templates", "vehicle_profile.json"))

    # Deduplicate while preserving order
    seen = set()
    unique = []
    for p in paths:
        norm = os.path.normcase(os.path.abspath(p))
        if norm not in seen:
            seen.add(norm)
            unique.append(p)
    return unique


def _load_profile_prefs() -> dict:
    """Load persisted UI preferences from the first readable vehicle_profile.json."""
    for path in _candidate_profile_paths():
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def get_app_pref(key: str, default=None):
    """Read a persisted application preference from vehicle_profile.json."""
    data = _load_profile_prefs()
    return data.get(key, default)


def set_app_pref(key: str, value) -> None:
    """Persist an application preference in vehicle_profile.json across candidate paths."""
    candidates = _candidate_profile_paths()
    wrote_any = False
    for path in candidates:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            data[key] = value
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
                wrote_any = True
            except Exception:
                pass

    if not wrote_any and candidates:
        target = candidates[0]
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                json.dump({"vehicle_name": "Toyota VVT-i", key: value}, f, indent=2, ensure_ascii=False)
        except Exception:
            pass


def get_language() -> str:
    """Load the saved UI language ('en' or 'el'). Defaults to 'en'."""
    global _current_lang
    if _current_lang in SUPPORTED_LANGUAGES:
        return _current_lang

    lang = get_app_pref("language", DEFAULT_LANGUAGE)
    if lang in SUPPORTED_LANGUAGES:
        _current_lang = lang
        return lang

    _current_lang = DEFAULT_LANGUAGE
    return _current_lang


def set_language(lang: str) -> str:
    """Persist the selected language ('en' or 'el') and update cache."""
    global _current_lang
    if lang not in SUPPORTED_LANGUAGES:
        lang = DEFAULT_LANGUAGE
    _current_lang = lang
    set_app_pref("language", lang)
    return lang


TRANSLATIONS = {
    "en": {
        # Window & Header
        "app_title": "Toyota Diagnostic Suite Pro",
        "hdr_vehicle": "🚗 Vehicle:",
        "status_disconnected": "● DISCONNECTED",
        "status_connecting": "● CONNECTING...",
        "status_probing": "● PROBING ECU...",
        "status_reconnecting": "● RECONNECTING K-LINE...",
        "status_hardware": "● J2534 HARDWARE ONLINE",
        "btn_connect": "🟢 Connect",
        "btn_disconnect": "🔴 Disconnect",
        "btn_about": "ℹ️ About",

        # Tabs (Clean short names)
        "tab_telemetry": "  📊 Telemetry  ",
        "tab_dtc": "  🔍 Health Check  ",
        "tab_active": "  ⚡ Active Tests  ",
        "tab_customize": "  ⚙️ Customizations  ",
        "tab_analyzer": "  📈 Analysis & GPS  ",
        "tab_setup": "  🛠️ Settings  ",

        # Statusbar
        "status_ready": "⚡ Ready. Select «Connect» to start.",
        "status_connected": "Connected successfully ({mode}).",
        "status_probe_hint": " Active Tests / Mode 21 not detected yet: run «Re-Probe ECU» in Settings (takes about a minute).",
        "log_need_connection": "Wait until the status shows Connected before starting a log. Nothing is recorded while connecting.",
        "status_probing_msg": "First-connect ECU probe (KWP2000 / Mode 21 / Active Tests)...",
        "status_probe_done": "ECU Probe ({veh}): {proto} | Mode21={m21} | ActiveTests={m30}",
        "status_reconnecting_msg": "K-Line lost (engine off?). Waiting for automatic 5-Baud reconnect...",
        "status_disconnected_msg": "Disconnected.",
        "status_connecting_panda": "Connecting via OBD/CAN (High-Speed CAN)...",
        "status_connecting_xhorse": "Connecting via OBD ({proto})...",
        "status_active_vehicle": "Active vehicle: {name}",
        "status_catalog_loaded": "Official Toyota catalog loaded successfully!",
        "status_drivers_refreshed": "Drivers and catalog status refreshed.",
        "samples_init": "Samples: 0 | 0 Hz | K-Line 10.4k",
        "samples_count": "Samples: {count}",

        # Tab 1: Telemetry
        "chk_fast": "⚡ FAST MODE (6 PIDs, ~1.2 Hz)",
        "chk_always_log": "Always log when connected",
        "btn_log_start": "▶️ Start CSV Logging",
        "btn_log_stop": "⏹️ Stop Logging",
        "log_idle": "Logging: Inactive",
        "log_saved": "Logging: Saved",
        "log_active": "Logging: {name}",
        "log_error": "Logging stopped: {err}",
        "log_error_title": "CSV Logging",
        "log_error_start": "Could not create the CSV log file:\n{err}",
        "btn_reset_stats": "🔄 Reset Min/Max",
        "mode_info_btn": "ⓘ FAST vs FULL",
        "mode_info_title": "FAST MODE vs FULL MODE (Logging)",
        "mode_info_intro": ("FAST MODE drops speed, load and fuel system status to log about 1.7× faster on the Corolla's slow "
                            "K-Line (10.400 baud), so you can catch quick WOT stabs, timing cut and momentary voltage sags. "
                            "On ISO 9141-2 every PID request to the ECU costs ~100–130 ms, so the fewer PIDs you request per "
                            "cycle, the denser the data written to the log."),
        "mode_info_col_feat": "Feature",
        "mode_info_col_fast": "FAST MODE (6 PIDs per sample)",
        "mode_info_col_full": "FULL MODE (10 PIDs per sample)",
        "mode_info_r_rate": "Sampling rate",
        "mode_info_v_rate_fast": "~1.2 Hz (about 1.7× FULL)",
        "mode_info_v_rate_full": "~0.7 – 0.9 Hz (~1 sample/sec)",
        "mode_info_r_logged": "Continuously logged",
        "mode_info_v_logged_fast": "RPM, STFT, MAF, Ignition Advance, TPS (+ voltage if the cable provides it)",
        "mode_info_v_logged_full": "All of FAST + Speed, Load, Coolant, LTFT, Fuel System",
        "mode_info_r_ect": "Coolant (ECT) & LTFT",
        "mode_info_v_ect_fast": "Read in turn, one per sample: each refreshed about every 1.7 s",
        "mode_info_v_ect_full": "Refreshed on every sample",
        "mode_info_r_enh": "Enhanced (--fast)",
        "mode_info_v_enh_fast": "5 Mode 01 + 8 core Mode 21 (VVT, Knock, Inj PW, A/F)",
        "mode_info_v_enh_full": "11 Mode 01 + all 36 Mode 21 PIDs",
        "mode_info_r_best": "Best for",
        "mode_info_v_best_fast": "WOT pulls, advance/knock checks, MAF/IDC curve, voltage sags",
        "mode_info_v_best_full": "General diagnostics, warm-up, OBD vs GPS speed, TPS & closed/open loop",
        "mode_info_close": "Close",
        "mode_info_hint": ("⚡ FAST = 6 PIDs @ ~1.2 Hz (no speed/load) · FULL = 10 PIDs @ ~0.7 Hz "
                           "(full diagnostics) — click «ⓘ FAST vs FULL» for details"),
        "card_volt_t": "ECU VOLTAGE (V)",
        "card_rpm_t": "ENGINE SPEED (RPM)",
        "card_spd_t": "SPEED (KM/H)",
        "card_spd_s": "Gearbox / VSS",
        "card_trim_t": "TOTAL TRIM (%)",
        "card_maf_t": "AIRFLOW MAF",
        "card_ect_t": "COOLANT TEMP (ECT)",
        "card_ect_s": "Coolant Sensor",
        "card_adv_t": "IGNITION ADV (°)",
        "volt_sag_sub": "⚠️ LOW VOLTAGE < 12.0V!",
        "osc_volt": "⚡ ECU Voltage",
        "osc_dyn": "🏎️ RPM OSCILLOSCOPE (Green: RPM) & FUEL TRIM (Yellow: % with ±15% Limits)",

        # Tab 2: Health Check
        "btn_scan_dtc": "🔍 Full 5-ECU Health Check",
        "btn_clear_dtc": "🗑️ Clear All DTCs",
        "btn_export_dtc": "💾 Save Report",
        "ecu_efi": "Engine & ECT\n(0xEA / 0x6A)",
        "ecu_emps": "Electric Steering\n(0x32 / 0x40)",
        "ecu_abs": "Brakes ABS/VSC\n(0x29 / 0x28)",
        "ecu_srs": "Airbag System\n(0x58 / 0x15)",
        "ecu_immo": "Immobiliser\n(0x54 / 0xA5)",
        "ecu_standby": "Standby",
        "ecu_fault": "FAULT",
        "ecu_ok": "OK (Clean)",
        "ecu_no_resp": "N/A",
        "ecu_no_resp_sub": "No response",
        "ecu_cleared": "CLEARED",
        "ecu_cnt_zero": "0 Faults",
        "ecu_cnt_n": "{n} Fault(s)",
        "col_ecu": "ECU Module",
        "col_code": "DTC Code",
        "col_desc": "Fault Description",
        "dtc_guide_title": "📘 OFFICIAL TOYOTA DIAGNOSTIC GUIDELINE",
        "dtc_guide_hint": "Select a DTC code from the list to view technical details, probable causes, and inspection checks.",
        "dtc_clear_summary": "{confirmed}/{attempted} contacted ECUs acknowledged a clear request. Run a new Health Check to refresh the displayed codes.",
        "dtc_clear_ack": "Acknowledged",
        "dtc_clear_rejected": "Rejected",
        "dtc_clear_unconfirmed": "No acknowledgement",
        "dtc_clear_skipped": "Not attempted",
        "dtc_scanning_status": "Running 5-ECU Health Check (EFI, EPS, ABS, SRS, Immo)...",
        "dtc_done_faults": "Health Check complete: Found {n} fault code(s)!",
        "dtc_done_clean": "Health Check complete: All ECUs clean (0 faults)!",
        "dtc_done_no_resp": "Health Check complete: No ECU responded. Check ignition ON and cable connection.",
        "dtc_clearing_status": "Sending fault code clear command...",
        "dtc_clear_confirm_t": "Confirm Clear",
        "dtc_clear_confirm_m": "Are you sure you want to clear all fault codes (DTCs) from all ECUs?",
        "dtc_clear_done_t": "Completed",

        # Tab 3: Active Tests
        "act_warn_title": "⚠️ ACTIVE TESTS SAFETY WARNING:",
        "act_warn_desc": "Vehicle parked, handbrake on. Each test shows whether the engine must be OFF or RUNNING. A test is sent only if the ECU lists its id, and control always returns to the ECU.",
        "act_fp_title": "⛽ Fuel Pump (Circuit Opening Relay)",
        "act_fp_desc": "Activates the fuel pump for 5 seconds (fuel line pressure / leak check).",
        "act_fp_btn": "▶️ Test Fuel Pump (5 sec)",
        "act_cyl_title": "✂️ Cylinder Power Balance (Cut Injector)",
        "act_cyl_desc": "Momentarily cuts injection per cylinder at idle. If healthy, RPM drops immediately.",
        "act_cyl_btn": "Cut Cyl. {n}",
        "act_vvt_title": "⚙️ VVT-i Actuator (OCV Advance Step Test)",
        "act_vvt_desc": "Commands an advance step to the OCV solenoid. At idle, the engine should stumble noticeably.",
        "act_vvt_btn": "▶️ Test OCV Valve (5 sec)",
        "act_aux_title": "⚡ Auxiliary Actuators & Relays",
        "act_fan_lo": "🌀 Cooling Fan Lo",
        "act_fan_hi": "🌀 Cooling Fan Hi",
        "act_ac": "❄️ A/C Clutch (3x)",
        "act_mil": "💡 Test MIL Bulb (3x)",
        "act_evap": "💨 EVAP Purge VSV",
        "act_emps": "⚠️ EPS P/S Lamp",
        "act_console_title": "💻 TECHSTREAM MODE 0x30 CONSOLE",
        "act_ready": "Ready for testing",
        "act_sys_init": "[SYSTEM] Select any test to start a Techstream Mode 0x30 / KWP2000 command.\n",
        "act_running": "Running: {name}...",
        "act_ok": "COMPLETED SUCCESSFULLY",
        "act_fail": "FAILED / TIMEOUT",
        "act_e12_bits_title": "🔌 Output tests (ON for 3 s, then OFF)",
        "act_e12_bits_desc": "Exactly the frames Techstream sent to this engine ECU, named as in Techstream (fuel pump and EVAP VSV also confirmed on the car).",
        "act_e12_btn_named": "{name}\n{code}",
        "act_e12_name_fuel_pump": "Fuel pump",
        "act_e12_name_evap_vsv": "EVAP purge VSV",
        "act_e12_name_idle_fc_prohibit": "Idle fuel cut prohibit",
        "act_e12_name_tc_te1": "Connect TC and TE1",
        "act_e12_name_ac_cut": "A/C cut signal",
        "act_e12_name_injection_volume": "Injection volume",
        "act_e12_name_isc_step": "ISC step position (idle)",
        "act_e12_req_off": "🔑 Ignition ON, engine OFF",
        "act_e12_req_run": "🚗 Engine RUNNING at idle (parked)",
        "act_e12_req_run_ac": "🚗 Engine RUNNING at idle, A/C switched ON",
        "act_e12_desc_fuel_pump": "Runs the fuel pump for 3 s. Listen near the fuel tank (under the rear seat): a steady hum. With the engine running the pump is already on, so nothing changes.",
        "act_e12_desc_evap_vsv": "Opens the purge valve between the charcoal canister and the intake. The valve clicks rapidly while it is on.",
        "act_e12_desc_idle_fc_prohibit": "Stops the ECU from cutting fuel when the throttle closes (deceleration fuel cut). No effect with the engine stopped.",
        "act_e12_desc_tc_te1": "Same as bridging TC and TE1 in the diagnostic connector: the ECU fixes the ignition at base timing, for a check with a timing light.",
        "act_e12_desc_ac_cut": "Sends the A/C cut signal: the compressor clutch disengages (click, small change in idle). No effect with the engine stopped or the A/C off.",
        "act_e12_desc_injection_volume": "Changes the injected fuel quantity at idle; idle and fuel trims react. 0x40 is the minimum of Techstream's range (about -12.5 %, leaner), 0xFF the maximum (about +24.8 %, richer). No effect with the engine stopped.",
        "act_e12_desc_isc_step": "Moves the idle air control to a fixed position recorded with the engine stopped; PID 01 E6 follows the value. ENGINE OFF ONLY: at a running idle these low positions cut the idle air and the engine can stall, so the test is not sent while the engine runs.",
        "act_e12_vals_title": "🎚️ Parameter tests (captured values only)",
        "act_e12_vals_desc": "Set a one-byte value for 3 s, then return control to the ECU. Only the values Techstream sent; each run asks for confirmation.",
        "act_e12_tools_title": "🧰 ECU test list & stop",
        "act_e12_read_btn": "🔎 Read ECU test list",
        "act_e12_stop_btn": "⏹ Stop / return control to ECU",
        "act_e12_supported": "ECU declares tests: {ids}",
        "act_e12_supported_unknown": "ECU test list not read yet (it is read before every test).",
        "act_e12_confirm_title": "Parameter test",
        "act_e12_confirm_value": "{label}\n\n{desc}\n\nRequires: {req}\n\nHeld for 3 seconds, then control returns to the ECU.\n\nRun it?",
        "act_e12_wrong_ecu": "These tests are valid only on the ISO 9141-2 engine ECU (0x33 session). Nothing was sent.",
        "act_e12_not_declared": "NOT SENT: the ECU does not declare this test",
        "act_e12_no_bitmap": "NOT SENT: the ECU did not report its test list",
        "act_e12_no_reply": "NO ACKNOWLEDGEMENT FROM ECU",
        "act_e12_engine_running": "NOT SENT: engine is running (this test is only for a stopped engine)",
        "act_e12_no_rpm": "NOT SENT: could not read the engine speed",
        "act_e12_stopped": "STOPPED, control returned to ECU",
        "act_e12_stop_requested": "Stop requested: switching off and returning control...",
        "act_e12_returned": "Control returned to the ECU",
        "act_e12_ef_title": "📡 LIVE OUTPUTS (PID 01 EF)",
        "act_e12_ef_ac": "A/C",
        "act_e12_ef_fp": "Fuel pump",
        "act_e12_ef_evap": "EVAP VSV",
        "volt_stub_sub": "Fixed 12.0 V: possibly the cable's dummy value",

        # Tab 4: Analysis & GPS
        "lbl_obd_csv": "OBD CSV Log:",
        "lbl_gps_csv": "GPS Tracker CSV:",
        "btn_browse": "Browse...",
        "btn_latest": "Latest",
        "btn_auto": "Auto",
        "btn_sync_obd": "☁️ Sync",
        "btn_dl_gps_range": "📅 Custom",
        "btn_run_an": "📊 Run Full Analysis",
        "btn_popout": "🔍 Open Full Window",
        "btn_export_txt": "💾 Export (.txt)",
        "btn_copy_txt": "📋 Copy",
        "an_elec_t": "ELECTRICAL STABILITY",
        "an_elec_s": "Sags: --",
        "an_drop_t": "GROUND DROP (ΔV)",
        "an_drop_s": "Battery vs ECU",
        "an_fuel_t": "MIXTURE & FUEL TRIMS",
        "an_fuel_s": "Cruise LTFT: --",
        "an_spd_t": "SPEEDO VS GPS",
        "an_spd_s": "WOT Pulls: --",
        "rep_ph_title": "📈 EMBEDDED REPORT VIEWER (IN-APP REPORT VIEWER)",
        "rep_ph_desc": "Select an OBD CSV log file (and optionally a GPS Tracker CSV) and click «Run Full Analysis».\nThe full report with charts, WOT acceleration tables, and mechanical insights will appear automatically here.",
        "an_running": "Running statistical data analysis...",
        "an_done": "Analysis completed successfully! Report is displayed in-app.",
        "an_gps_done": "GPS report generated successfully in-app!",

        # Tab 5: Customizations
        "cust_title": "⚙️ Comfort Customizations (Techstream Customize): {name}",
        "cust_refresh": "🔄 Refresh Compatibility",
        "cust_read_all": "📥 Read All",
        "cust_cats": "Categories:",
        "cust_all_cats": "⭐ All Customizations",
        "cust_col_name": "Setting Parameter",
        "cust_col_ecu": "ECU Module",
        "cust_col_cur": "Current Value",
        "cust_col_choices": "Available Options",
        "cust_col_action": "Status",
        "cust_press_read": "❓ (Click Read All)",
        "cust_binary": "Binary (0/1)",
        "cust_ready": "Ready",
        "cust_verified": "Verified",
        "cust_unverified": "Unverified",
        "cust_read_again": "The ECU acknowledged the write. Read the setting again to verify its current value.",
        "cust_incompat_title": "ℹ️ Mechanical / Analog Comfort Modules",
        "cust_incompat_msg": (
            "The selected vehicle «{name}» uses classic analog K-Line modules\n"
            "without a digital CAN Body Gateway (Multiplexing).\n\n"
            "Factory digital Techstream customizations (such as auto door lock,\n"
            "light timers, remote windows) are supported on CAN-bus models\n"
            "(e.g. Toyota Yaris, Auris, Prius, Corolla E150/E210, RAV4, C-HR, etc.)."
        ),
        "cust_nocat_title": "📦 Catalog Download Required (catalog.sqlite)",
        "cust_nocat_msg": (
            "To view compatible customizations for your vehicle,\n"
            "the official Techstream catalog (~328 MB) is required."
        ),
        "cust_nocat_btn": "⬇️ Download Catalog from GitHub",

        # Tab 6: Settings
        "lang_card_title": "🌐 Application Language / Γλώσσα Εφαρμογής",
        "lang_label": "Interface & Reports Language:",
        "lang_hint": "Changes apply immediately and are saved automatically.",
        "lang_switched_status": "Language changed to English.",
        "upd_btn": "🔄 Check for Updates...",
        "fleet_title": "🚗 Vehicle Manager",
        "fleet_desc": "Save multiple vehicles, auto-cross-check VIN, and configure communication preferences.",
        "fleet_active": "Active: {name} | Protocol: {proto} | VIN: {vin}",
        "fleet_no_vin": "Not registered",
        "fleet_btn": "⚙️ Open Vehicle Manager...",
        "adap_title": "🔌 Connection & Driver",
        "adap_desc": "Choose 1. OBD or 2. OBD/CAN to install drivers or run a protocol support check. Click ⓘ for cable details.",
        "adap_info_title": "Diagnostic Cable Types (OBD vs OBD/CAN)",
        "adap_info_body": (
            "• 1. OBD  →  Xhorse Mini VCI (J2534 PassThru / MVCI32.dll)\n"
            "  Supports both K-Line (ISO 9141-2, KWP2000, M-OBD) for older Toyota/Lexus "
            "models and High-Speed CAN (ISO 15765-4) for newer models.\n\n"
            "• 2. OBD/CAN  →  Comma Panda (Direct USB CAN)\n"
            "  Supports High-Speed CAN (ISO 15765-4, 500 kbps) for CAN-equipped Toyota/Lexus "
            "models (2005+)."
        ),
        "adap_toggle_title": "Cable Selection",
        "adap_toggle_msg": "Preferred cable set to: {label}",
        "adap_refresh_btn": "🔄 Refresh",
        "cable_conn_ok": "🟢 Connected",
        "cable_conn_no": "🔴 Not connected",
        "cable_drv_missing_m": "OBD driver (MVCI32.dll) is not installed.\n\nClick «⚡ 1-Click Install Driver» first.",
        "cable_not_conn_t": "Cable Not Connected",
        "cable_not_conn_m": "No OBD cable detected on USB.\n\nPlug your OBD cable into USB first, then try «🔎 Protocol Support Check» again.",
        "cable_not_conn_confirm_m": (
            "No FTDI/VCP USB cable port was detected in Windows Registry.\n\n"
            "If your J2534 cable is already plugged in (using a non-VCP driver), click Yes to probe PassThru directly, "
            "or No to cancel and connect the cable first."
        ),
        "xh_title": "1. OBD",
        "xh_ok": "🟢 Installed",
        "xh_missing": "🔴 Not found",
        "xh_btn": "⚡ 1-Click Install Driver",
        "xh_scan_btn": "🔎 Protocol Support Check",
        "cable_card_title": "🔌 Protocol Support Check",
        "cable_empty": "No protocol check saved yet. Connect your OBD cable and click «🔎 Protocol Support Check».",
        "cable_scanning": "Running protocol support check (Registry, USB port, Version, READ_VBATT, Protocols)...",
        "cable_scan_done": "Cable scan completed and saved ({fw}).",
        "cable_lbl_dev": "Device Name (Registry):",
        "cable_lbl_port": "USB Port:",
        "cable_lbl_fw": "Firmware Version:",
        "cable_lbl_dll": "DLL Version:",
        "cable_lbl_api": "J2534 API Version:",
        "cable_lbl_vbatt": "Pin 16 (READ_VBATT):",
        "cable_vbatt_stub_note": "Mini VCI v1.03 firmware often returns default 12.00V on the bench without a vehicle",
        "cable_col_id": "ID",
        "cable_col_proto": "Protocol",
        "cable_col_speed": "Speed",
        "cable_col_status": "Status",
        "cable_col_usage": "Toyota Usage",
        "cable_stat_ok": "✅ Supported",
        "cable_stat_no": "❌ Unsupported",
        "cable_use_kline": "Older Toyota (e.g. Corolla E120, Yaris XP10, Avensis T250)",
        "cable_use_kwp": "Toyota Enhanced (Mode 21/22, K-Line Active Tests)",
        "cable_use_can_raw": "Raw CAN frames & bus sniffing",
        "cable_use_iso15765": "Newer Toyota (2005+), UDS, VIN, Customizations",
        "cable_use_j1850_vpw": "Older GM / US vehicles",
        "cable_use_j1850_pwm": "Older Ford vehicles",
        "cable_use_sci": "Legacy Chrysler only (not used by Toyota)",
        "cable_summary_ok": "💡 Summary: Cable is 100% functional and supports both K-Line (older Toyota) and CAN / ISO 15765-2 (newer Toyota, VIN, UDS, Customizations). Click «🟢 Connect» to start.",
        "cable_summary_partial": "💡 Summary: J2534 interface responded, but some expected Toyota protocols were unavailable.",
        "pd_title": "2. OBD/CAN",
        "pd_ok": "🟢 Ready",
        "pd_pkg": "🟡 Package OK (no USB)",
        "pd_missing": "🔴 Not found",
        "pd_btn": "⚡ 1-Click Install Driver",
        "cat_title": "📦 Factory Toyota Catalog (catalog.sqlite)",
        "cat_ok": "🟢 Installed ({mb:.1f} MB) - 6,400+ ECUs, 290+ Models",
        "cat_missing": "🔴 Missing (Required for Customizations & Advanced PIDs)",
        "cat_btn": "📥 Download / Update Catalog from GitHub...",
        "cat_check_btn": "🔍 Check Locally",
        "cat_local_missing_m": "No valid catalog.sqlite was found in the installation folder:\n{dirs}\n\nPlace catalog.sqlite inside one of these paths or click «Download / Update Catalog from GitHub...».",
        "cat_already_t": "Toyota Catalog",
        "cat_already_m": "Official Toyota catalog is already installed and verified:\n{path}\n({mb:.1f} MB)\n\nNo download needed.",
        "cat_recheck_m": "A catalog file already exists at:\n{path}\n({mb:.1f} MB)\n\nIts checksum differs from the latest upstream file. Download and replace it?",
        "cat_verifying": "Verifying catalog SHA-256...",
        "cat_invalid_m": "catalog.sqlite was found but its SHA-256 checksum is invalid:\n{path}\n({mb:.1f} MB)\n\nDownload the official catalog again.",
        "gps_card_title": "🌐 GPS Tracking Platform Integration",
        "gps_lbl_url": "API URL:",
        "gps_lbl_user": "Username:",
        "gps_lbl_pass": "Password:",
        "gps_lbl_imei": "IMEI / Vehicle:",
        "gps_lbl_token": "API Key:",
        "gps_btn_save": "💾 Save API Settings",
        "gps_btn_creds": "🔑 Change Credentials...",
        "gps_btn_test": "🔌 Test Connection & Find IMEI",
        "gps_btn_dl": "📅 Download GPS (Today/Yesterday/etc.)...",
        "scan_title": "🔬 Advanced PID & DID Scanner (Toyota Mode 21 & Mode 22 UDS)",
        "scan_desc": "Brute-force discovery of proprietary parameters for the Engine ECU and Electric Power Steering (EPS).",
        "scan_info_title": "What are Mode 01, Mode 21, Mode 22 & Mode 30?",
        "scan_info_body": (
            "• Mode 01 (Standard OBD-II Live Data):\n"
            "  Universal SAE/ISO engine parameters (RPM, Speed, Coolant Temp, STFT/LTFT, MAF, Ignition Timing).\n"
            "  Scanning A0–FF checks extended standard PIDs supported by your ECU.\n\n"
            "• Mode 21 (Toyota Proprietary Data — K-Line / Older CAN):\n"
            "  Manufacturer-specific Toyota/Lexus parameters not exposed in Mode 01 (e.g. battery/alternator state, "
            "misfire counters, VVT angles, injector pulse widths, EPS data on K-Line ECUs).\n\n"
            "• Mode 22 (UDS ReadDataByIdentifier — Newer CAN / EPS & EFI):\n"
            "  Modern ISO 14229 (UDS) 2-byte Data Identifiers (DIDs) used by CAN-based Toyota ECUs (e.g. steering "
            "torque/angle sensors, hybrid battery blocks, detailed actuator feedback).\n\n"
            "• Mode 30 (Input/Output Active Control):\n"
            "  Probes which live actuator test IDs (fan, fuel pump, VVT, injectors) the ECU accepts."
        ),
        "scan_btn_21": "▶️ Scan Mode 21 PIDs (0x00-0x7F)",
        "scan_btn_22": "▶️ Scan Mode 22 DIDs (EPS & EFI)",
        "scan_btn_01_30": "▶️ Scan Mode 01 (A0-FF) & 30",
        "scan_btn_reprobe": "🔄 Re-Probe ECU",
        "scan_btn_open_log": "📄 Open App Log",
        "scan_chk_debug": "DEBUG",
        "scan_chk_always_debug": "Always debug",
        "scan_log_missing": "App log file has not been created yet ({path}).",
        "scan_init_log": "[SETUP] Ready for advanced diagnostic scans.\n",

        # GPS Login Dialog
        "gps_dlg_title": "🛰️ GPS Tracking Platform Login",
        "gps_dlg_hdr": "🛰️  GPS Tracking Platform — Connection Credentials",
        "gps_dlg_sub": "Enter your GPS platform API URL and account credentials.\nSaved locally in .env (never in JSON config).",
        "gps_dlg_url_lbl": "API URL:",
        "gps_dlg_show_pass": "Show password",
        "gps_dlg_token_lbl": "API Key:",
        "gps_dlg_token_hint": "(Optional — used if username/password are not provided)",
        "gps_dlg_imei_lbl": "IMEI / Vehicle Name:",
        "gps_dlg_ok": "  ✅ Connect & Save  ",
        "gps_dlg_cancel": "  Cancel  ",
        "gps_dlg_footer": "Credentials are stored ONLY in .env — never in JSON config.",
        "gps_dlg_warn_t": "Incomplete Credentials",
        "gps_dlg_warn_m": "Please enter an API URL and at least Username/Password or API Key.",
        "gps_creds_updated": "GPS credentials updated successfully (.env).",

        # GPS Download Dialog
        "gps_dl_title": "📥 Standalone GPS Data Download",
        "gps_dl_hdr": "🛰️ Standalone GPS Points Download",
        "gps_dl_sub": "Download telemetry history from your configured GPS platform regardless of whether an OBD session ran.",
        "gps_dl_veh": "Vehicle / IMEI:",
        "gps_dl_range": " 📅 Select Time Range ",
        "gps_dl_from": "From (Start):",
        "gps_dl_to": "To (End):",
        "gps_dl_today": "☀️ Today",
        "gps_dl_yesterday": "⏪ Yesterday",
        "gps_dl_7days": "📅 Last 7 Days",
        "gps_dl_month": "📆 This Month",
        "gps_dl_custom": "✏️ Custom",
        "gps_dl_ready": "Ready to download.",
        "gps_dl_btn": "⬇️ Download GPS CSV",
        "gps_dl_folder": "📂 Open GPS Folder",
        "gps_dl_close": "Close",

        # About Dialog
        "about_title": "About Toyota Diagnostic Suite Pro",
        "about_sub": "Specially crafted for Toyota / Lexus vehicles with K-Line & CAN bus protocols",
        "about_subsys": "Core Suite Subsystems:",
        "about_close": "Close",
        "about_f1": "Live Telemetry & Dual Digital Oscilloscopes (V_batt, RPM, Trims, MAF, ECT)",
        "about_f2": "5-ECU Health Check (EFI, EPS Steering, ABS/VSC, SRS Airbags, Immobiliser)",
        "about_f3": "Active Actuator Tests (Techstream Mode 0x30 / KWP2000)",
        "about_f4": "Factory Customizations (Techstream OEM Customizations via catalog.sqlite)",
        "about_f5": "Integrated Log & FMB920 GPS Tracker Analysis (Skytrack API & Voltage Sags)",
        "about_f6": "Multi-Vehicle Fleet Management, Auto VIN Recognition & Cross-Check",

        # InAppReportViewer
        "rep_hdr_title": "📊 DIAGNOSTIC REPORT & TELEMETRY ANALYSIS",
        "rep_v_danger": "⚠️ WARNING: LOW VOLTAGE SAGS DETECTED",
        "rep_v_warn": "🟡 CAUTION: MILD DEVIATIONS (CHECK VOLTAGE/TRIMS)",
        "rep_v_ok": "🟢 SYSTEM HEALTHY: ALL READINGS WITHIN SPEC",
        "rep_meta": "Vehicle: {veh}  |  File: {file}  |  Samples: {n}",
        "rep_c_elec": "ELECTRICAL STABILITY",
        "rep_c_elec_s": "Avg: {vavg:.2f}V | Sags: {sags}",
        "rep_c_fuel": "MIXTURE & FUEL TRIMS",
        "rep_c_pwr": "WOT POWER & PULLS",
        "rep_c_spd": "SPEEDO VS GPS",
        "rep_c_spd_sync": "Synced Points: {n}",
        "rep_c_spd_no": "No GPS",
        "rep_c_spd_no_s": "No GPS tracker connected",
        "rep_t_diag": "  📋 Summary & Diagnosis  ",
        "rep_t_charts": "  📈 Waveforms & Charts  ",
        "rep_t_wot": "  🏎️ WOT Pulls ({n})  ",
        "rep_t_events": "  ⚠️ Voltage Events ({n})  ",
        "rep_t_raw": "  📄 Full Text Report  ",
        "rep_btn_exp": "💾 Export Report (.txt)",
        "rep_btn_cp": "📋 Copy to Clipboard",
        "rep_btn_close": "Close Window",
    },

    "el": {
        # Window & Header
        "app_title": "Toyota Diagnostic Suite Pro",
        "hdr_vehicle": "🚗 Όχημα:",
        "status_disconnected": "● ΑΠΟΣΥΝΔΕΔΕΜΕΝΟ",
        "status_connecting": "● ΣΥΝΔΕΣΗ...",
        "status_probing": "● ΑΝΙΧΝΕΥΣΗ ECU...",
        "status_reconnecting": "● ΕΠΑΝΑΣΥΝΔΕΣΗ K-LINE...",
        "status_hardware": "● J2534 HARDWARE ONLINE",
        "btn_connect": "🟢 Σύνδεση",
        "btn_disconnect": "🔴 Αποσύνδεση",
        "btn_about": "ℹ️ About",

        # Tabs (Exact clean names requested)
        "tab_telemetry": "  📊 Τηλεμετρία  ",
        "tab_dtc": "  🔍 Health Check  ",
        "tab_active": "  ⚡ Ενεργά Τεστ  ",
        "tab_customize": "  ⚙️ Προσαρμογές  ",
        "tab_analyzer": "  📈 Ανάλυση & GPS  ",
        "tab_setup": "  🛠️ Ρυθμίσεις  ",

        # Statusbar
        "status_ready": "⚡ Έτοιμο. Επιλέξτε «Σύνδεση» για εκκίνηση.",
        "status_connected": "Συνδέθηκε επιτυχώς ({mode}).",
        "status_probe_hint": " Active Tests / Mode 21 δεν έχουν ανιχνευθεί ακόμα: τρέξτε «Re-Probe ECU» στις Ρυθμίσεις (περίπου ένα λεπτό).",
        "log_need_connection": "Περιμένετε να δείξει «Συνδέθηκε» πριν ξεκινήσετε καταγραφή. Όσο γίνεται η σύνδεση δεν καταγράφεται τίποτα.",
        "status_probing_msg": "Πρώτη ανίχνευση δυνατοτήτων ECU (KWP2000 / Mode 21 / Active Tests)...",
        "status_probe_done": "ECU Probe ({veh}): {proto} | Mode21={m21} | ActiveTests={m30}",
        "status_reconnecting_msg": "Χάθηκε το K-Line (σβηστός κινητήρας;). Αναμονή για αυτόματο 5-Baud reconnect...",
        "status_disconnected_msg": "Αποσυνδέθηκε.",
        "status_connecting_panda": "Σύνδεση μέσω OBD/CAN (High-Speed CAN)...",
        "status_connecting_xhorse": "Σύνδεση μέσω OBD ({proto})...",
        "status_active_vehicle": "Ενεργό όχημα: {name}",
        "status_catalog_loaded": "Ο επίσημος κατάλογος Toyota φορτώθηκε επιτυχώς!",
        "status_drivers_refreshed": "Η κατάσταση των οδηγών και του καταλόγου ανανεώθηκε.",
        "samples_init": "Δείγματα: 0 | 0 Hz | K-Line 10.4k",
        "samples_count": "Δείγματα: {count}",

        # Tab 1: Telemetry
        "chk_fast": "⚡ FAST MODE (6 PIDs, ~1,2 Hz)",
        "chk_always_log": "Always log when connected",
        "btn_log_start": "▶️ Έναρξη Καταγραφής CSV",
        "btn_log_stop": "⏹️ Διακοπή Καταγραφής",
        "log_idle": "Καταγραφή: Ανενεργή",
        "log_saved": "Καταγραφή: Αποθηκεύτηκε",
        "log_active": "Καταγραφή: {name}",
        "log_error": "Η καταγραφή σταμάτησε: {err}",
        "log_error_title": "Καταγραφή CSV",
        "log_error_start": "Δεν ήταν δυνατή η δημιουργία του αρχείου CSV:\n{err}",
        "btn_reset_stats": "🔄 Μηδενισμός Min/Max",
        "mode_info_btn": "ⓘ FAST vs FULL",
        "mode_info_title": "FAST MODE vs FULL MODE (Καταγραφή)",
        "mode_info_intro": ("Το FAST MODE παραλείπει ταχύτητα, φορτίο και κατάσταση ψεκασμού ώστε να καταγράφει περίπου 1,7× πιο γρήγορα "
                            "πάνω στο αργό K-Line (10.400 baud) της Corolla, επιτρέποντάς σου να πιάνεις γρήγορα πατήματα WOT, "
                            "κόψιμο αβάνς και στιγμιαίες βυθίσεις τάσης. Στο ISO 9141-2 κάθε ερώτηση PID στην ECU κοστίζει "
                            "~100–130 ms, οπότε όσο λιγότερα PIDs ζητάς ανά κύκλο, τόσο πιο πυκνά δεδομένα γράφει το log."),
        "mode_info_col_feat": "Χαρακτηριστικό",
        "mode_info_col_fast": "FAST MODE (6 PIDs ανά δείγμα)",
        "mode_info_col_full": "FULL MODE (10 PIDs ανά δείγμα)",
        "mode_info_r_rate": "Ρυθμός δειγματοληψίας",
        "mode_info_v_rate_fast": "~1,2 Hz (περίπου 1,7× του FULL)",
        "mode_info_v_rate_full": "~0,7 – 0,9 Hz (~1 δείγμα/δευτ.)",
        "mode_info_r_logged": "Τι καταγράφει συνεχώς",
        "mode_info_v_logged_fast": "RPM, STFT, MAF, Αβάνς, TPS (+ τάση αν τη δίνει το καλώδιο)",
        "mode_info_v_logged_full": "Όλα του FAST + Speed, Load, Coolant, LTFT, Fuel System",
        "mode_info_r_ect": "Coolant (ECT) & LTFT",
        "mode_info_v_ect_fast": "Διαβάζονται εναλλάξ, ένα ανά δείγμα: το καθένα ανανεώνεται περίπου κάθε 1,7 δευτ.",
        "mode_info_v_ect_full": "Ανανεώνονται σε κάθε δείγμα",
        "mode_info_r_enh": "Enhanced (--fast)",
        "mode_info_v_enh_fast": "5 Mode 01 + 8 βασικά Mode 21 (VVT, Knock, Inj PW, A/F)",
        "mode_info_v_enh_full": "11 Mode 01 + όλα τα 36 Mode 21 PIDs",
        "mode_info_r_best": "Ιδανικό για",
        "mode_info_v_best_fast": "Πατήματα WOT, έλεγχο αβάνς/knock, καμπύλη MAF/IDC, βυθίσεις τάσης",
        "mode_info_v_best_full": "Γενική διάγνωση, ζέσταμα κινητήρα, σύγκριση ταχυμέτρου OBD vs GPS, έλεγχο TPS & Closed/Open Loop",
        "mode_info_close": "Κλείσιμο",
        "mode_info_hint": ("⚡ FAST = 6 PIDs @ ~1,2 Hz (χωρίς ταχύτητα/φορτίο) · FULL = 10 PIDs @ ~0,7 Hz "
                           "(πλήρης διάγνωση) — πάτησε «ⓘ FAST vs FULL» για λεπτομέρειες"),
        "card_volt_t": "ΤΑΣΗ ECU (V)",
        "card_rpm_t": "ΣΤΡΟΦΕΣ (RPM)",
        "card_spd_t": "ΤΑΧΥΤΗΤΑ (KM/H)",
        "card_spd_s": "Σασμάν / VSS",
        "card_trim_t": "TOTAL TRIM (%)",
        "card_maf_t": "ΡΟΗ ΑΕΡΑ MAF",
        "card_ect_t": "ΘΕΡΜΟΚΡΑΣΙΑ (ECT)",
        "card_ect_s": "Αισθητήρας Ψυκτικού",
        "card_adv_t": "ΑΒΑΝΣ (ADVANCE)",
        "volt_sag_sub": "⚠️ ΧΑΜΗΛΗ ΤΑΣΗ < 12.0V!",
        "osc_volt": "⚡ Τάση ECU",
        "osc_dyn": "🏎️ ΠΑΛΜΟΓΡΑΦΟΣ ΣΤΡΟΦΩΝ (Πράσινο: RPM) & FUEL TRIM (Κίτρινο: % με Όρια ±15%)",

        # Tab 2: Health Check
        "btn_scan_dtc": "🔍 Πλήρης Έλεγχος 5 Εγκεφάλων (Health Check)",
        "btn_clear_dtc": "🗑️ Διαγραφή Όλων των Βλαβών (Clear All)",
        "btn_export_dtc": "💾 Αποθήκευση Αναφοράς",
        "ecu_efi": "Engine & ECT\n(0xEA / 0x6A)",
        "ecu_emps": "Electric Steering\n(0x32 / 0x40)",
        "ecu_abs": "Brakes ABS/VSC\n(0x29 / 0x28)",
        "ecu_srs": "Airbag System\n(0x58 / 0x15)",
        "ecu_immo": "Immobiliser\n(0x54 / 0xA5)",
        "ecu_standby": "Αναμονή",
        "ecu_fault": "ΒΛΑΒΗ",
        "ecu_ok": "ΟΚ (Καθαρό)",
        "ecu_no_resp": "ΜΗ ΔΙΑΘ.",
        "ecu_no_resp_sub": "Χωρίς απόκριση",
        "ecu_cleared": "ΔΙΑΓΡΑΦΗΚΕ",
        "ecu_cnt_zero": "0 Βλάβες",
        "ecu_cnt_n": "{n} Βλάβες",
        "col_ecu": "Εγκέφαλος (ECU)",
        "col_code": "Κωδικός DTC",
        "col_desc": "Περιγραφή Σφάλματος",
        "dtc_guide_title": "📘 ΕΠΙΣΗΜΗ ΔΙΑΓΝΩΣΤΙΚΗ ΟΔΗΓΙΑ TOYOTA",
        "dtc_guide_hint": "Επιλέξτε έναν κωδικό DTC από τη λίστα για αναλυτικές τεχνικές πληροφορίες, πιθανά αίτια και ελέγχους.",
        "dtc_clear_summary": "Επιβεβαίωση εντολής διαγραφής από {confirmed}/{attempted} ECU που ελέγχθηκαν. Εκτελέστε νέο Health Check για ενημέρωση των κωδικών.",
        "dtc_clear_ack": "Επιβεβαιώθηκε",
        "dtc_clear_rejected": "Απορρίφθηκε",
        "dtc_clear_unconfirmed": "Χωρίς επιβεβαίωση",
        "dtc_clear_skipped": "Δεν επιχειρήθηκε",
        "dtc_scanning_status": "Εκτέλεση Health Check 5 εγκεφάλων (EFI, EPS, ABS, SRS, Immo)...",
        "dtc_done_faults": "Health Check ολοκληρώθηκε: Εντοπίστηκαν {n} κωδικοί βλάβης!",
        "dtc_done_clean": "Health Check ολοκληρώθηκε: Όλοι οι εγκέφαλοι είναι καθαροί (0 βλάβες)!",
        "dtc_done_no_resp": "Health Check ολοκληρώθηκε: Κανένας εγκέφαλος δεν αποκρίθηκε. Ελέγξτε διακόπτη ON & καλώδιο.",
        "dtc_clearing_status": "Αποστολή εντολής διαγραφής κωδικών βλάβης...",
        "dtc_clear_confirm_t": "Επιβεβαίωση Διαγραφής",
        "dtc_clear_confirm_m": "Είστε βέβαιοι ότι θέλετε να διαγράψετε όλες τις βλάβες (DTCs) από όλους τους εγκεφάλους;",
        "dtc_clear_done_t": "Ολοκληρώθηκε",

        # Tab 3: Active Tests
        "act_warn_title": "⚠️ ΠΡΟΕΙΔΟΠΟΙΗΣΗ ΑΣΦΑΛΕΙΑΣ ACTIVE TESTS:",
        "act_warn_desc": "Όχημα σταθμευμένο, χειρόφρενο τραβηγμένο. Κάθε τεστ δείχνει αν θέλει κινητήρα ΣΒΗΣΤΟ ή ΑΝΑΜΜΕΝΟ. Στέλνεται μόνο αν το ECU δηλώνει το ID του, και ο έλεγχος επιστρέφει πάντα στο ECU.",
        "act_fp_title": "⛽ Αντλία Καυσίμου (Circuit Opening Relay)",
        "act_fp_desc": "Ενεργοποιεί την αντλία βενζίνης για 5 δευτερόλεπτα (έλεγχος πίεσης γραμμής / διαρροών).",
        "act_fp_btn": "▶️ Έλεγχος Αντλίας (5 δευτ.)",
        "act_cyl_title": "✂️ Ισορροπία Κυλίνδρων (Cylinder Power Balance - Cut Injector)",
        "act_cyl_desc": "Στιγμιαία διακοπή ψεκασμού ανά κύλινδρο στο ρελαντί. Εάν ο κύλινδρος είναι υγιής, οι στροφές πέφτουν αμέσως.",
        "act_cyl_btn": "Κόψιμο Κυλ. {n}",
        "act_vvt_title": "⚙️ Ενεργοποιητής VVT-i (OCV Advance Step Test)",
        "act_vvt_desc": "Εντολή βήματος προπορείας στην ηλεκτροβαλβίδα OCV. Στο ρελαντί το μοτέρ πρέπει να ρετάρει έντονα.",
        "act_vvt_btn": "▶️ Έλεγχος Βαλβίδας OCV (5 δευτ.)",
        "act_aux_title": "⚡ Λοιποί Ενεργοποιητές & Ρελέ",
        "act_fan_lo": "🌀 Βεντιλατέρ Lo",
        "act_fan_hi": "🌀 Βεντιλατέρ Hi",
        "act_ac": "❄️ A/C Clutch (3x)",
        "act_mil": "💡 Test MIL Bulb (3x)",
        "act_evap": "💨 EVAP Purge VSV",
        "act_emps": "⚠️ EPS P/S Lamp",
        "act_console_title": "💻 ΚΟΝΣΟΛΑ TECHSTREAM MODE 0x30",
        "act_ready": "Έτοιμο για δοκιμή",
        "act_sys_init": "[SYSTEM] Επιλέξτε οποιοδήποτε τεστ για έναρξη εντολής Techstream Mode 0x30 / KWP2000.\n",
        "act_running": "Εκτέλεση: {name}...",
        "act_ok": "ΟΛΟΚΛΗΡΩΘΗΚΕ ΕΠΙΤΥΧΩΣ",
        "act_fail": "ΑΠΕΤΥΧΕ / TIMEOUT",
        "act_e12_bits_title": "🔌 Τεστ εξόδων (ON για 3 δευτ., μετά OFF)",
        "act_e12_bits_desc": "Ακριβώς τα frames που έστειλε το Techstream σε αυτόν τον εγκέφαλο, με τα ονόματα του Techstream (η αντλία καυσίμου και η βαλβίδα EVAP επιβεβαιώθηκαν και στο αυτοκίνητο).",
        "act_e12_btn_named": "{name}\n{code}",
        "act_e12_name_fuel_pump": "Αντλία καυσίμου",
        "act_e12_name_evap_vsv": "Βαλβίδα EVAP (purge VSV)",
        "act_e12_name_idle_fc_prohibit": "Απαγόρευση διακοπής καυσίμου στο ρελαντί",
        "act_e12_name_tc_te1": "Γεφύρωση TC και TE1",
        "act_e12_name_ac_cut": "Σήμα διακοπής A/C",
        "act_e12_name_injection_volume": "Ποσότητα ψεκασμού",
        "act_e12_name_isc_step": "Θέση βηματικού ISC (ρελαντί)",
        "act_e12_req_off": "🔑 Διακόπτης ON, κινητήρας ΣΒΗΣΤΟΣ",
        "act_e12_req_run": "🚗 Κινητήρας ΑΝΑΜΜΕΝΟΣ στο ρελαντί (σταθμευμένο)",
        "act_e12_req_run_ac": "🚗 Κινητήρας ΑΝΑΜΜΕΝΟΣ στο ρελαντί, A/C ανοιχτό",
        "act_e12_desc_fuel_pump": "Λειτουργεί την αντλία καυσίμου για 3 δευτ. Ακούστε κοντά στο ρεζερβουάρ (κάτω από το πίσω κάθισμα): σταθερό βουητό. Με αναμμένο κινητήρα η αντλία ήδη δουλεύει, άρα δεν αλλάζει τίποτα.",
        "act_e12_desc_evap_vsv": "Ανοίγει τη βαλβίδα καθαρισμού ανάμεσα στο δοχείο ενεργού άνθρακα (canister) και την εισαγωγή. Η βαλβίδα κάνει γρήγορο «τικ-τικ» όσο είναι ενεργή.",
        "act_e12_desc_idle_fc_prohibit": "Εμποδίζει τον εγκέφαλο να κόβει τον ψεκασμό όταν κλείνει η πεταλούδα (διακοπή καυσίμου στην επιβράδυνση). Με σβηστό κινητήρα δεν κάνει τίποτα.",
        "act_e12_desc_tc_te1": "Ισοδυναμεί με γεφύρωση TC και TE1 στη διαγνωστική υποδοχή: ο εγκέφαλος κλειδώνει την προπορεία στη βασική τιμή, για έλεγχο με στροβοσκόπιο.",
        "act_e12_desc_ac_cut": "Στέλνει σήμα διακοπής του A/C: ο συμπλέκτης του συμπιεστή απεμπλέκεται (κλικ, μικρή αλλαγή στο ρελαντί). Με σβηστό κινητήρα ή κλειστό A/C δεν κάνει τίποτα.",
        "act_e12_desc_injection_volume": "Αλλάζει την ποσότητα ψεκασμού στο ρελαντί· αντιδρούν το ρελαντί και τα trims. Το 0x40 είναι το ελάχιστο του εύρους του Techstream (περίπου -12,5 %, φτωχότερο), το 0xFF το μέγιστο (περίπου +24,8 %, πλουσιότερο). Με σβηστό κινητήρα δεν κάνει τίποτα.",
        "act_e12_desc_isc_step": "Μετακινεί τον έλεγχο αέρα ρελαντί σε σταθερή θέση που καταγράφηκε με σβηστό κινητήρα· το PID 01 E6 ακολουθεί την τιμή. ΜΟΝΟ ΜΕ ΣΒΗΣΤΟ ΚΙΝΗΤΗΡΑ: με αναμμένο, οι χαμηλές αυτές θέσεις κόβουν τον αέρα ρελαντί και ο κινητήρας μπορεί να σβήσει, γι' αυτό το τεστ δεν στέλνεται όσο δουλεύει.",
        "act_e12_vals_title": "🎚️ Τεστ παραμέτρων (μόνο τιμές που καταγράφηκαν)",
        "act_e12_vals_desc": "Ορίζουν μια τιμή ενός byte για 3 δευτ. και μετά επιστρέφουν τον έλεγχο στο ECU. Μόνο οι τιμές που έστειλε το Techstream· ζητείται επιβεβαίωση σε κάθε εκτέλεση.",
        "act_e12_tools_title": "🧰 Λίστα τεστ του ECU & διακοπή",
        "act_e12_read_btn": "🔎 Ανάγνωση λίστας τεστ ECU",
        "act_e12_stop_btn": "⏹ Διακοπή / επιστροφή ελέγχου στο ECU",
        "act_e12_supported": "Το ECU δηλώνει τα τεστ: {ids}",
        "act_e12_supported_unknown": "Η λίστα τεστ του ECU δεν έχει διαβαστεί ακόμα (διαβάζεται πριν από κάθε τεστ).",
        "act_e12_confirm_title": "Τεστ παραμέτρου",
        "act_e12_confirm_value": "{label}\n\n{desc}\n\nΑπαιτεί: {req}\n\nΚρατιέται 3 δευτερόλεπτα και μετά ο έλεγχος επιστρέφει στο ECU.\n\nΝα εκτελεστεί;",
        "act_e12_wrong_ecu": "Αυτά τα τεστ ισχύουν μόνο για τον εγκέφαλο κινητήρα ISO 9141-2 (session 0x33). Δεν στάλθηκε τίποτα.",
        "act_e12_not_declared": "ΔΕΝ ΣΤΑΛΘΗΚΕ: το ECU δεν δηλώνει αυτό το τεστ",
        "act_e12_no_bitmap": "ΔΕΝ ΣΤΑΛΘΗΚΕ: το ECU δεν έδωσε λίστα τεστ",
        "act_e12_no_reply": "ΧΩΡΙΣ ΕΠΙΒΕΒΑΙΩΣΗ ΑΠΟ ΤΟ ECU",
        "act_e12_engine_running": "ΔΕΝ ΣΤΑΛΘΗΚΕ: ο κινητήρας δουλεύει (το τεστ είναι μόνο για σβηστό κινητήρα)",
        "act_e12_no_rpm": "ΔΕΝ ΣΤΑΛΘΗΚΕ: δεν διαβάστηκαν οι στροφές του κινητήρα",
        "act_e12_stopped": "ΔΙΑΚΟΠΗΚΕ, ο έλεγχος επέστρεψε στο ECU",
        "act_e12_stop_requested": "Ζητήθηκε διακοπή: απενεργοποίηση και επιστροφή ελέγχου...",
        "act_e12_returned": "Ο έλεγχος επέστρεψε στο ECU",
        "act_e12_ef_title": "📡 ΖΩΝΤΑΝΕΣ ΕΞΟΔΟΙ (PID 01 EF)",
        "act_e12_ef_ac": "A/C",
        "act_e12_ef_fp": "Αντλία",
        "act_e12_ef_evap": "EVAP VSV",
        "volt_stub_sub": "Σταθερά 12.0 V: πιθανόν ψεύτικη τιμή του καλωδίου",

        # Tab 4: Analysis & GPS
        "lbl_obd_csv": "OBD CSV Log:",
        "lbl_gps_csv": "GPS Tracker CSV:",
        "btn_browse": "Αναζήτηση...",
        "btn_latest": "Τελευταίο",
        "btn_auto": "Αυτόματο",
        "btn_sync_obd": "☁️ Sync",
        "btn_dl_gps_range": "📅 Custom",
        "btn_run_an": "📊 Εκτέλεση Πλήρους Ανάλυσης",
        "btn_popout": "🔍 Προβολή σε Πλήρες Παράθυρο",
        "btn_export_txt": "💾 Εξαγωγή (.txt)",
        "btn_copy_txt": "📋 Αντιγραφή",
        "an_elec_t": "ΗΛΕΚΤΡΙΚΗ ΕΥΣΤΑΘΕΙΑ",
        "an_elec_s": "Βυθίσεις: --",
        "an_drop_t": "ΠΤΩΣΗ ΓΕΙΩΣΗΣ (ΔV)",
        "an_drop_s": "Μπαταρία vs ECU",
        "an_fuel_t": "ΜΕΙΓΜΑ & FUEL TRIMS",
        "an_fuel_s": "Cruise LTFT: --",
        "an_spd_t": "ΤΑΧΥΜΕΤΡΟ VS GPS",
        "an_spd_s": "WOT Pulls: --",
        "rep_ph_title": "📈 ΕΝΣΩΜΑΤΩΜΕΝΗ ΠΡΟΒΟΛΗ ΑΝΑΦΟΡΑΣ (IN-APP REPORT VIEWER)",
        "rep_ph_desc": "Επιλέξτε αρχείο καταγραφής OBD CSV (και προαιρετικά GPS Tracker CSV) και πατήστε «Εκτέλεση Πλήρους Ανάλυσης».\nΗ πλήρης αναφορά με διαγράμματα, πίνακες επιταχύνσεων WOT και μηχανικά συμπεράσματα θα εμφανιστεί αυτόματα εδώ εντός της εφαρμογής.",
        "an_running": "Εκτέλεση στατιστικής ανάλυσης δεδομένων...",
        "an_done": "Ανάλυση ολοκληρώθηκε επιτυχώς! Η αναφορά εμφανίζεται εντός της εφαρμογής.",
        "an_gps_done": "Έκθεση GPS ολοκληρώθηκε επιτυχώς εντός της εφαρμογής!",

        # Tab 5: Customizations
        "cust_title": "⚙️ Προσαρμογές Άνεσης (Techstream Customize): {name}",
        "cust_refresh": "🔄 Ανανέωση Συμβατότητας",
        "cust_read_all": "📥 Ανάγνωση Όλων (Read All)",
        "cust_cats": "Κατηγορίες:",
        "cust_all_cats": "⭐ Όλες οι Προσαρμογές",
        "cust_col_name": "Παράμετρος Ρύθμισης",
        "cust_col_ecu": "Εγκέφαλος (ECU)",
        "cust_col_cur": "Τρέχουσα Τιμή",
        "cust_col_choices": "Διαθέσιμες Επιλογές",
        "cust_col_action": "Κατάσταση",
        "cust_press_read": "❓ (Πατήστε Ανάγνωση)",
        "cust_binary": "Δυαδική (0/1)",
        "cust_ready": "Έτοιμο",
        "cust_verified": "Επαληθεύτηκε",
        "cust_unverified": "Χωρίς επαλήθευση",
        "cust_read_again": "Η ECU αποδέχτηκε την εγγραφή. Διαβάστε ξανά τη ρύθμιση για επαλήθευση της τρέχουσας τιμής.",
        "cust_incompat_title": "ℹ️ Μηχανικές / Αναλογικές Μονάδες Άνεσης",
        "cust_incompat_msg": (
            "Το επιλεγμένο όχημα «{name}» χρησιμοποιεί κλασικές αναλογικές μονάδες K-Line\n"
            "χωρίς ψηφιακό εγκέφαλο CAN Body Gateway (Multiplexing).\n\n"
            "Οι εργοστασιακές ψηφιακές προσαρμογές Techstream (όπως αυτόματο κλείδωμα θυρών,\n"
            "χρονισμός φώτων, παράθυρα από το τηλεχειριστήριο) υποστηρίζονται σε μοντέλα με CAN bus\n"
            "(π.χ. Toyota Yaris, Auris, Prius, Corolla E150/E210, RAV4, C-HR κ.λπ.)."
        ),
        "cust_nocat_title": "📦 Απαιτείται Λήψη Καταλόγου (catalog.sqlite)",
        "cust_nocat_msg": (
            "Για να εμφανιστούν οι συμβατές προσαρμογές για το όχημά σας,\n"
            "απαιτείται ο επίσημος κατάλογος Techstream (~328 MB)."
        ),
        "cust_nocat_btn": "⬇️ Λήψη Καταλόγου από το GitHub",

        # Tab 6: Settings
        "lang_card_title": "🌐 Γλώσσα Εφαρμογής / Application Language",
        "lang_label": "Γλώσσα Περιβάλλοντος & Αναφορών:",
        "lang_hint": "Οι αλλαγές εφαρμόζονται άμεσα και αποθηκεύονται αυτόματα.",
        "lang_switched_status": "Η γλώσσα άλλαξε σε Ελληνικά.",
        "upd_btn": "🔄 Έλεγχος για Ενημερώσεις...",
        "fleet_title": "🚗 Vehicle Manager",
        "fleet_desc": "Αποθηκεύστε πολλαπλά αυτοκίνητα, διασταυρώστε αυτόματα το VIN και ορίστε προτιμήσεις επικοινωνίας.",
        "fleet_active": "Ενεργό: {name} | Πρωτόκολλο: {proto} | VIN: {vin}",
        "fleet_no_vin": "Μη καταχωρημένο",
        "fleet_btn": "⚙️ Άνοιγμα Vehicle Manager...",
        "adap_title": "🔌 Connection & Driver",
        "adap_desc": "Επιλέξτε 1. OBD ή 2. OBD/CAN για εγκατάσταση driver ή έλεγχο πρωτοκόλλων. Πατήστε ⓘ για λεπτομέρειες καλωδίων.",
        "adap_info_title": "Τύποι Καλωδίων (OBD vs OBD/CAN)",
        "adap_info_body": (
            "• 1. OBD  →  Xhorse Mini VCI (J2534 PassThru / MVCI32.dll)\n"
            "  Υποστηρίζει K-Line (ISO 9141-2, KWP2000, M-OBD) για παλαιότερα Toyota/Lexus "
            "καθώς και High-Speed CAN (ISO 15765-4) για νεότερα μοντέλα.\n\n"
            "• 2. OBD/CAN  →  Comma Panda (Direct USB CAN)\n"
            "  Υποστηρίζει High-Speed CAN (ISO 15765-4, 500 kbps) για οχήματα Toyota/Lexus "
            "με δίαυλο CAN (2005+)."
        ),
        "adap_toggle_title": "Επιλογή Καλωδίου",
        "adap_toggle_msg": "Ορίστηκε ως προτιμώμενο καλώδιο: {label}",
        "adap_refresh_btn": "🔄 Ανανέωση",
        "cable_conn_ok": "🟢 Connected",
        "cable_conn_no": "🔴 Not connected",
        "cable_drv_missing_m": "Ο οδηγός OBD (MVCI32.dll) δεν είναι εγκατεστημένος.\n\nΠατήστε πρώτα «⚡ 1-Click Install Driver».",
        "cable_not_conn_t": "Καλώδιο Μη Συνδεδεμένο",
        "cable_not_conn_m": "Δεν εντοπίστηκε συνδεδεμένο καλώδιο OBD στο USB.\n\nΣυνδέστε πρώτα το καλώδιο OBD σε θύρα USB και δοκιμάστε ξανά το «🔎 Protocol Support Check».",
        "cable_not_conn_confirm_m": (
            "Δεν εντοπίστηκε θύρα USB FTDI/VCP στο Windows Registry.\n\n"
            "Αν το καλώδιο J2534 είναι ήδη συνδεδεμένο (με άλλον driver), πατήστε «Ναι» για άμεσο έλεγχο PassThru, "
            "ή «Όχι» για ακύρωση ώστε να το συνδέσετε πρώτα."
        ),
        "xh_title": "1. OBD",
        "xh_ok": "🟢 Εγκατεστημένο",
        "xh_missing": "🔴 Δεν βρέθηκε",
        "xh_btn": "⚡ 1-Click Install Driver",
        "xh_scan_btn": "🔎 Protocol Support Check",
        "cable_card_title": "🔌 Protocol Support Check",
        "cable_empty": "Δεν υπάρχει αποθηκευμένος έλεγχος. Συνδέστε το καλώδιο OBD και πατήστε «🔎 Protocol Support Check».",
        "cable_scanning": "Γίνεται έλεγχος υποστήριξης πρωτοκόλλων (Registry, USB port, Firmware, READ_VBATT, Πρωτόκολλα)...",
        "cable_scan_done": "Ο έλεγχος καλωδίου ολοκληρώθηκε και αποθηκεύτηκε ({fw}).",
        "cable_lbl_dev": "Device Name (Registry):",
        "cable_lbl_port": "USB Port:",
        "cable_lbl_fw": "Firmware Version:",
        "cable_lbl_dll": "DLL Version:",
        "cable_lbl_api": "J2534 API Version:",
        "cable_lbl_vbatt": "Τάση Pin 16 (READ_VBATT):",
        "cable_vbatt_stub_note": "τα Mini VCI με firmware v1.03 συχνά επιστρέφουν default 12.00V στον πάγκο χωρίς αυτοκίνητο",
        "cable_col_id": "ID",
        "cable_col_proto": "Πρωτόκολλο",
        "cable_col_speed": "Ταχύτητα",
        "cable_col_status": "Κατάσταση",
        "cable_col_usage": "Χρήση στα Toyota",
        "cable_stat_ok": "✅ Υποστηρίζεται",
        "cable_stat_no": "❌ Δεν υποστηρίζεται",
        "cable_use_kline": "Παλαιότερα Toyota (π.χ. Corolla E120, Yaris XP10, Avensis T250)",
        "cable_use_kwp": "Toyota Enhanced (Mode 21/22, Active Tests σε K-Line)",
        "cable_use_can_raw": "Raw CAN frames & sniffing",
        "cable_use_iso15765": "Όλα τα νεότερα Toyota (2005+), UDS, VIN, Customizations",
        "cable_use_j1850_vpw": "Παλαιότερα GM / αμερικανικά οχήματα",
        "cable_use_j1850_pwm": "Παλαιότερα Ford",
        "cable_use_sci": "Μόνο παλιά Chrysler — δεν χρειάζεται στα Toyota",
        "cable_summary_ok": "💡 Συμπέρασμα: Το καλώδιο είναι 100% λειτουργικό και υποστηρίζει τόσο K-Line (παλαιότερα Toyota) όσο και CAN / ISO 15765-2 (νεότερα Toyota, VIN, UDS, Customizations). Πατήστε «🟢 Σύνδεση».",
        "cable_summary_partial": "💡 Συμπέρασμα: Το interface απάντησε, αλλά λείπουν ορισμένα αναμενόμενα πρωτόκολλα Toyota.",
        "pd_title": "2. OBD/CAN",
        "pd_ok": "🟢 Έτοιμο",
        "pd_pkg": "🟡 Πακέτο OK (χωρίς USB)",
        "pd_missing": "🔴 Δεν βρέθηκε",
        "pd_btn": "⚡ 1-Click Install Driver",
        "cat_title": "📦 Εργοστασιακός Κατάλογος Toyota (catalog.sqlite)",
        "cat_ok": "🟢 Εγκατεστημένος ({mb:.1f} MB) - 6.400+ ECUs, 290+ Μοντέλα",
        "cat_missing": "🔴 Λείπει (Απαιτείται για Customizations & Advanced PIDs)",
        "cat_btn": "📥 Λήψη / Ενημέρωση Καταλόγου από GitHub...",
        "cat_check_btn": "🔍 Check Locally",
        "cat_local_missing_m": "Δεν βρέθηκε έγκυρο catalog.sqlite στον φάκελο εγκατάστασης:\n{dirs}\n\nΤοποθετήστε το catalog.sqlite σε μία από αυτές τις διαδρομές ή πατήστε «Λήψη / Ενημέρωση Καταλόγου από GitHub...».",
        "cat_already_t": "Κατάλογος Toyota",
        "cat_already_m": "Ο επίσημος κατάλογος Toyota υπάρχει ήδη έγκυρος στον φάκελο εγκατάστασης:\n{path}\n({mb:.1f} MB)\n\nΔεν χρειάζεται εκ νέου λήψη.",
        "cat_recheck_m": "Υπάρχει ήδη αρχείο καταλόγου στη διαδρομή:\n{path}\n({mb:.1f} MB)\n\nΤο checksum του διαφέρει από την τελευταία έκδοση. Θέλετε να κατέβει ξανά και να αντικατασταθεί;",
        "cat_verifying": "Έλεγχος SHA-256 καταλόγου...",
        "cat_invalid_m": "Βρέθηκε catalog.sqlite αλλά το SHA-256 checksum είναι άκυρο:\n{path}\n({mb:.1f} MB)\n\nΚατεβάστε ξανά τον επίσημο κατάλογο.",
        "gps_card_title": "🌐 Διασύνδεση Πλατφόρμας GPS Tracking",
        "gps_lbl_url": "API URL:",
        "gps_lbl_user": "Username:",
        "gps_lbl_pass": "Password:",
        "gps_lbl_imei": "IMEI / Όχημα:",
        "gps_lbl_token": "API Key:",
        "gps_btn_save": "💾 Αποθήκευση API Στοιχείων",
        "gps_btn_creds": "🔑 Αλλαγή Credentials...",
        "gps_btn_test": "🔌 Δοκιμή Σύνδεσης & Εύρεση IMEI",
        "gps_btn_dl": "📅 Αυτόνομη Λήψη GPS (Σήμερα/Χθες/κλπ)...",
        "scan_title": "🔬 Προηγμένη Σάρωση PIDs & DIDs (Toyota Mode 21 & Mode 22 UDS)",
        "scan_desc": "Brute-force ανακάλυψη ιδιοταγών παραμέτρων του εγκεφάλου κινητήρα και του ηλεκτρικού τιμονιού (EPS).",
        "scan_info_title": "Τι είναι τα Mode 01, Mode 21, Mode 22 & Mode 30;",
        "scan_info_body": (
            "• Mode 01 (Τυπικά Δεδομένα OBD-II):\n"
            "  Καθολικές παράμετροι SAE/ISO κινητήρα (Στροφές, Ταχύτητα, Θερμοκρασία, STFT/LTFT, MAF, Προπορεία).\n"
            "  Η σάρωση A0–FF ελέγχει επιπλέον εκτεταμένα πρότυπα PIDs που υποστηρίζει η ECU.\n\n"
            "• Mode 21 (Ιδιοταγείς Παράμετροι Toyota — K-Line / Παλαιότερα CAN):\n"
            "  Εργοστασιακές τιμές Toyota/Lexus εκτός Mode 01 (π.χ. τάση/δυναμό, μετρητές misfire, γωνία VVT, "
            "χρόνος ψεκασμού, δεδομένα EPS σε K-Line εγκεφάλους).\n\n"
            "• Mode 22 (UDS ReadDataByIdentifier — Νεότερα CAN / EPS & EFI):\n"
            "  Σύγχρονα 2-byte Data Identifiers (DIDs) κατά ISO 14229 για νεότερους CAN εγκεφάλους Toyota "
            "(π.χ. αισθητήρες ροπής/γωνίας τιμονιού, στοιχεία μπαταρίας/υβριδικού συστήματος).\n\n"
            "• Mode 30 (Ενεργοί Έλεγχοι / Active Tests):\n"
            "  Ανιχνεύει ποια τεστ ενεργοποίησης (βεντιλατέρ, αντλία καυσίμου, VVT, μπεκ) δέχεται η ECU."
        ),
        "scan_btn_21": "▶️ Σάρωση Mode 21 PIDs (0x00-0x7F)",
        "scan_btn_22": "▶️ Σάρωση Mode 22 DIDs (EPS & EFI)",
        "scan_btn_01_30": "▶️ Σάρωση Mode 01 (A0-FF) & 30",
        "scan_btn_reprobe": "🔄 Επανέλεγχος ECU (Re-Probe)",
        "scan_btn_open_log": "📄 Άνοιγμα App Log",
        "scan_chk_debug": "DEBUG",
        "scan_chk_always_debug": "Always debug",
        "scan_log_missing": "Το αρχείο app log δεν έχει δημιουργηθεί ακόμα ({path}).",
        "scan_init_log": "[SETUP] Έτοιμο για προηγμένους διαγνωστικούς ελέγχους.\n",

        # GPS Login Dialog
        "gps_dlg_title": "🛰️ Σύνδεση Πλατφόρμας GPS Tracking",
        "gps_dlg_hdr": "🛰️  Πλατφόρμα GPS — Στοιχεία Σύνδεσης",
        "gps_dlg_sub": "Συμπληρώστε το API URL και τα στοιχεία σύνδεσης της πλατφόρμας GPS.\nΑποθηκεύονται τοπικά στο αρχείο .env (όχι στο JSON config).",
        "gps_dlg_url_lbl": "API URL:",
        "gps_dlg_show_pass": "Εμφάνιση κωδικού",
        "gps_dlg_token_lbl": "API Key:",
        "gps_dlg_token_hint": "(Προαιρετικό — χρησιμοποιείται αν δεν δοθεί username/password)",
        "gps_dlg_imei_lbl": "IMEI / Όνομα Οχήματος:",
        "gps_dlg_ok": "  ✅ Σύνδεση & Αποθήκευση  ",
        "gps_dlg_cancel": "  Ακύρωση  ",
        "gps_dlg_footer": "Τα στοιχεία αποθηκεύονται ΜΟΝΟ στο .env — ποτέ στο JSON config.",
        "gps_dlg_warn_t": "Ελλιπή Στοιχεία",
        "gps_dlg_warn_m": "Συμπληρώστε API URL και τουλάχιστον Username/Password ή API Key.",
        "gps_creds_updated": "Τα GPS credentials ενημερώθηκαν επιτυχώς (.env).",

        # GPS Download Dialog
        "gps_dl_title": "📥 Αυτόνομη Λήψη GPS Δεδομένων",
        "gps_dl_hdr": "🛰️ Αυτόνομη Λήψη Στιγμάτων GPS",
        "gps_dl_sub": "Κατεβάστε ιστορικό τηλεμετρίας από την πλατφόρμα GPS ανεξάρτητα αν έτρεξε OBD διαγνωστικό.",
        "gps_dl_veh": "Όχημα / IMEI:",
        "gps_dl_range": " 📅 Επιλογή Χρονικού Διαστήματος ",
        "gps_dl_from": "Από (Start):",
        "gps_dl_to": "Έως (End):",
        "gps_dl_today": "☀️ Σήμερα",
        "gps_dl_yesterday": "⏪ Χθες",
        "gps_dl_7days": "📅 Τελ. 7 Ημέρες",
        "gps_dl_month": "📆 Μήνας",
        "gps_dl_custom": "✏️ Ελεύθερο",
        "gps_dl_ready": "Έτοιμο για λήψη.",
        "gps_dl_btn": "⬇️ Κατέβασμα GPS CSV",
        "gps_dl_folder": "📂 Άνοιγμα Φακέλου GPS",
        "gps_dl_close": "Κλείσιμο",

        # About Dialog
        "about_title": "Σχετικά με το Toyota Diagnostic Suite Pro",
        "about_sub": "Ειδικά σχεδιασμένο για οχήματα Toyota / Lexus με πρωτόκολλα K-Line & CAN bus",
        "about_subsys": "Βασικά Υποσυστήματα Σουίτας:",
        "about_close": "Κλείσιμο",
        "about_f1": "Ζωντανή Τηλεμετρία & Διπλοί Ψηφιακοί Παλμογράφοι (V_batt, RPM, Trims, MAF, ECT)",
        "about_f2": "Έλεγχος 5 Εγκεφάλων (EFI, Ηλ. Τιμόνι EPS, ABS/VSC, SRS Αερόσακοι, Immobiliser)",
        "about_f3": "Ενεργά Τεστ Ενεργοποιητών (Techstream Active Actuator Tests Mode 0x30 / KWP2000)",
        "about_f4": "Εργοστασιακές Προσαρμογές (Techstream OEM Customizations μέσω catalog.sqlite)",
        "about_f5": "Ενσωματωμένη Ανάλυση Log & FMB920 GPS Tracker (Skytrack API & Πτώσεις Τάσης)",
        "about_f6": "Διαχείριση Στόλου Οχημάτων, Αυτόματη Αναγνώριση & Διασταύρωση VIN",

        # InAppReportViewer
        "rep_hdr_title": "📊 ΔΙΑΓΝΩΣΤΙΚΗ ΕΚΘΕΣΗ & ΑΝΑΛΥΣΗ ΤΗΛΕΜΕΤΡΙΑΣ",
        "rep_v_danger": "⚠️ ΠΡΟΣΟΧΗ: ΒΥΘΙΣΕΙΣ ΤΑΣΗΣ ΚΑΤΩ ΑΠΟ 12.0V",
        "rep_v_warn": "🟡 ΠΡΟΕΙΔΟΠΟΙΗΣΗ: ΗΠΙΕΣ ΑΠΟΚΛΙΣΕΙΣ (ΕΛΕΓΞΤΕ ΤΑΣΗ/TRIMS)",
        "rep_v_ok": "🟢 ΣΥΣΤΗΜΑ ΥΓΙΕΣ: ΟΛΕΣ ΟΙ ΜΕΤΡΗΣΕΙΣ ΕΝΤΟΣ ΟΡΙΩΝ",
        "rep_meta": "Όχημα: {veh}  |  Αρχείο: {file}  |  Δείγματα: {n}",
        "rep_c_elec": "ΗΛΕΚΤΡΙΚΗ ΕΥΣΤΑΘΕΙΑ",
        "rep_c_elec_s": "Μέση: {vavg:.2f}V | Πτώσεις: {sags}",
        "rep_c_fuel": "ΜΕΙΓΜΑ & FUEL TRIMS",
        "rep_c_pwr": "ΙΣΧΥΣ WOT & PULLS",
        "rep_c_spd": "ΤΑΧΥΜΕΤΡΟ VS GPS",
        "rep_c_spd_sync": "Συγχρονισμένα Σημεία: {n}",
        "rep_c_spd_no": "Χωρίς GPS",
        "rep_c_spd_no_s": "Δεν συνδέθηκε GPS tracker",
        "rep_t_diag": "  📋 Σύνοψη & Διάγνωση  ",
        "rep_t_charts": "  📈 Κυματομορφές & Γραφήματα  ",
        "rep_t_wot": "  🏎️ Πίνακας WOT Pulls ({n})  ",
        "rep_t_events": "  ⚠️ Συμβάντα Τάσης ({n})  ",
        "rep_t_raw": "  📄 Πλήρες Κείμενο Έκθεσης  ",
        "rep_btn_exp": "💾 Εξαγωγή Αναφοράς (.txt)",
        "rep_btn_cp": "📋 Αντιγραφή στο Πρόχειρο",
        "rep_btn_close": "Κλείσιμο Παραθύρου",
    },
}


def t(key: str, lang: str = None, **kwargs) -> str:
    """Translate key for the given (or active) language."""
    active = lang if lang in SUPPORTED_LANGUAGES else get_language()
    text = TRANSLATIONS.get(active, {}).get(key)
    if text is None:
        text = TRANSLATIONS[DEFAULT_LANGUAGE].get(key, key)
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text
