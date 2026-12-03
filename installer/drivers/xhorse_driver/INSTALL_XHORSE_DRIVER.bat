@echo off
chcp 65001 >nul
title Xhorse Mini VCI J2534 Driver Installer
cd /d "%~dp0"

:: Auto-Elevation check
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [INFO] Απαιτούνται δικαιώματα Διαχειριστή. Εκκίνηση αιτήματος UAC...
    powershell -Command "Start-Process cmd.exe -ArgumentList '/c \"\"%~f0\"\"' -Verb RunAs"
    exit /b %errorlevel%
)

set "REG_EXE=%SystemRoot%\System32\reg.exe"
if defined PROCESSOR_ARCHITEW6432 (
    if exist "%SystemRoot%\Sysnative\reg.exe" set "REG_EXE=%SystemRoot%\Sysnative\reg.exe"
)

echo ======================================================================
echo    XHORSE MINI VCI J2534 DRIVER AUTOMATED INSTALLER (WINDOWS 10/11)
echo ======================================================================
echo.
echo [1/3] Εγκατάσταση βασικού πακέτου MVCI Driver for Toyota...
if not exist "%~dp0MVCI Driver for TOYOTA.msi" (
    echo [ERROR] Δεν βρέθηκε το πακέτο MVCI Driver for TOYOTA.msi!
    timeout /t 4 >nul
    exit /b 1
)
start /wait "" msiexec /i "%~dp0MVCI Driver for TOYOTA.msi" /quiet /norestart
set "MSI_RC=%errorlevel%"
if %MSI_RC% neq 0 if %MSI_RC% neq 3010 (
    echo [ERROR] Αποτυχία εγκατάστασης του MSI ^(κωδικός %MSI_RC%^).
    timeout /t 4 >nul
    exit /b %MSI_RC%
)

echo [2/3] Επαλήθευση και αντιγραφή αρχείων βιβλιοθηκης DLL...
set "TARGET_DIR=C:\Program Files (x86)\XHorse Electronics\MVCI Driver for TOYOTA TIS"
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"
if %errorlevel% neq 0 (
    echo [ERROR] Αδυναμία δημιουργίας φακέλου: %TARGET_DIR%
    timeout /t 4 >nul
    exit /b 1
)

for %%F in ("MVCI32.dll" "ftd2xx.dll" "FirmwareUpdateTool.exe" "setting.ini") do (
    if not exist "%~dp0%%~F" (
        echo [ERROR] Λείπει το απαραίτητο αρχείο: %%~F
        timeout /t 4 >nul
        exit /b 1
    )
    copy /y "%~dp0%%~F" "%TARGET_DIR%\" >nul
    if errorlevel 1 (
        echo [ERROR] Αποτυχία αντιγραφής αρχείου %%~F στο %TARGET_DIR%
        timeout /t 4 >nul
        exit /b 1
    )
)

echo [3/3] Εισαγωγή ρυθμίσεων Μητρώου (Registry PassThru 64-bit / 32-bit)...
if not exist "%~dp0xhorse_64bit_registry_fix.reg" (
    echo [ERROR] Δεν βρέθηκε το αρχείο xhorse_64bit_registry_fix.reg!
    timeout /t 4 >nul
    exit /b 1
)
"%REG_EXE%" import "%~dp0xhorse_64bit_registry_fix.reg" >nul
if %errorlevel% neq 0 (
    echo [ERROR] Αποτυχία εισαγωγής ρυθμίσεων στο Μητρώο των Windows.
    timeout /t 4 >nul
    exit /b 1
)

echo.
echo ======================================================================
echo  ΕΠΙΤΥΧΙΑ: Ο Driver του Xhorse Mini VCI εγκαταστάθηκε πλήρως!
echo  Τοποθεσία: %TARGET_DIR%\MVCI32.dll
echo  Το Toyota Diagnostic Studio είναι πλέον έτοιμο για χρήση με το καλώδιο.
echo ======================================================================
echo.
echo Το παράθυρο θα κλείσει αυτόματα σε 3 δευτερόλεπτα...
timeout /t 3 >nul
exit /b 0
