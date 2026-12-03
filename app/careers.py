"""Careers website ↔ MITRA (the website is a separate repo on Vercel: MobilyInfotechCarrerWebsite).

  Website (Vercel server functions) ──HTTPS──► ngrok ──► MITRA
     GET  /webhooks/careers/jobs?token=…            published, open jobs (JSON)
     POST /webhooks/careers/apply?token=…           multipart: job_id, name, email, phone, whatsapp_ok, resume (file)

A job appears on the website once HR approves its job post (`publish`), together with the LinkedIn post (queued for the
"MITRA LinkedIn" Power Automate flow when the outbox is on). An application creates candidate + application (source
"careers"), ranks it when auto-ranking is on, and — each behind its own switch, all OFF by default — sends a thank-you
email (Power Automate outbox / SMTP) and starts the WhatsApp opt-in so the bot can collect the candidate's details.

Settings: careers_on (0), careers_token (secret, the owner pastes the same value into Vercel), careers_site_url,
careers_ack_email (0), careers_whatsapp (0), careers_hr_review (0: after WhatsApp details → HR 'confirm to proceed').
"""
import hmac
import json
import os
import re

from . import db

ACTOR = "careers website"
SOURCE = "careers"
MAX_BYTES = 5 * 1024 * 1024
ALLOWED = {".pdf", ".doc", ".docx", ".txt", ".rtf"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

NEW_COLUMNS = {"jobs": [("careers_published", "INTEGER DEFAULT 0"), ("careers_published_at", "TEXT"),
                        ("vendor_published", "INTEGER DEFAULT 0"), ("vendor_published_at", "TEXT")],
               "candidates": [("vendor_name", "TEXT")]}
VENDOR_SOURCE = "vendor"
VENDOR_ACTOR = "vendor portal"

ACK_TEMPLATE = ("application_ack", "Application received (careers website)",
                "We received your application: {job_title} at {company}",
                "Hi {first_name},\n\nThank you for applying for the {job_title} role at {company}. We have received your "
                "resume and our team is reviewing it.\n\nIf you agreed to WhatsApp, you will get a short message from us "
                "there to collect a few details (notice period, current and expected CTC, location).\n\n"
                "Best regards,\n{recruiter}\n{company} Talent Acquisition")


def init():
    with db.tx() as c:
        for table, cols in NEW_COLUMNS.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, ddl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        c.execute("INSERT OR IGNORE INTO email_templates(kind, name, subject, body) VALUES (?,?,?,?)", ACK_TEMPLATE)
    db._cols_cache.clear()
    _default_sourcing()


def _default_sourcing():
    """Owner (29 Nov 2026): a JRF without a sourcing choice means the Mobily Infotech careers website — only 'Vendor'
    sends the job to the vendor portal. Fills empty values (old JRFs once, new ones by a trigger)."""
    from . import jrf_fields
    have = {r["name"] for r in db.query("PRAGMA table_info(requisitions)")}
    if "sourcing_details" not in have:
        return
    d = jrf_fields.DEFAULT_SOURCING.replace("'", "''")
    with db.tx() as c:
        c.execute("UPDATE requisitions SET sourcing_details=? WHERE COALESCE(TRIM(sourcing_details),'')=''", (jrf_fields.DEFAULT_SOURCING,))
        c.execute("DROP TRIGGER IF EXISTS trg_req_default_sourcing")
        c.execute(f"""CREATE TRIGGER trg_req_default_sourcing AFTER INSERT ON requisitions
                      WHEN COALESCE(TRIM(NEW.sourcing_details),'')=''
                      BEGIN UPDATE requisitions SET sourcing_details='{d}' WHERE id=NEW.id; END""")


def enabled():
    return db.get_setting("careers_on", "0") == "1" and bool(db.get_setting("careers_token"))


def token_ok(token):
    expected = db.get_setting("careers_token") or ""
    return enabled() and bool(token) and hmac.compare_digest(str(token).encode("utf8"), expected.encode("utf8"))


def vendor_token_ok(token):
    """Vendor portal secret (`vendor_token`; blank = the careers secret, so one Vercel value can serve both sites)."""
    expected = db.get_setting("vendor_token") or db.get_setting("careers_token") or ""
    return enabled() and bool(token) and bool(expected) and hmac.compare_digest(str(token).encode("utf8"), expected.encode("utf8"))


def is_vendor_job(job):
    """Owner (28 Nov 2026): the JRF's 'Sourcing Details' says Vendor → the job goes ONLY to the vendor portal;
    anything else → ONLY the Mobily Infotech careers website."""
    rid = job.get("requisition_id") if job else None
    r = db.one("SELECT sourcing_details FROM requisitions WHERE id=?", (rid,)) if rid else None
    return bool(r and "vendor" in (r.get("sourcing_details") or "").lower())


def _on(key):
    return db.get_setting(key, "0") == "1"


def site_url():
    return (db.get_setting("careers_site_url") or "").rstrip("/")


# ------------------------------------------------------------------ jobs on the website
def jobs(column="careers_published"):
    out = []
    order = "vendor_published_at" if column == "vendor_published" else "careers_published_at"
    for j in db.query(f"SELECT * FROM jobs WHERE status='open' AND {column}=1 AND COALESCE(is_demo,0)=0 "
                      f"ORDER BY {order} DESC, id DESC"):   # demo jobs never reach the public sites / vendors
        out.append({"id": j["id"], "title": j["title"], "department": j["department"] or "",
                    "location": j["location"] or "", "role_type": j["role_type"] or "",
                    "experience": db.exp_range(j["min_exp"], j["max_exp"]) or "",
                    "must_have_skills": j["must_have_skills"] or "", "nice_to_have_skills": j["nice_to_have_skills"] or "",
                    "description": j["jd_text"] or "",
                    "posted_at": (j["vendor_published_at"] if column == "vendor_published" else j["careers_published_at"]) or ""})
    return out


def vendor_jobs():
    return jobs("vendor_published")


def publish(job_id, actor):
    """HR approved the job post → it goes live on the careers website, and the LinkedIn post is queued for Power
    Automate (outbox on) — the old Copilot/flow webhook still fires as before."""
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j:
        return
    try:   # owner (30 Nov 2026): every published MITRA job also exists in Zoho
        from . import zoho
        if zoho.configured() and db.get_setting("zoho_push_jobs", "1") == "1" and not j.get("zoho_job_id"):
            zoho.push_job(job_id, actor)
    except Exception as e:
        db.log("job", job_id, "zoho_job_error", str(e)[:300], actor)
    if is_vendor_job(j):   # sourcing = vendor → vendor portal only (no careers website, no LinkedIn)
        db.update("jobs", job_id, {"vendor_published": 1, "careers_published": 0,
                                   "vendor_published_at": j.get("vendor_published_at") or db.now()})
        db.log("job", job_id, "published_on_vendor_portal", db.get_setting("vendor_site_url") or "vendor portal", actor)
        return
    db.update("jobs", job_id, {"careers_published": 1, "vendor_published": 0,
                               "careers_published_at": j.get("careers_published_at") or db.now()})
    db.log("job", job_id, "published_on_careers_site", site_url() or "careers website", actor)
    from . import pa_outbox
    if pa_outbox.enabled():
        text = (j["linkedin_post_text"] or "").strip() or f"We're hiring: {j['title']} ({j['location'] or ''})"
        link = f"{site_url()}/?job={job_id}" if site_url() else ""
        if link and link not in text:
            text += f"\n\nApply here: {link}"
        oid = pa_outbox.queue_linkedin(job_id, j["title"], text, link)
        db.log("job", job_id, "linkedin_post_queued", f"outbox #{oid}", actor)
    try:   # silver medalists: matching near-miss candidates join the new job (silver_auto_add, default OFF; sends nothing)
        from . import insights
        added = insights.on_job_live(job_id, actor)
        if added:
            db.log("job", job_id, "silver_medalists_added", f"{len(added)} earlier candidate(s) added", actor)
    except Exception as e:
        db.log("job", job_id, "silver_medalists_error", str(e)[:300], actor)


def unpublish(job_id, actor):
    db.update("jobs", job_id, {"careers_published": 0})
    db.log("job", job_id, "removed_from_careers_site", "", actor)


def vendor_unpublish(job_id, actor):
    db.update("jobs", job_id, {"vendor_published": 0})
    db.log("job", job_id, "removed_from_vendor_portal", "", actor)


def vendor_show(job_id, actor):
    j = db.one("SELECT vendor_published_at FROM jobs WHERE id=?", (job_id,))
    db.update("jobs", job_id, {"vendor_published": 1, "vendor_published_at": (j or {}).get("vendor_published_at") or db.now()})
    db.log("job", job_id, "published_on_vendor_portal", "shown again by HR", actor)


# ------------------------------------------------------------------ applications from the website
class ApplyError(ValueError):
    pass


def apply(job_id, name, email, phone, filename, data, whatsapp_ok=False, vendor_name=None):
    """Returns (application_id, created). Raises ApplyError with a message the website can show.
    vendor_name set = the application came through the vendor portal (job must be on the vendor portal)."""
    from . import resume_parser, zoho
    via_vendor = vendor_name is not None
    column = "vendor_published" if via_vendor else "careers_published"
    actor_ = VENDOR_ACTOR if via_vendor else ACTOR
    job = db.one(f"SELECT * FROM jobs WHERE id=? AND status='open' AND {column}=1", (job_id,))
    if not job:
        raise ApplyError("This job is no longer open.")
    name, email, phone = (name or "").strip()[:120], (email or "").strip()[:200], (phone or "").strip()[:40]
    if not name or not EMAIL_RE.match(email):
        raise ApplyError("Please give your name and a valid email address.")
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED:
        raise ApplyError("Please upload your resume as PDF, Word (.doc/.docx), RTF or text.")
    if not data or len(data) > MAX_BYTES:
        raise ApplyError("The resume must be smaller than 5 MB.")
    dup = db.one("""SELECT a.id FROM applications a JOIN candidates c ON c.id=a.candidate_id
                    WHERE a.job_id=? AND lower(c.email)=lower(?)""", (job_id, email))
    if dup:
        return dup["id"], False
    text = resume_parser.extract_text(filename, data) or ""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(filename))[-80:]
    dest = os.path.join(db.UPLOAD_DIR, f"job{job_id}_{'vendor' if via_vendor else 'careers'}_"
                                       f"{db.now().replace(':', '').replace(' ', '_')}_{safe}")
    os.makedirs(db.UPLOAD_DIR, exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)
    row = {"name": name, "email": email, "phone": phone or None, "resume_file": dest, "resume_text": text,
           "source": VENDOR_SOURCE if via_vendor else SOURCE}
    if via_vendor:
        row["vendor_name"] = (vendor_name or "").strip()[:120] or "Vendor"
    cid = db.insert("candidates", row)
    db.log("candidate", cid, "applied_on_vendor_portal" if via_vendor else "applied_on_careers_site",
           f"job #{job_id} · {safe}" + (f" · vendor {row['vendor_name']}" if via_vendor else ""), actor_)
    aid, _ = zoho.ensure_application(cid, job_id, actor_)  # queues ranking when auto-ranking is ON
    after_apply(aid, whatsapp_ok)
    return aid, True


