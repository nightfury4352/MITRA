"""'My desk' — the top of the dashboard, made for the person who signed in (owner, 29 Nov 2026): what is waiting for
them (approvals by type + role tasks), a few numbers that matter to their role, and what they did lately.

Roles: CEO / FINANCE (decisions + the big picture), HR (incl. the HR head: approvals + HR work), RECRUITER (candidate
work), HOD (their requisitions), PANEL (their interviews), ADMIN (everything). Read-only: nothing here changes data.
"""
from datetime import datetime, timedelta

from . import db, workflow as wf

TYPE_ICON = {"jrf": "📝", "rfa": "💼", "job_post": "📣", "candidate_hr": "🙋", "panel": "🧑‍⚖️"}


def _n(sql, p=()):
    r = db.one(sql, p)
    return (r or {}).get("n") or 0


def _greeting():
    h = datetime.now().hour
    return "Good morning" if h < 12 else ("Good afternoon" if h < 17 else "Good evening")


def approvals_by_type(user):
    """Approvals waiting for this person, grouped by type (same order as the approvals page)."""
    groups = {}
    for a in wf.pending_for_user(user):
        groups.setdefault(a["entity_type"], []).append(dict(
            a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
            link=wf.entity_link(a["entity_type"], a["entity_id"])))
    order = ["jrf", "rfa", "job_post", "panel", "candidate_hr"]
    return [{"type": t, "label": wf.APPROVAL_LABELS.get(t, t), "icon": TYPE_ICON.get(t, "✅"), "items": groups[t]}
            for t in order + [t for t in groups if t not in order] if t in groups]


def _task(icon, label, n, link, hint=""):
    return {"icon": icon, "label": label, "n": n, "link": link, "hint": hint}


def tasks(user):
    """Role work besides approvals — only the ones with something to do."""
    role = user["role"]
    today = datetime.now().strftime("%Y-%m-%d")
    week = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d 23:59")
    out = []
    if role in ("HR", "RECRUITER", "ADMIN"):
        out += [
            _task("⭐", "Good matches to shortlist", _n("SELECT COUNT(*) n FROM applications WHERE stage IN ('new','ranked') "
                                                     "AND ai_recommendation IN ('strong_match','good_match')"), "/tracker",
                  "AI rated them a strong or good match"),
            _task("💬", "Candidates who replied", _n("SELECT COUNT(*) n FROM applications WHERE stage='responded'"), "/tracker",
                  "check their details and move them on"),
            _task("⏳", "No reply for 3+ days", _n("SELECT COUNT(*) n FROM applications WHERE stage='contacted' AND "
                                                  "COALESCE(stage_changed_at, updated_at) <= datetime('now','-3 days')"),
                  "/tracker", "send a follow-up"),
            _task("📅", "Interviews today", _n("SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND "
                                               "substr(scheduled_at,1,10)=?", (today,)), "/interviews"),
            _task("📝", "Interview feedback missing", _n("SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND "
                                                         "scheduled_at < ?", (datetime.now().strftime("%Y-%m-%d %H:%M"),)),
                  "/interviews", "interviews that are over without a result"),
            _task("📂", "Documents to verify", _n("SELECT COUNT(*) n FROM candidate_documents WHERE status='received'"),
                  "/tracker", "uploaded by candidates"),
        ]
    if role in ("HR", "ADMIN"):
        out += [
            _task("🗂️", "JRF drafts to raise", _n("SELECT COUNT(*) n FROM requisitions WHERE status='submitted'"),
                  "/requisitions", "drafts with HR, not sent for approval yet"),
            _task("📣", "Job posts to review", _n("SELECT COUNT(*) n FROM jobs WHERE posting_status='review_pending'"), "/jobs"),
            _task("🎉", "Offers accepted — mark joined", _n("SELECT COUNT(*) n FROM offers WHERE status IN ('accepted','released') "
                                                            "AND accepted_at IS NOT NULL"), "/offers"),
        ]
    if role == "HOD":
        out += [
            _task("📝", "My requisitions in approval", _n("SELECT COUNT(*) n FROM requisitions WHERE status='jrf_pending' "
                                                          "AND hod_id=?", (user["id"],)), "/requisitions"),
            _task("📅", "Interviews this week", _n("SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND "
                                                   "scheduled_at BETWEEN ? AND ?", (today, week)), "/interviews"),
        ]
    if role == "PANEL":
        email = (user.get("email") or "").strip().lower()
        mine = "lower(COALESCE(panel_emails,'')) LIKE ?" if email else "1=0"
        p = (f"%{email}%",) if email else ()
        out += [
            _task("📅", "My interviews this week", _n(f"SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND {mine} "
                                                      "AND scheduled_at BETWEEN ? AND ?", p + (today, week)), "/interviews"),
            _task("📝", "My feedback to give", _n(f"SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND {mine} "
                                                  "AND scheduled_at < ?", p + (datetime.now().strftime("%Y-%m-%d %H:%M"),)),
                  "/interviews"),
        ]
    return [t for t in out if t["n"]]


