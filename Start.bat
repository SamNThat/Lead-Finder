@echo off
title Lead finder
cd /d "%~dp0"
set PY=py
where py >nul 2>nul || set PY=python
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Get it from python.org/downloads, tick "Add to PATH", then try again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo First start: setting up. This takes a minute or two.
  %PY% -m venv .venv
)
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo Could not install. Check your internet connection and try again.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" app.py
pause
