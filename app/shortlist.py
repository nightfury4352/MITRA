"""HR clicks Shortlist (owner, 28 Nov 2026) → MITRA asks the candidate at once for notice period, current / expected CTC
and location — on WhatsApp (whatsapp.ask_details: the details question, or the first message when they haven't said
YES yet) and by email through Power Automate (the mobilyinfotech.in "MITRA panel mail (2 min)" flow, reused: its
queue sends any email it is given).

Only HR's own click triggers it (job page, candidate page, tracker) — never the agent, never a bulk 'threshold' run of
more than 25 people. Switch: `shortlist_auto_contact` (Settings → Candidate messages).
"""
from . import db, engage, mailer

ACTOR = "MITRA (shortlist)"
MAX_BULK = 25

TEMPLATE = ("shortlist_details", "Shortlisted — please share your details",
            "Shortlisted: {job_title} at {company} — a few quick details",
            "Hi {first_name},\n\nGood news — you have been shortlisted for the {job_title} role at {company}.\n\n"
            "To move your application forward, please reply to this email with:\n"
            "1. Your notice period\n2. Current CTC\n3. Expected CTC\n4. Current / preferred location\n\n"
            "If you allowed WhatsApp, you can also answer there.\n\n"
            "Best regards,\n{recruiter}\n{company} Talent Acquisition")


def init():
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO email_templates(kind, name, subject, body) VALUES (?,?,?,?)", TEMPLATE)


def enabled():
    return db.get_setting("shortlist_auto_contact", "1") == "1"


def mail_channel():
    if db.get_setting("shortlist_mail_route", "infotech") == "infotech" and mailer.pa_ok():
        return "pa_panel"   # Power Automate queue 'panel_mail' → Infotech flow (Outlook)
    return mailer.default_channel()


def contact(aid, actor, recruiter=None):
    """Returns a short result line for HR. Moves the candidate to 'contacted' when something went out."""
    from . import whatsapp, workflow as wf
    a = db.one("""SELECT a.*, c.name, c.email, c.phone FROM applications a JOIN candidates c ON c.id=a.candidate_id
                  WHERE a.id=?""", (aid,))
    if not a:
        return ""
    parts, sent = [], False
    from . import portal
    has_portal = False
    if portal.enabled():   # owner (29 Nov 2026): the candidate portal sign-in goes out at shortlist
        try:
            has_portal, _m = portal.issue(aid, actor, send=False)
        except Exception as e:
            db.log("application", aid, "candidate_portal_error", str(e)[:300], actor)
    try:
        ok, msg = whatsapp.ask_details(aid, actor)
        sent = sent or ok
        parts.append(f"WhatsApp: {msg}")
        if has_portal:
            pok, pmsg = portal.send_whatsapp(aid, actor)
            parts.append(f"portal sign-in {pmsg}")
    except Exception as e:
        parts.append(f"WhatsApp: error ({e})")
        db.log("application", aid, "shortlist_whatsapp_error", str(e)[:300], actor)
    if a["email"]:
        try:
            subject, body = engage.render_template("shortlist_details", aid, recruiter or
                                                   db.get_setting("recruiter_name") or "Talent Acquisition")
            if has_portal:
                extra = portal.email_lines(aid)
                marker = chr(10) + chr(10) + "Best regards,"
                body = body.replace(marker, extra + marker, 1) if marker in body else body + extra
            status, error = engage.send_email(aid, a["email"], subject, body, mail_channel(), "shortlist_details", actor)
            sent = sent or status in ("sent", "queued")
            parts.append("Email: " + {"queued": "queued for Power Automate (Outlook)", "sent": "sent",
                                      "logged": "logged only (no mail route set up)"}.get(status, f"failed — {error}"))
        except Exception as e:
            parts.append(f"Email: error ({e})")
            db.log("application", aid, "shortlist_email_error", str(e)[:300], actor)
    else:
        parts.append("Email: no address")
    if has_portal:
        row = portal.for_app(aid)
        if row and not row["sent_at"] and a["email"]:
            db.update("candidate_portal", row["id"], {"sent_at": db.now()})
    db.log("application", aid, "shortlist_contacted", " · ".join(parts), actor)
    cur = db.one("SELECT stage FROM applications WHERE id=?", (aid,))
    if sent and cur and cur["stage"] == "shortlisted":
        wf.move_stage(aid, "contacted", actor)
    return " · ".join(parts)


def after_shortlist(ids, actor, recruiter=None):
    """Call after HR moved `ids` to shortlisted. Returns a message for the page (or '')."""
    if not enabled() or not ids:
        return ""
    if len(ids) > MAX_BULK:
        return f" Not contacted automatically ({len(ids)} at once — more than {MAX_BULK}); contact them from each page."
    lines = [contact(i, actor, recruiter) for i in ids]
    if len(ids) == 1:
        return " " + lines[0]
    return f" Asked {len(ids)} candidates for their details (WhatsApp + email)."
