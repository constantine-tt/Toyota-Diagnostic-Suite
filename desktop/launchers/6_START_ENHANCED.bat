@echo off
title Toyota Enhanced Logger
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
echo Starting Enhanced Logger (Mode 01 + Mode 21 + EMPS)...
echo Commands: log --fast --emps
echo Press Ctrl+C to stop.
echo.
"%PY%" "%~dp0..\src\toyota_enhanced.py" log --fast --emps %*
echo.
pause
