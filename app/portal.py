"""Candidate portal (owner, 28 Nov 2026): every selected candidate gets their own sign-in to a small web page where
they see their application status and upload the documents HR asked for. Uploads land straight in MITRA's
document checklist (status 'received'; HR still verifies). Access ends when the candidate is onboarded, rejected or
withdraws (workflow.move_stage → revoke).

* One row per application in `candidate_portal` (reusable for any number of candidates).
* User name = the candidate's name in lower case without spaces (a number is added when two people share a name);
  password = the same (owner's choice for now). Stored as a salted PBKDF2 hash (auth.hash_password).
* Pages under /portal (the tunnel guard lets /portal through; each page checks the signed candidate cookie).
* Access is sent on WhatsApp (when the candidate said YES) and by email.
"""
import hashlib
import hmac
import re
import time

from . import auth, db

COOKIE = "mitra_portal"
MAX_AGE = 60 * 60 * 8
CLOSED_STAGES = ("onboarded", "rejected", "withdrawn")
ACTOR = "MITRA (candidate portal)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidate_portal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL UNIQUE REFERENCES applications(id),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    sent_at TEXT,
    revoked_at TEXT,
    revoked_reason TEXT,
    last_login_at TEXT
);
"""

# what the candidate sees for each internal stage (never internal words like 'hr_approval')
CANDIDATE_STAGES = [
    ("received", "Application received", ("new", "ranked")),
    ("review", "Profile under review", ("shortlisted", "contacted", "responded", "hr_approval", "screening", "panel_review")),
    ("interviews", "Interviews", ("interview_1", "interview_2", "interview_3")),
    ("documents", "Documents & HR discussion", ("hr_discussion",)),
    ("approval", "Final approval", ("rfa",)),
    ("offer", "Offer", ("offer",)),
    ("joined", "Welcome aboard", ("onboarded",)),
]


def init():
    with db.tx() as c:
        c.executescript(SCHEMA)
        have = {r[1] for r in c.execute("PRAGMA table_info(candidate_portal)").fetchall()}
        if "wa_sent_at" not in have:   # WhatsApp copy of the sign-in (sent once the candidate has said YES)
            c.execute("ALTER TABLE candidate_portal ADD COLUMN wa_sent_at TEXT")


def enabled():
    return db.get_setting("candidate_portal_on", "1") == "1"


def base_url():
    return (db.get_setting("public_base_url") or "http://localhost:8001").rstrip("/")


def login_url():
    return base_url() + "/portal/login"


def for_app(aid):
    return db.one("SELECT * FROM candidate_portal WHERE application_id=?", (aid,))


def _username_for(name, aid):
    base = re.sub(r"[^a-z0-9]", "", (name or "").lower())[:30] or f"candidate{aid}"
    taken = db.one("SELECT application_id FROM candidate_portal WHERE username=?", (base,))
    return base if not taken or taken["application_id"] == aid else f"{base}{aid}"


def issue(aid, actor, send=True):
    """Create (or re-open) the candidate's access and send it. Returns (ok, message)."""
    a = db.one("""SELECT a.*, c.name, c.email, j.title job_title FROM applications a JOIN candidates c ON c.id=a.candidate_id
                  JOIN jobs j ON j.id=a.job_id WHERE a.id=?""", (aid,))
    if not a:
        return False, "Application not found"
    if a["stage"] in CLOSED_STAGES:
        return False, "The candidate is " + a["stage"] + " — no portal access"
    row = for_app(aid)
    username = row["username"] if row else _username_for(a["name"], aid)
    password = username          # owner (28 Nov 2026): password = user name for now
    if row:
        db.update("candidate_portal", row["id"], {"active": 1, "revoked_at": None, "revoked_reason": None,
                                                  "password_hash": auth.hash_password(password)})
    else:
        db.insert("candidate_portal", {"application_id": aid, "username": username,
                                       "password_hash": auth.hash_password(password), "active": 1})
    db.log("application", aid, "candidate_portal_access", f"user name {username}", actor)
    if not send:
        return True, f"Portal access ready (user name {username})"
    return send_access(aid, actor, username, password)


