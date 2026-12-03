# Project Progress — Toyota Diagnostic Suite

> Διαβάζεται στην αρχή κάθε session αντί για full-repo scan. Ενημερώνεται μετά από κάθε αλλαγή.

## Τρέχουσα Κατάσταση
- **Repository**: `constantine-tt/Toyota-Diagnostic-Suite` (νέο public repo με καθαρό baseline από `v0.5.0`, το προηγούμενο αρχειοθετήθηκε ως private)
- **Branch**: `main` / `dev`
- **App Version**: `0.5.0`
- **Δοκιμές**: 159 hardware-free unit tests (`desktop/tests/`). Εκκρεμεί επιβεβαίωση στο αυτοκίνητο.

## Χάρτης Βασικών Αρχείων
- `desktop/src/toyota_studio.py` — Κύριο desktop GUI app (`APP_VERSION`)
- `desktop/src/toyota_gui.py`, `desktop/src/toyota_gui_extensions.py` — UI components & extensions
- `desktop/src/toyota_adapter.py`, `desktop/src/toyota_can.py`, `desktop/src/toyota_enhanced.py` — J2534/Panda adapter, CAN & enhanced KWP2000/Toyota protocols
- `desktop/src/toyota_active_tests.py`, `desktop/src/toyota_customize.py`, `desktop/src/toyota_dtc.py` — Active tests, customization, DTC handling
- `desktop/src/toyota_probe.py`, `desktop/src/kwp2000_probe.py` — ECU probing & KWP2000 discovery
- `desktop/src/toyota_catalog.py`, `desktop/src/toyota_vehicles.py`, `desktop/src/toyota_analyzer.py` — Catalog, vehicle profiles, log/data analysis
- `desktop/src/toyota_logger.py`, `desktop/src/toyota_app_log.py`, `desktop/src/toyota_gps_api.py`, `desktop/src/toyota_i18n.py`, `desktop/src/toyota_updater.py` — Logging, GPS, i18n, auto-updater
- `desktop/tests/` — Unit tests (`fake_j2534.py`, `test_adapter.py`, `test_connect.py`, `test_drive_log_fixes.py`, `test_fixes.py`, `test_kline.py`, `test_updater.py`)
- `installer/` — `installer.py`, `uninstaller.py`, `ToyotaDiagnosticStudio_Setup.spec`

## Πρόσφατο Ιστορικό
- **v0.5.0 (2026-12-03)** — Νέα καθαρή αρχική έκδοση στο νέο public repo `Toyota-Diagnostic-Suite` (με όλες τις τελευταίες αλλαγές από `8dff55e`: CAN Mode 03/07 parsing, per-ECU Clear All, Panda multi-frame ISO-TP, ECU customization read-back verification, live PID `01 EF`, E12 Active Tests & K-Line FAST_INIT timing), αναλυτικό `README.md` και build EXE/Setup release.

## Επόμενα Βήματα / Εκκρεμότητες
- [ ] Επιβεβαίωση στο αυτοκίνητο για τους κωδικούς Mode 03/07, τα αποτελέσματα Clear All ανά ECU, τις απαντήσεις πολλών πλαισίων με Panda, το FAST_INIT timing και τα E12 Active Tests UI.
