@echo off
title CodevSave Local Server
cd /d "%~dp0backend"
if not exist ".venv\Scripts\python.exe" (
  echo [CodevSave] Setting up Python environment for the first run...
  python -m venv .venv
  ".venv\Scripts\pip.exe" install -r requirements.txt
)
echo [CodevSave] Starting server on http://localhost:8787 ...
start "" "http://localhost:8787/"
".venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8787
pause
