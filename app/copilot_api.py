"""MITRA Copilot API — reusable operations for a Teams / Copilot Studio agent (REST API tool or custom connector).

Base path /api/copilot/v1. OFF by default (`copilot_api_enabled`). Every call carries:
  X-API-Key         `copilot_api_key` (Settings → LinkedIn & Microsoft)
  X-MITRA-User      the Teams user's email   — bind to System.User.Email in Copilot Studio (never AI-filled)
  X-MITRA-User-Id   the Teams user's Entra object ID — bind to System.User.Id (optional, recommended)
The caller is matched to a MITRA user (Settings → Users & access) and every operation checks that person's
permissions (app/access.py): role defaults + the exceptions in the access sheet, department scope, CTC visibility,
Finance approval limit.

Conversation design: every answer has `say` (one or two sentences to relay), short lists, at most 3
`next_actions`; actions that change data or contact candidates return a `preview` + `confirmation_token` first and
only run when called again with that token (one use, 15 minutes, same person, same request). Logged as
"Copilot (name)". OPERATIONS at the bottom drives both openapi.json and the /api-docs page.
"""
import json
import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse

from . import access, db, documents, engage, mailer, workflow as wf

router = APIRouter(prefix="/api/copilot/v1")
ACTOR_PREFIX = "Copilot"
TOKEN_MINUTES = 15
SAFE_STAGES = {"shortlisted": "Shortlisted", "on_hold": "On Hold", "rejected": "Rejected", "withdrawn": "Withdrawn"}
CTC_FIELDS = ("current_ctc", "expected_ctc", "hr_ctc")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS copilot_confirmations (
    token TEXT PRIMARY KEY,
    operation TEXT,
    target TEXT,
    params TEXT,
    user_id INTEGER,
    created_at TEXT,
    used_at TEXT
);
"""


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)


# ================================================================ plumbing
class ApiError(Exception):
    def __init__(self, status, code, say):
        self.status, self.code, self.say = status, code, say


def error_response(e: ApiError):
    return JSONResponse({"ok": False, "error": e.code, "say": e.say}, status_code=e.status)


def _out(say, data=None, next_actions=None, **extra):
    body = {"ok": True, "say": say, "data": data if data is not None else {}, "next_actions": (next_actions or [])[:3]}
    body.update(extra)
    return body


def _act(label, operation, **args):
    return {"label": label, "operation": operation, "args": args}


IDENTITY_SAY = {
    "unknown_user": "I couldn't match you to a MITRA user. Ask an admin to add your work email under Settings → Users & access.",
    "inactive": "Your MITRA access is switched off. Ask an admin if you still need it.",
    "id_mismatch": "Your Teams sign-in doesn't match the MITRA record for this email. Ask an admin to check your access.",
}


def _user(x_api_key, x_mitra_user, x_mitra_user_id=None, perm=None):
    if db.get_setting("copilot_api_enabled", "0") != "1":
        raise ApiError(403, "api_off", "The MITRA Copilot API is switched off. An admin can switch it on in "
                                       "Settings → LinkedIn & Microsoft.")
    key = db.get_setting("copilot_api_key", "")
    if not key or not secrets.compare_digest(str(x_api_key or ""), key):
        raise ApiError(401, "bad_key", "MITRA didn't accept the connection key. Check the API key in the connector.")
    u, problem = access.find_identity(x_mitra_user, x_mitra_user_id)
    if problem:
        raise ApiError(401 if problem != "inactive" else 403, problem, IDENTITY_SAY[problem])
    if perm and not access.can(u, perm):
        label = access.PERMISSIONS[perm][0]
        raise ApiError(403, "permission", f"You don't have access to “{label}”. An admin can grant it in Settings → "
                                          "Users & access.")
    return u


def _actor(u):
    return f"{ACTOR_PREFIX} ({u['name']})"


def _first(name):
    return (name or "").split(" ")[0] or "there"


def _canon(params):
    out = {}
    for k, v in (params or {}).items():
        if k == "confirmation_token" or v in (None, "", False, [], ()):
            continue
        if isinstance(v, (list, tuple)):
            v = ",".join(sorted(str(x).strip().lower() for x in v))
        out[k] = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v).strip()
    return json.dumps(out, sort_keys=True)


def _needs_confirm(u, operation, target, params, say, preview):
    token = secrets.token_urlsafe(18)
    db.insert("copilot_confirmations", {"token": token, "operation": operation, "target": str(target),
                                        "params": _canon(params), "user_id": u["id"], "created_at": db.now()})
    return _out(say + " Shall I go ahead?", {"preview": preview}, needs_confirmation=True, confirmation_token=token,
                expires_in_minutes=TOKEN_MINUTES)


def _use_token(u, operation, target, params):
    token = (params or {}).get("confirmation_token")
    if not token:
        return False
    row = db.one("SELECT * FROM copilot_confirmations WHERE token=?", (token,))
    if not row or row["used_at"] or row["user_id"] != u["id"] or row["operation"] != operation \
            or row["target"] != str(target) or row["params"] != _canon(params):
        raise ApiError(409, "bad_token", "That confirmation doesn't match this request any more. Let me prepare it again.")
    if datetime.now() - datetime.strptime(row["created_at"][:19], "%Y-%m-%d %H:%M:%S") > timedelta(minutes=TOKEN_MINUTES):
        raise ApiError(409, "expired", "That confirmation has expired (15 minutes). Let me prepare it again.")
    db.execute("UPDATE copilot_confirmations SET used_at=? WHERE token=?", (db.now(), token))
    return True


def _hours(ts):
    try:
        return round((datetime.now() - datetime.strptime((ts or "")[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1)
    except Exception:
        return None


def _why(a):
    try:
        r = json.loads(a.get("ai_result_json") or "{}")
    except Exception:
        r = {}
    return {"matched": (r.get("matched_skills") or [])[:3], "missing": (r.get("missing_skills") or [])[:2],
            "summary": a.get("ai_summary") or ""}


APP_SQL = """SELECT a.*, c.name, c.email, c.phone, c.current_title, c.current_company, c.location c_location,
                    c.total_exp, j.title job_title, j.id job_id, j.status job_status, j.department
             FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id"""


def _panel_for(u, aid):
    return bool(u.get("email")) and bool(db.one(
        "SELECT 1 FROM interviews WHERE application_id=? AND lower(COALESCE(panel_emails,'')) LIKE ?",
        (aid, f"%{u['email'].lower()}%")))


def _app_row(aid, u=None, perm="view_pipeline"):
    a = db.one(APP_SQL + " WHERE a.id=?", (aid,))
    if not a:
        raise ApiError(404, "not_found", f"I can't find application #{aid}. Try searching by the candidate's name.")
    if u is not None:
        own_panel = u["role"] == "PANEL" and _panel_for(u, aid)
        if not own_panel and (not access.can(u, perm) or not access.dept_ok(u, a["department"])):
            raise ApiError(403, "scope", f"{a['name']} isn't in your area of access.")
    return a


def _card(a, u=None):
    return {"application_id": a["id"], "name": a["name"], "job": a["job_title"], "job_id": a["job_id"],
            "score": a["ai_score"], "recommendation": a["ai_recommendation"], "stage": wf.STAGE_LABEL.get(a["stage"], a["stage"]),
            "next_step": engage.NEXT_STEP.get(a["stage"], ""), "why": _why(a)}


def _find_job(job, u):
    job = str(job or "").strip()
    if job.isdigit():
        j = db.one("SELECT * FROM jobs WHERE id=?", (int(job),))
    else:
        sql, p = access.dept_sql(u, "department")
        j = db.one("SELECT * FROM jobs WHERE status='open' AND lower(title) LIKE ?" + sql + " ORDER BY id",
                   [f"%{job.lower()}%"] + p)
    if not j or not access.dept_ok(u, j["department"]):
        raise ApiError(404, "no_job", f"I couldn't find an open job matching “{job}” in your area. Ask me to list the open jobs.")
    return j


def _threshold():
    return float(db.get_setting("shortlist_threshold", "70") or 70)


def _excluded(a, exclude):
    for x in exclude or []:
        x = str(x).strip().lower()
        if x and (x == str(a["id"]) or x in (a["name"] or "").lower()):
            return True
    return False


def _names(rows, n=5):
    names = [r["name"] for r in rows[:n]]
    more = len(rows) - n
    return ", ".join(names) + (f" and {more} more" if more > 0 else "")


# ================================================================ 0. who am I
@router.get("/me", operation_id="get_my_access")
def get_my_access(x_api_key: str = Header(None), x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id)
    perms = access.permissions(u)
    labels = [access.PERMISSIONS[k][0] for k in access.PERMISSIONS if k in perms]
    extra = []
    if u.get("departments"):
        extra.append(f"departments: {u['departments']}")
    if u.get("approval_limit_lpa"):
        extra.append(f"approval limit {u['approval_limit_lpa']:g} LPA")
    say = (f"You're set up as {wf.ROLE_LABELS.get(u['role'], u['role'])}" + (f" ({'; '.join(extra)})" if extra else "")
           + f". You can: {'; '.join(lab.split(' — ')[0].split(' (')[0].lower() for lab in labels)}.")
    return _out(say, {"name": u["name"], "role": u["role"], "permissions": sorted(perms),
                      "departments": u.get("departments") or "all", "approval_limit_lpa": u.get("approval_limit_lpa"),
                      "can_see_ctc": "see_ctc" in perms},
                [_act("What's on my plate?", "get_briefing")])


# ================================================================ 1. briefing
@router.get("/briefing", operation_id="get_briefing")
def get_briefing(x_api_key: str = Header(None), x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "briefing")
    dsql, dp = access.dept_sql(u)
    approvals = []
    if access.can(u, "decide_approval"):
        for p in wf.pending_for_role(u["role"]):
            approvals.append(dict(id=p["id"], what=wf.describe_entity(p["entity_type"], p["entity_id"]),
                                  type=wf.APPROVAL_LABELS.get(p["entity_type"]), level=p["level"],
                                  waiting_hours=_hours(p.get("pending_since") or p.get("created_at"))))
        approvals.sort(key=lambda x: -(x["waiting_hours"] or 0))
    matches = []
    if access.can(u, "view_pipeline"):
        matches = db.query(APP_SQL + " WHERE j.status='open' AND a.stage='ranked' AND a.ai_score >= ?" + dsql
                           + " ORDER BY a.ai_score DESC", [_threshold()] + dp)
    today = datetime.now().strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    isql, ip = (" AND lower(COALESCE(i.panel_emails,'')) LIKE ?", [f"%{(u['email'] or '').lower()}%"]) \
        if u["role"] == "PANEL" else (dsql, dp)
    interviews = db.query("""SELECT i.*, c.name, j.title job_title, a.id aid FROM interviews i
                             JOIN applications a ON a.id=i.application_id JOIN candidates c ON c.id=a.candidate_id
                             JOIN jobs j ON j.id=a.job_id WHERE i.result='scheduled' AND substr(i.scheduled_at,1,10) IN (?,?)"""
                          + isql + " ORDER BY i.scheduled_at", [today, tomorrow] + ip)
    waiting_reply = 0
    if access.can(u, "chase_no_reply"):
        waiting_reply = db.one("""SELECT COUNT(*) n FROM applications a JOIN jobs j ON j.id=a.job_id WHERE a.stage='contacted'
                                  AND COALESCE(a.stage_changed_at, a.updated_at) <= datetime('now','-3 days','localtime')"""
                               + dsql, dp)["n"]
    moved = db.one("""SELECT COUNT(*) n FROM activity_log WHERE action='stage_changed'
                      AND created_at >= datetime('now','-1 day','localtime')""")["n"]
    parts = []
    if approvals:
        parts.append(f"{len(approvals)} approval{'s' if len(approvals) > 1 else ''} waiting for you"
                     + (f" (oldest {approvals[0]['waiting_hours']:.0f} h)" if approvals[0]["waiting_hours"] else ""))
    if matches:
        parts.append(f"{len(matches)} strong match{'es' if len(matches) > 1 else ''} not contacted yet")
    if interviews:
        n_today = sum(i["scheduled_at"].startswith(today) for i in interviews)
        parts.append(f"{n_today} interview{'s' if n_today != 1 else ''} today" if n_today else
                     f"{len(interviews)} interview{'s' if len(interviews) > 1 else ''} tomorrow")
    if waiting_reply:
        parts.append(f"{waiting_reply} candidate{'s' if waiting_reply > 1 else ''} waiting 3+ days for a follow-up")
    say = f"Hi {_first(u['name'])}! " + ("Here's what needs you: " + "; ".join(parts) + "." if parts else "Nothing urgent right now.")
    if moved:
        say += f" Good progress: {moved} candidate move{'s' if moved > 1 else ''} in the last 24 h."
    nxt = []
    if approvals:
        nxt.append(_act(f"Review: {approvals[0]['what']}", "decide_approval", approval_id=approvals[0]["id"]))
    if matches and access.can(u, "reach_out"):
        nxt.append(_act(f"Reach out to the top matches for {matches[0]['job_title']}", "reach_out_top", job=str(matches[0]["job_id"])))
    if waiting_reply:
        nxt.append(_act("Chase everyone who hasn't replied", "chase_no_reply"))
    return _out(say, {"user": {"name": u["name"], "role": u["role"]}, "approvals": approvals[:5],
                      "strong_matches": [_card(m) for m in matches[:5]], "more_matches": max(0, len(matches) - 5),
                      "interviews": [{"application_id": i["aid"], "name": i["name"], "job": i["job_title"],
                                      "round": i["round"], "at": i["scheduled_at"], "mode": i["mode"]} for i in interviews[:5]],
                      "waiting_for_follow_up": waiting_reply}, nxt)


# ================================================================ 2-5. look-ups
@router.get("/jobs", operation_id="find_jobs")
def find_jobs(q: str = "", x_api_key: str = Header(None), x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "view_pipeline")
    dsql, dp = access.dept_sql(u)
    rows = db.query("""SELECT j.id, j.title, j.location, j.department, j.posting_status,
                         COUNT(a.id) applicants, COALESCE(SUM(a.rank_status='done'),0) ranked,
                         COALESCE(SUM(a.ai_score >= ?),0) strong, COALESCE(SUM(a.stage LIKE 'interview_%'),0) interviewing,
                         COALESCE(SUM(a.stage IN ('offer','onboarded')),0) offers
                       FROM jobs j LEFT JOIN applications a ON a.job_id=j.id
                       WHERE j.status='open' AND lower(j.title) LIKE ?""" + dsql + " GROUP BY j.id ORDER BY j.id",
                    [_threshold(), f"%{q.strip().lower()}%"] + dp)
    if not rows:
        return _out(f"No open jobs match “{q}”." if q else "There are no open jobs in your area right now.")
    top = sorted(rows, key=lambda r: -(r["strong"] or 0))[0]
    say = f"{len(rows)} open job{'s' if len(rows) > 1 else ''}" + (
        f". {top['title']} has the most strong matches ({top['strong']})." if top["strong"] else ".")
    return _out(say, {"jobs": rows[:10], "more": max(0, len(rows) - 10)},
                [_act(f"Top candidates for {top['title']}", "get_top_candidates", job=str(top["id"]))])


@router.get("/jobs/top-candidates", operation_id="get_top_candidates")
def get_top_candidates(job: str, limit: int = 5, include_contacted: bool = False, x_api_key: str = Header(None),
                       x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "view_pipeline")
    j = _find_job(job, u)
    stages = "('new','ranked','shortlisted','contacted','responded')" if include_contacted else "('ranked','shortlisted')"
    rows = db.query(APP_SQL + f" WHERE a.job_id=? AND a.rank_status='done' AND a.stage IN {stages} ORDER BY a.ai_score DESC",
                    (j["id"],))
    waiting = db.one("SELECT COUNT(*) n FROM applications WHERE job_id=? AND rank_status IN ('pending','queued','running')",
                     (j["id"],))["n"]
    limit = max(1, min(10, limit))
    if not rows:
        return _out(f"No ranked candidates waiting for {j['title']} yet"
                    + (f" — {waiting} resume(s) are still being ranked." if waiting else "."),
                    {"job": {"id": j["id"], "title": j["title"]}, "candidates": []},
                    [_act(f"Find people online for {j['title']}", "source_candidates", job=str(j["id"]))])
    cards = [_card(r) for r in rows[:limit]]
    say = f"Top for {j['title']}: " + ", ".join(f"{c['name']} ({c['score']:.0f})" for c in cards[:3]) + "."
    if cards[0]["why"]["matched"]:
        say += f" {_first(cards[0]['name'])} stands out for {', '.join(cards[0]['why']['matched'][:2])}."
    if waiting:
        say += f" {waiting} more resume(s) are still being ranked."
    nxt = [_act(f"Reach out to the top {min(len(cards), 5)}", "reach_out_top", job=str(j["id"]), count=min(len(cards), 5)),
           _act(f"Full profile of {cards[0]['name']}", "get_candidate", application_id=cards[0]["application_id"])]
    return _out(say, {"job": {"id": j["id"], "title": j["title"]}, "candidates": cards, "more": max(0, len(rows) - limit)}, nxt)


@router.get("/candidates", operation_id="find_candidates")
def find_candidates(q: str, limit: int = 5, x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                    x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "view_pipeline")
    like = f"%{q.strip().lower()}%"
    dsql, dp = access.dept_sql(u)
    rows = db.query(APP_SQL + """ WHERE (lower(c.name) LIKE ? OR lower(COALESCE(c.email,'')) LIKE ?
                      OR lower(COALESCE(c.current_title,'')) LIKE ? OR lower(COALESCE(c.resume_text,'')) LIKE ?)""" + dsql
                    + " ORDER BY (lower(c.name) LIKE ?) DESC, a.ai_score DESC", [like, like, like, like] + dp + [like])
    limit = max(1, min(10, limit))
    if not rows:
        return _out(f"No one in your area matches “{q}”.")
    cards = [_card(r) for r in rows[:limit]]
    if len(rows) == 1:
        say = f"Found {cards[0]['name']} — {cards[0]['job']}, {cards[0]['stage']}. Next: {cards[0]['next_step']}."
    else:
        say = f"{len(rows)} matches for “{q}”: " + ", ".join(f"{c['name']} ({c['job']})" for c in cards[:3]) + "."
    return _out(say, {"candidates": cards, "more": max(0, len(rows) - limit)},
                [_act(f"Open {cards[0]['name']}", "get_candidate", application_id=cards[0]["application_id"])])


@router.get("/applications/{application_id}", operation_id="get_candidate")
def get_candidate(application_id: int, x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                  x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id)
    a = _app_row(application_id, u)
    from . import whatsapp
    ivs = db.query("SELECT id, round, scheduled_at, mode, result, rating FROM interviews WHERE application_id=? ORDER BY round",
                   (application_id,))
    events = db.query("SELECT action, details, actor, created_at FROM activity_log WHERE entity_type='application' "
                      "AND entity_id=? ORDER BY id DESC LIMIT 5", (application_id,))
    pend = db.one("SELECT * FROM approvals WHERE entity_id=? AND entity_type IN ('candidate_hr','panel','rfa') "
                  "AND status='pending'", (application_id,))
    card = _card(a)
    data = dict(card, current_title=a["current_title"], current_company=a["current_company"], location=a["c_location"],
                experience_years=a["total_exp"], email=a["email"], notice_period_days=a["notice_period_days"],
                interviews=ivs, recent_activity=events, whatsapp=whatsapp.status(application_id).get("label"),
                pending_approval=(f"{wf.APPROVAL_LABELS.get(pend['entity_type'])} — waiting for {pend['approver_role']}"
                                  if pend else None),
                link=f"{db.get_setting('public_base_url')}/applications/{application_id}")
    if access.can(u, "see_ctc"):
        data.update({k: a[k] for k in CTC_FIELDS})
    if a["stage"] == "hr_discussion":
        data["documents"] = documents.summary(application_id)
    say = f"{a['name']} — {a['job_title']}, {card['stage']}"
    if a["ai_score"] is not None:
        say += f", score {a['ai_score']:.0f}"
        if card["why"]["matched"]:
            say += f" (strong in {', '.join(card['why']['matched'][:2])}"
            say += f"; gap: {card['why']['missing'][0]})" if card["why"]["missing"] else ")"
    say += f". Next: {card['next_step']}." if card["next_step"] else "."
    nxt = []
    if a["stage"] in ("ranked", "shortlisted") and access.can(u, "reach_out"):
        nxt.append(_act("Reach out", "reach_out", application_id=application_id))
    if any(i["result"] == "scheduled" for i in ivs) and access.can(u, "record_interview_result"):
        nxt.append(_act("Record the interview result", "record_interview_result", application_id=application_id))
    if a["stage"] == "hr_discussion" and access.can(u, "selection_terms"):
        nxt.append(_act("Record the agreed offer terms", "selection_terms", application_id=application_id))
    if a["stage"] not in ("rejected", "withdrawn", "onboarded") and access.can(u, "update_stage"):
        nxt.append(_act("Put on hold or reject", "update_stage", application_id=application_id))
    return _out(say, data, nxt)


# ================================================================ 6. raise a requisition
@router.post("/requisitions", operation_id="raise_requisition")
def raise_requisition(body: dict = Body(default={}), x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                      x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "raise_requisition")
    title = (body.get("title") or "").strip()
    if not title:
        raise ApiError(400, "title", "Which role do you need? For example: 2 Java developers in Bangalore, 4-7 years.")
    dept = (body.get("department") or "").strip() or (access.departments(u)[0].title() if access.departments(u) else "")
    if not access.dept_ok(u, dept):
        raise ApiError(403, "scope", f"You can raise requisitions for {u.get('departments')} only.")
    fields = {"title": title, "department": dept, "headcount": int(body.get("headcount") or 1),
              "location": (body.get("location") or "").strip(), "min_exp": float(body.get("min_exp") or 0),
              "max_exp": float(body.get("max_exp") or 0), "must_have_skills": (body.get("must_have_skills") or "").strip(),
              "nice_to_have_skills": (body.get("nice_to_have_skills") or "").strip(),
              "justification": (body.get("justification") or "").strip(), "mpp_code": (body.get("mpp_code") or "").strip()}
    missing = [lab for k, lab in (("mpp_code", "MPP code"), ("must_have_skills", "must-have skills"),
                                  ("location", "location")) if not fields[k]]
    params = dict(fields, confirmation_token=body.get("confirmation_token"))
    if not _use_token(u, "raise_requisition", "new", params):
        say = (f"I'll raise a requisition for {fields['headcount']} × {title}"
               + (f" in {fields['location']}" if fields["location"] else "") + " and send it to HR.")
        if missing:
            say += f" Still missing: {', '.join(missing)}" + (" — HR needs the MPP code before the JRF can start."
                                                              if "MPP code" in missing else ".")
        return _needs_confirm(u, "raise_requisition", "new", params, say,
                              dict(fields, missing=missing, after="The JRF goes HR → Finance → CEO; the MITRA Agent "
                                                                  "raises it automatically once the MPP code is there."))
    rid = db.insert("requisitions", dict(fields, hod_id=u["id"], status="submitted"))
    db.log("jrf", rid, "requisition_created", "via Copilot", _actor(u))
    return _out(f"Requisition #{rid} for {title} is with HR."
                + (" Next: the JRF goes HR → Finance → CEO." if not missing else f" HR will add the {', '.join(missing)}."),
                {"requisition_id": rid, "link": f"{db.get_setting('public_base_url')}/requisitions/{rid}"},
                [_act("What's on my plate?", "get_briefing")])


# ================================================================ 7. publish a job
@router.post("/jobs/{job_id}/publish", operation_id="publish_job")
def publish_job(job_id: int, body: dict = Body(default={}), x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "publish_job")
    j = _find_job(str(job_id), u)
    from . import flows, inbox, ranking
    if j["posting_status"] in ("approved", "posted"):
        return _out(f"{j['title']} is already published" + (f": {j['linkedin_url']}" if j.get("linkedin_url") else ".") )
    params = {"confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "publish_job", job_id, params):
        text = j["linkedin_post_text"]
        if not text:
            try:
                text = ranking.draft_linkedin_post(j)
                db.update("jobs", job_id, {"linkedin_post_text": text})
            except Exception as e:
                raise ApiError(502, "draft_failed", f"I couldn't draft the LinkedIn post: {e}")
        linked = bool(flows.url_for("job_post.approved"))
        return _needs_confirm(u, "publish_job", job_id, params,
                              f"I'll publish {j['title']}" + (" to LinkedIn" if linked else "")
                              + " with this post" + ("" if linked else " (the LinkedIn flow isn't set up yet, so it's "
                                                                        "approved in MITRA and you post it yourself)") + ".",
                              {"post": text, "linkedin_flow": linked,
                               "after": "The job's resume inbox folder is ready; new resumes are ranked as they arrive."})
    wf.submit_job_post_for_review(job_id, _actor(u))
    ap = db.one("SELECT * FROM approvals WHERE entity_type='job_post' AND entity_id=? AND status='pending'", (job_id,))
    if ap and access.can(u, "decide_approval") and u["role"] in (ap["approver_role"], "ADMIN"):
        wf.decide(ap["id"], "approve", "Published via Copilot", _actor(u), u["role"], approver=u)
        state = "published"
    else:
        state = "sent for review"
    try:
        inbox.ensure_folders()
    except OSError:
        pass
    return _out(f"{j['title']} is {state}." + (" LinkedIn posting has been triggered." if state == "published"
                                               and flows.url_for("job_post.approved") else ""),
                {"job_id": job_id, "posting_status": db.one("SELECT posting_status FROM jobs WHERE id=?", (job_id,))["posting_status"]},
                [_act(f"Find people online for {j['title']}", "source_candidates", job=str(job_id))])


# ================================================================ 8. find candidates online
@router.post("/jobs/{job_id}/source", operation_id="source_candidates")
def source_candidates(job_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                      x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "source_candidates")
    j = _find_job(str(job_id), u)
    from . import ranking, sourcing
    ok, why = sourcing.ready()
    if not ok:
        raise ApiError(409, "not_ready", why)
    if db.one("SELECT 1 FROM source_searches WHERE job_id=? AND status='running'", (job_id,)):
        return _out(f"A search for {j['title']} is already running. Ask me for the results in a few minutes.", {},
                    [_act("Show the search results", "get_search_results", job_id=job_id)])
    n = max(5, min(30, int(body.get("max_results") or 15)))
    add_min = body.get("auto_add_min_score")
    add_min = _threshold() if add_min in (None, "") else float(add_min)
    sourcing.start_search(job_id, (body.get("instructions") or "").strip(), n, _actor(u), auto_add_min=add_min or None)
    slow = sourcing.engine() == "ollama" and ranking.engine() == "local"
    return _out(f"Searching the web for up to {n} people for {j['title']} ({sourcing.engine_label()}). "
                + (f"Anyone scoring {add_min:.0f}+ is added to the job and ranked. " if add_min else "")
                + f"It takes about {'5–10' if slow else '1–3'} minutes — ask me for the results then.",
                {"job_id": job_id, "engine": sourcing.engine_label()},
                [_act("Show the search results", "get_search_results", job_id=job_id)])


@router.get("/jobs/{job_id}/source", operation_id="get_search_results")
def get_search_results(job_id: int, x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                       x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "view_pipeline")
    j = _find_job(str(job_id), u)
    s = db.one("SELECT * FROM source_searches WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,))
    if not s:
        return _out(f"No online search has been run for {j['title']} yet.", {},
                    [_act("Search now", "source_candidates", job_id=job_id)])
    if s["status"] == "running":
        return _out(f"Still searching for {j['title']} (started {s['created_at'][11:16]}). Try again in a minute or two.")
    if s["status"] == "error":
        return _out(f"The last search for {j['title']} failed: {s['error']}")
    leads = db.query("SELECT * FROM sourced_leads WHERE search_id=? ORDER BY match_score DESC", (s["id"],))
    added = [x for x in leads if x["status"] == "added"]
    say = (f"The search for {j['title']} found {len(leads)} people"
           + (f"; {len(added)} strong ones were added to the job and are being ranked" if added else "") + ".")
    if leads:
        say += " Best: " + ", ".join(f"{x['name']} ({x['match_score']})" for x in leads[:3]) + "."
    return _out(say, {"search_id": s["id"], "leads": [{k: x[k] for k in ("id", "name", "headline", "location", "profile_url",
                                                                         "match_score", "match_reasons", "status", "application_id")}
                                                        for x in leads[:10]]},
                [_act(f"Top candidates for {j['title']}", "get_top_candidates", job=str(job_id))])


# ================================================================ 9-10. reach out (one / top N)
def _reach_out_one(u, a, whatsapp_too):
    subject, text = engage.render_template("outreach", a["id"], u["name"].split(" (")[0])
    if a["stage"] in ("new", "ranked"):
        wf.move_stage(a["id"], "shortlisted", _actor(u))
    status, err = engage.send_email(a["id"], a["email"], subject, text, mailer.default_channel(), "outreach", _actor(u))
    if status == "failed":
        return status, f"email failed ({err})"
    wf.move_stage(a["id"], "contacted", _actor(u))
    wa = ""
    if whatsapp_too and a["phone"]:
        from . import whatsapp
        ok, msg = whatsapp.set_consent(a["id"], a["phone"], True, _actor(u))
        wa = "; WhatsApp opt-in queued" if ok else f"; WhatsApp skipped ({msg})"
    return status, f"email {status}{wa}"


@router.post("/applications/{application_id}/reach-out", operation_id="reach_out")
def reach_out(application_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
              x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "reach_out")
    a = _app_row(application_id, u, "reach_out")
    whatsapp_too = bool(body.get("whatsapp"))
    if a["stage"] not in ("new", "ranked", "shortlisted", "contacted"):
        raise ApiError(409, "stage", f"{a['name']} is already at {wf.STAGE_LABEL.get(a['stage'])} — outreach is for new candidates.")
    if not a["email"]:
        raise ApiError(409, "no_email", f"{a['name']} has no email address on file. Add it on the candidate page first.")
    already = db.one("SELECT created_at FROM emails WHERE application_id=? AND kind='outreach' ORDER BY id DESC LIMIT 1",
                     (application_id,))
    params = {"whatsapp": whatsapp_too, "confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "reach_out", application_id, params):
        subject, text = engage.render_template("outreach", application_id, u["name"].split(" (")[0])
        note = f" Heads-up: an outreach email already went out on {already['created_at'][:10]}." if already else ""
        wa_note = (" and send the WhatsApp opt-in to " + a["phone"]) if whatsapp_too and a["phone"] else ""
        return _needs_confirm(u, "reach_out", application_id, params,
                              f"I'll email {a['name']} ({a['email']}) about {a['job_title']}{wa_note}.{note}",
                              {"to": a["email"], "subject": subject, "body": text, "whatsapp": bool(whatsapp_too and a["phone"]),
                               "after": "They move to Contacted; the WhatsApp bot collects their details once they opt in."})
    status, note = _reach_out_one(u, a, whatsapp_too)
    if status == "failed":
        raise ApiError(502, "email_failed", f"The email to {a['name']} didn't go out: {note}. Nothing else was changed.")
    return _out(f"Done — {a['name']}: {note}. They're now Contacted.", {"application_id": application_id, "email_status": status},
                [_act("Reach out to more top candidates", "reach_out_top", job=str(a["job_id"]))])


@router.post("/jobs/{job_id}/reach-out-top", operation_id="reach_out_top")
def reach_out_top(job_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                  x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "reach_out")
    j = _find_job(str(job_id), u)
    count = max(1, min(20, int(body.get("count") or 5)))
    min_score = float(body.get("min_score") or _threshold())
    whatsapp_too = bool(body.get("whatsapp", True))
    exclude = body.get("exclude") or []
    if isinstance(exclude, str):
        exclude = [x for x in exclude.split(",") if x.strip()]
    rows = db.query(APP_SQL + """ WHERE a.job_id=? AND a.rank_status='done' AND a.ai_score >= ? AND a.stage IN ('ranked','shortlisted')
                      AND NOT EXISTS (SELECT 1 FROM emails e WHERE e.application_id=a.id AND e.kind='outreach')
                      ORDER BY a.ai_score DESC""", (job_id, min_score))
    no_mail = [r for r in rows if not r["email"]]
    pick = [r for r in rows if r["email"] and not _excluded(r, exclude)][:count]
    if not pick:
        return _out(f"Nobody left to contact for {j['title']} at {min_score:.0f}+"
                    + (f" ({len(no_mail)} strong match(es) have no email address)" if no_mail else "") + ".", {},
                    [_act(f"Find people online for {j['title']}", "source_candidates", job_id=job_id)])
    params = {"count": count, "min_score": min_score, "whatsapp": whatsapp_too, "exclude": exclude,
              "confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "reach_out_top", job_id, params):
        subject, text = engage.render_template("outreach", pick[0]["id"], u["name"].split(" (")[0])
        return _needs_confirm(u, "reach_out_top", job_id, params,
                              f"I'll email {len(pick)} people for {j['title']}: "
                              + ", ".join(f"{r['name']} ({r['ai_score']:.0f})" for r in pick)
                              + (" — and start WhatsApp with those who have a number" if whatsapp_too else "")
                              + ". You can leave anyone out.",
                              {"candidates": [{"application_id": r["id"], "name": r["name"], "score": r["ai_score"],
                                               "email": r["email"], "whatsapp": bool(whatsapp_too and r["phone"])} for r in pick],
                               "sample_email": {"subject": subject, "body": text},
                               "skipped_no_email": [r["name"] for r in no_mail]})
    results = []
    for r in pick:
        status, note = _reach_out_one(u, r, whatsapp_too)
        results.append({"application_id": r["id"], "name": r["name"], "result": note})
    ok = [x for x in results if not x["result"].startswith("email failed")]
    return _out(f"Done — contacted {len(ok)} of {len(pick)} for {j['title']}." + (
        " The WhatsApp bot takes over once they reply YES." if whatsapp_too else ""), {"results": results},
                [_act("What's on my plate?", "get_briefing")])


# ================================================================ 11. chase no-replies
@router.post("/follow-ups", operation_id="chase_no_reply")
def chase_no_reply(body: dict = Body(default={}), x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                   x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "chase_no_reply")
    days = max(1, int(body.get("days") or 3))
    whatsapp_too = bool(body.get("whatsapp", True))
    exclude = body.get("exclude") or []
    if isinstance(exclude, str):
        exclude = [x for x in exclude.split(",") if x.strip()]
    job = body.get("job")
    jsql, jp = ("", [])
    if job not in (None, ""):
        j = _find_job(str(job), u)
        jsql, jp = " AND a.job_id=?", [j["id"]]
    dsql, dp = access.dept_sql(u)
    rows = db.query(APP_SQL + """ WHERE a.stage='contacted' AND j.status='open'
                      AND COALESCE(a.stage_changed_at, a.updated_at) <= datetime('now', ?, 'localtime')
                      AND (SELECT COUNT(*) FROM emails e WHERE e.application_id=a.id AND e.kind='follow_up') < 2
                      AND NOT EXISTS (SELECT 1 FROM emails e WHERE e.application_id=a.id AND e.kind='follow_up'
                                      AND e.created_at > datetime('now', ?, 'localtime'))""" + jsql + dsql
                    + " ORDER BY a.stage_changed_at LIMIT 20", [f"-{days} days", f"-{days} days"] + jp + dp)
    pick = [r for r in rows if r["email"] and not _excluded(r, exclude)]
    if not pick:
        return _out(f"Nobody is waiting more than {days} days for a follow-up. 👍")
    params = {"days": days, "whatsapp": whatsapp_too, "exclude": exclude, "job": job, "confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "chase_no_reply", "all", params):
        subject, text = engage.render_template("follow_up", pick[0]["id"], u["name"].split(" (")[0])
        return _needs_confirm(u, "chase_no_reply", "all", params,
                              f"{len(pick)} candidate(s) haven't replied in {days}+ days: {_names(pick)}. I'll send each a "
                              "follow-up email" + (" and a WhatsApp nudge where they've opted in" if whatsapp_too else "") + ".",
                              {"candidates": [{"application_id": r["id"], "name": r["name"], "job": r["job_title"],
                                               "contacted": (r["stage_changed_at"] or "")[:10]} for r in pick],
                               "sample_email": {"subject": subject, "body": text}})
    from . import whatsapp
    results = []
    for r in pick:
        subject, text = engage.render_template("follow_up", r["id"], u["name"].split(" (")[0])
        status, err = engage.send_email(r["id"], r["email"], subject, text, mailer.default_channel(), "follow_up", _actor(u))
        note = f"email {status}" + (f" ({err})" if err else "")
        conv = whatsapp.conversation(r["id"])
        if whatsapp_too and conv and conv["opted_in"] and not conv["opted_out"]:
            ok, msg = whatsapp._say(r["id"], f"Hi {_first(r['name'])}, just checking in about the {r['job_title']} role "
                                             "— are you still interested? A quick reply here is enough.", _actor(u))
            note += "; WhatsApp nudge sent" if ok else f"; WhatsApp: {msg}"
        db.log("application", r["id"], "follow_up_chased", note, _actor(u))
        results.append({"application_id": r["id"], "name": r["name"], "result": note})
    return _out(f"Followed up with {len(results)} candidate(s). Replies will show up on their pages.", {"results": results},
                [_act("What's on my plate?", "get_briefing")])


# ================================================================ 12-13. interviews (one / a whole round)
@router.post("/applications/{application_id}/interview", operation_id="schedule_interview")
def schedule_interview(application_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                       x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "schedule_interviews")
    a = _app_row(application_id, u, "schedule_interviews")
    from . import whatsapp
    if a["stage"] in ("rejected", "withdrawn", "onboarded", "offer", "rfa", "hr_discussion"):
        raise ApiError(409, "stage", f"{a['name']} is at {wf.STAGE_LABEL.get(a['stage'])}, so there's no interview to book.")
    if db.one("SELECT 1 FROM interviews WHERE application_id=? AND result='scheduled'", (application_id,)):
        raise ApiError(409, "already", f"{a['name']} already has an interview booked. Reschedule it on the candidate page.")
    rnd = int(body.get("round") or engage.next_round(application_id))
    when = (body.get("when") or "").replace("T", " ").strip()[:16]
    if not when:
        slots = whatsapp.free_slots(n=3)
        if not slots:
            return _out("I couldn't find a free slot in the next weeks. Check the slot times on the Agent page.")
        labels = [whatsapp._slot_label(s) for s in slots]
        return _out(f"Round {rnd} for {a['name']}: I can do " + ", ".join(labels[:-1]) + f" or {labels[-1]}. Which one?",
                    {"round": rnd, "slots": [{"when": s, "label": lab} for s, lab in zip(slots, labels)]},
                    [_act(f"Book {lab}", "schedule_interview", application_id=application_id, when=s) for s, lab in zip(slots, labels)])
    dt = engage._parse_dt(when)
    if not dt or dt < datetime.now():
        raise ApiError(400, "when", "Give a future date and time like 2026-11-25 15:00.")
    params = {k: body.get(k) for k in ("round", "mode", "panel_emails", "meeting_link", "confirmation_token")}
    params["when"] = when
    if not _use_token(u, "schedule_interview", application_id, params):
        clash = any(engage._parse_dt(r["scheduled_at"]) and abs((engage._parse_dt(r["scheduled_at"]) - dt).total_seconds()) < 2700
                    for r in db.query("SELECT scheduled_at FROM interviews WHERE result='scheduled'"))
        return _needs_confirm(u, "schedule_interview", application_id, params,
                              f"I'll book round {rnd} for {a['name']} on {whatsapp._slot_label(when)}"
                              + (" and email them a calendar invite" if a["email"] else "")
                              + (". Note: another interview is booked close to that time" if clash else "") + ".",
                              {"round": rnd, "when": when, "mode": body.get("mode") or "online",
                               "panel_emails": body.get("panel_emails") or "", "invite_to_candidate": bool(a["email"])})
    iid = _book(u, a, rnd, when, body)
    return _out(f"Booked ✅ Round {rnd} with {a['name']} on {whatsapp._slot_label(when)}."
                + (" The invite is on its way." if a["email"] else " They have no email, so tell them yourself."),
                {"interview_id": iid}, [_act(f"Open {a['name']}", "get_candidate", application_id=application_id)])


def _book(u, a, rnd, when, body=None):
    body = body or {}
    data = {"round": rnd, "scheduled_at": when, "duration_min": int(db.get_setting("wa_interview_minutes", "45") or 45),
            "mode": body.get("mode") or "online", "meeting_link": body.get("meeting_link") or db.get_setting("wa_meeting_link", ""),
            "panel_names": "", "panel_emails": body.get("panel_emails") or "", "notes": f"Booked via {_actor(u)}",
            "notify_candidate": bool(a["email"]), "notify_panel": bool(body.get("panel_emails")),
            "channel": mailer.default_channel()}
    iid, _ = engage.schedule(a["id"], data, _actor(u), u["name"])
    return iid


@router.post("/jobs/{job_id}/schedule-round", operation_id="schedule_round")
def schedule_round(job_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                   x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    """Everyone in the job who is ready for their next interview: WhatsApp candidates pick a slot themselves,
    the others are booked into the next free slots."""
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "schedule_interviews")
    j = _find_job(str(job_id), u)
    from . import whatsapp
    exclude = body.get("exclude") or []
    if isinstance(exclude, str):
        exclude = [x for x in exclude.split(",") if x.strip()]
    rows = db.query(APP_SQL + " WHERE a.job_id=? AND a.stage LIKE 'interview_%' ORDER BY a.ai_score DESC", (job_id,))
    ready = [r for r in rows if whatsapp._needs_slots(r["id"], r) and not _excluded(r, exclude)]
    before = db.one("""SELECT COUNT(*) n FROM applications WHERE job_id=? AND stage IN
                       ('shortlisted','contacted','responded','hr_approval','screening','panel_review')""", (job_id,))["n"]
    if not ready:
        return _out(f"Nobody in {j['title']} is waiting for an interview slot right now"
                    + (f" — {before} candidate(s) are still before interviews (reply, HR approval, screening or panel review)." if before else "."))
    on_wa = [r for r in ready if (whatsapp.conversation(r["id"]) or {}).get("opted_in") and not (whatsapp.conversation(r["id"]) or {}).get("opted_out")]
    direct = [r for r in ready if r not in on_wa]
    slots = whatsapp.free_slots(n=len(direct)) if direct else []
    plan = [{"application_id": r["id"], "name": r["name"], "round": engage.next_round(r["id"]),
             "how": "picks a slot on WhatsApp"} for r in on_wa]
    plan += [{"application_id": r["id"], "name": r["name"], "round": engage.next_round(r["id"]),
              "how": f"booked {whatsapp._slot_label(slots[k])}" if k < len(slots) else "no free slot — book manually"}
             for k, r in enumerate(direct)]
    params = {"exclude": exclude, "confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "schedule_round", job_id, params):
        say = f"{len(ready)} candidate(s) in {j['title']} are ready for their next interview."
        if on_wa:
            say += f" {len(on_wa)} will get 3 slots on WhatsApp and book themselves."
        if direct:
            say += f" I'll book {min(len(direct), len(slots))} directly into the next free slots and email the invites."
        if before:
            say += f" ({before} are still before interviews, so not included.)"
        return _needs_confirm(u, "schedule_round", job_id, params, say, {"plan": plan})
    results = []
    for r in on_wa:
        ok, msg = whatsapp._offer_slots(r["id"], whatsapp._app(r["id"]))
        results.append({"name": r["name"], "result": "slots offered on WhatsApp" if ok else f"WhatsApp: {msg}"})
    fresh = whatsapp.free_slots(n=len(direct)) if direct else []
    for k, r in enumerate(direct):
        if k >= len(fresh):
            results.append({"name": r["name"], "result": "no free slot — book manually"})
            continue
        _book(u, r, engage.next_round(r["id"]), fresh[k])
        results.append({"name": r["name"], "result": f"booked {whatsapp._slot_label(fresh[k])}"})
    return _out(f"Done for {j['title']}: " + "; ".join(f"{x['name']} — {x['result']}" for x in results[:5])
                + ("…" if len(results) > 5 else "") + ".", {"results": results},
                [_act("What's on my plate?", "get_briefing")])


# ================================================================ 14. interview result
@router.post("/applications/{application_id}/interview-result", operation_id="record_interview_result")
def record_interview_result(application_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                            x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "record_interview_result")
    a = _app_row(application_id, u, "record_interview_result")
    result = (body.get("result") or "").strip().lower().replace(" ", "_").replace("-", "_")
    result = {"pass": "passed", "fail": "failed", "noshow": "no_show"}.get(result, result)
    if result not in ("passed", "failed", "no_show"):
        raise ApiError(400, "result", f"How did {a['name']} do — passed, failed or no-show?")
    rating = body.get("rating")
    if rating not in (None, ""):
        rating = int(rating)
        if not 1 <= rating <= 5:
            raise ApiError(400, "rating", "Rating is 1 to 5.")
    rnd = body.get("round")
    iv = db.one("SELECT * FROM interviews WHERE application_id=? AND " + ("round=? " if rnd else "result='scheduled' ")
                + "ORDER BY id DESC LIMIT 1", (application_id, int(rnd)) if rnd else (application_id,))
    if not iv:
        raise ApiError(409, "no_interview", f"{a['name']} has no booked interview to record. Schedule one first.")
    if u["role"] == "PANEL" and (u["email"] or "").lower() not in (iv["panel_emails"] or "").lower():
        raise ApiError(403, "scope", "You can record results only for interviews where you're on the panel.")
    feedback = (body.get("feedback") or "").strip()
    params = {"result": result, "rating": rating, "feedback": feedback, "round": iv["round"],
              "confirmation_token": body.get("confirmation_token")}
    nxt_text = {"failed": "they move to Rejected (no email goes to them)", "no_show": "they move to Rejected (no email goes to them)",
                "passed": ("the HR discussion starts and the document request is emailed" if iv["round"] >= 3
                           else f"round {iv['round'] + 1} is set up (WhatsApp slots if they've opted in)")}[result]
    if not _use_token(u, "record_interview_result", application_id, params):
        return _needs_confirm(u, "record_interview_result", application_id, params,
                              f"I'll record round {iv['round']} for {a['name']} as {result.replace('_', '-')}"
                              + (f", rating {rating}/5" if rating else "") + f"; then {nxt_text}.",
                              {"round": iv["round"], "result": result, "rating": rating, "feedback": feedback})
    db.update("interviews", iv["id"], {"result": result, "rating": rating, "feedback": feedback})
    db.log("application", application_id, f"interview_{iv['round']}_{result}", f"Rating {rating or '-'}/5: {feedback[:300]}", _actor(u))
    extra = ""
    if result in ("failed", "no_show"):
        wf.move_stage(application_id, "rejected", _actor(u), reason=f"Interview round {iv['round']} {result}")
    elif iv["round"] >= 3:
        documents.start_hr_discussion(application_id, _actor(u))
        ok, msg = documents.request_documents(application_id, _actor(u), u["name"])
        extra = " HR discussion started; " + (msg[0].lower() + msg[1:] if ok else f"documents not requested: {msg}")
    else:
        from . import whatsapp
        wf.move_stage(application_id, f"interview_{iv['round'] + 1}", _actor(u))
        conv = whatsapp.conversation(application_id)
        if conv and conv["opted_in"] and not conv["opted_out"]:
            ok, msg = whatsapp._offer_slots(application_id, whatsapp._app(application_id))
            extra = " Round " + str(iv["round"] + 1) + (" slots offered on WhatsApp." if ok else f": WhatsApp {msg}")
        else:
            extra = f" Ready for round {iv['round'] + 1} — ask me to schedule it."
    return _out(f"Saved — {a['name']}, round {iv['round']}: {result.replace('_', '-')}.{extra}",
                {"application_id": application_id, "round": iv["round"], "result": result},
                [_act(f"Open {a['name']}", "get_candidate", application_id=application_id)])


# ================================================================ 15. selection terms
@router.post("/applications/{application_id}/selection", operation_id="selection_terms")
def selection_terms(application_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                    x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "selection_terms")
    a = _app_row(application_id, u, "selection_terms")
    passed = db.one("SELECT COUNT(*) n FROM interviews WHERE application_id=? AND result='passed'", (application_id,))["n"]
    if a["stage"] != "hr_discussion" and not (a["stage"] == "interview_3" and passed >= 3):
        raise ApiError(409, "stage", f"{a['name']} is at {wf.STAGE_LABEL.get(a['stage'])}. Selection terms come after all 3 interviews.")
    ctc = (body.get("ctc") or "").strip()
    if not ctc:
        raise ApiError(400, "ctc", f"What's the agreed CTC for {a['name']}? For example 18 LPA.")
    terms = {"hr_ctc": ctc, "hr_designation": (body.get("designation") or "").strip(),
             "hr_joining_date": (body.get("joining_date") or "").strip(), "hr_discussion_notes": (body.get("notes") or "").strip()}
    params = dict(terms, confirmation_token=body.get("confirmation_token"))
    docs = documents.summary(application_id)
    lpa = access.ctc_lpa(ctc)
    limits = [f["approval_limit_lpa"] for f in access.approvers("FINANCE") if f.get("approval_limit_lpa")]
    fin_final = lpa is not None and limits and lpa <= max(limits)
    route = "HR → Finance" + ("" if fin_final else " → CEO")
    if docs["all_verified"]:
        after = f"All documents are verified, so I'll raise the RFA now ({route})."
    else:
        after = (f"Documents still open: {', '.join(docs['missing'] + docs['to_verify']) or 'checklist not started'}. The RFA "
                 f"({route}) is raised as soon as HR has verified them.")
    if not _use_token(u, "selection_terms", application_id, params):
        return _needs_confirm(u, "selection_terms", application_id, params,
                              f"I'll record {a['name']}'s terms: {ctc}" + (f", {terms['hr_designation']}" if terms["hr_designation"] else "")
                              + (f", joining {terms['hr_joining_date']}" if terms["hr_joining_date"] else "") + f". {after}",
                              dict(terms, documents=docs, approval_route=route))
    if a["stage"] != "hr_discussion":
        documents.start_hr_discussion(application_id, _actor(u))
    documents.save_hr_discussion(application_id, terms, _actor(u))
    if docs["all_verified"]:
        documents.raise_rfa(application_id, _actor(u), ctc, terms["hr_designation"], terms["hr_joining_date"],
                            terms["hr_discussion_notes"])
        say = f"Terms saved and the RFA for {a['name']} is raised ({route})."
    else:
        auto = db.get_setting("agent_enabled", "0") == "1" and db.get_setting("agent_auto_rfa", "1") == "1"
        say = (f"Terms saved for {a['name']}. " + ("The MITRA Agent raises the RFA once HR verifies the documents."
                                                   if auto else "Raise the RFA on the candidate page once the documents are verified."))
    return _out(say, {"application_id": application_id}, [_act("What's on my plate?", "get_briefing")])


# ================================================================ 16. shortlist / hold / reject
@router.post("/applications/{application_id}/stage", operation_id="update_stage")
def update_stage(application_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                 x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "update_stage")
    a = _app_row(application_id, u, "update_stage")
    stage = (body.get("stage") or "").strip().lower().replace(" ", "_")
    if stage not in SAFE_STAGES:
        raise ApiError(400, "stage", "I can shortlist, put on hold, reject or mark as withdrawn. Interviews, approvals and "
                                     "offers happen through their own steps.")
    reason = (body.get("reason") or "").strip()
    if stage == "rejected" and not reason:
        raise ApiError(400, "reason", f"What's the reason for rejecting {a['name']}? A short note is enough.")
    if a["stage"] == stage:
        return _out(f"{a['name']} is already {SAFE_STAGES[stage]}.")
    params = {"stage": stage, "reason": reason, "confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "update_stage", application_id, params):
        return _needs_confirm(u, "update_stage", application_id, params,
                              f"I'll move {a['name']} from {wf.STAGE_LABEL.get(a['stage'])} to {SAFE_STAGES[stage]}"
                              + (f" (reason: {reason})" if reason else "") + ". No email goes to the candidate.",
                              {"from": wf.STAGE_LABEL.get(a["stage"]), "to": SAFE_STAGES[stage], "reason": reason,
                               "undo": "You can move them back from the candidate page."})
    wf.move_stage(application_id, stage, _actor(u), reason=reason or None)
    return _out(f"Done — {a['name']} is now {SAFE_STAGES[stage]}. You can move them back on the candidate page any time.",
                {"application_id": application_id, "stage": stage},
                [_act(f"Next best for {a['job_title']}", "get_top_candidates", job=str(a["job_id"]))])


# ================================================================ 17. approvals
APPROVAL_TYPES = {"jrf": "jrf", "rfa": "rfa", "job_post": "job_post", "candidate_hr": "candidate_hr", "panel": "panel"}


def _approval_item(p, u, with_details=False):
    et, eid = p["entity_type"], p["entity_id"]
    n = len(wf.APPROVAL_CHAINS[et])
    people = [{"name": x["name"], "email": x["email"]} for x in wf._approvers(p["approver_role"])]
    item = {"approval_id": p["id"], "type": et, "type_label": wf.APPROVAL_LABELS.get(et), "what": wf.describe_entity(et, eid),
            "level": p["level"], "of": n, "waiting_for_role": wf.ROLE_LABELS.get(p["approver_role"], p["approver_role"]),
            "waiting_for": people, "waiting_hours": _hours(p.get("pending_since") or p.get("created_at")),
            "can_decide": access.can(u, "decide_approval") and u["role"] in (p["approver_role"], "ADMIN"),
            "link": f"{db.get_setting('public_base_url')}{wf.entity_link(et, eid)}"}
    if with_details:
        item["chain"] = wf.chain_view(et, eid)
        item["details"] = wf.approval_packet(et, eid, show_ctc=access.can(u, "see_ctc"))
    return item


def _approval_visible(u, p):
    """Approvers see their own level; HR / Admin / people who can see the pipeline see everything in their departments."""
    if u["role"] in (p["approver_role"], "ADMIN"):
        return True
    if not access.can(u, "view_pipeline"):
        return False
    et, eid = p["entity_type"], p["entity_id"]
    if et == "jrf":
        r = db.one("SELECT department FROM requisitions WHERE id=?", (eid,))
    elif et == "job_post":
        r = db.one("SELECT department FROM jobs WHERE id=?", (eid,))
    else:
        r = db.one("SELECT j.department FROM applications a JOIN jobs j ON j.id=a.job_id WHERE a.id=?", (eid,))
    return access.dept_ok(u, r["department"] if r else None)


@router.get("/approvals", operation_id="list_pending_approvals")
def list_pending_approvals(scope: str = "mine", type: str = "", x_api_key: str = Header(None),
                           x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id)
    if not (access.can(u, "decide_approval") or access.can(u, "view_pipeline")):
        raise ApiError(403, "permission", "You don't have access to approvals. An admin can grant it in Settings → Users & access.")
    scope = (scope or "mine").strip().lower()
    types = [t.strip().lower() for t in (type or "").split(",") if t.strip()]
    bad = [t for t in types if t not in APPROVAL_TYPES]
    if bad:
        raise ApiError(400, "type", f"Unknown approval type {', '.join(bad)}. Use jrf, rfa, job_post, candidate_hr or panel.")
    rows = db.query("SELECT * FROM approvals WHERE status='pending' ORDER BY COALESCE(pending_since, created_at)")
    rows = [p for p in rows if (not types or p["entity_type"] in types) and _approval_visible(u, p)]
    items = [_approval_item(p, u) for p in rows]
    if scope != "all":
        items = [i for i in items if i["can_decide"]]
    if not items:
        say = ("Nothing is waiting for you right now. 🎉" if scope != "all"
               else "There are no pending approvals" + (f" of type {', '.join(types)}" if types else "") + ".")
        return _out(say, {"approvals": [], "count": 0},
                    [_act("Show all pending approvals", "list_pending_approvals", scope="all")] if scope != "all" else [])
    oldest = max(items, key=lambda i: i["waiting_hours"] or 0)
    lines = [f"{i['what']} — {i['type_label']}, level {i['level']}/{i['of']}, waiting for {i['waiting_for_role']}"
             + (f" ({', '.join(p['name'] for p in i['waiting_for'])})" if i["waiting_for"] else "")
             for i in items[:5]]
    say = (f"{len(items)} approval{'s' if len(items) > 1 else ''} "
           + ("waiting for you" if scope != "all" else "pending") + ": " + "; ".join(lines)
           + (f"; and {len(items) - 5} more" if len(items) > 5 else "") + "."
           + (f" Oldest has waited {oldest['waiting_hours']:.0f} h." if oldest["waiting_hours"] else ""))
    first = next((i for i in items if i["can_decide"]), items[0])
    nxt = [_act(f"Open: {first['what']}", "get_approval", approval_id=first["approval_id"])]
    if first["can_decide"]:
        nxt.append(_act("Approve it", "decide_approval", approval_id=first["approval_id"], decision="approve"))
    return _out(say, {"approvals": items[:20], "count": len(items)}, nxt)


@router.get("/approvals/{approval_id}", operation_id="get_approval")
def get_approval(approval_id: int, x_api_key: str = Header(None), x_mitra_user: str = Header(None),
                 x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id)
    p = db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    if not p:
        raise ApiError(404, "not_found", f"I can't find approval #{approval_id}. Ask me what's pending.")
    if not _approval_visible(u, p):
        raise ApiError(403, "scope", "That approval isn't in your area of access.")
    item = _approval_item(p, u, with_details=True)
    item["status"] = p["status"]
    d = item["details"]
    if d.get("kind") == "jrf":
        gist = f"{d['headcount']} × {d['title']} in {d['location'] or '-'} ({d['experience']})" + \
               (f", MPP {d['mpp_code']}" if d.get("mpp_code") else "")
    elif d.get("candidate"):
        rk = d["ranking"]
        gist = f"{d['candidate']['name']} for {d['job']['title']}, score {rk['score'] if rk['score'] is not None else '-'}"
        if rk["matched_skills"]:
            gist += f" (strong in {', '.join(rk['matched_skills'][:3])})"
        passed = [i for i in d["interviews"] if i["result"] == "passed"]
        if passed:
            gist += f"; passed {len(passed)} interview round{'s' if len(passed) > 1 else ''}"
        if d.get("terms", {}).get("proposed_ctc"):
            gist += f"; proposed {d['terms']['proposed_ctc']}"
        if d.get("documents"):
            gist += f"; documents {d['documents']['verified']}/{d['documents']['total']} verified"
    else:
        gist = item["what"]
    done = [c for c in item["chain"] if c["status"] == "approved"]
    trail = "; ".join(f"{c['role_label']} approved ({c['decided_by']})" for c in done)
    if p["status"] == "pending":
        say = (f"{gist}. {item['type_label']}, level {p['level']} of {item['of']} — waiting for {item['waiting_for_role']}"
               + (f" ({', '.join(x['name'] for x in item['waiting_for'])})" if item["waiting_for"] else "")
               + (f", {item['waiting_hours']:.0f} h so far" if item["waiting_hours"] else "") + "."
               + (f" Already: {trail}." if trail else ""))
    else:
        say = f"{gist}. This level is {p['status']}." + (f" {trail}." if trail else "")
    nxt = []
    if p["status"] == "pending" and item["can_decide"]:
        nxt = [_act("Approve", "decide_approval", approval_id=approval_id, decision="approve"),
               _act("Reject", "decide_approval", approval_id=approval_id, decision="reject")]
    nxt.append(_act("What else is pending?", "list_pending_approvals"))
    return _out(say, item, nxt)


@router.post("/approvals/{approval_id}/decision", operation_id="decide_approval")
def decide_approval(approval_id: int, body: dict = Body(default={}), x_api_key: str = Header(None),
                    x_mitra_user: str = Header(None), x_mitra_user_id: str = Header(None)):
    u = _user(x_api_key, x_mitra_user, x_mitra_user_id, "decide_approval")
    ap = db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    if not ap or ap["status"] != "pending":
        raise ApiError(404, "not_pending", "That approval isn't waiting any more — someone may have decided it already.")
    if u["role"] not in (ap["approver_role"], "ADMIN"):
        raise ApiError(403, "role", f"This one waits for {wf.ROLE_LABELS.get(ap['approver_role'])}, not you.")
    what = wf.describe_entity(ap["entity_type"], ap["entity_id"])
    chain = wf.APPROVAL_CHAINS[ap["entity_type"]]
    lim = wf.within_limit(ap, u)
    nxt_role = chain[ap["level"]] if ap["level"] < len(chain) else None
    if lim:
        after = f"that's final — {lim[0]:g} LPA is within your {lim[1]:g} LPA limit, so the CEO isn't needed"
    else:
        after = f"then it goes to {wf.ROLE_LABELS.get(nxt_role, nxt_role)}" if nxt_role else "that's the final approval"
    decision = (body.get("decision") or "").strip().lower()
    if not decision:
        return _out(f"{what} — {wf.APPROVAL_LABELS.get(ap['entity_type'])}, level {ap['level']} of {len(chain)}, "
                    f"waiting {_hours(ap.get('pending_since') or ap.get('created_at')) or 0:.0f} h. If you approve, {after}.",
                    {"approval_id": approval_id, "what": what, "level": ap["level"], "of": len(chain),
                     "link": f"{db.get_setting('public_base_url')}{wf.entity_link(ap['entity_type'], ap['entity_id'])}",
                     "chain": wf.chain_view(ap["entity_type"], ap["entity_id"]),
                     "details": wf.approval_packet(ap["entity_type"], ap["entity_id"], show_ctc=access.can(u, "see_ctc"))},
                    [_act("Approve", "decide_approval", approval_id=approval_id, decision="approve"),
                     _act("Reject", "decide_approval", approval_id=approval_id, decision="reject")])
    if db.get_setting("copilot_allow_approvals", "0") != "1":
        raise ApiError(403, "approvals_off", "Deciding approvals from chat is switched off. Open the Approvals page in "
                                             "MITRA, or ask an admin to allow it in Settings.")
    if decision not in ("approve", "reject"):
        raise ApiError(400, "decision", "Say approve or reject.")
    comments = (body.get("comments") or "").strip()
    if decision == "reject" and not comments:
        raise ApiError(400, "comments", "Please give a short reason for the rejection — it's shared with the team.")
    params = {"decision": decision, "comments": comments, "confirmation_token": body.get("confirmation_token")}
    if not _use_token(u, "decide_approval", approval_id, params):
        return _needs_confirm(u, "decide_approval", approval_id, params,
                              f"I'll {decision} {what} as {wf.ROLE_LABELS.get(u['role'])}"
                              + (f"; {after}" if decision == "approve" else "; the remaining levels are cancelled") + ".",
                              {"what": what, "decision": decision, "comments": comments,
                               "undo": "A decision can't be undone from chat; the chain would have to be raised again."})
    wf.decide(approval_id, decision, comments, _actor(u), u["role"], approver=u)
    return _out(f"{'Approved' if decision == 'approve' else 'Rejected'} ✅ {what}" + (f" — {after}." if decision == "approve" else "."),
                {"approval_id": approval_id, "decision": decision}, [_act("What else needs me?", "get_briefing")])


# ================================================================ catalogue (drives openapi.json and /api-docs)
def _p(name, where, typ, req, desc):
    return {"name": name, "in": where, "type": typ, "required": req, "description": desc}


def _b(**fields):
    return {k: {"type": v[0], "description": v[1], **({"required": True} if len(v) > 2 and v[2] else {})} for k, v in fields.items()}


TOKEN = ("string", "From the preview — send only after the user said yes")
AID = _p("application_id", "path", "integer", True, "Application id (from another answer)")
JID = _p("job_id", "path", "integer", True, "Job id (from find_jobs / get_top_candidates)")

OPERATIONS = [
    dict(id="get_my_access", group="Start here", method="get", path="/me", perm=None, confirm=False,
         summary="What can I do?", desc="The caller's role, permissions, departments and approval limit.",
         ask="What can I do in MITRA?", params=[], body=None,
         say="You're set up as Finance (approval limit 25 LPA). You can: briefing; see jobs and candidates; approve / reject…"),
    dict(id="get_briefing", group="Start here", method="get", path="/briefing", perm="briefing", confirm=False,
         summary="What needs my attention",
         desc="Approvals waiting for the caller (oldest first), strong matches not contacted, today's / tomorrow's "
              "interviews, overdue follow-ups and the last 24 h progress — scoped to the caller's access.",
         ask="What's on my plate today?", params=[], body=None,
         say="Hi Priya! Here's what needs you: 1 approval waiting for you (oldest 26 h); 4 strong matches not contacted yet."),
    dict(id="find_jobs", group="Look up", method="get", path="/jobs", perm="view_pipeline", confirm=False,
         summary="Find open jobs", desc="Open jobs with pipeline numbers. q = words from the title.",
         ask="How are our open jobs doing?", params=[_p("q", "query", "string", False, "Words from the job title")], body=None,
         say="10 open jobs. Java Backend Developer has the most strong matches (3)."),
    dict(id="get_top_candidates", group="Look up", method="get", path="/jobs/top-candidates", perm="view_pipeline", confirm=False,
         summary="Top candidates for a job", desc="Best-ranked candidates with matched skills and the main gap.",
         ask="Who are the best people for the Oracle DBA role?",
         params=[_p("job", "query", "string", True, "Job id or words from the title"),
                 _p("limit", "query", "integer", False, "How many (default 5, max 10)"),
                 _p("include_contacted", "query", "boolean", False, "Also include candidates already contacted")], body=None,
         say="Top for Oracle DBA: Aarav Banerjee (88), …. Aarav stands out for Oracle 19c administration, RMAN backup & recovery."),
    dict(id="find_candidates", group="Look up", method="get", path="/candidates", perm="view_pipeline", confirm=False,
         summary="Find a candidate", desc="Search by name, email, current title or a skill in the resume.",
         ask="Do we have anyone with Kubernetes?",
         params=[_p("q", "query", "string", True, "Name, email, title or skill"), _p("limit", "query", "integer", False, "Max results")],
         body=None, say="3 matches for “kubernetes”: Nandini Reddy (DevOps Engineer), …"),
    dict(id="get_candidate", group="Look up", method="get", path="/applications/{application_id}", perm="view_pipeline", confirm=False,
         summary="Candidate details", desc="Score with reasons, stage, next step, interviews, recent activity; CTC only "
                                           "for people allowed to see it. Panel members see candidates they interview.",
         ask="Tell me about Ajay before my call.", params=[AID], body=None,
         say="Ajay Joshi — Java Backend Developer, Interview R1, score 88 (strong in Java 11+, Spring Boot; gap: Kafka)."),
    dict(id="get_search_results", group="Look up", method="get", path="/jobs/{job_id}/source", perm="view_pipeline", confirm=False,
         summary="Online search results", desc="Status and best people of the latest online search for a job.",
         ask="Any results from the Java search?", params=[JID], body=None,
         say="The search for Java Backend Developer found 12 people; 4 strong ones were added to the job and are being ranked."),
    dict(id="raise_requisition", group="Hiring", method="post", path="/requisitions", perm="raise_requisition", confirm=True,
         summary="Raise a requisition", desc="A HOD or HR asks for a position. The preview lists what's missing (MPP code…); "
                                             "confirmed → submitted to HR, the agent raises the JRF.",
         ask="I need 2 Java developers in Bangalore, 4-7 years, MPP-1234.", params=[],
         body=_b(title=("string", "Role title", True), headcount=("integer", "How many people"), department=("string", "Defaults to the caller's department"),
                 location=("string", ""), min_exp=("number", "Years"), max_exp=("number", "Years"),
                 must_have_skills=("string", "Comma-separated"), nice_to_have_skills=("string", "Comma-separated"),
                 justification=("string", "Why the role is needed"), mpp_code=("string", "Manpower plan code"), confirmation_token=TOKEN),
         say="I'll raise a requisition for 2 × Java Developer in Bangalore and send it to HR. Shall I go ahead?"),
    dict(id="publish_job", group="Hiring", method="post", path="/jobs/{job_id}/publish", perm="publish_job", confirm=True,
         summary="Publish a job", desc="Drafts the LinkedIn post (preview), then sends it for review — or, when the caller is "
                                       "the reviewer (HR), approves it so the LinkedIn flow posts it. Prepares the resume inbox folder.",
         ask="Publish the Java job.", params=[JID], body=_b(confirmation_token=TOKEN),
         say="I'll publish Java Backend Developer to LinkedIn with this post. Shall I go ahead?"),
    dict(id="source_candidates", group="Sourcing", method="post", path="/jobs/{job_id}/source", perm="source_candidates", confirm=False,
         summary="Find candidates online", desc="Starts a web search (Claude or Ollama, see Settings). People scoring at or "
                                                "above auto_add_min_score (default: the shortlist score) are added to the job "
                                                "and ranked. Runs in the background — read results with get_search_results.",
         ask="Find 15 Java people in Bangalore online for this job.", params=[JID],
         body=_b(instructions=("string", "Hints such as city, industry, companies"), max_results=("integer", "5-30, default 15"),
                 auto_add_min_score=("number", "Add people at or above this score (0 = don't add)")),
         say="Searching the web for up to 15 people for Java Backend Developer. Anyone scoring 70+ is added to the job and ranked."),
    dict(id="reach_out", group="Engage", method="post", path="/applications/{application_id}/reach-out", perm="reach_out", confirm=True,
         summary="Reach out to one candidate", desc="Preview of the outreach email → shortlist, send, Contacted, optional WhatsApp opt-in.",
         ask="Email Anjali and start WhatsApp with her.", params=[AID],
         body=_b(whatsapp=("boolean", "Also send the WhatsApp opt-in"), confirmation_token=TOKEN),
         say="I'll email Anjali Qureshi about Java Backend Developer and send the WhatsApp opt-in. Shall I go ahead?"),
    dict(id="reach_out_top", group="Engage", method="post", path="/jobs/{job_id}/reach-out-top", perm="reach_out", confirm=True,
         summary="Reach out to the top N", desc="The best not-yet-contacted candidates of a job (score ≥ min_score) in one go: "
                                                "one preview, then emails + WhatsApp opt-ins. Leave people out with exclude.",
         ask="Reach out to the top 5 for Oracle DBA, except Rohan.", params=[JID],
         body=_b(count=("integer", "How many (default 5, max 20)"), min_score=("number", "Default: shortlist score"),
                 whatsapp=("boolean", "Start WhatsApp too (default true)"), exclude=("string", "Names or ids to leave out, comma-separated"),
                 confirmation_token=TOKEN),
         say="I'll email 5 people for Oracle DBA: Aarav Banerjee (88), … — and start WhatsApp with those who have a number. Shall I go ahead?"),
    dict(id="chase_no_reply", group="Engage", method="post", path="/follow-ups", perm="chase_no_reply", confirm=True,
         summary="Chase candidates who haven't replied", desc="Everyone contacted more than `days` ago with no reply "
                                                              "(max 2 follow-ups each): follow-up email + WhatsApp nudge.",
         ask="Chase everyone who hasn't replied.", params=[],
         body=_b(days=("integer", "Default 3"), job=("string", "Limit to one job (id or title words)"),
                 whatsapp=("boolean", "Default true"), exclude=("string", "Names or ids to leave out"), confirmation_token=TOKEN),
         say="4 candidates haven't replied in 3+ days: … I'll send each a follow-up email and a WhatsApp nudge. Shall I go ahead?"),
    dict(id="schedule_interview", group="Interviews", method="post", path="/applications/{application_id}/interview",
         perm="schedule_interviews", confirm=True, summary="Schedule one interview",
         desc="Without `when`: 3 free slots to choose from. With `when`: preview → booked + calendar invite.",
         ask="Set up round 1 with Ajay.", params=[AID],
         body=_b(when=("string", "YYYY-MM-DD HH:MM"), round=("integer", "1-3 (default: next round)"),
                 mode=("string", "online, in_person or phone"), panel_emails=("string", "Comma-separated"),
                 meeting_link=("string", "Teams / Meet link"), confirmation_token=TOKEN),
         say="Round 1 for Ajay Joshi: I can do Tue 25 Nov, 10:30 AM, Tue 25 Nov, 12:00 PM or Tue 25 Nov, 3:00 PM. Which one?"),
    dict(id="schedule_round", group="Interviews", method="post", path="/jobs/{job_id}/schedule-round",
         perm="schedule_interviews", confirm=True, summary="Schedule a whole round",
         desc="Everyone in the job ready for their next interview: WhatsApp candidates pick a slot themselves, the others "
              "are booked into the next free slots with invites. Candidates still before interviews are reported, not moved.",
         ask="Set up the next interviews for all Java candidates.", params=[JID],
         body=_b(exclude=("string", "Names or ids to leave out"), confirmation_token=TOKEN),
         say="3 candidates in Java Backend Developer are ready. 2 will get 3 slots on WhatsApp; I'll book 1 directly. Shall I go ahead?"),
    dict(id="record_interview_result", group="Interviews", method="post", path="/applications/{application_id}/interview-result",
         perm="record_interview_result", confirm=True, summary="Record an interview result",
         desc="passed → next round set up (WhatsApp slots) or, after round 3, HR discussion + document request; "
              "failed / no-show → Rejected. Panel members only for their own interviews.",
         ask="Ajay passed round 2, rating 4, strong in APIs.", params=[AID],
         body=_b(result=("string", "passed, failed or no_show", True), rating=("integer", "1-5"), feedback=("string", ""),
                 round=("integer", "Default: the booked interview"), confirmation_token=TOKEN),
         say="I'll record round 2 for Ajay Joshi as passed, rating 4/5; then round 3 is set up. Shall I go ahead?"),
    dict(id="selection_terms", group="Closing", method="post", path="/applications/{application_id}/selection",
         perm="selection_terms", confirm=True, summary="Record selection terms",
         desc="Agreed CTC, designation, joining date. Raises the RFA now if every document is verified; otherwise the agent "
              "raises it once HR verifies them. Shows whether Finance's limit makes Finance the final approver.",
         ask="Selected Ajay: 18 LPA, Senior Engineer, joining 1 Jan.", params=[AID],
         body=_b(ctc=("string", "e.g. 18 LPA", True), designation=("string", ""), joining_date=("string", "YYYY-MM-DD"),
                 notes=("string", "HR discussion notes"), confirmation_token=TOKEN),
         say="I'll record Ajay Joshi's terms: 18 LPA, Senior Engineer. Documents still open: PAN card. The RFA (HR → Finance) is raised as soon as HR has verified them."),
    dict(id="update_stage", group="Closing", method="post", path="/applications/{application_id}/stage", perm="update_stage", confirm=True,
         summary="Shortlist, hold or reject", desc="shortlisted, on_hold, rejected (reason required) or withdrawn. No email to the candidate.",
         ask="Reject Rohan, no Spring experience.", params=[AID],
         body=_b(stage=("string", "shortlisted, on_hold, rejected or withdrawn", True), reason=("string", "Required to reject"),
                 confirmation_token=TOKEN),
         say="I'll move Rohan Reddy from Ranked to Rejected (reason: no Spring experience). No email goes to the candidate. Shall I go ahead?"),
    dict(id="list_pending_approvals", group="Approvals", method="get", path="/approvals", perm=None, confirm=False,
         summary="Pending approvals and who must approve",
         desc="Pending JRF / RFA / other approvals, oldest first, each with its level (e.g. 2 of 3), the role and the people "
              "it is waiting for (HR head → Finance head → CEO), and how long it has waited. scope=mine (default): only "
              "what the caller can decide now; scope=all: everything pending in the caller's departments. "
              "Needs 'approve' or 'see jobs and candidates' access.",
         ask="What approvals are waiting for me? / Which RFAs are pending and with whom?",
         params=[_p("scope", "query", "string", False, "mine (default) or all"),
                 _p("type", "query", "string", False, "Filter: jrf, rfa, job_post, candidate_hr, panel (comma-separated)")],
         body=None,
         say="2 approvals waiting for you: Anjali Qureshi for Java Backend Developer — RFA (offer approval), level 2/3, "
             "waiting for Finance (Finance head); JRF #4: Data Engineer — JRF approval, level 2/3, waiting for Finance."),
    dict(id="get_approval", group="Approvals", method="get", path="/approvals/{approval_id}", perm=None, confirm=False,
         summary="Open one approval with its details",
         desc="Everything needed to decide: for an RFA the candidate (contact, current role, experience), AI score with "
              "strengths and gaps, every interview result, document status, proposed terms (CTC only with 'see salary'); "
              "for a JRF the role, headcount, experience, skills, MPP code, budget and justification. Plus the whole chain: "
              "each level's role, the people holding it, status and who decided.",
         ask="Show me the Anjali RFA.", params=[_p("approval_id", "path", "integer", True, "Approval id from list_pending_approvals")],
         body=None,
         say="Anjali Qureshi for Java Backend Developer, score 91 (strong in Java 17, Spring Boot, Kafka); passed 3 interview "
             "rounds; proposed 24 LPA; documents 5/5 verified. RFA, level 2 of 3 — waiting for Finance. Already: HR approved."),
    dict(id="decide_approval", group="Approvals", method="post", path="/approvals/{approval_id}/decision", perm="decide_approval",
         confirm=True, summary="Explain or decide an approval",
         desc="No decision: explains it (level, waiting time, what happens next). approve/reject: preview → confirm. Only the "
              "pending level's role; needs the 'Allow approving from chat' switch; Finance's approval limit can make it final.",
         ask="What's this JRF waiting for me? … Approve it.",
         params=[_p("approval_id", "path", "integer", True, "Approval id from the briefing")],
         body=_b(decision=("string", "approve or reject"), comments=("string", "Required to reject"), confirmation_token=TOKEN),
         say="JRF #3: Data Engineer — JRF approval, level 2 of 3, waiting 26 h. If you approve, then it goes to CEO."),
]


def openapi_spec(base_url):
    from urllib.parse import urlparse
    p = urlparse(base_url or "https://localhost")
    reply = {"type": "object", "properties": {
        "ok": {"type": "boolean"}, "say": {"type": "string", "description": "Short answer to relay to the user"},
        "data": {"type": "object"}, "next_actions": {"type": "array", "items": {"type": "object"}},
        "needs_confirmation": {"type": "boolean"}, "confirmation_token": {"type": "string"}}}
    ident = [_p("X-MITRA-User", "header", "string", True, "Signed-in user's email. In Copilot Studio: System.User.Email (not AI-filled)."),
             _p("X-MITRA-User-Id", "header", "string", False, "Signed-in user's Entra object ID. In Copilot Studio: System.User.Id.")]
    paths = {}
    for op in OPERATIONS:
        ps = list(op["params"])
        if op["body"]:
            req = [k for k, v in op["body"].items() if v.get("required")]
            props = {k: {kk: vv for kk, vv in v.items() if kk != "required"} for k, v in op["body"].items()}
            ps.append({"name": "body", "in": "body", "required": True,
                       "schema": {"type": "object", "properties": props, **({"required": req} if req else {})}})
        desc = op["desc"] + (" Two steps: the first call returns a preview and confirmation_token; show it, ask the user, "
                             "and call again with the token only after they agree." if op["confirm"] else "")
        paths.setdefault(op["path"], {})[op["method"]] = {
            "operationId": op["id"], "summary": op["summary"], "description": desc, "parameters": ps + ident,
            "responses": {"200": {"description": "OK", "schema": reply},
                          "default": {"description": "Problem: relay 'say' to the user", "schema": reply}}}
    return {"swagger": "2.0",
            "info": {"title": "MITRA Copilot API", "version": "2.0",
                     "description": "Recruitment operations for the MITRA Teams agent. Relay the 'say' field. For actions, "
                                    "always show the preview and ask before calling again with confirmation_token."},
            "host": p.netloc or "localhost", "basePath": "/api/copilot/v1", "schemes": [p.scheme or "https"],
            "consumes": ["application/json"], "produces": ["application/json"],
            "securityDefinitions": {"apiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"}},
            "security": [{"apiKey": []}], "paths": paths}


@router.get("/openapi.json", include_in_schema=False)
def openapi(request: Request):
    return openapi_spec(db.get_setting("public_base_url") or str(request.base_url))
