"""Candidate engagement: tracking, email templates, notes, interview scheduling (+ .ics invites), dashboard stats."""
import re
import uuid
from datetime import datetime, timedelta

from . import db, mailer, workflow as wf

# ------------------------------------------------------------------ schema & migrations
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS email_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT UNIQUE,
    name TEXT NOT NULL,
    subject TEXT,
    body TEXT
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER REFERENCES applications(id),
    body TEXT,
    author TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

NEW_COLUMNS = {
    "applications": [("starred", "INTEGER DEFAULT 0"), ("stage_changed_at", "TEXT")],
    "interviews": [("duration_min", "INTEGER DEFAULT 45"), ("panel_emails", "TEXT"), ("notes", "TEXT"),
                   ("invite_sent", "INTEGER DEFAULT 0"), ("attendee_emails", "TEXT"),
                   ("recommendation", "TEXT"), ("technical_rating", "INTEGER"), ("communication_rating", "INTEGER"),
                   ("culture_rating", "INTEGER"), ("strengths", "TEXT"), ("concerns", "TEXT"),
                   ("feedback_by", "TEXT"), ("feedback_at", "TEXT")],
    "emails": [("kind", "TEXT"), ("sent_by", "TEXT")],
}

DEFAULT_TEMPLATES = [
    ("outreach", "Outreach — first contact", "Opportunity: {job_title} at {company}",
     "Hi {first_name},\n\nI came across your profile and think you could be a great fit for our {job_title} role "
     "({job_location}).\n\nIf you're open to a conversation, could you reply with:\n1. Your notice period\n"
     "2. Current and expected CTC\n3. Preferred location / willingness to relocate\n4. A good time for a quick call\n\n"
     "Best regards,\n{recruiter}\n{company} Talent Acquisition"),
    ("follow_up", "Follow-up (no reply yet)", "Following up: {job_title} at {company}",
     "Hi {first_name},\n\nJust following up on my earlier note about the {job_title} role. Would you be open to a "
     "short call this week? A quick reply with your notice period and expected CTC would help a lot.\n\n"
     "Thanks,\n{recruiter}\n{company} Talent Acquisition"),
    ("interview_invite", "Interview invitation", "Interview: {job_title} — Round {round} on {date}",
     "Hi {first_name},\n\nThank you for your interest in the {job_title} role. We'd like to invite you to "
     "interview round {round}.\n\nDate: {date}\nTime: {time} ({duration} minutes)\nMode: {mode}\n"
     "Joining link / location: {meeting_link}\nInterviewer(s): {panel}\n\n"
     "A calendar invite is attached. Please reply to confirm, or suggest another time if this doesn't work.\n\n"
     "Best regards,\n{recruiter}\n{company} Talent Acquisition"),
    ("interview_reschedule", "Interview rescheduled", "Updated time: {job_title} interview — Round {round}",
     "Hi {first_name},\n\nYour round {round} interview for {job_title} has moved to:\n\nDate: {date}\n"
     "Time: {time} ({duration} minutes)\nJoining link / location: {meeting_link}\n\n"
     "An updated calendar invite is attached. Sorry for any inconvenience.\n\n{recruiter}\n{company}"),
    ("panel_invite", "Panel — interview brief", "Interview panel: {candidate_name} for {job_title} (Round {round})",
     "Hi,\n\nYou're on the panel for {candidate_name} ({job_title}), round {round}.\n\nDate: {date} at {time} "
     "({duration} min)\nLink: {meeting_link}\n\nAI summary: {ai_summary}\n\nPlease add your feedback in MITRA "
     "after the interview: {app_link}\n\nThanks,\n{recruiter}"),
    ("rejection", "Polite rejection", "Your application for {job_title}",
     "Hi {first_name},\n\nThank you for your time and interest in the {job_title} role at {company}. After careful "
     "consideration, we've decided to move forward with other candidates whose experience more closely matches "
     "our current needs.\n\nWe'll keep your profile on file for future openings.\n\nBest wishes,\n{recruiter}\n{company}"),
    ("offer", "Offer — cover note", "Offer: {job_title} at {company}",
     "Hi {first_name},\n\nCongratulations! We're delighted to offer you the position of {job_title} at {company}.\n"
     "Your offer letter is attached / will follow separately. Please let us know if you have any questions.\n\n"
     "Warm regards,\n{recruiter}\n{company}"),
]


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)
        for table, cols in NEW_COLUMNS.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, ddl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        for kind, name, subject, body in DEFAULT_TEMPLATES:
            c.execute("INSERT OR IGNORE INTO email_templates(kind, name, subject, body) VALUES (?,?,?,?)",
                      (kind, name, subject, body))


