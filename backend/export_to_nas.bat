@echo off
REM YaroTech AI Cowork - Copy exports and logs to NAS (manual run)
REM Rules: ASCII only, relative paths via %~dp0, python via PATH with venv fallback.
cd /d "%~dp0"

set PYTHON_EXE=python
if exist "venv\Scripts\python.exe" set PYTHON_EXE="venv\Scripts\python.exe"

%PYTHON_EXE% export_to_nas.py %*

if %ERRORLEVEL% NEQ 0 pause
pause
