r"""Load (or remove) the demo data from the command line — same as Settings → Job posts, JRFs & candidates → Demo data.

    %LOCALAPPDATA%\MITRA\venv\Scripts\python scripts\load_demo_cli.py load ["C:\...\MITRA Demo Data"]
    %LOCALAPPDATA%\MITRA\venv\Scripts\python scripts\load_demo_cli.py remove

Uses MITRA_DB when set (e.g. a demo copy), else mitra.db. Starts no background work and sends nothing.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import (access, auth, careers, claude_usage, demo, demo_load, db, documents, engage, insights,  # noqa: E402
                 offers, pa_outbox, panel_review, portal, rfa_fields, shortlist, vendor_portal, whatsapp)

db.init_db()
for m in (access, auth, engage, shortlist, portal, vendor_portal, demo, claude_usage, documents, pa_outbox, careers,
          offers, whatsapp, insights, panel_review, rfa_fields):
    m.init()
action = sys.argv[1] if len(sys.argv) > 1 else "load"
folder = sys.argv[2] if len(sys.argv) > 2 else demo_load.default_folder()
print(demo_load.load(folder, "command line") if action == "load" else demo_load.remove("command line"))
