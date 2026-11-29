"""Live agent dashboard data (/agent/live, polled every few seconds). Read-only: it only counts what happened.

"Hours saved" is an estimate: each automated action × the minutes a recruiter would typically spend on it
(MINUTES below). It is labelled as an estimate on the page.
"""
from datetime import datetime, timedelta

from . import db, workflow as wf

# minutes of manual work each automated action replaces (rough, conservative)
MINUTES = {
    "resume_imported": 3,      # download, rename, create the candidate
    "ranked": 8,               # read a resume against the JD and score it
    "outreach_email": 5,       # write and send a personal email
    "follow_up": 3,
    "whatsapp_out": 2,         # one chat message to a candidate
    "details_collected": 6,    # calling for notice period / CTC / availability
    "interview_booked": 10,    # finding a slot, sending the invite
    "documents_requested": 5,
    "approval_reminder": 2,
    "rfa_raised": 10,
    "offer_released": 15,
}

FEED_ACTIONS = {
    "imported_from_inbox": ("📥", "Resume imported"),
    "imported_from_zoho": ("🟠", "Imported from Zoho"),
    "ranked": ("🧠", "Ranked"),
    "stage_changed": ("➡️", "Stage"),
    "whatsapp_opted_in": ("💬", "Opted in on WhatsApp"),
    "whatsapp_details_collected": ("📝", "Details collected on WhatsApp"),
    "whatsapp_slots_offered": ("📅", "Interview slots offered"),
    "whatsapp_handover": ("🙋", "Handed to a recruiter"),
    "documents_requested": ("📄", "Documents requested"),
    "document_received": ("📎", "Document received"),
    "online_search_done": ("🔎", "Online search finished"),
    "requisition_created": ("📝", "Requisition raised"),
    "follow_up_chased": ("🔁", "Follow-up sent"),
}


def _n(sql, params=()):
    r = db.one(sql, params)
    return (list(r.values())[0] if r else 0) or 0


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _counts(since):
    """Automated work since a timestamp (local time string)."""
    p = (since,)
    c = {
        "resume_imported": _n("SELECT COUNT(*) FROM activity_log WHERE action IN ('imported_from_inbox','imported_from_zoho') AND created_at >= ?", p),
        "ranked": _n("SELECT COUNT(*) FROM applications WHERE rank_status='done' AND ranked_at >= ?", p),
        "outreach_email": _n("SELECT COUNT(*) FROM emails WHERE kind='outreach' AND created_at >= ?", p),
        "follow_up": _n("SELECT COUNT(*) FROM emails WHERE kind='follow_up' AND created_at >= ?", p),
        "whatsapp_out": _n("SELECT COUNT(*) FROM wa_messages WHERE direction='out' AND created_at >= ?", p),
        "whatsapp_in": _n("SELECT COUNT(*) FROM wa_messages WHERE direction='in' AND created_at >= ?", p),
        "details_collected": _n("SELECT COUNT(*) FROM activity_log WHERE action='whatsapp_details_collected' AND created_at >= ?", p),
        "interview_booked": _n("SELECT COUNT(*) FROM interviews WHERE created_at >= ?", p),
        "documents_requested": _n("SELECT COUNT(*) FROM activity_log WHERE action IN ('documents_requested','documents_reminder_sent') AND created_at >= ?", p),
        "approval_reminder": _n("SELECT COUNT(*) FROM agent_actions WHERE kind='reminder' AND status='done' AND created_at >= ?", p),
        "rfa_raised": _n("SELECT COUNT(*) FROM rfas WHERE status != 'draft' AND created_at >= ?", p),
        "offer_released": _n("SELECT COUNT(*) FROM offers WHERE released_at >= ?", p),
    }
    c["minutes_saved"] = sum(c.get(k, 0) * m for k, m in MINUTES.items())
    return c


def _feed(limit=18):
    rows = db.query("""SELECT l.id, l.entity_type, l.entity_id, l.action, l.details, l.actor, l.created_at,
                              c.name cand, j.title job
                       FROM activity_log l
                       LEFT JOIN applications a ON l.entity_type='application' AND a.id=l.entity_id
                       LEFT JOIN candidates c ON c.id = CASE WHEN l.entity_type='candidate' THEN l.entity_id ELSE a.candidate_id END
                       LEFT JOIN jobs j ON j.id = CASE WHEN l.entity_type='job' THEN l.entity_id ELSE a.job_id END
                       WHERE l.action IN (%s) ORDER BY l.id DESC LIMIT ?""" % ",".join("?" * len(FEED_ACTIONS)),
                    tuple(FEED_ACTIONS) + (limit,))
    out = []
    for r in rows:
        icon, label = FEED_ACTIONS[r["action"]]
        text = label
        if r["action"] == "stage_changed":
            text = (r["details"] or "").split(" (")[0].replace("->", "→")
        elif r["action"] == "ranked":
            text = "Ranked" + (f" · {r['details']}" if r["details"] else "")
        who = r["cand"] or ""
        out.append({"id": f"l{r['id']}", "icon": icon, "text": text, "who": who, "job": r["job"] or "",
                    "actor": r["actor"] or "", "at": r["created_at"],
                    "agent": "Agent" in (r["actor"] or "") or "Copilot" in (r["actor"] or "") or r["actor"] in ("system", "Resume inbox folder")})
    for a in db.query("SELECT * FROM agent_actions WHERE status IN ('done','error') ORDER BY id DESC LIMIT ?", (limit,)):
        out.append({"id": f"a{a['id']}", "icon": "🤖" if a["status"] == "done" else "⚠️", "text": a["summary"], "who": "",
                    "job": "", "actor": "MITRA Agent", "at": a["created_at"], "agent": True})
    out.sort(key=lambda x: x["at"] or "", reverse=True)
    return out[:limit]


