"""Vendor portal inside MITRA (owner, 29 Nov 2026): recruitment agencies sign in on their own page (/vendor/login),
see the job posts opened for vendors (JRF sourcing = Vendor), submit candidates with a resume, and follow every
profile they submitted: under review, shortlisted, interview scheduled, selected, offer released, joined.

* Vendor accounts in `vendor_accounts` (one per agency; Settings → Users & roles → Vendor accounts). A demo account
  vendor / vendor is created once (`vendor_seed_v1`).
* Submissions are ordinary applications (careers.apply with vendor_name) + `candidates.vendor_account_id`, so a
  vendor only ever sees the profiles their own agency submitted — never other candidates, scores, notes or salaries.
* Pages under /vendor (the tunnel guard lets them through; each page checks the signed vendor cookie).
"""
import hashlib
import hmac
import time

from . import auth, careers, db

COOKIE = "mitra_vendor"
MAX_AGE = 60 * 60 * 10
ACTOR = "vendor portal"
NL = chr(10)

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendor_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    agency TEXT NOT NULL,
    contact_name TEXT,
    email TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    last_login_at TEXT
);
"""


def init():
    with db.tx() as c:
        c.executescript(SCHEMA)
        have = {r[1] for r in c.execute("PRAGMA table_info(candidates)").fetchall()}
        if "vendor_account_id" not in have:
            c.execute("ALTER TABLE candidates ADD COLUMN vendor_account_id INTEGER")
    db._cols_cache.clear()
    if db.get_setting("vendor_seed_v1") != "1":
        if not db.one("SELECT 1 FROM vendor_accounts WHERE username='vendor'"):
            db.insert("vendor_accounts", {"username": "vendor", "password_hash": auth.hash_password("vendor"),
                                          "agency": "Demo Vendor", "contact_name": "Vendor"})
        db.set_setting("vendor_seed_v1", "1")


# ---------------------------------------------------------------- accounts (Admin)
def accounts():
    return db.query("""SELECT v.*, (SELECT COUNT(*) FROM candidates c WHERE c.vendor_account_id=v.id) submitted
                       FROM vendor_accounts v ORDER BY v.active DESC, v.agency""")


def save_account(username, password, agency, contact_name, email, actor, active=True):
    import re
    username = re.sub(r"[^a-z0-9._-]", "", (username or "").strip().lower())[:40]
    agency = (agency or "").strip()[:120]
    if not username or not agency:
        raise ValueError("User name and agency name are needed.")
    row = db.one("SELECT * FROM vendor_accounts WHERE username=?", (username,))
    data = {"agency": agency, "contact_name": (contact_name or "").strip()[:120] or None,
            "email": (email or "").strip()[:200] or None, "active": 1 if active else 0}
    if password:
        data["password_hash"] = auth.hash_password(password)
    if row:
        db.update("vendor_accounts", row["id"], data)
        db.log("vendor", row["id"], "vendor_account_updated", username, actor)
        return row["id"]
    if not password:
        raise ValueError("Give the new vendor a password.")
    vid = db.insert("vendor_accounts", dict(data, username=username))
    db.log("vendor", vid, "vendor_account_created", f"{username} · {agency}", actor)
    return vid


def access_mail(vid, password, actor):
    """Welcome / sign-in email to the vendor through Power Automate (owner, 29 Nov 2026). Returns (ok, message)."""
    from . import mailer
    v = db.one("SELECT * FROM vendor_accounts WHERE id=?", (vid,))
    if not v or not (v.get("email") or "").strip():
        return False, "no contact email for this vendor"
    company = db.get_setting("company_name", "Mobily Infotech")
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    url = f"{base}/vendor/login" if base else "/vendor/login"
    lines = [f"Hello {v.get('contact_name') or v['agency']},", "",
             f"Welcome to the {company} vendor partner portal. You can now see our open requirements for vendors, "
             "submit candidates with their resumes and follow each profile you send (shortlisted, interviews, offer).", "",
             f"Sign in here: {url}", f"User name: {v['username']}",
             f"Password: {password}" if password else "Password: the one shared with you by our HR team", "",
             "Please keep these details within your agency.", "", "Regards,", f"{company} Talent Acquisition"]
    channel = "pa_panel" if mailer.pa_ok() else mailer.default_channel()
    status, error = mailer.send(None, v["email"], f"Your {company} vendor portal access", NL.join(lines), channel)
    db.log("vendor", vid, "vendor_access_email_" + ("sent" if status in ("sent", "queued") else status), v["email"], actor)
    if status == "failed":
        return False, f"email failed — {error}"
    return True, {"queued": "welcome email queued for Power Automate (Outlook)", "sent": "welcome email sent"}.get(
        status, "welcome email logged only (no mail route set up)")


def set_active(vid, active, actor):
    db.update("vendor_accounts", vid, {"active": 1 if active else 0})
    db.log("vendor", vid, "vendor_account_" + ("enabled" if active else "disabled"), "", actor)


# ---------------------------------------------------------------- sign-in
def authenticate(username, password):
    v = db.one("SELECT * FROM vendor_accounts WHERE username=?", ((username or "").strip().lower(),))
    if not v or not v["active"] or not auth.check_password(password or "", v["password_hash"]):
        return None
    db.update("vendor_accounts", v["id"], {"last_login_at": db.now()})
    return v


def _sign(text):
    key = ("vendor:" + (db.get_setting("session_secret") or "")).encode()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:40]


def make_cookie(vid):
    body = f"{vid}.{int(time.time()) + MAX_AGE}"
    return f"{body}.{_sign(body)}"


def from_cookie(value):
    try:
        vid, exp, sig = (value or "").split(".")
        if int(exp) < time.time() or not hmac.compare_digest(sig, _sign(f"{vid}.{exp}")):
            return None
    except Exception:
        return None
    v = db.one("SELECT * FROM vendor_accounts WHERE id=?", (int(vid),))
    return v if v and v["active"] else None


# ---------------------------------------------------------------- what the vendor sees
def jobs(vendor):
    """Open jobs on the vendor portal, with how many profiles this agency already sent to each."""
    out = []
    for j in careers.vendor_jobs():
        j["mine"] = db.one("""SELECT COUNT(*) n FROM applications a JOIN candidates c ON c.id=a.candidate_id
                              WHERE a.job_id=? AND c.vendor_account_id=?""", (j["id"], vendor["id"]))["n"]
        out.append(j)
    return out


def job(vendor, job_id):
    return next((j for j in jobs(vendor) if j["id"] == job_id), None)


def status_of(a, iv, offer):
    """(label, colour) for a vendor — more detail than the candidate gets, still no internal words."""
    st = a["stage"]
    if st in ("rejected", "withdrawn"):
        return ("Not selected" if st == "rejected" else "Withdrawn"), "bad"
    if st == "onboarded":
        return "Joined 🎉", "good"
    if offer and offer.get("accepted_at"):
        return "Offer accepted", "good"
    if offer and offer.get("status") in ("released", "accepted"):
        return "Offer released", "good"
    if st in ("rfa", "offer"):
        return "Selected — offer in progress", "good"
    if st == "hr_discussion":
        return "Selected — documents", "good"
    if iv:
        return f"Interview round {iv['round']} on {(iv['scheduled_at'] or '')[:16]}", "brand"
    if st.startswith("interview_"):
        return f"Interviews (round {st[-1]})", "brand"
    if st in ("shortlisted", "contacted", "responded", "screening", "panel_review", "hr_approval"):
        return "Shortlisted", "brand"
    return "Received — under review", "muted"


def submissions(vendor, job_id=None):
    sql = """SELECT a.id, a.stage, a.created_at, a.job_id, c.name, c.email, j.title job_title
             FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
             WHERE c.vendor_account_id=?"""
    p = [vendor["id"]]
    if job_id:
        sql += " AND a.job_id=?"
        p.append(job_id)
    out = []
    for a in db.query(sql + " ORDER BY a.id DESC", p):
        iv = db.one("""SELECT round, scheduled_at FROM interviews WHERE application_id=? AND result='scheduled'
                       ORDER BY scheduled_at LIMIT 1""", (a["id"],))
        offer = db.one("SELECT * FROM offers WHERE application_id=? ORDER BY id DESC LIMIT 1", (a["id"],))
        label, tone = status_of(a, iv, offer)
        rounds = db.one("SELECT COUNT(*) n FROM interviews WHERE application_id=? AND result NOT IN ('scheduled','cancelled')",
                        (a["id"],))["n"]
        out.append(dict(a, status=label, tone=tone, interview=iv, rounds_done=rounds,
                        offer=bool(offer and offer.get("status") in ("released", "accepted", "joined"))))
    return out


def summary(vendor):
    subs = submissions(vendor)
    return {"submitted": len(subs),
            "review": sum(s["tone"] == "muted" for s in subs),
            "progress": sum(s["tone"] == "brand" for s in subs),
            "selected": sum(s["tone"] == "good" for s in subs),
            "offers": sum(1 for s in subs if s["offer"])}


def submit(vendor, job_id, name, email, phone, filename, data, whatsapp_ok=False):
    """Returns (application_id, created). Raises careers.ApplyError with a message for the vendor."""
    if not job(vendor, job_id):
        raise careers.ApplyError("This job is not open for vendors any more.")
    aid, created = careers.apply(job_id, name, email, phone, filename, data, whatsapp_ok, vendor_name=vendor["agency"])
    if created:
        cid = db.one("SELECT candidate_id FROM applications WHERE id=?", (aid,))["candidate_id"]
        db.update("candidates", cid, {"vendor_account_id": vendor["id"]})
        db.log("application", aid, "vendor_submitted", f"{vendor['agency']} ({vendor['username']})", ACTOR)
    return aid, created