RECOMMENDATIONS = {"strong_hire": "Strong hire", "hire": "Hire", "hold": "Hold / not sure", "no_hire": "No hire"}


# ------------------------------------------------------------------ tracking
NEXT_STEP = {
    "new": "Waiting for AI ranking", "ranked": "Review & shortlist", "shortlisted": "Send outreach email",
    "contacted": "Waiting for reply — follow up after 3 days", "responded": "Check fit → request HR approval",
    "hr_approval": "Waiting for HR approval", "screening": "Do the screening call",
    "panel_review": "Waiting for panel review", "interview_1": "Schedule / record Round 1",
    "interview_2": "Schedule / record Round 2", "interview_3": "Schedule / record Round 3 → HR discussion",
    "hr_discussion": "Collect & verify documents → raise RFA", "rfa": "Waiting for RFA approvals", "offer": "Waiting for joining", "onboarded": "Done 🎉",
}

TRACKER_COLUMNS = [
    ("good", "⭐ Good matches", ["new", "ranked"]),
    ("shortlisted", "Shortlisted", ["shortlisted"]),
    ("contacted", "Contacted", ["contacted"]),
    ("responded", "Responded", ["responded", "hr_approval"]),
    ("screening", "Screening & panel", ["screening", "panel_review"]),
    ("interviews", "Interviews", ["interview_1", "interview_2", "interview_3"]),
    ("documents", "HR discussion & docs", ["hr_discussion"]),
    ("closing", "RFA & offer", ["rfa", "offer"]),
]


def tracker(job_id=None, starred_only=False):
    sql = """SELECT a.*, c.name, c.email, c.current_title, j.title job_title,
             (SELECT MAX(created_at) FROM emails e WHERE e.application_id=a.id) last_email,
             (SELECT MIN(scheduled_at) FROM interviews i WHERE i.application_id=a.id AND i.result='scheduled') next_interview
             FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
             WHERE j.status='open' AND a.stage NOT IN ('rejected','withdrawn','onboarded','on_hold')"""
    p = []
    if job_id:
        sql += " AND a.job_id=?"
        p.append(job_id)
    if starred_only:
        sql += " AND a.starred=1"
    sql += " ORDER BY a.starred DESC, a.ai_score DESC"
    rows = db.query(sql, p)
    cols = []
    for key, label, stages in TRACKER_COLUMNS:
        items = [r for r in rows if r["stage"] in stages]
        if key == "good":  # only genuinely good, ranked ones, or ones a recruiter starred
            items = [r for r in items if r["starred"] or r["ai_recommendation"] in ("strong_match", "good_match")]
        for r in items:
            r["next_step"] = NEXT_STEP.get(r["stage"], "")
            r["days"] = _days_since(r.get("stage_changed_at") or r["updated_at"])
        cols.append({"key": key, "label": label, "items": items})
    return cols


# dashboard "Applicant ageing" chart: (label, from day, to day — None = no upper end)
AGEING_BUCKETS = [("0–15 days", 0, 15), ("16–30 days", 16, 30), ("31–60 days", 31, 60),
                  ("61–90 days", 61, 90), ("91–150 days", 91, 150), ("150+ days", 151, None)]