def message_text(first, job_title, username, password):
    return (f"Hi {first}, you can now follow your {job_title} application online and upload your documents here:\n"
            f"{login_url()}\nUser name: {username}\nPassword: {password}\n"
            "Please keep these details to yourself.")


def send_access(aid, actor, username, password):
    from . import engage, mailer, whatsapp, shortlist
    a = db.one("""SELECT c.name, c.email, j.title job_title FROM applications a JOIN candidates c ON c.id=a.candidate_id
                  JOIN jobs j ON j.id=a.job_id WHERE a.id=?""", (aid,))
    first = (a["name"] or "").split(" ")[0] or "there"
    text = message_text(first, a["job_title"], username, password)
    parts = []
    try:
        conv = whatsapp.conversation(aid)
        if whatsapp.configured() and conv and conv["opted_in"] and not conv["opted_out"]:
            ok, msg = whatsapp.send_text(aid, text, actor)
            parts.append("WhatsApp: " + ("sent" if ok else msg))
        else:
            parts.append("WhatsApp: candidate not opted in")
    except Exception as e:
        parts.append(f"WhatsApp: error ({e})")
    if a["email"]:
        company = db.get_setting("company_name", "Mobily Infotech")
        body = (f"Hi {first},\n\nYou can now follow your {a['job_title']} application at {company} online and upload the "
                f"documents we asked for:\n\n{login_url()}\n\nUser name: {username}\nPassword: {password}\n\n"
                "Please keep these details to yourself. Access closes automatically when your application is complete.\n\n"
                f"Best regards,\n{company} Talent Acquisition")
        status, error = engage.send_email(aid, a["email"], f"Your candidate portal: {a['job_title']} at {company}", body,
                                          shortlist.mail_channel(), "portal_access", actor)
        parts.append("Email: " + ("queued for Power Automate" if status == "queued" else status if status != "failed" else f"failed — {error}"))
    else:
        parts.append("Email: no address")
    cp = for_app(aid)
    db.update("candidate_portal", cp["id"], {"sent_at": db.now()})
    db.log("application", aid, "candidate_portal_sent", " · ".join(parts), actor)
    return True, f"Portal access (user name {username}) — " + " · ".join(parts)


def credentials(aid):
    """(username, password) of an active portal access, or None."""
    row = for_app(aid)
    return (row["username"], row["username"]) if row and row["active"] else None


def send_whatsapp(aid, actor):
    """The sign-in on WhatsApp — only once, and only after the candidate said YES (Meta rule). Returns (ok, message)."""
    from . import whatsapp
    row, creds = for_app(aid), credentials(aid)
    if not creds:
        return False, "no portal access"
    if row.get("wa_sent_at"):
        return False, "already sent on WhatsApp"
    conv = whatsapp.conversation(aid)
    if not (whatsapp.configured() and conv and conv["opted_in"] and not conv["opted_out"]):
        return False, "sent on WhatsApp after the candidate replies YES"
    a = db.one("SELECT c.name, j.title job_title FROM applications a JOIN candidates c ON c.id=a.candidate_id "
               "JOIN jobs j ON j.id=a.job_id WHERE a.id=?", (aid,))
    ok, msg = whatsapp.send_text(aid, message_text((a["name"] or "").split(" ")[0] or "there", a["job_title"], *creds), actor)
    if ok:
        db.update("candidate_portal", row["id"], {"wa_sent_at": db.now()})
        db.log("application", aid, "candidate_portal_whatsapp_sent", "", actor)
    return ok, ("sent on WhatsApp" if ok else msg)


def email_lines(aid):
    """Lines added to the shortlist email (owner, 29 Nov 2026: sign-in goes out when the candidate is shortlisted)."""
    creds = credentials(aid)
    if not creds:
        return ""
    nl = chr(10)
    return (nl + nl + "You can follow your application and upload your documents in our candidate portal:" + nl
            + login_url() + nl + f"User name: {creds[0]}" + nl + f"Password: {creds[1]}" + nl
            + "Please keep these details to yourself.")


