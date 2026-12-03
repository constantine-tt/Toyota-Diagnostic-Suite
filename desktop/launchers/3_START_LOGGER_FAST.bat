@echo off
title Toyota Fast WOT/EMPS Logger (5 PIDs)
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0..\src\toyota_logger.py" --fast %*
echo.
pause
