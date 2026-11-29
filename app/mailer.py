"""Candidate email: SMTP, Copilot / Power Automate flow, or log-only."""
import base64
import json
import os
import smtplib
from email.message import EmailMessage

from . import db, flows


def safe_mode():
    """Tests set MITRA_SAFE_MODE=1: nothing ever leaves the laptop (emails are only logged, flows are not called)."""
    return os.environ.get("MITRA_SAFE_MODE") == "1"


def smtp_configured():
    return bool(db.get_setting("smtp_host") and db.get_setting("smtp_from"))


def send(application_id, to_email, subject, body, channel, attachments=None, cc=""):
    """attachments: list of (filename, bytes, mime) e.g. an .ics calendar invite."""
    error, status = None, "sent"
    attachments = [a for a in (attachments or []) if a and a[1]]
    from . import demo
    if demo.app(application_id):   # demo candidate: stored, never sent (app/demo.py)
        db.insert("emails", {"application_id": application_id, "to_email": to_email, "subject": subject,
                             "body": body, "channel": "manual", "status": "logged", "error": demo.NOTE})
        return "logged", None
    if _to_candidate(application_id, to_email) and channel in ("pa", "copilot", "flow") and candidate_smtp():
        channel = "smtp"   # owner (27 Nov 2026): mails to the candidate go by normal mail (SMTP), not Power Automate
    elif copilot_ok() and channel in ("pa", "smtp", "flow"):
        channel = "copilot"   # owner (27 Nov 2026): every email goes out of the Outlook account via Copilot Studio
    if channel == "pa_panel":   # panel emails: own Power Automate queue (mobilyinfotech.in flow)
        channel, queue = "pa", "panel_mail"
    else:
        queue = "mail"
    if safe_mode() and channel not in ("pa", "copilot"):
        channel = "manual"  # safe mode: log only (the Power Automate outbox only stores a row; nothing leaves MITRA)
    if channel == "pa":
        from . import pa_outbox
        if not pa_outbox.enabled():
            channel = "manual"
        else:
            eid = db.insert("emails", {"application_id": application_id, "to_email": to_email, "subject": subject,
                                       "body": body, "channel": "pa", "status": "queued", "error": None})
            pa_outbox.queue_mail(application_id, to_email, subject, body, email_id=eid, cc=cc, kind=queue)
            return "queued", None
    if channel == "copilot":
        return _send_copilot(application_id, to_email, subject, body, attachments)
    try:
        if channel == "smtp":
            if not smtp_configured():
                raise RuntimeError("SMTP is not configured (Settings → Email).")
            msg = EmailMessage()
            msg["From"] = db.get_setting("smtp_from")
            msg["To"] = to_email
            if cc:
                msg["Cc"] = ", ".join(e.strip() for e in str(cc).replace(";", ",").split(",") if "@" in e)
            msg["Subject"] = subject
            msg.set_content(body)
            for fname, data, mime in attachments:
                maintype, _, subtype = mime.partition("/")
                params = {"method": "REQUEST"} if mime == "text/calendar" else {}
                msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=fname, params=params)
            port = int(db.get_setting("smtp_port", "587") or 587)
            with smtplib.SMTP(db.get_setting("smtp_host"), port, timeout=30) as s:
                s.starttls()
                if db.get_setting("smtp_user"):
                    s.login(db.get_setting("smtp_user"), db.get_setting("smtp_password"))
                s.send_message(msg)
        elif channel == "flow":
            a = db.one("SELECT job_id FROM applications WHERE id=?", (application_id,))
            ok = flows.emit("candidate.outreach", {
                "application_id": application_id, "job_id": a["job_id"] if a else None,
                "to": to_email, "subject": subject, "body": body,
                "attachments": [{"name": f, "content_base64": base64.b64encode(d).decode(), "type": m}
                                for f, d, m in attachments],
                "reply_callback_url": f"{db.get_setting('public_base_url')}/api/flows/candidate-reply",
            }, wait=True)
            if not ok:
                raise RuntimeError("Email flow URL not configured or the flow returned an error.")
        else:
            status = "logged"
    except Exception as e:
        status, error = "failed", str(e)
    db.insert("emails", {"application_id": application_id, "to_email": to_email, "subject": subject,
                         "body": body, "channel": channel, "status": status, "error": error})
    return status, error


