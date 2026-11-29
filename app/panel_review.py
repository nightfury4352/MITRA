"""Panel profile review by email (owner, 27 Nov 2026) — replaces the in-portal 'panel' approval.

HR/recruiter types the panel's email ids and clicks Send → each panelist gets an Outlook email (through the normal
mail channel: Power Automate "MITRA emails" flow, or the Copilot Studio mail flow) with the candidate's details and a
private link to a short response form (/webhooks/panel/{token}, reachable through the tunnel). Their answer
(proceed / hold / reject, rating, comments, preferred interview slots) comes back into MITRA. When the panel says
proceed, HR schedules the interview in MITRA and the invite goes out through the Power Automate interview flow,
with the panel's emails pre-filled as interviewers.
"""
import json
import os
import re
import secrets

from . import db

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS panel_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    email TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    note TEXT,                       -- message from HR to the panel
    status TEXT DEFAULT 'sent',      -- sent, responded, cancelled
    decision TEXT,                   -- proceed, hold, reject
    rating INTEGER,                  -- 1..5
    comments TEXT,
    preferred_slots TEXT,
    responder_name TEXT,
    sent_by TEXT,
    sent_at TEXT,
    responded_at TEXT,
    mail_status TEXT
);
CREATE INDEX IF NOT EXISTS ix_panel_reviews_app ON panel_reviews(application_id);
CREATE TABLE IF NOT EXISTS interview_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    interview_id INTEGER NOT NULL,
    application_id INTEGER NOT NULL,
    email TEXT,
    answer TEXT,                     -- score "1".."10" (email button)
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

DECISIONS = {"proceed": "✅ Proceed to interview", "hold": "⏸ Hold", "reject": "❌ Not suitable"}
EMAIL_RE = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)
        have = {r[1] for r in c.execute("PRAGMA table_info(applications)").fetchall()}
        if "panel_review_emails" not in have:
            c.execute("ALTER TABLE applications ADD COLUMN panel_review_emails TEXT")
        have_iv = {r[1] for r in c.execute("PRAGMA table_info(interviews)").fetchall()}
        if "feedback_asked_at" not in have_iv:
            c.execute("ALTER TABLE interviews ADD COLUMN feedback_asked_at TEXT")
    db._cols_cache.clear()


def emails_in(text):
    out = []
    for e in EMAIL_RE.findall(text or ""):
        e = e.strip().lower()
        if e not in out:
            out.append(e)
    return out


def link(token):
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    return f"{base}/webhooks/panel/{token}"


def _candidate(aid):
    a = db.one("""SELECT a.*, c.id cid, c.name, c.email, c.phone, c.current_title, c.current_company, c.location c_location,
                         c.total_exp, c.resume_file, j.title job_title, j.department, j.must_have_skills
                  FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                  WHERE a.id=?""", (aid,))
    if not a:
        return None
    try:
        res = json.loads(a.get("ai_result_json") or "{}")
    except Exception:
        res = {}
    a["matched"] = (res.get("matched_skills") or [])[:8]
    a["missing"] = (res.get("missing_skills") or [])[:6]
    return a


def details_text(a, show_ctc=False):
    """Candidate summary for the panel (no contact details; CTC only when switched on)."""
    rows = [("Candidate", a["name"]), ("Role", f"{a['job_title']}" + (f" · {a['department']}" if a.get("department") else "")),
            ("Current", " @ ".join(x for x in (a.get("current_title"), a.get("current_company")) if x)),
            ("Experience", f"{a['total_exp']} yrs" if a.get("total_exp") is not None else ""),
            ("Location", a.get("c_location") or a.get("preferred_location") or ""),
            ("Notice period", f"{a['notice_period_days']} days" if a.get("notice_period_days") is not None else ""),
            ("AI match score", f"{a['ai_score']:.0f}/100" if a.get("ai_score") is not None else ""),
            ("AI summary", a.get("ai_summary") or ""),
            ("Strengths", ", ".join(a["matched"])), ("Gaps", ", ".join(a["missing"])),
            ("Screening notes", a.get("screening_notes") or "")]
    if show_ctc:
        rows.append(("CTC (current / expected)", f"{a.get('current_ctc') or '-'} / {a.get('expected_ctc') or '-'}"))
    return "\n".join(f"{k}: {v}" for k, v in rows if v)


