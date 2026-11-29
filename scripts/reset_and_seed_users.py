r"""Owner (29 Nov 2026): clear MITRA completely (every job, candidate, JRF, approval, message, log and user) and add the
owner's users. Settings (keys, flows, WhatsApp, approver choices), email templates and the AI usage logs stay.
The Desktop demo folder is not touched — load it again any time from Settings.

A full copy of the database (and the uploads folder) is saved first in %LOCALAPPDATA%\MITRA\backups.

    %LOCALAPPDATA%\MITRA\venv\Scripts\python scripts\reset_and_seed_users.py --yes
"""
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import (access, auth, careers, claude_usage, db, demo, documents, engage, insights, offers,  # noqa: E402
                 pa_outbox, panel_review, portal, rfa_fields, shortlist, vendor_portal, whatsapp)

KEEP = {"settings", "email_templates", "api_calls", "local_llm_calls", "sqlite_sequence"}

# The people to create: scripts/users.local.json (git-ignored — real names and emails never go into the public repo),
# else scripts/users.example.json. MITRA_USERS_FILE overrides. Each user: [name, role, extra roles, email, user name,
# password]; "heads": the approver for each level (HR / FINANCE / CEO) by email.
HERE = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.environ.get("MITRA_USERS_FILE") or next(
    (p for p in (os.path.join(HERE, "users.local.json"), os.path.join(HERE, "users.example.json")) if os.path.exists(p)))
with open(USERS_FILE, encoding="utf-8") as _f:
    _cfg = json.load(_f)
USERS = [tuple(u) for u in _cfg["users"]]
HEADS = _cfg.get("heads", {})


def backup():
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    folder = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "MITRA", "backups", f"{stamp}-before-full-reset")
    os.makedirs(folder, exist_ok=True)
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(os.path.join(folder, "mitra.db"))
    src.backup(dst)
    dst.close(); src.close()
    if os.path.isdir(db.UPLOAD_DIR):
        shutil.copytree(db.UPLOAD_DIR, os.path.join(folder, "uploads"), dirs_exist_ok=True)
    return folder


def main():
    if "--yes" not in sys.argv:
        print("This clears every job, candidate, JRF, approval, message, log and user. Run again with --yes.")
        return
    folder = backup()
    print("Backup:", folder)
    db.init_db()
    for m in (access, auth, engage, shortlist, portal, vendor_portal, demo, claude_usage, documents, pa_outbox, careers,
              offers, whatsapp, insights, panel_review, rfa_fields):
        m.init()
    with db.tx() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        c.execute("PRAGMA foreign_keys=OFF")
        cleared = [t for t in tables if t not in KEEP]
        for t in cleared:
            c.execute(f"DELETE FROM {t}")
        c.execute(f"DELETE FROM sqlite_sequence WHERE name IN ({','.join('?' * len(cleared))})", cleared)
    for sub in ("", "documents", "offers", "whatsapp", "demo"):   # uploaded files (all kept in the backup)
        d = os.path.join(db.UPLOAD_DIR, sub)
        if os.path.isdir(d):
            for f in os.listdir(d):
                p = os.path.join(d, f)
                if os.path.isfile(p):
                    os.remove(p)
    for name, role, extra, email, username, password in USERS:
        db.insert("users", {"name": name, "role": role, "extra_roles": extra or None, "email": email, "active": 1,
                            "username": username, "password_hash": auth.hash_password(password), "updated_at": db.now()})
    for role, email in HEADS.items():
        db.set_setting(f"approver_head_{role}", email)
    db.set_setting("login_seed_v1", "1")   # no demo sign-ins on the next start
    import secrets
    db.set_setting("session_secret", secrets.token_hex(32))   # user numbers restart: every old sign-in must end
    db.insert("vendor_accounts", {"username": "vendor", "password_hash": auth.hash_password("vendor"), "agency": "Demo Vendor",
                                  "contact_name": "Vendor"})
    db.set_setting("vendor_seed_v1", "1")
    db.log("system", 0, "full_reset", f"cleared {len(cleared)} tables; {len(USERS)} users added; backup {folder}", "reset script")
    print(f"Cleared {len(cleared)} tables. Users:")
    for name, role, extra, email, username, password in USERS:
        print(f"  {name:<12} {role:<9} {('+' + extra) if extra else '':<8} {email or '-':<30} sign-in {username} / {password}")


if __name__ == "__main__":
    main()