def _hourly(hours=12):
    """Agent + pipeline activity per hour for the sparkline."""
    start = datetime.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=hours - 1)
    rows = db.query("""SELECT substr(created_at,1,13) h, COUNT(*) n FROM activity_log WHERE created_at >= ?
                       GROUP BY h""", (start.strftime("%Y-%m-%d %H:%M:%S"),))
    rows += db.query("""SELECT substr(created_at,1,13) h, COUNT(*) n FROM agent_actions WHERE created_at >= ?
                        GROUP BY h""", (start.strftime("%Y-%m-%d %H:%M:%S"),))
    by = {}
    for r in rows:
        by[r["h"]] = by.get(r["h"], 0) + r["n"]
    out = []
    for i in range(hours):
        t = start + timedelta(hours=i)
        out.append({"h": t.strftime("%H:00"), "n": by.get(t.strftime("%Y-%m-%d %H"), 0)})
    return out


def stats():
    s = lambda k, d="": db.get_setting(k, d)  # noqa: E731
    on = s("agent_enabled", "0") == "1"
    interval = max(1, int(s("agent_interval_minutes", "5") or 5))
    last = s("agent_last_run", "")
    next_in = None
    if on:
        try:
            nxt = datetime.strptime(last[:19], "%Y-%m-%d %H:%M:%S") + timedelta(minutes=interval)
            next_in = max(0, int((nxt - datetime.now()).total_seconds()))
        except Exception:
            next_in = 30
    threshold = float(s("shortlist_threshold", "70") or 70)
    today = _today() + " 00:00:00"
    stage_rows = {r["stage"]: r["n"] for r in db.query(
        "SELECT a.stage, COUNT(*) n FROM applications a JOIN jobs j ON j.id=a.job_id WHERE j.status='open' GROUP BY a.stage")}
    funnel_def = [("Applied", None), ("Ranked", "ranked"), ("Shortlisted", "shortlisted"), ("Contacted", "contacted"),
                  ("Responded", "responded"), ("Interviewing", "interview_1"), ("HR discussion", "hr_discussion"),
                  ("Offer", "offer")]
    order = [k for k, _ in wf.STAGES]
    active = [k for k in order if k not in ("on_hold", "rejected", "withdrawn")]
    funnel = []
    for label, key in funnel_def:
        if key is None:
            n = sum(stage_rows.values())
        else:
            idx = active.index(key)
            n = sum(v for k, v in stage_rows.items() if k in active and active.index(k) >= idx)
        funnel.append({"label": label, "n": n})
    pend = wf.pending_for_role("ADMIN")
    oldest = max([(datetime.now() - datetime.strptime((p.get("pending_since") or p["created_at"])[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
                  for p in pend] or [0])
    today_c = _counts(today)
    total_c = _counts("0000")
    from . import inbox
    return {
        "now": db.now(),
        "agent": {"on": on, "interval_min": interval, "last_run": last, "next_run_in": next_in,
                  "whatsapp": s("agent_whatsapp", "0") == "1", "outreach": s("agent_auto_outreach", "0") == "1",
                  "inbox": s("inbox_enabled", "0") == "1", "auto_rank": s("auto_rank", "1") == "1"},
        "live": {
            "queue": _n("SELECT COUNT(*) FROM applications WHERE rank_status IN ('queued','running')"),
            "ranking_now": _n("SELECT COUNT(*) FROM applications WHERE rank_status='running'"),
            "waiting_rank": _n("SELECT COUNT(*) FROM applications WHERE rank_status='pending'"),
            "inbox_waiting": inbox.status()["waiting"],
            "strong": _n("""SELECT COUNT(*) FROM applications a JOIN jobs j ON j.id=a.job_id WHERE j.status='open'
                            AND a.ai_score >= ? AND a.stage NOT IN ('rejected','withdrawn')""", (threshold,)),
            "wa_active": _n("SELECT COUNT(*) FROM wa_conversations WHERE opted_in=1 AND opted_out=0"),
            "wa_human": _n("SELECT COUNT(*) FROM wa_conversations WHERE mode='human' AND opted_out=0"),
            "interviews_upcoming": _n("SELECT COUNT(*) FROM interviews WHERE result='scheduled' AND scheduled_at >= ?", (db.now()[:16],)),
            "approvals": len(pend), "approvals_oldest_h": round(oldest, 1),
            "needs_person": _n("SELECT COUNT(*) FROM agent_actions WHERE status='waiting' AND created_at >= ?",
                               ((datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S"),)),
            "candidates": _n("SELECT COUNT(*) FROM candidates"),
            "open_jobs": _n("SELECT COUNT(*) FROM jobs WHERE status='open'"),
        },
        "today": today_c, "total": total_c,
        "hours_saved_today": round(today_c["minutes_saved"] / 60, 1),
        "hours_saved_total": round(total_c["minutes_saved"] / 60, 1),
        "agent_actions_today": _n("SELECT COUNT(*) FROM agent_actions WHERE status='done' AND created_at >= ?", (today,)),
        "funnel": funnel, "hourly": _hourly(), "feed": _feed(), "minutes": MINUTES,
    }