def pa_ok():
    from . import pa_outbox
    return pa_outbox.enabled()


def copilot_ok():
    """Email via a Copilot Studio agent flow (HTTP trigger → Outlook 'Send an email (V2)'). Default OFF."""
    return db.get_setting("email_via_copilot", "0") == "1" and bool(db.get_setting("copilot_mail_flow_url"))


def _send_copilot(application_id, to_email, subject, body, attachments):
    """POST the email to the Copilot Studio agent flow and wait for its answer (the flow replies 200 once Outlook sent
    it). Safe mode (tests): nothing is posted, the email is stored as 'logged'."""
    from .pa_outbox import emails_in, to_html
    eid = db.insert("emails", {"application_id": application_id, "to_email": to_email, "subject": subject,
                               "body": body, "channel": "copilot", "status": "sending", "error": None})
    payload = {"email_id": eid, "to": ";".join(emails_in(to_email)), "subject": subject, "body_html": to_html(body),
               "body_text": body, "attachments": [{"name": f, "content_base64": base64.b64encode(d).decode(), "type": m}
                                                  for f, d, m in attachments]}
    if safe_mode():
        db.update("emails", eid, {"status": "logged", "error": "safe mode — not sent"})
        db.insert("flow_events", {"direction": "out", "event": "mail.send", "payload": json.dumps({"email_id": eid}),
                                  "status": "safe_mode", "response": "not sent (MITRA_SAFE_MODE)"})
        return "logged", None
    status, error = "sent", None
    try:
        import httpx
        r = httpx.post(db.get_setting("copilot_mail_flow_url"), json=payload,
                       headers={"Content-Type": "application/json", "X-MITRA-Event": "mail.send"}, timeout=90)
        if r.status_code >= 300:
            status, error = "failed", f"Copilot Studio flow answered HTTP {r.status_code}: {r.text[:300]}"
        resp = r.text[:2000]
    except Exception as e:
        status, error, resp = "failed", f"Copilot Studio flow not reachable: {e}", str(e)
    db.update("emails", eid, {"status": status, "error": error})
    db.insert("flow_events", {"direction": "out", "event": "mail.send",
                              "payload": json.dumps({"email_id": eid, "to": payload["to"], "subject": subject}),
                              "status": "ok" if status == "sent" else "error", "response": resp})
    return status, error


def candidate_smtp():
    """Candidate mails by normal mail: setting `candidate_mail_channel` = smtp (default) and SMTP filled in under
    Settings → Email. Until SMTP is filled in, candidate mails keep the old route so nothing is lost."""
    return db.get_setting("candidate_mail_channel", "smtp") == "smtp" and smtp_configured()


def _to_candidate(application_id, to_email):
    if not application_id or not to_email:
        return False
    a = db.one("SELECT c.email FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE a.id=?", (application_id,))
    return bool(a and a["email"] and a["email"].strip().lower() in [e.strip().lower() for e in str(to_email).replace(";", ",").split(",")])


def panel_channel():
    """Channel for emails to interview panelists (profile review, interview brief): the separate 'panel_mail' Power
    Automate queue when the outbox is on and `panel_mail_queue` = panel (default), else the normal channel."""
    if pa_ok() and db.get_setting("panel_mail_queue", "panel") == "panel":
        return "pa_panel"
    return default_channel()


def default_channel():
    if copilot_ok():
        return "copilot"
    if pa_ok():
        return "pa"   # owner: all communication via Power Automate when it's switched on
    if smtp_configured():
        return "smtp"
    if flows.url_for("candidate.outreach"):
        return "flow"
    return "manual"
