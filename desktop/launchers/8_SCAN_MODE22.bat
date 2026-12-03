@echo off
title Toyota Mode 22 DID Scanner
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
echo Mode 22 DID Discovery Scanner (EMPS + EFI)...
echo EMPS ECU: 0x40, EFI ECU: 0xEA
echo.
"%PY%" "%~dp0..\src\toyota_enhanced.py" scan22 %*
echo.
echo Scan complete.
pause