def send(aid, emails_text, note, actor):
    """Emails each panelist the candidate's details + their private response link. Returns (sent, messages)."""
    from . import engage, mailer, workflow as wf
    a = _candidate(aid)
    if not a:
        raise ValueError("Application not found.")
    emails = emails_in(emails_text)
    if not emails:
        raise ValueError("Add at least one panel email id.")
    by_buttons = mailer.pa_ok()   # owner (27 Nov 2026): panel answers with buttons in the email — no link to open
    if not by_buttons and not (db.get_setting("public_base_url") or "").startswith("http"):
        raise ValueError("Set the public MITRA address (Settings → public base URL / ngrok) so the panel can open the response form.")
    show_ctc = db.get_setting("panel_review_show_ctc", "0") == "1"
    company = db.get_setting("company_name") or "Mobily Infotech"
    msgs, sent = [], 0
    channel = mailer.panel_channel()
    for em in emails:
        # a fresh link each time: an earlier request to the same person is replaced (an earlier answer stays in the
        # timeline / notes, the new request asks again)
        db.execute("UPDATE panel_reviews SET status='cancelled' WHERE application_id=? AND email=? AND status<>'cancelled'", (aid, em))
        token = secrets.token_urlsafe(24)
        rid = db.insert("panel_reviews", {"application_id": aid, "email": em, "token": token, "note": (note or "").strip(),
                                          "status": "sent", "sent_by": actor, "sent_at": db.now()})
        subject = f"Profile review: {a['name']} for {a['job_title']}"
        if by_buttons:
            body = (f"Hi,\n\nPlease review this candidate for the {a['job_title']} role and tell us if we should "
                    f"schedule an interview.\n\n" + (f"Note from {actor}: {note.strip()}\n\n" if (note or "").strip() else "")
                    + details_text(a, show_ctc) +
                    "\n\nThe resume is attached. Please choose one of the buttons in this email: "
                    + " / ".join(REVIEW_OPTIONS) + ". Your answer goes straight back to MITRA."
                    f"\n\nThanks,\n{actor}\n{company} Talent Acquisition")
            eid = db.insert("emails", {"application_id": aid, "to_email": em, "subject": subject, "body": body,
                                       "channel": "pa", "status": "queued", "kind": "panel_review", "sent_by": actor})
            queue_ask(aid, em, subject, body, list(REVIEW_OPTIONS), {"type": "panel_review", "review_id": rid},
                      attachments=_resume_attachment(a), email_id=eid)
            db.update("panel_reviews", rid, {"mail_status": "queued"})
            sent += 1
            continue
        body = (f"Hi,\n\nPlease review this candidate for the {a['job_title']} role and tell us if we should "
                f"schedule an interview.\n\n" + (f"Note from {actor}: {note.strip()}\n\n" if (note or "").strip() else "")
                + details_text(a, show_ctc) +
                f"\n\nOpen the resume and send your feedback here (takes a minute):\n{link(token)}\n\n"
                f"Choose: Proceed to interview / Hold / Not suitable, add a rating and comments, and your preferred "
                f"interview slots.\n\nThanks,\n{actor}\n{company} Talent Acquisition")
        status, err = engage.send_email(aid, em, subject, body, channel, "panel_review", actor)
        db.update("panel_reviews", rid, {"mail_status": status})
        if status in ("failed",):
            msgs.append(f"{em}: email failed ({err})")
        else:
            sent += 1
    a2 = db.one("SELECT stage FROM applications WHERE id=?", (aid,))
    if a2 and a2["stage"] not in ("panel_review",) and not a2["stage"].startswith("interview_"):
        wf.move_stage(aid, "panel_review", actor)
    db.update("applications", aid, {"panel_review_emails": ", ".join(emails)})
    how = "email with answer buttons (Power Automate)" if by_buttons else channel
    db.log("application", aid, "panel_review_sent", f"{sent} panelist(s): {', '.join(emails)} via {how}", actor)
    msgs.insert(0, f"Profile sent to {sent} panelist(s) for review — {how}")
    return sent, msgs


