# Project Progress — Toyota Diagnostic Suite

> Διαβάζεται στην αρχή κάθε session αντί για full-repo scan. Ενημερώνεται μετά από κάθε αλλαγή.

## Τρέχουσα Κατάσταση
- **Repository**: `constantine-tt/Toyota-Diagnostic-Suite` (νέο public repo με καθαρό baseline από `v0.5.0`)
- **Branch**: `dev` / `main` (έκδοση `v0.5.2` released)
- **App Version**: `0.5.2`
- **Δοκιμές**: **223** hardware-free unit tests OK (`desktop/tests/`). Εκκρεμεί επιβεβαίωση στο αυτοκίνητο (κυρίως CAN 0x78, FastInit flag 0x0200, actuator restore, 0x29 attribution).

## Χάρτης Βασικών Αρχείων
- `desktop/src/toyota_studio.py` — Κύριο desktop GUI app (`APP_VERSION`)
- `desktop/src/toyota_gui.py`, `desktop/src/toyota_gui_extensions.py` — UI components & extensions
- `desktop/src/toyota_adapter.py`, `desktop/src/toyota_can.py`, `desktop/src/toyota_enhanced.py` — J2534/Panda adapter, CAN & enhanced KWP2000/Toyota protocols
- `desktop/src/toyota_active_tests.py`, `desktop/src/toyota_customize.py`, `desktop/src/toyota_dtc.py` — Active tests, customization, DTC handling
- `desktop/src/toyota_probe.py`, `desktop/src/kwp2000_probe.py` — ECU probing & KWP2000 discovery
- `desktop/src/toyota_catalog.py`, `desktop/src/toyota_vehicles.py`, `desktop/src/toyota_analyzer.py` — Catalog, vehicle profiles, log/data analysis
- `desktop/src/toyota_logger.py`, `desktop/src/toyota_app_log.py`, `desktop/src/toyota_gps_api.py`, `desktop/src/toyota_i18n.py`, `desktop/src/toyota_updater.py` — Logging, GPS, i18n, auto-updater
- `desktop/tests/` — Unit tests (`fake_j2534.py`, `test_adapter.py`, `test_connect.py`, `test_drive_log_fixes.py`, `test_fixes.py`, `test_gps_api.py`, `test_kline.py`, `test_safety_fixes.py`, `test_updater.py`)
- `installer/` — `installer.py`, `uninstaller.py`, `ToyotaDiagnosticStudio_Setup.spec`

## Πρόσφατες Ενημερώσεις
- **2026-12-11 · Batch 2 — UI resilience, 0x29 dedup, IOCTL checks, Panda/.env/manifest safety**:
  - **Κλείσιμο χωρίς πάγωμα (`toyota_studio.py`)**: Το `on_close_app()` τρέχει πλέον το `worker.stop()`/`join()` σε daemon thread (`_stop_worker_quietly`) και καταστρέφει το παράθυρο μετά από 60 ms αντί να μπλοκάρει το Tk main loop· guard `_closing` και `_e12_stop_requested` για ασφαλές κλείσιμο.
  - **`_diag_busy` gating (`toyota_studio.py`)**: νέο `_release_diag_busy()` και stale-flag recovery στο `_check_diag_busy()` (αν δεν τρέχει worker, καθαρίζει το flag). Το `finish_dtc_scan`/`finish_dtc_clear` μπαίνουν πλέον σε εγγυημένο `finally` (και αν αποτύχει το cleanup/reconnect), ενώ το reconnect του scan τυλίχθηκε σε try/except.
  - **0x29 DTC duplication (`toyota_dtc.py`, `toyota_studio.py`)**: address ownership μέσω `claimed_addrs` στο `scan_single_ecu` και στα clear loops — μία φυσική διεύθυνση (π.χ. 0x29 για EMPS/ABS) αποδίδεται μόνο σε ένα ECU.
  - **Return checks (`toyota_dtc.py`, `toyota_probe.py`, `toyota_adapter.py`, `toyota_enhanced.py`)**: `PassThruStartMsgFilter`/`SET_CONFIG` επιστρέφουν και ελέγχονται, με `log.warning` (ή print στο CLI) αντί για σιωπηλή αποτυχία.
  - **Panda error propagation (`toyota_adapter.py`, `toyota_studio.py`)**: `PandaAdapter.last_error()` καταγράφει TX/RX/connect σφάλματα· το worker τα μετατρέπει σε hardware error (stop + dialog) αντί για άδεια samples, και μετρά silent CAN cycles.
  - **`.env` atomic write (`toyota_gps_api.py`)**: `.env.tmp` + `flush`/`fsync` + `os.replace`, με log warning και διατήρηση του παλιού αρχείου σε αποτυχία.
  - **Silent-install manifest (`installer/installer.py`)**: κοινό `write_install_manifest()` + `SUITE_DIRS`; η `/S` εγκατάσταση γράφει πλέον `install_manifest.json` (και εξασφαλίζει `uninstall.exe`), ώστε ο uninstaller να μην πέφτει σε legacy mode.
  - **Tests**: 12 νέα tests στο `desktop/tests/test_safety_fixes.py` (env atomic write, Panda errors, 0x29 dedup, SET_CONFIG returns, diag-busy recovery, manifest) → **223** συνολικά OK. Χωρίς version bump/tag/release.
