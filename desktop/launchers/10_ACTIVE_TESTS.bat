@echo off
title Toyota Active Actuator Tests
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
echo Toyota Techstream Active Actuator Tests...
echo.
"%PY%" "%~dp0..\src\toyota_active_tests.py" %*
echo.
pause