def by_token(token):
    if not token or len(token) < 16:
        return None
    return db.one("SELECT * FROM panel_reviews WHERE token=? AND status<>'cancelled'", (token,))


def respond(token, decision, rating, comments, preferred_slots, name):
    r = by_token(token)
    if not r:
        raise ValueError("This review link is no longer valid.")
    return _record_review(r, decision, rating, comments, preferred_slots, name)


def _record_review(r, decision, rating, comments, preferred_slots, name):
    was_ok = summary(r["application_id"])["ok"]
    if decision not in DECISIONS:
        raise ValueError("Please choose Proceed, Hold or Not suitable.")
    try:
        rating = int(rating) if str(rating).strip() else None
    except ValueError:
        rating = None
    if rating is not None and not 1 <= rating <= 5:
        rating = None
    db.update("panel_reviews", r["id"], {"status": "responded", "decision": decision, "rating": rating,
                                        "comments": (comments or "").strip()[:4000],
                                        "preferred_slots": (preferred_slots or "").strip()[:500],
                                        "responder_name": (name or "").strip()[:120], "responded_at": db.now()})
    who = (name or "").strip() or r["email"]
    db.log("application", r["application_id"], "panel_review_response",
           f"{who}: {DECISIONS[decision]}" + (f" · {rating}/5" if rating else "") + (f" — {comments.strip()[:300]}" if (comments or "").strip() else ""),
           f"Panel ({r['email']})")
    try:
        from . import engage
        engage.add_note(r["application_id"], f"Panel review from {who}: {DECISIONS[decision]}"
                        + (f" ({rating}/5)" if rating else "") + (f"\n{comments.strip()}" if (comments or "").strip() else "")
                        + (f"\nPreferred slots: {preferred_slots.strip()}" if (preferred_slots or "").strip() else ""),
                        f"Panel ({r['email']})")
    except Exception:
        pass
    aid = r["application_id"]
    if not was_ok and summary(aid)["ok"] and db.get_setting("wa_slots_after_panel", "0") == "1":
        try:   # owner: after the panel review, check with the candidate for interview slots on WhatsApp
            from . import whatsapp
            whatsapp.ask_slots(aid, "MITRA (after panel review)")
        except Exception as e:
            db.log("application", aid, "whatsapp_slots_error", str(e)[:300], "MITRA")
    return aid


def for_app(aid):
    return db.query("SELECT * FROM panel_reviews WHERE application_id=? AND status<>'cancelled' ORDER BY id", (aid,))


def summary(aid):
    """{'sent', 'responded', 'proceed', 'reject', 'hold', 'ok', 'emails', 'slots'} — ok = at least one 'proceed' and no
    'reject' among those who answered."""
    rows = for_app(aid)
    resp = [r for r in rows if r["status"] == "responded"]
    s = {"sent": len(rows), "responded": len(resp), "emails": [r["email"] for r in rows],
         "slots": [r["preferred_slots"] for r in resp if r.get("preferred_slots")]}
    for d in DECISIONS:
        s[d] = sum(1 for r in resp if r["decision"] == d)
    s["ok"] = s["proceed"] > 0 and s["reject"] == 0
    return s


def public_page(r):
    """The data the response page shows (no candidate contact details)."""
    a = _candidate(r["application_id"])
    return {"review": r, "a": a, "details": details_text(a, db.get_setting("panel_review_show_ctc", "0") == "1") if a else "",
            "decisions": DECISIONS, "company": db.get_setting("company_name") or "Mobily Infotech"}