- **2026-12-11 · Review Fixes (actuator safety, cleanup, CSV/CAN)**:
  - **Active tests (`toyota_active_tests.py`)**: όλα τα legacy tests (fuel pump, cylinder cut, VVT-i, cooling fan, A/C clutch, MIL, EVAP, EMPS) εκτελούν πλέον το OFF/restore frame σε `finally`, ώστε διακοπή/exception να μην αφήνει ενεργό actuator.
  - **Telemetry (`toyota_studio.py`)**: hardware exception καλεί `worker.stop()` (κλείνει CSV + J2534/Panda handle), το `poll_telemetry` δεν σταματά μετά από ένα σφάλμα, το error branch συγχρονίζει τα logging controls, και το κλείσιμο παραθύρου δεσμεύει `WM_DELETE_WINDOW` → `on_close_app()` (stop + join + destroy). Τα exceptions του `_safe_task` (ανάλυση) και του `poll_ui_queue` καταγράφονται πλέον στο log.
  - **Registry (`toyota_vehicles.py`)**: ατομική εγγραφή (`*.tmp` + `os.replace` + fsync) και κατεστραμμένο JSON μετονομάζεται σε `*.corrupt-<timestamp>` αντί να αντικαθίσταται με άδειο μητρώο.
  - **CAN (`toyota_can.py`)**: `read_did`/`write_did`/`read_vin` αγνοούν `7F xx 78` (response pending) μέχρι το τελικό θετικό/αρνητικό answer.
  - **J2534 flag (`toyota_dtc.py`, `toyota_probe.py`, `toyota_adapter.py`)**: `ISO14230_NO_CHECKSUM` διορθώθηκε από `0x1000` (ISO9141_K_LINE_ONLY) σε `0x0200`.
  - **Analyzer (`toyota_analyzer.py`, `toyota_gps_api.py`)**: CSV με BOM/UTF-16/`;`/decimal comma διαβάζονται σωστά, αρχεία χωρίς OBD στήλες ή με όλα-μηδέν απορρίπτονται (όχι ψευδές “healthy”), `timestamp` είναι πάντα `str`, και `parse_float` χειρίζεται comma/NaN/inf.
  - **Tests**: 22 νέα tests στο `desktop/tests/test_safety_fixes.py` (**211** συνολικά OK). Χωρίς version bump/tag/release.
- **v0.5.2 (2026-12-07) — Release `v0.5.2`**:
  - Version bump σε `0.5.2` (`toyota_studio.py`, `toyota_gui_extensions.py`, `installer.py`), merge `dev -> main` (`09984e9`), rebuild `uninstall.exe` + `Toyota Diagnostic Studio.exe` + `installer/app_payload.zip` + `TDS_Setup.exe` + `SHA256SUMS.txt`, tag `v0.5.2` και GitHub Release: https://github.com/constantine-tt/Toyota-Diagnostic-Suite/releases/tag/v0.5.2
  - Περιλαμβάνει όλα τα Code Review Fixes της 2026-12-06 (uninstaller data safety, async catalog SHA-256, CSV logging robustness, GPS masking/HTTPS, Panda/Xhorse checks) με **189** tests OK.
