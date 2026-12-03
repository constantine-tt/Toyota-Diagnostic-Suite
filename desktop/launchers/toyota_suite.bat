@echo off
title Toyota Diagnostic Suite (J2534 PassThru)
cd /d "%~dp0..\src"
set "SRC_DIR=%CD%"
for %%I in ("%~dp0..\..") do set "ROOT_DIR=%%~fI"

set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"

:MENU
cls
echo ======================================================================
echo    TOYOTA DIAGNOSTIC SUITE (VVT-i / K-LINE J2534)
echo ======================================================================
echo.
echo   -- UNIFIED ALL-IN-ONE STUDIO -----------------------------------
echo   [0] Toyota Diagnostic Studio (toyota_studio.py)      *** START HERE ***
echo.
echo   -- STANDARD OBD-II (Mode 01) -----------------------------------
echo   [2] Full Diagnostic Logging - 11 PIDs  (toyota_logger.py)
echo   [3] Fast WOT / EMPS Logging - 5 PIDs   (toyota_logger.py --fast)
echo.
echo   -- TOYOTA ENHANCED (Mode 21 / Mode 22) -------------------------
echo   [4] Enhanced Logger (Mode01+21+EMPS)   (toyota_enhanced.py log)
echo   [5] Scan Mode 21 PIDs (0x00-0x7F)      (toyota_enhanced.py scan21)
echo   [6] Scan Mode 22 DIDs (EMPS + EFI)     (toyota_enhanced.py scan22)
echo.
echo   -- DIAGNOSTICS, ACTIVE TESTS ^& ANALYSIS -------------------------
echo   [7] Full 5-ECU Health Check (DTCs)     (toyota_dtc.py)
echo   [8] Clear All Fault Codes              (toyota_dtc.py --clear)
echo   [9] Techstream Active Actuator Tests   (toyota_active_tests.py)
echo   [A] Analyze Telemetry + FMB920 GPS     (toyota_analyzer.py)
echo   [I] Install Xhorse Mini VCI Driver     (INSTALL_XHORSE_DRIVER.bat)
echo   [X] Exit
echo.
echo ======================================================================
set "choice="
set /p "choice=Select option and press Enter: "

if /i "%choice%"=="0" goto RUN_STUDIO
if /i "%choice%"=="2" goto RUN_FULL
if /i "%choice%"=="3" goto RUN_FAST
if /i "%choice%"=="4" goto RUN_ENHANCED
if /i "%choice%"=="5" goto RUN_SCAN21
if /i "%choice%"=="6" goto RUN_SCAN22
if /i "%choice%"=="7" goto RUN_DTC
if /i "%choice%"=="8" goto RUN_CLEAR
if /i "%choice%"=="9" goto RUN_ACTIVE
if /i "%choice%"=="A" goto RUN_ANALYZER
if /i "%choice%"=="I" goto RUN_INSTALL
if /i "%choice%"=="X" goto EXIT_PROG

echo.
echo Invalid option. Please try again.
pause
goto MENU

:RUN_STUDIO
cls
echo Starting Toyota Diagnostic Suite (All-in-One)...
"%PY%" "%SRC_DIR%\toyota_studio.py"
pause
goto MENU

:RUN_FULL
cls
echo Starting Full Mode 01 Logging (11 PIDs)...
echo Press Ctrl+C to stop logging.
echo.
"%PY%" "%SRC_DIR%\toyota_logger.py"
echo.
pause
goto MENU

:RUN_FAST
cls
echo Starting Fast WOT/EMPS Mode 01 Logging (5 PIDs)...
echo Press Ctrl+C to stop logging.
echo.
"%PY%" "%SRC_DIR%\toyota_logger.py" --fast
echo.
pause
goto MENU

:RUN_ENHANCED
cls
echo Starting Enhanced Logger (Mode 01 + Mode 21 + Mode 22 EMPS)...
echo Press Ctrl+C to stop logging.
echo.
"%PY%" "%SRC_DIR%\toyota_enhanced.py" log --fast --emps
echo.
pause
goto MENU

:RUN_SCAN21
cls
echo Scanning Mode 21 Enhanced PIDs (0x00-0x7F) on ECU 0xEA...
echo.
"%PY%" "%SRC_DIR%\toyota_enhanced.py" scan21
echo.
pause
goto MENU

:RUN_SCAN22
cls
echo Scanning Mode 22 DIDs on EMPS (0x40/0x29) and EFI (0xEA)...
echo.
"%PY%" "%SRC_DIR%\toyota_enhanced.py" scan22
echo.
pause
goto MENU

:RUN_DTC
cls
echo Running Techstream Full 5-ECU Health Check...
echo.
"%PY%" "%SRC_DIR%\toyota_dtc.py"
echo.
pause
goto MENU

:RUN_CLEAR
cls
echo Clearing Fault Codes Across All 5 ECUs...
echo.
"%PY%" "%SRC_DIR%\toyota_dtc.py" --clear
echo.
pause
goto MENU

:RUN_ACTIVE
cls
echo Starting Techstream Active Actuator Tests...
echo.
"%PY%" "%SRC_DIR%\toyota_active_tests.py"
echo.
pause
goto MENU

:RUN_ANALYZER
cls
echo Analyzing latest CSV log + Teltonika FMB920 GPS...
echo.
"%PY%" "%SRC_DIR%\toyota_analyzer.py"
echo.
pause
goto MENU

:RUN_INSTALL
cls
echo Launching Xhorse Mini VCI Driver Automated Installer...
set "DRIVER_BAT=%ROOT_DIR%\installer\drivers\xhorse_driver\INSTALL_XHORSE_DRIVER.bat"
if not exist "%DRIVER_BAT%" set "DRIVER_BAT=%ROOT_DIR%\xhorse_driver\INSTALL_XHORSE_DRIVER.bat"
if not exist "%DRIVER_BAT%" (
    echo [ERROR] Could not find INSTALL_XHORSE_DRIVER.bat.
    pause
    goto MENU
)
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator privileges ^(UAC^)...
    powershell -NoProfile -Command "Start-Process cmd.exe -ArgumentList '/c \"\"%DRIVER_BAT%\"\"' -Verb RunAs -Wait"
) else (
    call "%DRIVER_BAT%"
)
pause
goto MENU

:EXIT_PROG
exit /b 0