# ================================================================ answers by email buttons (Power Automate)
# Outbox kind 'panel_ask' → feed /webhooks/outbox/panel_ask → Infotech flow "MITRA panel questions (2 min)":
# Office 365 Outlook "Send email with options" (the buttons) → the panelist clicks one → the flow calls
# /webhooks/outbox/{id}/answer?value=<button>&by=<their email> → recorded here. Nothing to open, works for any address.
REVIEW_OPTIONS = {"Proceed to interview": "proceed", "Hold": "hold", "Not suitable": "reject"}
FEEDBACK_OPTIONS = {str(n): str(n) for n in range(1, 11)}   # owner (27 Nov 2026): score 1 (poor) … 10 (excellent)


def score_to_recommendation(score):
    s = int(score)
    return "strong_hire" if s >= 9 else "hire" if s >= 7 else "hold" if s >= 5 else "no_hire"
MAX_ATTACH = 3 * 1024 * 1024


def _resume_attachment(a):
    import base64
    path = a.get("resume_file") if a else None
    if not path:
        return []
    if not os.path.exists(path):
        path = os.path.join(db.UPLOAD_DIR, os.path.basename(str(path).replace("\\", "/")))
    try:
        if os.path.getsize(path) > MAX_ATTACH:
            return []
        data = open(path, "rb").read()
    except OSError:
        return []
    return [{"Name": f"Resume - {a['name']}{os.path.splitext(path)[1] or '.pdf'}", "ContentBytes": base64.b64encode(data).decode()}]


def queue_ask(aid, to, subject, body, options, meta, attachments=None, email_id=None):
    from . import demo, pa_outbox
    if demo.app(aid):
        return None   # demo candidate: no panel question email
    payload = {"kind": "panel_ask", "to": ";".join(pa_outbox.emails_in(to)), "subject": subject,
               "body_html": pa_outbox.to_html(body), "body_text": body, "options": ",".join(options),
               "header": "MITRA - Mobily Infotech recruitment", "meta": meta, "attachments": attachments or []}
    return db.insert("pa_outbox", {"kind": "panel_ask", "application_id": aid, "subject": subject,
                                   "email_ids": str(email_id or ""), "payload": json.dumps(payload)})


def answer(oid, value, by):
    """The panelist clicked a button. Returns (ok, message). Only the first answer per question counts."""
    from . import pa_outbox
    row = db.one("SELECT * FROM pa_outbox WHERE id=? AND kind='panel_ask'", (oid,))
    if not row:
        return False, f"Question #{oid} not found."
    if row["status"] == "done":
        return False, "Already answered — thank you."
    meta = (json.loads(row["payload"] or "{}") or {}).get("meta") or {}
    value = (value or "").strip()
    by = (by or "").strip().lower()
    if meta.get("type") == "panel_review":
        decision = REVIEW_OPTIONS.get(value)
        r = db.one("SELECT * FROM panel_reviews WHERE id=?", (meta.get("review_id"),))
        if not decision or not r or r["status"] == "cancelled":
            return False, f"Unknown answer '{value}'." if not decision else "This review request was replaced."
        _record_review(r, decision, "", f"Answered by email button ({value})", "", by or r["email"])
    elif meta.get("type") == "interview_feedback":
        ans = FEEDBACK_OPTIONS.get(value)
        if not ans:
            return False, f"Unknown answer '{value}'."
        record_feedback(meta.get("interview_id"), by or meta.get("email") or "", ans)
    else:
        return False, "Unknown question."
    pa_outbox.done(oid, True)
    return True, f"Thank you — your answer '{value}' is recorded in MITRA."