- **2026-12-06 · Code Review Fixes (`installer/uninstaller.py`, `toyota_catalog.py`, `toyota_gps_api.py`, `toyota_adapter.py`, `toyota_studio.py`, `toyota_i18n.py`, tests)**:
  - **Uninstaller (High)**: Σε legacy εγκατάσταση χωρίς `install_manifest.json` δεν γίνεται πλέον `rmtree` στα `templates/` και `gps/` (διατηρούνται `vehicle_profile.json`, `vehicles_registry.json`, GPS tracks). Διαγράφονται μόνο τα pure-code folders (`xhorse_driver`, `tests`, `catalog`) και τα user-data folders μόνο αν είναι κενά.
  - **Catalog**: Η επαλήθευση SHA-256 τρέχει πλέον σε background thread (`_verify_catalog_async`) και το reload γίνεται μόνο μετά από έγκυρο checksum. Η `find_catalog_db()` δεν σαρώνει πλέον το `os.getcwd()`.
  - **CSV logging**: Σφάλμα εγγραφής/flush (disk full/permissions) σταματά μόνο το logging με μήνυμα (`log_error`) και δεν θεωρείται J2534 failure. Το `Always log` κάνει append στο ίδιο CSV μετά από reconnect αντί για νέο αρχείο.
  - **GPS**: Πιο επιθετικό masking σε short API keys, τα masked placeholders δεν αποθηκεύονται ποτέ ως πραγματικό token, και τα public `http://` URLs γίνονται `https://` (local/LAN παραμένουν HTTP).
  - **Hardware checks**: `_probe_panda_async()` χειρίζεται exceptions, το `is_xhorse_cable_connected()` απαιτεί και J2534 registration, και προστέθηκαν tests (**189** tests OK).
  - **Local build (2026-12-06)**: Rebuilt `installer/uninstall.exe`, `Toyota Diagnostic Studio.exe`, `installer/app_payload.zip` (32 entries) και `TDS_Setup.exe`; το frozen app ξεκίνησε σωστά (`Version 0.5.1`) και το setup περιέχει το νέο payload. Χωρίς version bump/tag/release.
- **v0.5.1 (2026-12-03) — Release `v0.5.1`**:
  - Version bump σε `0.5.1` (`toyota_studio.py`, `toyota_gui_extensions.py`, `installer.py`), merge `dev -> main`, build `uninstall.exe` + `Toyota Diagnostic Studio.exe` + `TDS_Setup.exe` + `SHA256SUMS.txt` και GitHub Release `v0.5.1`.
  - Περιλαμβάνει: ασφαλή uninstaller (`install_manifest.json`), `ToyotaCatalog.reload()`, J2534 `OSError` recovery & `RECONNECTING` active-test guard, EMPS `0xF0` stop, CAN `Always log when connected`, `Always debug`, masked GPS `API Key:` + custom URL, non-blocking `Connection & Driver` cable status + `Mode 01/21/22` `(i)`, `Vehicle Manager` inline save & VIN wrapping, και `sag_events + spike_events` count fix (**182** tests OK).
- **2026-12-03 · Catalog Reload, OSError Recovery, Active Tests & GPS Validation (`toyota_catalog.py`, `toyota_studio.py`, `toyota_analyzer.py`, `test_fixes.py`)**:
  - Προστέθηκε `ToyotaCatalog.reload()` + αυτόματο reload στο `get_catalog()` & `on_catalog_downloaded()` (μαζί με `refresh_driver_status()`), ώστε να ενημερώνονται άμεσα τα Customizations και το `lbl_cat_info` χωρίς restart.
  - Προστέθηκε ανάκτηση `OSError` του J2534 DLL (`RECONNECTING` + μηδενισμός `dev_id`/`ch_id`), `RECONNECTING`/`PROBING`/`CONNECTING` guard στο `_active_tests_worker()`, `tester_addr=0xF0` στο `_stop_kwp_comm()` για 9600-baud EMPS, ευθυγράμμιση `GpsLoginDialog._on_ok()` (`api_token or (username and password)`), και `sag_events + spike_events` στο header του tab Voltage Events (`toyota_analyzer.py`) (**182** tests OK).
