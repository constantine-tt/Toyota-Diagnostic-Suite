@echo off
title Toyota Diagnostic Studio
cd /d "%~dp0..\src"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312-32\python.exe"
if not exist "%PY%" set "PY=C:\Python312-32\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0..\src\toyota_studio.py" %*
if %errorlevel% neq 0 (
    echo.
    echo [ERROR] Failed to launch Toyota Diagnostic Studio.
    pause
)
