@echo off
setlocal
cd /d "%~dp0"
title Kentik API Helper

rem Find Python (the "py" launcher is preferred on Windows)
set "PYCMD="
where py >nul 2>nul && set "PYCMD=py"
if not defined PYCMD (
  where python >nul 2>nul && set "PYCMD=python"
)
if not defined PYCMD (
  echo Python was not found.
  echo Install it with:  winget install Python.Python.3.12
  echo or from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  pause
  exit /b 1
)

rem First run: make a private environment inside this folder, so nothing is installed system-wide
if not exist ".venv\Scripts\python.exe" (
  echo First run: creating a private Python environment...
  %PYCMD% -m venv .venv
  if errorlevel 1 (
    echo Could not create the Python environment.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo Could not install the required packages. Check your internet connection and try again.
  pause
  exit /b 1
)

rem Starts the app on a free local port and opens your browser. Close this window to stop it.
".venv\Scripts\python.exe" kentik_api_helper.py
pause
