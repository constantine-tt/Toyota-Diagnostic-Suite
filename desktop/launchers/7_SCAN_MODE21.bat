@echo off
title Toyota Mode 21 PID Scanner
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
echo Mode 21 PID Discovery Scanner...
echo ECU address: 0xEA (EFI)
echo Range: 0x00 - 0x7F (~90 seconds)
echo.
"%PY%" "%~dp0..\src\toyota_enhanced.py" scan21 %*
echo.
echo Scan complete. Check output above for active PIDs.
pause
