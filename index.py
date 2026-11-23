"""Entry point for hosting on Vercel (FastAPI). Locally, use run.ps1 (port 8001) instead.

On Vercel MITRA runs in demo mode: database in /tmp (resets), no background pollers, and every page needs the
MITRA_ACCESS_KEY password (set it in Vercel → Settings → Environment Variables). See README → Hosting on Vercel.
"""
from app.main import app  # noqa: F401
