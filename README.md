# Toyota Diagnostic Suite

Bilingual (**English / Greek**) automotive diagnostic, live telemetry, multi-ECU fault scanner, actuator testing, customization, and GPS/log-analysis suite for **Toyota** and **Lexus** vehicles.

Designed as a modern, standalone Windows desktop application (`Toyota Diagnostic Studio.exe` & `TDS_Setup.exe`) that communicates directly over **SAE J2534-1 PassThru** (**Xhorse Mini VCI**, 32-bit `MVCI32.dll`) and **Comma Panda** USB CAN interfaces.

---

## How the Application Works

1. **First Boot, Vehicle Profile & Catalog:**
   - Choose your UI language (`EN` / `EL`).
   - Decode your 17-character Toyota/Lexus **VIN** (plant/manufacturer WMI, chassis generation, engine displacement, model year `1999–2026`, suggested protocol) or pick a vehicle profile manually (`templates/vehicles_registry.json`).
   - Optionally download the Techstream/GTS factory catalog (`catalog.sqlite`, `~344 MB`, SHA-256 verified directly from [kaikozlov/toyota-diagnostics](https://github.com/kaikozlov/toyota-diagnostics)) for vehicle-specific ECU topologies, PIDs, DTCs, and customizations.
2. **Adapter Selection & Protocol Discovery (`AUTO` / `K-Line` / `CAN`):**
   - **Xhorse Mini VCI (J2534-1):** Loads 32-bit `MVCI32.dll` (via Windows Registry or bundled driver folder) and handles both K-Line and CAN (`ISO 15765-4`).
   - **Comma Panda (USB CAN):** Connects over USB for High-Speed CAN (`500 kbps`) using software ISO-TP (`ISO 15765-2`) framing and multi-frame USB batch buffering.
   - In **`AUTO` mode**, the suite first probes CAN liveness (confirming an engine ECU actually replies) before keeping CAN; if CAN is silent, it falls back to K-Line (`ISO 9141-2` 5-Baud Init `0x33` at `10400 baud`, `ISO 14230` KWP2000 Fast Init, or Toyota `M-OBD` at `9600 baud`) with automatic bus-idle pauses and USB/handle recovery.
   - **Re-Probe ECU (`Settings`):** Discovers which enhanced modes (`Mode 0x21`, `Mode 0x22`, `Mode 0x30`) and EMPS addresses (`0x32` / `0x40` / `0x29`) your vehicle supports and caches the capability profile per VIN.
3. **Live Polling & Session Reuse:**
   - `TelemetryWorker` continuously polls OBD-II Mode `0x01` in **`FAST`** (~1.2 Hz: 5 core PIDs + rotating LTFT/ECT, plus PID `0xEF` where supported) or **`FULL`** mode and records timestamped CSV logs to `logs/`.
   - When you run a **Health Check**, **Active Test**, or **Mode 21/22 Scan**, polling pauses temporarily so the tool reuses the live K-Line/CAN channel (`worker.ch_id`) without dropping the bus or waiting 5.5 seconds for a full re-init.

---

## Requirements (What You Need)

### Hardware
- **Windows PC / Laptop:** Windows 10 or Windows 11 (x86 or x64).
- **Supported Diagnostic Interface (at least one):**
  - **Xhorse Mini VCI J2534 Cable** — supports both older K-Line Toyota/Lexus (`ISO 9141-2` / `KWP2000` / `M-OBD`) and newer `CAN` (`ISO 15765-4`) vehicles. Drivers (`MVCI32.dll` + FTDI USB drivers) are included in `installer/drivers/xhorse_driver/` and registered automatically by `TDS_Setup.exe`.
  - **Comma Panda USB CAN Adapter** — supports CAN-equipped Toyota/Lexus vehicles (requires the `panda` Python package and WinUSB driver, installable from the **Settings** tab).
- **Vehicle Conditions:**
  - Ignition **ON (`IG-ON`)** for key-on diagnostics, or **idling parked** for live fuel/engine checks.
  - Stable battery voltage (**`>= 12.2 V`**) before running Active Actuator Tests or ECU Customizations.

### Software
- **End Users:** Just run `TDS_Setup.exe` (recommended, registers PassThru & installs drivers/shortcuts) or the portable `Toyota.Diagnostic.Studio.exe` — no Python installation needed.
- **Running from Source:**
  - **32-bit Python 3.12** (recommended on Windows because `MVCI32.dll` is a 32-bit DLL; 64-bit Python cannot load 32-bit J2534 PassThru DLLs).
  - Built-in Python standard library + `tkinter` (no external pip dependencies required for Xhorse J2534; `panda` is only needed if using Comma Panda hardware).
- **Optional:**
  - Internet connection to download `catalog.sqlite` or check GitHub Releases updates.
  - **Teltonika FMB920 / Skytrack** GPS CSV exports for route correlation and external voltage comparison in the Analyzer tab.

---

## What It Checks & Controls (Tabs & Capabilities)

| Tab | What It Checks / Does | Protocols & Details |
| :--- | :--- | :--- |
| **📊 Telemetry** | Live gauges, oscilloscope plots, and CSV logging of Battery/ECU Voltage (`READ_VBATT` / Mode `0x21` / PID `0x42`), RPM, Speed (VSS), Engine Load, TPS, Coolant Temp (ECT), STFT & LTFT Fuel Trims, MAF (g/s), Ignition Advance, Fuel System Status, and live **PID `01 EF`** output bits (A/C Clutch, Fuel Pump, EVAP VSV). | Mode `0x01` in **`FAST`** or **`FULL`** mode; unavailable cards are automatically hidden; mode switching is locked while logging. |
| **🔍 Health Check** | Scans confirmed (**Mode `0x03`**), pending (**Mode `0x07`**), and UDS (**`0x19`**) DTCs with freeze-frame inspection, and clears DTCs (**`0x04`** / **`0x14`**) across up to **5 ECUs**: Engine/ECT, EMPS, ABS/VSC/TRC, SRS Airbag, and Immobiliser. | Separates clean `OK` from `N/A — No response`. Supports Techstream KWP2000 `SET_CONFIG` 12-param timing for FAST_INIT ECUs (`0x32`, `0x29`, `0x58`) and CAN ECU pairs (`0x7E0`–`0x7C4`). Shows per-ECU Clear All results. |
| **⚡ Active Tests** | Sends direct **Mode `0x30`** / KWP2000 IO Control commands to actuate vehicle relays/valves while watching live status PIDs (`0xEF` / `0xE6`) and keeping the session alive. | On Corolla E12 (`ISO 9141-2`), offers only Techstream-captured frames enabled by the ECU's `30 00` bitmap: Fuel Pump Relay, EVAP Purge VSV, Idle F/C Prohibit, TC-TE1, A/C Cut, Injection Volume (`0x40`/`0xFF`), and ISC Step (`0x66`/`0x5D`, blocked unless engine RPM = 0). Always restores control in `finally`. |
| **⚙️ Customizations** | Reads and writes factory comfort/body settings (Wireless Door Lock, Lighting, Windows, Buzzers) filtered strictly to ECUs installed on the active vehicle. | Uses `catalog.sqlite` definitions + UDS `ReadDID` (`0x22`) / `WriteDID` (`0x2E`) with automatic read-back verification (`Unverified` warning if write succeeds but read-back fails). |
| **📈 Analysis & GPS** | Offline diagnostic audit of OBD CSV logs + **Teltonika FMB920 / Skytrack** GPS logs, generating interactive **HTML reports** with Leaflet route maps. | Checks electrical stability (EMPS voltage sags, alternator over-voltage `> 15.0 V`, ground drops), STFT/LTFT health (separating cold warm-up `< 70 °C` from hot lean conditions), MAF/HP/Torque/Injector Duty Cycle vs RPM, and Doppler GPS vs OBD speed calibration. |
| **🛠️ Settings** | Adapter manager & 1-click driver checks (Xhorse / Panda), Protocol selector (`AUTO`/`K-Line`/`CAN`), Vehicle Profiles & VIN Decoder, **Scan Mode 01 (`A0–FF`) & `30`**, Mode `21`/`22` scanners, Re-Probe ECU, `catalog.sqlite` downloader, Language (`EN`/`EL`), and SHA-256 verified Auto-Updater. | Validates live vehicle VIN against active profile on connect; logs full diagnostics to `logs/studio_app.log`. |

---

## Changelog

### v0.5.2 — Code Review Fixes
- **Uninstaller data safety:** legacy (manifest-less) uninstalls no longer delete `templates/` (vehicle profiles/registry) or `gps/` (downloaded tracks); only pure suite folders are removed.
- **Non-blocking catalog verification:** SHA-256 checks for `catalog.sqlite` now run on a worker thread, so `Check Locally` / `Download` do not freeze the UI, and a catalog is reloaded only after a valid checksum.
- **Logging robustness:** CSV write/flush errors (disk full, permissions) stop logging with a clear message instead of being treated as J2534 faults; `Always log` appends to the same CSV across reconnects.
- **GPS security:** short API keys are masked more aggressively, masked placeholders are never persisted as the real token, and public `http://` URLs are upgraded to `https://`.
- **Hardware checks:** Panda probe exceptions are handled, Xhorse cable detection also requires the J2534 driver registration, and `find_catalog_db()` no longer scans `os.getcwd()`.
- **Unit Tests:** `189` hardware-free tests passing (`desktop/tests/`).

### v0.5.1 — Safety, Reliability & GPS Platform Update
- **Safer Uninstaller:** `install_manifest.json`-based removal so only suite-owned files are deleted; unrelated files in a shared folder (e.g. Documents) are preserved, and `vehicle_profile.json` survives reinstalls.
- **Catalog Reliability:** `ToyotaCatalog.reload()` + `verify_catalog_sha256()` skip a 329 MB re-download when a valid catalog already exists; `Check Locally` validates the file.
- **Connection Recovery:** J2534 `OSError` recovery enters `RECONNECTING`, active-test workers refuse to run while reconnecting, and EMPS `0xF0` stop is sent at 9600 baud.
- **Telemetry & Logging:** `Always log when connected` now works for CAN too, `Always debug` persists, and CSV logging failures no longer look like hardware faults.
- **GPS Platform:** generic `API URL`, masked `API Key`, clearer gprs.gr login/IMEI/empty-export/HTML errors, and HTTP→HTTPS upgrade for public hosts.
- **Settings & Vehicle Manager:** cable status indicators, `ⓘ` explanations for adapters and Mode `01/21/22`, inline vehicle rename `💾 Save`, and VIN wrapping.
- **Analyzer:** voltage-event count is now `sag_events + spike_events`; EMPS/air-leak wording removed.
- **Unit Tests:** `182` hardware-free tests passing (`desktop/tests/`).
- **Pending On-Car Validation:** Mode `0x03`/`0x07` decoding, per-ECU Clear All, Panda multi-frame ISO-TP, FAST_INIT timing, and E12 Active Tests UI.

### v0.5.0 — Clean Baseline Release
- **Fresh unified release** consolidating all K-Line, CAN, Panda, Active Tests, Telemetry, Customization, and Analyzer improvements:
  - **CAN Health Check & Panda ISO-TP:** `_scan_can_dtcs` accurately parses Mode `0x03`/`0x07` DTC counts (e.g. `43 01 01 71` -> `P0171`), rejects incomplete frames, and `PandaAdapter.recv_with_id` preserves remaining frames from multi-frame USB batches so ISO-TP responses complete reliably.
  - **Per-ECU Clear All & Persistent Results:** Clear All DTCs logs and displays per-ECU outcomes (including `FAST_INIT` ECUs) and keeps previous Health Check findings visible until the next scan.
  - **E12 Active Tests & Live PID `01 EF`:** Uses Techstream-captured Mode `0x30` frames gated by the `30 00` bitmap, enforces engine-stopped guard (`0 RPM`) for ISC position tests, logs engine RPM before every test, and decodes live A/C Clutch / Fuel Pump / EVAP VSV bits from PID `01 EF`.
  - **K-Line FAST_INIT & J2534 Timing:** Sends Techstream's 12-parameter KWP2000 `SET_CONFIG` timing (`9600 baud` for `0x32`/`0x29`/`0x58`), uses `CLEAR_RX_BUFFER` (`0x08`) across every module, and reuses live channels without dropping the bus.
  - **ECU Customizations Verification:** Clearly reports `"Unverified"` when an ECU accepts `WriteDID` (`0x2E`) but read-back verification fails.
  - **Telemetry & Analyzer:** `FAST` mode polls 6 PIDs (~1.2 Hz) with rotating LTFT/ECT; over-voltage threshold set to `15.0 V` and cold-engine lean trims (`< 70 °C`) flagged as warm-up warnings.
  - **Unit Tests:** `159` hardware-free unit tests passing (`desktop/tests/`).
  - **Pending On-Car Validation:** Confirming latest CAN Mode `0x03`/`0x07` decoding, per-ECU Clear All reporting, Panda multi-frame ISO-TP, FAST_INIT timing/clear, and E12 Active Tests UI directly on vehicle hardware.

---

## Project Structure

```text
├── desktop/
│   ├── src/                   # Tkinter GUI, J2534/Panda adapters, DTC, Active Tests, Analyzer, i18n
│   ├── tests/                 # Hardware-free unittest suite (fake_j2534 + 6 test modules)
│   ├── launchers/             # Standalone .bat / PowerShell menu launchers
│   ├── assets/                # Application icons (toyota_logo.ico / .png)
│   └── ToyotaDiagnosticSuite.spec
├── installer/
│   ├── installer.py           # Windows Setup wizard (TDS_Setup.exe)
│   ├── uninstaller.py         # Application uninstaller (uninstall.exe)
│   ├── drivers/xhorse_driver/ # Xhorse Mini VCI J2534 driver, FTDI USB drivers & registry script
│   └── ToyotaDiagnosticStudio_Setup.spec
├── data/templates/            # Default logging_presets.json, pid_definitions.json, vehicle_profile.json
├── AGENTS.md                  # Repository development & release workflow rules
├── PROGRESS.md                # Session progress tracker & module map
├── LICENSE                    # MIT License
└── NOTICE                     # Third-party notices
```

---

## Installation & Quick Start

1. **Windows End Users (Recommended):**
   - Download `TDS_Setup.exe` (full installer with Xhorse drivers & PassThru registry setup) or `Toyota.Diagnostic.Studio.exe` (portable) from **Releases**.
   - Run `TDS_Setup.exe` as **Administrator**, connect your cable, and launch **Toyota Diagnostic Suite**.
   - Select your language (`EN` / `EL`), enter or decode your VIN, and optionally download `catalog.sqlite` from the prompt or **Settings** tab.
2. **Running from Source (32-bit Python 3.12):**
   ```powershell
   python .\desktop\src\toyota_studio.py
   ```
3. **Running Unit Tests (No Hardware Needed):**
   ```powershell
   python -B -m unittest discover -s desktop/tests -t desktop/tests -v
   ```

---

## Privacy & Safety Notes

- Personal credentials (`.env`), vehicle registries (`vehicles_registry.json`), Teltonika GPS `.csv` tracks, OBD telemetry logs, HTML reports, and `catalog.sqlite` are excluded via `.gitignore` and never bundled into release builds.
- **Hardware Caution:** Active Tests and ECU Customizations transmit commands directly to vehicle ECUs. Only run them on a parked vehicle with stable battery voltage (`>= 12.2 V`).

---

## Credits & Licensing

- **Desktop Suite, J2534/Panda Adapters, Active Tests, VIN Decoder, Teltonika GPS Analyzer & Setup/Updater:** Developed by **tsavman** ([constantine-tt](https://github.com/constantine-tt)).
- **Techstream Catalog (`catalog.sqlite`):** Provided upstream by **[@kaikozlov](https://github.com/kaikozlov)** in [kaikozlov/toyota-diagnostics](https://github.com/kaikozlov/toyota-diagnostics) (downloaded on demand by the user; not redistributed in this repository).
- Code written for this project (`desktop/`, `installer/installer.py`, `installer/uninstaller.py`, `desktop/launchers/`, `data/templates/`) is licensed under the [MIT License](LICENSE) (see [NOTICE](NOTICE) for third-party driver/trademark terms).
- **Disclaimer:** Provided without warranty of any kind. This software sends diagnostic commands to vehicle ECUs; use at your own risk.