def ask_feedback(iid, actor, emails=None):
    """Ask the interview panel for their verdict with email buttons. Returns (n_asked, message)."""
    from . import mailer
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    if not iv:
        return 0, "Interview not found."
    if not mailer.pa_ok():
        return 0, "Switch the Power Automate outbox on (Settings → LinkedIn & Microsoft) to ask the panel by email."
    to = emails_in(emails or iv.get("panel_emails") or "")
    if not to:
        return 0, "This interview has no interviewer emails."
    a = _candidate(iv["application_id"])
    company = db.get_setting("company_name") or "Mobily Infotech"
    when = (iv.get("scheduled_at") or "")[:16]
    for em in to:
        subject = f"Interview feedback: {a['name']} — {a['job_title']} (round {iv['round']})"
        body = (f"Hi,\n\nThank you for interviewing {a['name']} for {a['job_title']} (round {iv['round']}, {when}).\n\n"
                "How would you score this candidate? Click one number in this email, from 1 (poor) to 10 (excellent). "
                "Your score goes straight back to MITRA and HR decides the next step."
                f"\n\n{details_text(a)}\n\nThanks,\n{company} Talent Acquisition")
        eid = db.insert("emails", {"application_id": iv["application_id"], "to_email": em, "subject": subject, "body": body,
                                   "channel": "pa", "status": "queued", "kind": "interview_feedback_ask", "sent_by": actor})
        queue_ask(iv["application_id"], em, subject, body, list(FEEDBACK_OPTIONS),
                  {"type": "interview_feedback", "interview_id": iid, "email": em}, email_id=eid)
    db.update("interviews", iid, {"feedback_asked_at": db.now()})
    db.log("application", iv["application_id"], "interview_feedback_asked", f"Round {iv['round']}: {', '.join(to)}", actor)
    return len(to), f"Feedback question emailed to {len(to)} interviewer(s) (answer buttons, Power Automate)."


def record_feedback(iid, email, ans):
    """An interviewer's button answer. The interview row shows the verdict; HR then decides the next step."""
    from . import engage
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    if not iv:
        return
    db.insert("interview_answers", {"interview_id": iid, "application_id": iv["application_id"], "email": email, "answer": ans})
    label = f"{ans}/10"
    upd = {"feedback_by": iv.get("feedback_by") or email, "feedback_at": iv.get("feedback_at") or db.now()}
    if not iv.get("recommendation"):
        upd["recommendation"] = score_to_recommendation(ans)
    if not iv.get("rating"):
        upd["rating"] = max(1, min(5, (int(ans) + 1) // 2))   # 1–10 → the 1–5 overall rating
    note = f"{email}: {label} (email button)"
    upd["feedback"] = ((iv.get("feedback") or "") + ("\n" if iv.get("feedback") else "") + note)[:4000]
    db.update("interviews", iid, upd)
    db.log("application", iv["application_id"], "interview_feedback_received", f"Round {iv['round']} — {note}", f"Panel ({email})")
    try:
        engage.add_note(iv["application_id"], f"Interview round {iv['round']} feedback — {note}. HR to decide the next step.",
                        f"Panel ({email})")
    except Exception:
        pass


def answers(aid):
    return db.query("SELECT * FROM interview_answers WHERE application_id=? ORDER BY id", (aid,))


def feedback_due(now=None):
    """interview_feedback_ask=1: after each interview's end time, ask its interviewers once (background loop)."""
    from datetime import datetime, timedelta
    from . import mailer
    if db.get_setting("interview_feedback_ask", "0") != "1" or not mailer.pa_ok():
        return 0
    now = now or datetime.now()
    n = 0
    for iv in db.query("SELECT * FROM interviews WHERE result='scheduled' AND feedback_asked_at IS NULL "
                       "AND COALESCE(panel_emails,'')<>''"):
        try:
            start = datetime.strptime((iv["scheduled_at"] or "")[:16].replace("T", " "), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if start + timedelta(minutes=int(iv.get("duration_min") or 45)) <= now:
            k, _ = ask_feedback(iv["id"], "MITRA (after the interview)")
            n += k
    return n