def numbers(user):
    """3–4 numbers for the role (tiles)."""
    role = user["role"]
    month = datetime.now().strftime("%Y-%m-01")
    if role in ("CEO", "FINANCE"):
        return [
            {"icon": "📌", "label": "Open positions", "val": _n("SELECT COALESCE(SUM(headcount),0) n FROM requisitions WHERE status='approved'"), "link": "/pipeline"},
            {"icon": "⏳", "label": "JRFs waiting for approval", "val": _n("SELECT COUNT(*) n FROM requisitions WHERE status='jrf_pending'"), "link": "/requisitions"},
            {"icon": "💼", "label": "Offers released this month", "val": _n("SELECT COUNT(*) n FROM offers WHERE released_at >= ?", (month,)), "link": "/offers"},
            {"icon": "🤝", "label": "Joined this month", "val": _n("SELECT COUNT(*) n FROM offers WHERE status='joined' AND onboarded_at >= ?", (month,)), "link": "/reports"},
        ]
    if role == "HOD":
        return [
            {"icon": "📝", "label": "My requisitions", "val": _n("SELECT COUNT(*) n FROM requisitions WHERE hod_id=?", (user["id"],)), "link": "/requisitions"},
            {"icon": "👥", "label": "Candidates in interviews", "val": _n("SELECT COUNT(*) n FROM applications WHERE stage LIKE 'interview_%'"), "link": "/interviews"},
            {"icon": "🤝", "label": "Joined this month", "val": _n("SELECT COUNT(*) n FROM offers WHERE status='joined' AND onboarded_at >= ?", (month,)), "link": "/offers"},
        ]
    if role == "PANEL":
        return []
    return [
        {"icon": "💼", "label": "Open jobs", "val": _n("SELECT COUNT(*) n FROM jobs WHERE status='open'"), "link": "/jobs"},
        {"icon": "👥", "label": "Active candidates", "val": _n("SELECT COUNT(*) n FROM applications WHERE stage NOT IN ('rejected','withdrawn','onboarded')"), "link": "/candidates"},
        {"icon": "📅", "label": "Interviews this week", "val": _n("SELECT COUNT(*) n FROM interviews WHERE result='scheduled' AND scheduled_at BETWEEN ? AND ?",
                                                                  (datetime.now().strftime("%Y-%m-%d"), (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d 23:59"))), "link": "/interviews"},
        {"icon": "🎉", "label": "Offers this month", "val": _n("SELECT COUNT(*) n FROM offers WHERE released_at >= ?", (month,)), "link": "/offers"},
    ]


def recent(user, limit=8):
    """What this person did lately (activity log rows written under their name)."""
    return db.query("SELECT * FROM activity_log WHERE actor=? AND action NOT IN ('signed_in') ORDER BY id DESC LIMIT ?",
                    (user["name"], limit))


def desk(user):
    groups = approvals_by_type(user)
    from .access import head_roles
    heads = head_roles((user.get("email") or "").strip().lower())
    title = {"CEO": "CEO", "FINANCE": "Finance", "HR": "HR head" if "HR" in heads else "HR", "RECRUITER": "Recruiter",
             "HOD": "Hiring manager", "PANEL": "Interview panel", "ADMIN": "Admin"}.get(user["role"], user["role"])
    t = tasks(user)
    return {"greeting": _greeting(), "first": (user["name"] or "").split(" (")[0].split(" ")[0], "title": title,
            "groups": groups, "approvals": sum(len(g["items"]) for g in groups), "tasks": t,
            "todo": sum(len(g["items"]) for g in groups) + sum(x["n"] for x in t),
            "numbers": numbers(user), "recent": recent(user),
            "full": user["role"] in ("HR", "RECRUITER", "ADMIN")}
