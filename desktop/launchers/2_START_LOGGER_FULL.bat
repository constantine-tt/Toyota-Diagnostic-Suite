@echo off
title Toyota Full Diagnostic Logger (11 PIDs)
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0..\src\toyota_logger.py" %*
echo.
pause