def revoke(aid, reason, actor):
    row = for_app(aid)
    if row and row["active"]:
        db.update("candidate_portal", row["id"], {"active": 0, "revoked_at": db.now(), "revoked_reason": reason})
        db.log("application", aid, "candidate_portal_revoked", reason, actor)
        return True
    return False


def on_stage(aid, stage, actor):
    """workflow.move_stage hook: onboarded / rejected / withdrawn → access ends."""
    if stage in CLOSED_STAGES:
        revoke(aid, f"candidate {stage}", actor)


# ---------------------------------------------------------------- sign-in (candidate)
def authenticate(username, password):
    row = db.one("SELECT * FROM candidate_portal WHERE username=?", ((username or "").strip().lower(),))
    if not row or not row["active"] or not auth.check_password(password or "", row["password_hash"]):
        return None
    a = db.one("SELECT stage FROM applications WHERE id=?", (row["application_id"],))
    if not a or a["stage"] in CLOSED_STAGES:
        revoke(row["application_id"], "candidate " + (a["stage"] if a else "removed"), ACTOR)
        return None
    db.update("candidate_portal", row["id"], {"last_login_at": db.now()})
    return row


def _sign(text):
    key = ("portal:" + (db.get_setting("session_secret") or "")).encode()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:40]


def make_cookie(row_id):
    body = f"{row_id}.{int(time.time()) + MAX_AGE}"
    return f"{body}.{_sign(body)}"


def from_cookie(value):
    try:
        rid, exp, sig = (value or "").split(".")
        if int(exp) < time.time() or not hmac.compare_digest(sig, _sign(f"{rid}.{exp}")):
            return None
    except Exception:
        return None
    row = db.one("SELECT * FROM candidate_portal WHERE id=?", (int(rid),))
    if not row or not row["active"]:
        return None
    a = db.one("SELECT stage FROM applications WHERE id=?", (row["application_id"],))
    if not a or a["stage"] in CLOSED_STAGES:
        return None
    return row


def view(row):
    """Everything the candidate page shows — no scores, notes, salaries or internal names."""
    from . import documents
    a = db.one("""SELECT a.*, c.name, j.title job_title, j.location job_location FROM applications a
                  JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE a.id=?""",
               (row["application_id"],))
    idx = next((i for i, (_, _, st) in enumerate(CANDIDATE_STAGES) if a["stage"] in st), 0)
    steps = [{"label": label, "state": "done" if i < idx else ("now" if i == idx else "next")}
             for i, (_, label, _) in enumerate(CANDIDATE_STAGES)]
    interviews = db.query("""SELECT round, scheduled_at, duration_min, mode, meeting_link, result FROM interviews
                             WHERE application_id=? AND result='scheduled' ORDER BY scheduled_at""", (a["id"],))
    docs = [{"id": d["id"], "name": d["name"], "status": d["status"], "file": d["original_name"],
             "uploaded_at": d["uploaded_at"], "can_upload": d["status"] in ("requested", "rejected", "received"),
             "note": d["notes"] if d["status"] == "rejected" else ""} for d in documents.for_app(a["id"])]
    return {"name": a["name"], "first": (a["name"] or "").split(" ")[0], "job_title": a["job_title"],
            "location": a["job_location"] or "", "applied_at": (a["created_at"] or "")[:10], "steps": steps,
            "stage_label": CANDIDATE_STAGES[idx][1], "interviews": interviews, "docs": docs,
            "company": db.get_setting("company_name", "Mobily Infotech")}


def upload(row, doc_id, filename, data):
    from . import documents
    d = db.one("SELECT * FROM candidate_documents WHERE id=? AND application_id=?", (doc_id, row["application_id"]))
    if not d:
        raise ValueError("That document isn't on your list.")
    if d["status"] in ("verified", "waived"):
        raise ValueError("This document is already verified — no need to upload it again.")
    if len(data or b"") > 8 * 1024 * 1024:
        raise ValueError("The file must be smaller than 8 MB.")
    documents.save_upload(doc_id, filename, data, "candidate (portal)")
    return d["name"]