- **2026-12-03 · Code Review Fixes & Mode 01/21/22 Info (`installer.py`, `uninstaller.py`, `toyota_studio.py`, `toyota_adapter.py`, `toyota_gui_extensions.py`, `toyota_i18n.py`, `test_fixes.py`)**:
  - **Uninstaller Data-Loss Fix**: Ο installer γράφει `install_manifest.json` και ο uninstaller διαγράφει ΜΟΝΟ αρχεία/φακέλους της εφαρμογής από το manifest (ή allowlist σε legacy εγκατάσταση) με μη-αναδρομικό `rmdir`, προστατεύοντας τυχόν προσωπικά αρχεία αν εγκατασταθεί π.χ. στον φάκελο Documents.
  - **CAN Auto-Log Fix**: Το `Always log when connected` (`_is_ready_for_logging`) ενεργοποιείται πλέον κανονικά και για `J2534 CAN` / `PANDA CAN` (όχι μόνο `HARDWARE`/`CONNECTED`), παρακάμπτοντας μόνο `CONNECTING`/`PROBING`/`RECONNECTING`.
  - **Cable Preflight & Non-blocking GUI**: Στο `Protocol Support Check` γίνεται άμεσος non-blocking Registry έλεγχος (`_refresh_xhorse_badge_ui`) χωρίς 5s PowerShell freeze για Panda (`_probe_panda_async`) και με Yes/No επιβεβαίωση αν λείπει `VCP`/`FTDI` entry αντί για απόλυτη απόρριψη.
  - **Panda Frozen Guard & Vehicle Rename**: Η `install_panda_driver()` δεν επανεκκινεί ποτέ το `.exe` όταν τρέχει packaged (`sys.frozen`), η `on_save_vehicle_name()` ενημερώνει μόνο το listbox (`_refresh_listbox_only`) διατηρώντας άλλες αλλαγές στη φόρμα, και προστέθηκε `(i)` επεξήγηση για `Mode 01/21/22/30` στο Scanner (**177** tests OK).
- **2026-12-03 · Preflight Connection Check στο Protocol Support Check (`toyota_studio.py`, `toyota_i18n.py`, `test_fixes.py`)**:
  - Η `on_scan_cable()` ανανεώνει πλέον το adapter status, ελέγχει αν υπάρχει driver (`check_xhorse_driver()`) και αν είναι συνδεδεμένο το καλώδιο USB (`is_xhorse_cable_connected()`) **πριν** καλέσει `scan_xhorse_cable()` (`PassThruOpen`), δείχνοντας καθαρό μήνυμα σύνδεσης αντί για `PassThruOpen failed (ret=8)` (**173** tests OK).
- **2026-12-03 · Vehicle Manager Layout & Inline Save (`toyota_gui_extensions.py`, `test_fixes.py`)**:
  - Το `Profile Name:` έγινε `Vehicle:` (σε `VehicleManagerDialog` και `VehicleSetupDialog`) με δυναμικό κουμπί `💾 Save` δίπλα στο πεδίο όταν τροποποιείται το όνομα (`on_save_vehicle_name()`).
  - Το `Preferred Adapter:` μετακινήθηκε πριν από το `Connection Protocol:` (μετονομασία από `OBD Protocol:`).
  - Προστέθηκε δυναμικό `wraplength` + `anchor="w"` στην κάτω γραμμή πληροφοριών VIN (`lbl_vin_info`) ώστε να μην κόβεται δεξιά/αριστερά (**172** tests OK).
- **2026-12-03 · Cable Status, Masked API Key, Auto-Log & Always Debug (`toyota_adapter.py`, `toyota_gps_api.py`, `toyota_i18n.py`, `toyota_studio.py`, tests)**:
  - **Connection & Driver (`1. OBD` / `2. OBD/CAN`)**: προστέθηκε live ένδειξη φυσικής σύνδεσης καλωδίου (`🟢 Connected` / `🔴 Not connected`) μέσω `is_xhorse_cable_connected()` / `check_panda_driver()` και ενεργής σύνδεσης, μαζί με κουμπί `🔄 Refresh` / αυτόματη ανανέωση σε connect/disconnect.
  - **GPS API Key**: μετονομάστηκε από `API Token` σε `API Key:` (Settings & `GpsLoginDialog`) με masking στα μεσαία ψηφία (`mask_api_key()`) και διατήρηση του πραγματικού key στο `.env` όταν αποθηκεύεται χωρίς αλλαγή.
  - **Telemetry & Settings**: προστέθηκαν οι μόνιμες προτιμήσεις (`get_app_pref` / `set_app_pref` στο `vehicle_profile.json`) `Always log when connected` (Telemetry bar) και `Always debug` (Settings Scanner console). **171** tests OK.
