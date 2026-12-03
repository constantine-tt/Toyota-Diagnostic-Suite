# Toyota VVT-i OBD-II PowerShell Launcher
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$srcDir = Join-Path (Split-Path $PSScriptRoot -Parent) "src"
$rootDir = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if (Test-Path $srcDir) { Set-Location $srcDir }

$py = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312-32\python.exe"
if (-not (Test-Path $py)) { $py = "C:\Python312-32\python.exe" }
if (-not (Test-Path $py)) { $py = "python" }

function Show-Menu {
    Clear-Host
    Write-Host "======================================================================" -ForegroundColor Cyan
    Write-Host "   TOYOTA DIAGNOSTIC SUITE (VVT-i / K-LINE J2534)" -ForegroundColor Yellow
    Write-Host "======================================================================" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  ── UNIFIED ALL-IN-ONE STUDIO ─────────────────────────────────────" -ForegroundColor Cyan
    Write-Host "  [0] Toyota Diagnostic Studio  (toyota_studio.py)  *** START HERE ***" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  ── STANDARD OBD-II (Mode 01) ─────────────────────────────────────" -ForegroundColor DarkCyan
    Write-Host "  [2] Πλήρης Καταγραφή - 11 PIDs            (toyota_logger.py)" -ForegroundColor White
    Write-Host "  [3] Γρήγορη Καταγραφή WOT/EMPS - 5 PIDs   (toyota_logger.py --fast)" -ForegroundColor White
    Write-Host ""
    Write-Host "  ── TOYOTA ENHANCED (Mode 21/22) ──────────────────────────────────" -ForegroundColor DarkYellow
    Write-Host "  [4] Enhanced Logger (Mode01+21+EMPS)       (toyota_enhanced.py log --fast --emps)" -ForegroundColor Yellow
    Write-Host "  [5] Σάρωση Mode 21 PIDs (0x00-0x7F)       (toyota_enhanced.py scan21)" -ForegroundColor Yellow
    Write-Host "  [6] Σάρωση Mode 22 DIDs (EMPS + EFI)      (toyota_enhanced.py scan22)" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "  ── ΔΙΑΓΝΩΣΤΙΚΑ, ΕΝΕΡΓΑ ΤΕΣΤΣ & ΑΝΑΛΥΣΗ ───────────────────────────" -ForegroundColor DarkCyan
    Write-Host "  [7] Health Check 5 Εγκεφάλων (DTC Scan)   (toyota_dtc.py)" -ForegroundColor Magenta
    Write-Host "  [8] Διαγραφή Βλαβών Όλων των Εγκεφάλων    (toyota_dtc.py --clear)" -ForegroundColor Red
    Write-Host "  [T] Ενεργά Διαγνωστικά Τεστ Techstream    (toyota_active_tests.py)" -ForegroundColor Yellow
    Write-Host "  [A] Ανάλυση Τηλεμετρίας & FMB920 GPS      (toyota_analyzer.py --open)" -ForegroundColor Cyan
    Write-Host "  [I] Εγκατάσταση Driver Xhorse Mini VCI    (xhorse_driver)" -ForegroundColor Green
    Write-Host "  [X] Έξοδος" -ForegroundColor DarkGray
    Write-Host ""
    Write-Host "======================================================================" -ForegroundColor Cyan
}

while ($true) {
    Show-Menu
    $choice = (Read-Host "Επιλέξτε (0/2-9/T/A/I/X)").ToUpper()
    switch ($choice) {
        "0" { & $py (Join-Path $srcDir "toyota_studio.py"); Read-Host "Πατήστε Enter για επιστροφή..." }
        "2" { & $py (Join-Path $srcDir "toyota_logger.py"); Read-Host "Πατήστε Enter για επιστροφή..." }
        "3" { & $py (Join-Path $srcDir "toyota_logger.py") --fast; Read-Host "Πατήστε Enter για επιστροφή..." }
        "4" { & $py (Join-Path $srcDir "toyota_enhanced.py") log --fast --emps; Read-Host "Πατήστε Enter για επιστροφή..." }
        "5" { & $py (Join-Path $srcDir "toyota_enhanced.py") scan21; Read-Host "Πατήστε Enter για επιστροφή..." }
        "6" { & $py (Join-Path $srcDir "toyota_enhanced.py") scan22; Read-Host "Πατήστε Enter για επιστροφή..." }
        "7" { & $py (Join-Path $srcDir "toyota_dtc.py"); Read-Host "Πατήστε Enter για επιστροφή..." }
        "8" { & $py (Join-Path $srcDir "toyota_dtc.py") --clear; Read-Host "Πατήστε Enter για επιστροφή..." }
        "T" { & $py (Join-Path $srcDir "toyota_active_tests.py"); Read-Host "Πατήστε Enter για επιστροφή..." }
        "A" { & $py (Join-Path $srcDir "toyota_analyzer.py") --open; Read-Host "Πατήστε Enter για επιστροφή..." }
        "I" {
            $drvBat = Join-Path $rootDir "installer\drivers\xhorse_driver\INSTALL_XHORSE_DRIVER.bat"
            if (-not (Test-Path $drvBat)) { $drvBat = Join-Path $rootDir "xhorse_driver\INSTALL_XHORSE_DRIVER.bat" }
            Start-Process -FilePath $drvBat -Verb RunAs -Wait
        }
        "X" { exit }
        default { Write-Host "Μη έγκυρη επιλογή." -ForegroundColor Red; Start-Sleep -Seconds 1 }
    }
}
