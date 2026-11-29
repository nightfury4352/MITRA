"""All candidate / interviewer communication through Power Automate, using STANDARD connectors only.

MITRA never sends anything itself on this channel. It puts each message in the `pa_outbox` table and lists the waiting
ones as RSS feeds; Power Automate flows pick them up and report back:

  Flow "MITRA emails"   : RSS "When a feed item is published"  GET /webhooks/outbox/mail?token=…
                          → Office 365 Outlook "Send an email (V2)"   (To/Subject/Body from the item's JSON summary)
                          → RSS "List all RSS feed items"           GET /webhooks/outbox/{id}/done?token=…&ok=1
  Flow "MITRA interviews": RSS trigger on /webhooks/outbox/meetings?token=…
                          → Microsoft Teams "Create a Teams meeting" (subject, start, end, time zone, attendees, body)
                          → RSS "List all RSS feed items" on /webhooks/outbox/{id}/done?token=…&ok=1&link=<join url>

Each feed item: guid = outbox id, title = subject, description = JSON payload, categories = the recipients.
OFF unless `pa_outbox_on` = 1 (Settings → LinkedIn & Microsoft). Uses the same secret as the approvals feed
(`approval_feed_token`), so one secret covers every MITRA ↔ Power Automate feed.
"""
import html
import json
import re
from datetime import datetime, timedelta

from . import db

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pa_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,                 -- mail, meeting
    application_id INTEGER,
    interview_id INTEGER,
    email_ids TEXT,                     -- emails rows this item covers (comma separated)
    subject TEXT,
    payload TEXT,                       -- JSON handed to the flow
    status TEXT DEFAULT 'queued',       -- queued, done, failed
    error TEXT,
    ref TEXT,                           -- e.g. the Teams join link reported back
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    done_at TEXT
);
"""


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)
        have = {r[1] for r in c.execute("PRAGMA table_info(pa_outbox)").fetchall()}
        for col in ("feed_seen_at", "job_id", "claimed_at"):
            if col not in have:
                c.execute(f"ALTER TABLE pa_outbox ADD COLUMN {col} {'INTEGER' if col == 'job_id' else 'TEXT'}")
    db._cols_cache.clear()


def enabled():
    return db.get_setting("pa_outbox_on", "0") == "1" and bool(db.get_setting("approval_feed_token"))


def token_ok(token):
    import hmac
    expected = db.get_setting("approval_feed_token") or ""
    return enabled() and bool(token) and hmac.compare_digest(str(token).encode("utf8"), expected.encode("utf8"))


def timezone():
    """Windows time-zone name, as Outlook / Teams expect it."""
    return db.get_setting("pa_timezone", "India Standard Time") or "India Standard Time"


def emails_in(text):
    return list(dict.fromkeys(e.strip() for e in re.split(r"[,;\s]+", text or "") if "@" in e))


def to_html(text):
    return "<p>" + html.escape(text or "").replace("\n\n", "</p><p>").replace("\n", "<br>") + "</p>"


# ------------------------------------------------------------------ queue
def queue_mail(application_id, to, subject, body, email_id=None, cc="", kind="mail"):
    """kind 'mail' = feed /webhooks/outbox/mail (mobily.com.sa "MITRA emails" flow); 'panel_mail' = feed
    /webhooks/outbox/panel_mail (owner, 27 Nov 2026: panel emails go from the mobilyinfotech.in flow)."""
    from . import demo
    if demo.app(application_id):
        return None   # demo candidate: nothing goes to Power Automate
    payload = {"kind": kind, "to": ";".join(emails_in(to)), "cc": ";".join(emails_in(cc)), "subject": subject,
               "body_html": to_html(body), "body_text": body}
    return db.insert("pa_outbox", {"kind": kind, "application_id": application_id, "subject": subject,
                                   "email_ids": str(email_id or ""), "payload": json.dumps(payload)})


def queue_meeting(application_id, interview_id, subject, body, start, duration_min, attendees, optional=(),
                  location="", online=True, email_ids=()):
    from . import demo
    if demo.app(application_id):
        return None   # demo candidate: no Teams meeting
    end = start + timedelta(minutes=int(duration_min or 45))
    payload = {"kind": "meeting", "subject": subject, "start": start.strftime("%Y-%m-%dT%H:%M:%S"),
               "end": end.strftime("%Y-%m-%dT%H:%M:%S"), "time_zone": timezone(),
               "attendees": ";".join(dict.fromkeys(attendees)), "optional_attendees": ";".join(dict.fromkeys(optional)),
               "location": location or ("Microsoft Teams" if online else ""), "online": bool(online),
               "body_html": to_html(body), "body_text": body}
    return db.insert("pa_outbox", {"kind": "meeting", "application_id": application_id, "interview_id": interview_id,
                                   "subject": subject, "email_ids": ",".join(str(i) for i in email_ids if i),
                                   "payload": json.dumps(payload)})


def queue_linkedin(job_id, title, text, link=""):
    """Approved job post → flow "MITRA LinkedIn" (RSS /webhooks/outbox/linkedin → LinkedIn 'Share a post' → done with
    the post URL as link)."""
    from . import demo
    if demo.job(job_id):
        return None
    payload = {"kind": "linkedin", "job_id": job_id, "title": title, "text": text, "link": link}
    return db.insert("pa_outbox", {"kind": "linkedin", "job_id": job_id, "subject": f"LinkedIn: {title}",
                                   "payload": json.dumps(payload)})


# ------------------------------------------------------------------ feeds for Power Automate
def _rfc822(local_ts):
    from email.utils import format_datetime
    try:
        dt = datetime.strptime(local_ts or "", "%Y-%m-%d %H:%M:%S").astimezone()
    except ValueError:
        dt = datetime.now().astimezone()
    return format_datetime(dt)


CLAIM_RETRY_MIN = 120   # claimed but no done-callback after this → offered again (flow run failed / tunnel was down)


def feed_xml(kind, claim=False, limit=None):
    """claim=False: RSS trigger feed (every queued item). claim=True: schedule-trigger mode (…?claim=1, flow polls every
    1–3 min with 'List all RSS feed items'): hands out at most `limit` items (default 10) and stamps `claimed_at`, so an
    overlapping poll can't send the same email / meeting twice."""
    from .approval_bridge import _rss, first_seen
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    items = []
    if claim:
        # a 'panel_ask' run waits (up to 30 days) for the panelist's button click, so it is never handed out twice
        retry_min = 30 * 24 * 60 if kind == "panel_ask" else CLAIM_RETRY_MIN
        retry = (datetime.now() - timedelta(minutes=retry_min)).strftime("%Y-%m-%d %H:%M:%S")
        cand = db.query("SELECT * FROM pa_outbox WHERE kind=? AND status='queued' AND (claimed_at IS NULL OR claimed_at < ?) "
                        "ORDER BY id", (kind, retry))
        now, rows = db.now(), []
        for r in cand:
            if len(rows) >= max(1, int(limit or 10)):
                break
            with db.tx() as c:
                n = c.execute("UPDATE pa_outbox SET claimed_at=?, feed_seen_at=COALESCE(feed_seen_at, ?) WHERE id=? "
                              "AND status='queued' AND (claimed_at IS NULL OR claimed_at < ?)",
                              (now, now, r["id"], retry)).rowcount
            if n:
                rows.append(r)
        seen = {r["id"]: now for r in rows}
    else:
        rows = db.query("SELECT * FROM pa_outbox WHERE kind=? AND status='queued' ORDER BY id", (kind,))
        seen = first_seen("pa_outbox", rows)
    for r in rows:
        p = json.loads(r["payload"] or "{}")
        who = emails_in(p.get("to", "") + ";" + p.get("attendees", "") + ";" + p.get("optional_attendees", ""))
        items.append({"guid": str(r["id"]), "title": r["subject"] or "", "link": f"{base}/communications",
                      "description": r["payload"], "pubDate": _rfc822(seen[r["id"]]), "categories": who})
    return _rss(f"MITRA outbox: {kind}", items, base)