- **2026-12-03 · Installer, Settings UI & Generic GPS Platform (`installer.py`, `toyota_studio.py`, `toyota_i18n.py`, `toyota_gps_api.py`, `test_gps_api.py`)**:
  - Installer options: `Create Desktop Shortcut`, `Create Start Menu Entry`, `Register OBD Drivers`, `Launch Toyota Diagnostic Studio`.
  - Settings: `Vehicle Manager`, `Connection & Driver` (`1. OBD`, `2. OBD/CAN`, περιγραφές καλωδίων πίσω από το `ⓘ`, `Protocol Support Check`), κουμπί `Check Locally` στο `Factory Toyota Catalog`.
  - Generic GPS Tracking Platform Integration: προστέθηκε πεδίο `API URL` (Settings & `GpsLoginDialog`), `normalize_base_url()` στο `toyota_gps_api.py` και generic μηνύματα ανά `host_label` (**167** tests OK).
- **2026-12-03 · Έλεγχος υπάρχοντος catalog (`toyota_catalog.py`, `toyota_studio.py`, `toyota_i18n.py`, `test_updater.py`)**:
  - Η `find_catalog_db()` ελέγχει επιπλέον το `os.getcwd()` και προστέθηκε η `verify_catalog_sha256()`.
  - Η `download_catalog()` (όταν δεν δίνεται ρητό `dest_path`) και η `on_download_catalog()` στις Ρυθμίσεις ελέγχουν αν υπάρχει ήδη έγκυρο `catalog.sqlite` στο path εγκατάστασης, παραλείποντας την εκ νέου λήψη (~329 MB).
  - Προστέθηκαν 2 unit tests στο `test_updater.py` (**166** tests OK).
- **2026-12-03 · Ονομασίες καλωδίων OBD / OBD/CAN (`toyota_adapter.py`, `toyota_studio.py`, `toyota_gui_extensions.py`, `toyota_i18n.py`, `test_adapter.py`)**:
  - Το `Xhorse` εμφανίζεται πλέον ως **`OBD`** και το `Comma Panda` ως **`OBD/CAN`** (`ADAPTER_LABELS`, header badge, Vehicle Manager/VIN dialogs, About, Settings & status messages).
  - Προστέθηκε κουμπί **`ⓘ`** δίπλα στο badge καλωδίου στο header και στο Settings card `Hardware Adapter & Drivers` που εξηγεί ποιο καλώδιο αντιστοιχεί σε κάθε περίπτωση.
  - Προστέθηκε `adapter_type_from_label` + test στο `test_adapter.py` (164 unit tests OK).
- **2026-12-03 · UI Labels & Reports (`toyota_i18n.py`, `toyota_studio.py`, `toyota_analyzer.py`)**:
  - Ο τίτλος παραθύρου/About έγινε `Toyota Diagnostic Suite Pro`, το κουμπί σύνδεσης `Connect` (`Σύνδεση`), το γράφημα τάσης `ECU Voltage` (`Τάση ECU`), και τα κουμπιά στο Analysis & GPS `Sync` και `Custom`.
  - Αφαιρέθηκαν οι αναφορές σε `EMPS` (π.χ. `EPS` σε generic ECU labels, γενικά μηνύματα τάσης χωρίς EMPS) και `air/vacuum leak` από μενού, γραφήματα και αναφορές (HTML, text, in-app).
- **2026-12-03 · GPRS.gr GPS API (`toyota_gps_api.py`, `test_gps_api.py`)**:
  - Το `login_web()` και το `download_history_web_csv()` καταγράφουν πλέον αναλυτικά το `_last_web_error` (λάθος credentials, κενή απάντηση export).
  - Στο `download_history_to_csv()`, αν το web login πετύχει αλλά το `fn_export.php` επιστρέψει κενό αποτέλεσμα, γίνεται έλεγχος με `fetch_objects_web()` και επιστρέφεται σαφές μήνυμα με τις διαθέσιμες συσκευές/IMEI του λογαριασμού αντί για πτώση στα ανενεργά REST/V1 endpoints (`404`).
  - Το `_api_request()` ανιχνεύει PHP/HTML απαντήσεις (όπως το σχολιασμένο `/api/api.php` του `gprs.gr`) αντί για ασαφές `JSONDecodeError`.
- **v0.5.0 (2026-12-03)** — Νέα καθαρή αρχική έκδοση στο νέο public repo `Toyota-Diagnostic-Suite` (με όλες τις τελευταίες αλλαγές από `8dff55e`), αναλυτικό `README.md` και GitHub Release `v0.5.0`.

## Επόμενα Βήματα / Εκκρεμότητες
- [ ] Επιβεβαίωση στο αυτοκίνητο για τους κωδικούς Mode 03/07, τα αποτελέσματα Clear All ανά ECU, τις απαντήσεις πολλών πλαισίων με Panda, το FAST_INIT timing και τα E12 Active Tests UI.
