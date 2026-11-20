#!/usr/bin/env bash
# Start TalentFlow on http://localhost:8001 (macOS / Linux). Port 8001 matches the Zoho redirect URI.
# Windows users: run.ps1 instead.
set -euo pipefail
cd "$(dirname "$0")"
VENV="${TALENTFLOW_VENV:-.venv}"
if [ ! -x "$VENV/bin/python" ]; then
  echo "First run: setting up Python packages (about 1 minute)..."
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install --upgrade pip -q
  "$VENV/bin/pip" install -r requirements.txt -q
fi
mkdir -p uploads
echo "TalentFlow is starting on http://localhost:8001  (Ctrl+C to stop)"
exec "$VENV/bin/python" -m uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8001}"
