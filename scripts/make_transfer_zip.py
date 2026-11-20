r"""Pack TalentFlow (code + database + resume files) into one zip to move to another laptop.

Run:  $env:LOCALAPPDATA\TalentFlow\venv\Scripts\python -m scripts.make_transfer_zip [output.zip]
The database is copied with SQLite's online backup, so it is consistent even while the app is running.
The zip contains secrets (Zoho token, API keys in Settings) and candidates' personal data — keep it private.
"""
import os
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".venv", "__pycache__", ".claude", ".git"}
SKIP_FILES = {"talentflow.db", "talentflow.db-wal", "talentflow.db-shm", "talentflow.db-journal"}


def main(out):
    tmp = os.path.join(tempfile.mkdtemp(), "talentflow.db")
    src = sqlite3.connect(os.path.join(ROOT, "talentflow.db"))
    dst = sqlite3.connect(tmp)
    src.backup(dst)
    dst.execute("PRAGMA journal_mode = DELETE")
    counts = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("jobs", "candidates", "applications")}
    dst.close(); src.close()
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                if f in SKIP_FILES and base == ROOT:
                    continue
                full = os.path.join(base, f)
                z.write(full, os.path.join("TalentFlow", os.path.relpath(full, ROOT)))
                n += 1
        z.write(tmp, os.path.join("TalentFlow", "talentflow.db"))
    print(f"Wrote {out}  ({os.path.getsize(out) / 1e6:.1f} MB, {n + 1} files)  data: {counts}")


if __name__ == "__main__":
    default = os.path.join(os.path.dirname(ROOT), f"TalentFlow-transfer-{datetime.now():%Y-%m-%d}.zip")
    main(sys.argv[1] if len(sys.argv) > 1 else default)
