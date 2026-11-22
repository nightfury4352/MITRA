"""Candidate email: SMTP, Copilot / Power Automate flow, or log-only."""
import base64
import os
import smtplib
from email.message import EmailMessage

from . import db, flows


def safe_mode():
    """Tests set MITRA_SAFE_MODE=1: nothing ever leaves the laptop (emails are only logged, flows are not called)."""
    return os.environ.get("MITRA_SAFE_MODE") == "1"


def smtp_configured():
    return bool(db.get_setting("smtp_host") and db.get_setting("smtp_from"))


def send(application_id, to_email, subject, body, channel, attachments=None):
    """attachments: list of (filename, bytes, mime) e.g. an .ics calendar invite."""
    error, status = None, "sent"
    attachments = [a for a in (attachments or []) if a and a[1]]
    if safe_mode():
        channel = "manual"  # safe mode: log only
    try:
        if channel == "smtp":
            if not smtp_configured():
                raise RuntimeError("SMTP is not configured (Settings → Email).")
            msg = EmailMessage()
            msg["From"] = db.get_setting("smtp_from")
            msg["To"] = to_email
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


def default_channel():
    if smtp_configured():
        return "smtp"
    if flows.url_for("candidate.outreach"):
        return "flow"
    return "manual"
