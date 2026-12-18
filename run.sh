#!/usr/bin/env bash
# Mac / Linux launcher: creates a private environment in this folder on first run, then starts the app.
set -e
cd "$(dirname "$0")"
PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python
if [ ! -x .venv/bin/python ]; then
  echo "First run: creating a private Python environment..."
  "$PY" -m venv .venv
fi
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
exec .venv/bin/python kentik_api_helper.py