def done(oid, ok, error="", link=""):
    """The flow reports back. Returns (ok, message); never raises."""
    r = db.one("SELECT * FROM pa_outbox WHERE id=?", (oid,))
    if not r:
        return False, f"Outbox item #{oid} not found."
    if r["status"] != "queued":
        return False, f"Outbox item #{oid} was already {r['status']}."
    status = "done" if ok else "failed"
    db.update("pa_outbox", oid, {"status": status, "error": (error or "")[:1000] or None, "ref": (link or "")[:1000] or None,
                                 "done_at": db.now()})
    for eid in [int(x) for x in (r["email_ids"] or "").split(",") if x.strip().isdigit()]:
        db.update("emails", eid, {"status": "sent" if ok else "failed", "error": None if ok else (error or "Power Automate failed")})
    if r["kind"] == "linkedin" and r.get("job_id"):
        if ok:
            db.update("jobs", r["job_id"], {"posting_status": "posted", "linkedin_url": (link or "")[:1000] or None})
        db.log("job", r["job_id"], "posted_to_linkedin" if ok else "linkedin_post_failed", link or error or "", "power-automate")
    if r["interview_id"] and ok:
        iv = db.one("SELECT meeting_link FROM interviews WHERE id=?", (r["interview_id"],))
        upd = {"invite_sent": 1}
        if link and iv and not (iv["meeting_link"] or "").strip():
            upd["meeting_link"] = link
        db.update("interviews", r["interview_id"], upd)
    if r["application_id"]:
        db.log("application", r["application_id"], f"pa_{r['kind']}_{status}",
               f"{r['subject']}" + (f" — {error}" if error else ""), "power-automate")
    return True, f"Outbox item #{oid} marked {status}."


def result_xml(oid, ok, message):
    from .approval_bridge import _rss
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    return _rss("MITRA outbox result", [{
        "guid": f"outbox-{oid}-{datetime.now().timestamp():.0f}", "title": ("OK: " if ok else "NOT RECORDED: ") + message,
        "link": f"{base}/communications", "description": message, "pubDate": _rfc822(db.now()),
        "categories": ["ok" if ok else "error"]}], base)


def waiting():
    return db.query("SELECT * FROM pa_outbox WHERE status='queued' ORDER BY id DESC LIMIT 50")