def _days_since(ts):
    try:
        return (datetime.now() - datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S")).days
    except Exception:
        return 0


def toggle_star(app_id, actor):
    a = db.one("SELECT starred FROM applications WHERE id=?", (app_id,))
    new = 0 if a and a["starred"] else 1
    db.update("applications", app_id, {"starred": new})
    db.log("application", app_id, "tracked" if new else "untracked", "", actor)
    return new


def add_note(app_id, body, actor):
    if body.strip():
        db.insert("notes", {"application_id": app_id, "body": body.strip(), "author": actor})


def timeline(app_id):
    """Activity + emails + notes, newest first."""
    items = [{"at": r["created_at"], "kind": "activity", "title": r["action"].replace("_", " "),
              "body": r["details"], "who": r["actor"]}
             for r in db.query("SELECT * FROM activity_log WHERE entity_type IN ('application') AND entity_id=?", (app_id,))]
    items += [{"at": e["created_at"], "kind": "email", "title": f"✉️ {e['subject']}", "body": e["body"],
               "who": e.get("sent_by") or e["channel"], "status": e["status"], "error": e["error"], "to": e["to_email"]}
              for e in db.query("SELECT * FROM emails WHERE application_id=?", (app_id,))]
    items += [{"at": n["created_at"], "kind": "note", "title": "📝 Note", "body": n["body"], "who": n["author"]}
              for n in db.query("SELECT * FROM notes WHERE application_id=?", (app_id,))]
    try:
        items += [{"at": m["created_at"], "kind": "whatsapp",
                   "title": ("💬 WhatsApp from candidate" if m["direction"] == "in" else "💬 WhatsApp sent")
                   + (f" ({m['template']} template)" if m["template"] else ""),
                   "body": m["body"] or m["media_name"] or "", "who": m["sent_by"] or ("candidate" if m["direction"] == "in" else ""),
                   "status": m["status"] if m["direction"] == "out" else None}
                  for m in db.query("SELECT * FROM wa_messages WHERE application_id=?", (app_id,))]
    except Exception:
        pass  # table not created yet
    return sorted(items, key=lambda x: x["at"] or "", reverse=True)


# ------------------------------------------------------------------ templates
class _Safe(dict):
    def __missing__(self, k):
        return "{" + k + "}"


def context(app_id, recruiter, interview=None):
    a = db.one("""SELECT a.*, c.name, c.email, j.title job_title, j.location job_location FROM applications a
                  JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE a.id=?""", (app_id,))
    ctx = _Safe(first_name=(a["name"] or "").split(" ")[0], candidate_name=a["name"], job_title=a["job_title"],
                job_location=a["job_location"] or "location flexible", company=db.get_setting("company_name"),
                recruiter=recruiter, ai_summary=a["ai_summary"] or "-",
                app_link=f"{db.get_setting('public_base_url')}/applications/{app_id}")
    if interview:
        dt = _parse_dt(interview["scheduled_at"])
        ctx.update(round=interview["round"], date=dt.strftime("%A, %d %B %Y") if dt else interview["scheduled_at"],
                   time=dt.strftime("%I:%M %p").lstrip("0") if dt else "", duration=interview.get("duration_min") or 45,
                   mode={"online": "Online (video call)", "in_person": "In person", "phone": "Phone"}.get(interview["mode"], interview["mode"]),
                   meeting_link=interview["meeting_link"] or "will be shared", panel=interview["panel_names"] or "-")
    return ctx


def render_template(kind, app_id, recruiter, interview=None):
    t = db.one("SELECT * FROM email_templates WHERE kind=?", (kind,)) or {"subject": "", "body": ""}
    ctx = context(app_id, recruiter, interview)
    return t["subject"].format_map(ctx), t["body"].format_map(ctx)


def send_email(app_id, to, subject, body, channel, kind, actor, attachments=None, cc=""):
    status, error = mailer.send(app_id, to, subject, body, channel, attachments=attachments, cc=cc)
    last = db.one("SELECT id FROM emails WHERE application_id=? ORDER BY id DESC LIMIT 1", (app_id,))
    if last:
        db.update("emails", last["id"], {"kind": kind, "sent_by": actor})
    return status, error


# ------------------------------------------------------------------ interviews
def _parse_dt(s):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime((s or "")[:19 if "S" in fmt else 16], fmt)
        except Exception:
            continue
    return None


def next_round(app_id):
    passed = db.one("SELECT COUNT(*) n FROM interviews WHERE application_id=? AND result='passed'", (app_id,))["n"]
    return min(3, passed + 1)


def ics(interview, app_id, summary, description, method="REQUEST"):
    start = _parse_dt(interview["scheduled_at"])
    if not start:
        return None
    end = start + timedelta(minutes=int(interview.get("duration_min") or 45))
    fmt = "%Y%m%dT%H%M%S"
    uid = f"mitra-{app_id}-r{interview['round']}@mitra.local"
    org = db.get_setting("smtp_from") or "mitra@localhost"
    desc = re.sub(r"\r?\n", r"\\n", description)[:1500]
    lines = ["BEGIN:VCALENDAR", "PRODID:-//MITRA//EN", "VERSION:2.0", f"METHOD:{method}", "BEGIN:VEVENT",
             f"UID:{uid}", f"DTSTAMP:{datetime.utcnow().strftime(fmt)}Z", f"DTSTART:{start.strftime(fmt)}",
             f"DTEND:{end.strftime(fmt)}", f"SUMMARY:{summary}", f"DESCRIPTION:{desc}",
             f"LOCATION:{interview.get('meeting_link') or ''}", f"ORGANIZER:mailto:{org}",
             f"SEQUENCE:{int(datetime.now().timestamp()) % 100000}", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines).encode()


def schedule(app_id, data, actor, recruiter):
    """data: round, scheduled_at, duration_min, mode, meeting_link, panel_names, panel_emails, notes,
    notify_candidate, notify_panel, channel, subject, body. Returns (interview_id, messages)."""
    rnd = int(data["round"])
    iid = db.insert("interviews", {
        "application_id": app_id, "round": rnd, "scheduled_at": data["scheduled_at"].replace("T", " "),
        "duration_min": int(data.get("duration_min") or 45), "mode": data.get("mode") or "online",
        "meeting_link": data.get("meeting_link", ""), "panel_names": data.get("panel_names", ""),
        "panel_emails": data.get("panel_emails", ""), "notes": data.get("notes", ""),
        "attendee_emails": _attendees(data)})
    wf.move_stage(app_id, f"interview_{rnd}", actor)
    msgs = _send_invites(app_id, iid, data, actor, recruiter, "interview_invite")
    return iid, msgs


def reschedule(iid, data, actor, recruiter):
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    db.update("interviews", iid, {"scheduled_at": data["scheduled_at"].replace("T", " "),
                                  "duration_min": int(data.get("duration_min") or iv["duration_min"] or 45),
                                  "meeting_link": data.get("meeting_link") or iv["meeting_link"]})
    db.log("application", iv["application_id"], "interview_rescheduled", f"Round {iv['round']} → {data['scheduled_at']}", actor)
    return _send_invites(iv["application_id"], iid, data, actor, recruiter, "interview_reschedule")


def cancel(iid, actor):
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    db.update("interviews", iid, {"result": "cancelled"})
    db.log("application", iv["application_id"], "interview_cancelled", f"Round {iv['round']}", actor)


def _attendees(data):
    """Other people who should attend (picked MITRA users + typed emails), comma separated."""
    picked = data.get("attendee_users") or []
    if isinstance(picked, str):
        picked = [picked]
    emails = [u["email"] for u in (db.one("SELECT email FROM users WHERE id=?", (int(x),)) for x in picked if str(x).isdigit())
              if u and u["email"]]
    emails += [e.strip() for e in re.split(r"[,;\s]+", data.get("attendee_emails") or "") if "@" in e]
    return ", ".join(dict.fromkeys(emails))


def _invites_via_pa(app_id, iv, a, data, actor, recruiter, kind):
    """One Teams meeting (Power Automate) with the candidate, interviewers and other attendees, plus a short
    brief email to each interviewer. Nothing is sent by MITRA itself."""
    from . import pa_outbox
    start = _parse_dt(iv["scheduled_at"])
    if not start:
        return ["invite not queued: the date/time could not be read"]
    subj, body = (data.get("subject"), data.get("body")) if data.get("subject") else render_template(kind, app_id, recruiter, iv)
    people, ids, msgs = [], [], []
    if data.get("notify_candidate") and a["email"]:
        people.append(a["email"])
        ids.append(db.insert("emails", {"application_id": app_id, "to_email": a["email"], "subject": subj, "body": body,
                                        "channel": "pa", "status": "queued", "kind": kind, "sent_by": actor}))
    elif data.get("notify_candidate"):
        msgs.append("candidate has no email address — not invited")
    panel = pa_outbox.emails_in(iv["panel_emails"]) if data.get("notify_panel") else []
    others = pa_outbox.emails_in(iv.get("attendee_emails") or "")
    people += panel + others
    if not people:
        return msgs + ["nobody to invite"]
    online = (iv["mode"] or "online") == "online"
    location = "" if online else (iv["meeting_link"] or "")
    pa_outbox.queue_meeting(app_id, iv["id"], subj, body, start, iv["duration_min"] or 45, people, location=location,
                            online=online, email_ids=ids)
    msgs.append(f"Teams meeting queued for Power Automate ({len(dict.fromkeys(people))} attendee(s))")
    # owner (27 Nov 2026): the Teams invite is the only interview mail (it carries the join link) — no separate
    # interviewer brief with a feedback link; the panel gets the 1–10 feedback buttons after the interview instead
    db.log("application", app_id, "interview_invite_queued", f"Round {iv['round']} · {', '.join(people)}", actor)
    return msgs


def _send_invites(app_id, iid, data, actor, recruiter, kind):
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    a = db.one("SELECT c.email, c.name, j.title FROM applications a JOIN candidates c ON c.id=a.candidate_id "
               "JOIN jobs j ON j.id=a.job_id WHERE a.id=?", (app_id,))
    channel, msgs = data.get("channel") or "manual", []
    if channel == "pa" and mailer.pa_ok():
        return _invites_via_pa(app_id, iv, a, data, actor, recruiter, kind)
    summary = f"Interview: {a['name']} — {a['title']} (Round {iv['round']})"
    if data.get("notify_candidate") and a["email"]:
        subj, body = (data.get("subject"), data.get("body")) if data.get("subject") else render_template(kind, app_id, recruiter, iv)
        att = ics(iv, app_id, summary, body)
        status, err = send_email(app_id, a["email"], subj, body, channel, kind, actor,
                                 attachments=[("invite.ics", att, "text/calendar")] if att else None)
        msgs.append(f"candidate invite {status}" + (f" ({err})" if err else ""))
        if status in ("sent", "logged"):
            db.update("interviews", iid, {"invite_sent": 1})
    elif data.get("notify_candidate"):
        msgs.append("candidate has no email address — invite not sent")
    if data.get("notify_panel") and iv["panel_emails"]:
        subj, body = render_template("panel_invite", app_id, recruiter, iv)
        att = ics(iv, app_id, summary, body)
        for em in [e.strip() for e in re.split(r"[,;\s]+", iv["panel_emails"]) if "@" in e]:
            status, err = send_email(app_id, em, subj, body, channel, "panel_invite", actor,
                                     attachments=[("invite.ics", att, "text/calendar")] if att else None)
            msgs.append(f"panel invite to {em} {status}")
    return msgs


def interview_groups():
    rows = db.query("""SELECT i.*, c.name, j.title, a.id aid, a.ai_score FROM interviews i
                       JOIN applications a ON a.id=i.application_id JOIN candidates c ON c.id=a.candidate_id
                       JOIN jobs j ON j.id=a.job_id WHERE i.result != 'cancelled' ORDER BY i.scheduled_at""")
    today = datetime.now().date()
    groups = {"Needs feedback": [], "Today": [], "Tomorrow": [], "This week": [], "Later": [], "Completed": []}
    for r in rows:
        dt = _parse_dt(r["scheduled_at"])
        r["when"] = dt.strftime("%a %d %b · %I:%M %p") if dt else r["scheduled_at"]
        if r["result"] != "scheduled":
            groups["Completed"].append(r)
        elif not dt or dt < datetime.now():
            groups["Needs feedback"].append(r)
        elif dt.date() == today:
            groups["Today"].append(r)
        elif dt.date() == today + timedelta(days=1):
            groups["Tomorrow"].append(r)
        elif dt.date() <= today + timedelta(days=7):
            groups["This week"].append(r)
        else:
            groups["Later"].append(r)
    groups["Completed"] = groups["Completed"][::-1][:30]
    return groups


# ------------------------------------------------------------------ dashboard stats
STAGE_ORDER = [s for s, _ in wf.STAGES if s not in ("on_hold", "rejected", "withdrawn")]


def dashboard_stats():
    now = datetime.now()
    week_ago = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    two_weeks = (now - timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S")
    q1 = lambda sql, p=(): db.one(sql, p)["n"] or 0  # noqa: E731
    k = {
        "open_jobs": q1("SELECT COUNT(*) n FROM jobs WHERE status='open'"),
        "applicants": q1("SELECT COUNT(*) n FROM applications"),
        "applicants_7d": q1("SELECT COUNT(*) n FROM applications WHERE created_at >= ?", (week_ago,)),
        "applicants_prev_7d": q1("SELECT COUNT(*) n FROM applications WHERE created_at >= ? AND created_at < ?", (two_weeks, week_ago)),
        "avg_score": db.one("SELECT ROUND(AVG(ai_score)) n FROM applications WHERE rank_status='done'")["n"],
        "good_matches": q1("SELECT COUNT(*) n FROM applications WHERE ai_recommendation IN ('strong_match','good_match')"),
        "in_ranking": q1("SELECT COUNT(*) n FROM applications WHERE rank_status IN ('queued','running')"),
        "interviews_week": q1("SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND scheduled_at BETWEEN ? AND ?",
                              (now.strftime("%Y-%m-%d"), (now + timedelta(days=7)).strftime("%Y-%m-%d 23:59"))),
        "offers": q1("SELECT COUNT(*) n FROM offers"),
        "joined": q1("SELECT COUNT(*) n FROM offers WHERE status='joined'"),
        "emails_7d": q1("SELECT COUNT(*) n FROM emails WHERE created_at >= ?", (week_ago,)),
    }
    # applicants per day, last 14 days
    counts = {r["d"]: r["n"] for r in db.query(
        "SELECT substr(created_at,1,10) d, COUNT(*) n FROM applications WHERE created_at >= ? GROUP BY d", (two_weeks[:10],))}
    days = []
    for i in range(13, -1, -1):
        d = (now - timedelta(days=i)).date()
        days.append({"date": d.strftime("%Y-%m-%d"), "label": d.strftime("%d %b"), "short": d.strftime("%d"),
                     "dow": d.strftime("%a")[0], "n": counts.get(d.strftime("%Y-%m-%d"), 0)})
    # applicant ageing: days since the application arrived, for applicants still in the pipeline
    ageing = [{"label": lab, "lo": lo, "hi": hi, "n": 0} for lab, lo, hi in AGEING_BUCKETS]
    for r in db.query("SELECT created_at FROM applications WHERE stage NOT IN ('rejected','withdrawn','onboarded')"):
        age = _days_since(r["created_at"] or "")
        if age is None:
            continue
        for b in ageing:
            if b["lo"] <= age and (b["hi"] is None or age <= b["hi"]):
                b["n"] += 1
                break
    # funnel: how many reached at least each step
    stage_counts = {r["stage"]: r["n"] for r in db.query("SELECT stage, COUNT(*) n FROM applications GROUP BY stage")}
    idx = {s: i for i, s in enumerate(STAGE_ORDER)}
    # rejected/withdrawn/on_hold count only toward "Applied"
    def reached(stage):
        return sum(n for s, n in stage_counts.items() if s in idx and idx[s] >= idx[stage])
    funnel = [("Applied", k["applicants"]), ("AI ranked", q1("SELECT COUNT(*) n FROM applications WHERE rank_status='done'")),
              ("Shortlisted", reached("shortlisted")), ("Contacted", reached("contacted")),
              ("Interviewing", reached("interview_1")), ("Offer", reached("offer")), ("Joined", reached("onboarded"))]
    match = [(lab, q1("SELECT COUNT(*) n FROM applications WHERE ai_recommendation=?", (key,)))
             for key, lab in (("strong_match", "Strong"), ("good_match", "Good"), ("possible", "Possible"), ("not_a_fit", "Not a fit"))]
    sources = db.query("""SELECT COALESCE(NULLIF(c.source,''),'Unknown') src, COUNT(*) n FROM applications a
                          JOIN candidates c ON c.id=a.candidate_id GROUP BY src ORDER BY n DESC LIMIT 5""")
    jobs = db.query("""SELECT j.id, j.title, j.location, j.posting_status, COUNT(a.id) n,
                       SUM(a.rank_status='done') ranked,
                       SUM(a.ai_recommendation IN ('strong_match','good_match')) good,
                       SUM(a.stage LIKE 'interview_%') interviewing,
                       SUM(a.stage IN ('offer','onboarded')) offers, MAX(a.ai_score) top
                       FROM jobs j LEFT JOIN applications a ON a.job_id=j.id WHERE j.status='open'
                       GROUP BY j.id ORDER BY n DESC LIMIT 8""")
    to_act = db.query("""SELECT a.id, a.ai_score, a.ai_recommendation, a.ai_summary, a.stage, c.name, j.title job_title
                         FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                         WHERE a.ai_recommendation IN ('strong_match','good_match') AND a.stage IN ('new','ranked','shortlisted')
                         ORDER BY a.ai_score DESC LIMIT 6""")
    return {"k": k, "days": days, "ageing": ageing, "ageing_max": max([b["n"] for b in ageing] + [1]), "funnel": funnel, "match": match, "sources": sources, "jobs": jobs, "to_act": to_act,
            "days_max": max([d["n"] for d in days] + [1]), "funnel_max": max([n for _, n in funnel] + [1]),
            "sources_max": max([s["n"] for s in sources] + [1])}