def after_apply(aid, whatsapp_ok):
    """Thank-you email and WhatsApp opt-in — each only when its switch is ON (default OFF)."""
    from . import engage, mailer
    a = db.one("""SELECT a.*, c.email, c.phone, c.name FROM applications a JOIN candidates c ON c.id=a.candidate_id
                  WHERE a.id=?""", (aid,))
    if _on("careers_ack_email") and a["email"]:
        try:
            subject, body = engage.render_template("application_ack", aid, db.get_setting("recruiter_name") or "Talent Acquisition")
            engage.send_email(aid, a["email"], subject, body, mailer.default_channel(), "application_ack", ACTOR)
        except Exception as e:
            db.log("application", aid, "careers_ack_email_error", str(e), ACTOR)
    if _on("careers_whatsapp") and whatsapp_ok and a["phone"]:
        try:
            from . import whatsapp
            ok, msg = whatsapp.set_consent(aid, a["phone"], True, f"{ACTOR} (candidate ticked 'WhatsApp me')")
            if ok:
                ok, msg = whatsapp.send_template(aid, "optin", ACTOR)
            db.log("application", aid, "careers_whatsapp_" + ("started" if ok else "not_started"), msg or "", ACTOR)
            if ok:  # contacted → after YES the bot collects notice period / CTC / location (its 'details' step)
                from . import workflow as wf
                if db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] in ("new", "ranked"):
                    wf.move_stage(aid, "contacted", ACTOR)
        except Exception as e:
            db.log("application", aid, "careers_whatsapp_error", str(e), ACTOR)


def details_done(aid, actor):
    """WhatsApp collected everything (whatsapp._after_details) → with careers_hr_review ON, HR gets the
    'confirm to proceed' approval (candidate_hr) at once."""
    from . import workflow as wf
    if not _on("careers_hr_review") or not wf.chain_enabled("candidate_hr"):
        return False
    a = db.one("SELECT stage FROM applications WHERE id=?", (aid,))
    if not a or a["stage"] != "responded":
        return False
    if db.one("SELECT 1 FROM approvals WHERE entity_type='candidate_hr' AND entity_id=? AND status IN ('pending','waiting')", (aid,)):
        return False
    wf.move_stage(aid, "hr_approval", actor)
    wf.start_chain("candidate_hr", aid, actor)
    return True


def to_json(obj):
    return json.dumps(obj, ensure_ascii=False)
