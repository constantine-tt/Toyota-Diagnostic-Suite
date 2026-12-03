@echo off
title Toyota Telemetry Analyzer
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0..\src\toyota_analyzer.py" %*
echo.
pause
