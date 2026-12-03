"""MITRA (Mobily Infotech Recruitment AI) — FastAPI web app."""
import csv
from datetime import datetime, timedelta
import io
import json
import os
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from . import offers as offer_letters  # noqa: E402
from . import insights, panel_review, rfa_fields  # noqa: E402
from . import auth, demo, demo_load, mydesk, portal, shortlist, vendor_portal, access, agent, approval_bridge, careers, claude_usage, cleanup, jrf_fill, copilot_api, db, documents, engage, flows, inbox, jrf_fields, live, pa_outbox, local_llm, models_catalog, mailer, ranking, resume_parser, resume_view, whatsapp, workflow as wf, zoho  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
app = FastAPI(title="MITRA")
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
templates.env.globals["has_role"] = lambda u, *roles: can(u, *roles)   # main role or an extra role
templates.env.globals.update(STAGES=wf.STAGES, STAGE_LABEL=wf.STAGE_LABEL, APPROVAL_LABELS=wf.APPROVAL_LABELS,
                             ROLE_LABELS=wf.ROLE_LABELS)
templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else {}
templates.env.filters["exp"] = lambda r: db.exp_range(r["min_exp"], r["max_exp"])
app.include_router(copilot_api.router)  # /api/copilot/v1/* — OFF until switched on in Settings


@app.exception_handler(copilot_api.ApiError)
async def copilot_error(request: Request, e: copilot_api.ApiError):
    return copilot_api.error_response(e)


_ready = {"done": False}


@app.middleware("http")
async def hosted_guard(request: Request, call_next):
    """On Vercel (db.HOSTED): the whole app is behind a password (MITRA_ACCESS_KEY, set by the owner in Vercel →
    Settings → Environment Variables), because MITRA has no real login yet — the 'Acting as' switcher would let anyone
    be Admin. Webhooks and the Copilot / flow APIs keep their own keys. Also makes sure the tables exist even if the
    platform skips the startup event."""
    if not _ready["done"]:
        startup()
    if db.HOSTED:
        p = request.url.path
        if not (p.startswith("/webhooks/") or p.startswith("/api/copilot/") or p.startswith("/api/flows/")):
            key = os.environ.get("MITRA_ACCESS_KEY", "")
            if not key:
                return HTMLResponse("<h1>MITRA is not open yet</h1><p>The owner must set <code>MITRA_ACCESS_KEY</code> in "
                                    "Vercel → Project → Settings → Environment Variables, then redeploy.</p>", 503)
            import base64, secrets as _s
            given = ""
            basic = request.headers.get("authorization", "")
            if basic.lower().startswith("basic "):
                try:
                    given = base64.b64decode(basic[6:]).decode("utf-8", "ignore").split(":", 1)[-1]
                except Exception:
                    given = ""
            if not _s.compare_digest(given.encode(), key.encode()):
                return HTMLResponse("Sign in: any user name, password = the MITRA access key.", 401,
                                    headers={"WWW-Authenticate": 'Basic realm="MITRA", charset="UTF-8"'})
    elif (_via_tunnel(request) and not request.url.path.startswith(TUNNEL_OPEN_PATHS)
          and not (auth.remote_on() and (request.url.path.startswith(("/login", "/logout", "/static/"))
                                         or auth.session_user(request)))):
        # A request through a tunnel (ngrok / cloudflared) reaches the webhooks, the key-protected APIs and the
        # candidate portal. Pages only with Settings → Remote access ON, and then only after signing in.
        if auth.remote_on():
            return RedirectResponse("/login", status_code=303)
        return HTMLResponse("<h1>Not available</h1><p>MITRA can only be opened on its own laptop.</p>", 403)
    elif (auth.env_flag() and auth.needs_login(request.url.path) and not auth.is_test_client(request)
          and not auth.session_user(request)):
        # owner (28 Nov 2026): every MITRA page needs a sign-in (webhooks / APIs / candidate portal check their own)
        nxt = request.url.path + (("?" + request.url.query) if request.url.query else "")
        if request.method != "GET":
            nxt = "/"
        return RedirectResponse("/login?next=" + quote(nxt), status_code=303)
    if auth.env_flag() and not auth.is_test_client(request) and auth.needs_login(request.url.path)             and request.url.path not in PANEL_PATHS and panel_only(auth.session_user(request)):
        # interview-panel accounts: only their interviews (owner, 29 Nov 2026) — no other page, file or data
        return HTMLResponse("<p>Interview panel accounts see only their own interviews. <a href='/'>My interviews</a></p>", 403)
    return await call_next(request)


# Paths a tunnel may reach: each checks its own secret (Meta signature, Zoho token, X-API-Key / Copilot key).
TUNNEL_OPEN_PATHS = ("/webhooks/", "/api/flows/", "/api/copilot/", "/portal", "/vendor")   # /portal, /vendor: own sign-in
_TUNNEL_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip",
                   "ngrok-trace-id", "x-original-host")


def _via_tunnel(request):
    """The server only listens on 127.0.0.1, so a request is either from this laptop's browser or forwarded by a
    tunnel — and tunnels (ngrok, cloudflared) always add forwarding headers. A request from a non-local address is
    treated as remote too."""
    if any(h in request.headers for h in _TUNNEL_HEADERS):
        return True
    host = request.client.host if request.client else ""
    return bool(host) and host not in ("127.0.0.1", "::1", "localhost", "testclient")


@app.on_event("startup")
def startup():
    if _ready["done"]:
        return
    _ready["done"] = True
    db.init_db()
    access.init()
    auth.init()
    engage.init()
    shortlist.init()
    portal.init()
    vendor_portal.init()
    demo.init()
    zoho.init()
    claude_usage.init()
    local_llm.init()
    documents.init()
    pa_outbox.init()
    careers.init()
    offer_letters.init()
    agent.init()
    whatsapp.init()
    copilot_api.init()
    insights.init()
    panel_review.init()
    rfa_fields.init()
    if db.HOSTED:
        return  # serverless: no background threads (pollers / watchers / agent loop); buttons still work per request
    ranking.rank_waiting()
    zoho.start_poller()
    agent.start_loop()  # does nothing until the owner switches the agent ON
    inbox.start_watcher()  # does nothing until the resume inbox folder is switched ON
    insights.start_loop()  # weekly report / SLA alerts / quality reminders — each only when switched ON


@app.on_event("shutdown")
def shutdown():
    db.close()  # leave mitra.db complete and closed so OneDrive syncs a consistent file


# ---------------------------------------------------------------- helpers
def current_user(request: Request):
    """The signed-in person. An Admin may 'view as' someone else (cookie uid). The in-process TestClient and
    MITRA_LOGIN=0 keep the old behaviour (uid cookie, else Admin)."""
    uid = request.cookies.get("uid")
    if auth.env_flag() and not auth.is_test_client(request):
        me = auth.session_user(request)
        if not me:
            raise HTTPException(401, "Please sign in.")
        if me["role"] == "ADMIN" and uid and str(uid) != str(me["id"]):
            other = db.one("SELECT * FROM users WHERE id=?", (uid,))
            if other:
                return dict(other, viewing_as=True, signed_in_as=me["name"])
        return me
    u = db.one("SELECT * FROM users WHERE id=?", (uid,)) if uid else None
    return u or db.one("SELECT * FROM users WHERE role='ADMIN'") or db.one("SELECT * FROM users LIMIT 1")


PANEL_PATHS = ("/", "/interviews")


def panel_only(user):
    """An interview-panel account (no other role): sees only its own interviews (owner, 29 Nov 2026)."""
    return bool(user) and access.roles_of(user) == {"PANEL"}


def my_interviews(user):
    """Interviews this panelist is on: their email in the panel / attendee emails, or their name in the panel names."""
    email = (user.get("email") or "").strip().lower()
    name = (user.get("name") or "").strip().lower()
    cond, p = [], []
    if email:
        cond += ["lower(COALESCE(i.panel_emails,'')) LIKE ?", "lower(COALESCE(i.attendee_emails,'')) LIKE ?"]
        p += [f"%{email}%", f"%{email}%"]
    if len(name) >= 3:
        cond.append("lower(COALESCE(i.panel_names,'')) LIKE ?")
        p.append(f"%{name}%")
    if not cond:
        return [], []
    rows = db.query(f"""SELECT i.id, i.round, i.scheduled_at, i.duration_min, i.mode, i.meeting_link, i.result,
                           c.name, j.title job_title FROM interviews i JOIN applications a ON a.id=i.application_id
                           JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                           WHERE ({' OR '.join(cond)}) ORDER BY i.scheduled_at""", tuple(p))
    now = datetime.now()
    up, past = [], []
    for r in rows:
        dt = engage._parse_dt(r["scheduled_at"])
        if r["result"] == "scheduled" and dt and dt >= now - timedelta(hours=2):
            up.append(dict(r, day=dt.strftime("%d"), month=dt.strftime("%b %Y"), time=dt.strftime("%I:%M %p").lstrip("0"),
                           is_today=dt.date() == now.date()))
        elif dt and dt >= now - timedelta(days=45):
            past.append(r)
    return up, list(reversed(past))[:20]


def signed_in(request):
    """The real signed-in person (not the 'view as' one)."""
    if auth.env_flag() and not auth.is_test_client(request):
        return auth.session_user(request)
    return current_user(request)


def render(request, name, **ctx):
    user = current_user(request)
    if panel_only(user) and request.url.path not in PANEL_PATHS and name != "error.html":
        raise HTTPException(403, "Interview panel accounts see only their own interviews.")
    try:   # which approval levels this person may decide (heads / backups from Settings → Approvers)
        user = dict(user, acting_roles=sorted(wf.acting_roles(user)))
    except Exception:
        user = dict(user, acting_roles=[user["role"]])
    me = signed_in(request) or user
    ctx.update(request=request, user=user, users=db.query("SELECT * FROM users ORDER BY id"), me=me,
               panel_view=panel_only(user),
               can_switch=(me["role"] == "ADMIN"), login_on=auth.env_flag(),
               pending_count=len(wf.pending_for_user(user)), msg=request.query_params.get("msg"),
               err=request.query_params.get("err"), path=request.url.path,
               zoho_on=zoho.configured(), ai_on=ranking.configured(), agent_on=agent.enabled(),
               zoho_last_sync=db.get_setting("zoho_last_sync"), offers_accepted=_safe(offer_letters.accepted_unseen),
               wa_unmatched=_wa_unmatched())
    ctx.setdefault("pa_ok", mailer.pa_ok())
    return templates.TemplateResponse(request, name, ctx)


def _safe(fn):
    try:
        return fn()
    except Exception:
        return []


def _wa_unmatched():
    try:
        return db.one("SELECT COUNT(DISTINCT phone) n FROM wa_messages WHERE application_id IS NULL")["n"]
    except Exception:
        return 0


def _group(rows, key):
    out = {}
    for r in rows:
        out.setdefault(r[key], []).append(r)
    return out


def back(url, msg=None, err=None):
    url, _, anchor = url.partition("#")
    url = url.split("?msg=")[0].split("&msg=")[0].split("?err=")[0].split("&err=")[0]
    sep = "&" if "?" in url else "?"
    if msg:
        url += f"{sep}msg={quote(msg[:400])}"
    elif err:
        url += f"{sep}err={quote(err[:400])}"
    return RedirectResponse(url + (f"#{anchor}" if anchor else ""), status_code=303)


def can(user, *roles):
    """Main role or any extra role (Settings → Users → Edit, owner 29 Nov 2026) opens the action."""
    have = access.roles_of(user)
    return "ADMIN" in have or bool(have & set(roles))


def require(user, *roles):
    if not can(user, *roles):
        raise HTTPException(403, f"This action needs role: {', '.join(roles)} (you are acting as {user['role']}).")


def actor(user):
    return f"{user['name']}"


def get_app(app_id):
    a = db.one("""SELECT a.*, c.name, c.email, c.phone, c.current_title, c.current_company, c.location AS c_location,
                  c.total_exp, c.resume_file, c.resume_text, c.source, c.zoho_candidate_id, c.is_demo, c.vendor_name,
                  j.title AS job_title, j.id AS job_id, j.min_exp, j.max_exp
                  FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                  WHERE a.id=?""", (app_id,))
    if not a:
        raise HTTPException(404, "Application not found")
    return a


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith(("/api/", "/webhooks/")):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 401 and exc.detail == "Please sign in.":
        return RedirectResponse("/login?next=" + quote(request.url.path), status_code=303)
    try:
        resp = render(request, "error.html", status=exc.status_code, detail=exc.detail)
    except HTTPException:
        return HTMLResponse(f"<p>{exc.detail}</p><p><a href='/login'>Sign in</a></p>", exc.status_code)
    resp.status_code = exc.status_code
    return resp


# ---------------------------------------------------------------- dashboard
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    user = current_user(request)
    if panel_only(user):
        up, past = my_interviews(user)
        return render(request, "panel_home.html", upcoming=up, past=past)
    d = engage.dashboard_stats()
    my_approvals = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                         link=wf.entity_link(a["entity_type"], a["entity_id"]))
                    for a in wf.pending_for_user(user)][:6]
    upcoming = db.query("""SELECT i.*, c.name, j.title FROM interviews i JOIN applications a ON a.id=i.application_id
                           JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                           WHERE i.result='scheduled' AND i.scheduled_at >= ? ORDER BY i.scheduled_at LIMIT 5""",
                        (db.now()[:16],))
    activity = db.query("SELECT * FROM activity_log ORDER BY id DESC LIMIT 10")
    return render(request, "dashboard.html", d=d, my_approvals=my_approvals, upcoming=upcoming, activity=activity,
                  desk=mydesk.desk(user))


@app.post("/switch-user")
def switch_user(request: Request, user_id: int = Form(...)):
    """Admin only: look at MITRA as another person ('View as'). Signing in as that person is not needed."""
    me = signed_in(request)
    if not me or me["role"] != "ADMIN":
        raise HTTPException(403, "Only an Admin can view MITRA as another person.")
    resp = RedirectResponse(request.headers.get("referer") or "/", status_code=303)
    resp.set_cookie("uid", str(user_id), max_age=60 * 60 * 12, httponly=True, samesite="lax")
    return resp


# ---------------------------------------------------------------- sign-in (owner, 28 Nov 2026)
_login_fail = {}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", err: str = ""):
    if auth.session_user(request):
        return RedirectResponse(auth.safe_next(next), status_code=303)
    return templates.TemplateResponse(request, "login.html", {"next": auth.safe_next(next), "err": err,
                                                              "company": db.get_setting("company_name", "Mobily Infotech")})


@app.post("/login")
def login_do(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")):
    ip = auth.client_ip(request)
    now = datetime.now().timestamp()
    fails = [t for t in _login_fail.get(ip, []) if now - t < 300]
    if len(fails) >= 10:
        return RedirectResponse("/login?err=" + quote("Too many tries — wait 5 minutes.") + "&next=" + quote(next), 303)
    u = auth.authenticate(username, password)
    if not u:
        _login_fail[ip] = fails + [now]
        return RedirectResponse("/login?err=" + quote("Wrong user name or password.") + "&next=" + quote(auth.safe_next(next)), 303)
    if _via_tunnel(request) and auth.weak_password(u, password):
        # remote sign-in never with a demo password (password = user name) — anyone could guess it
        return RedirectResponse("/login?err=" + quote("For sign-in from outside this laptop, the Admin must first give "
                                "you a password that is not your user name (Settings → Users & roles → Sign-in).") +
                                "&next=" + quote(auth.safe_next(next)), 303)
    _login_fail.pop(ip, None)
    db.log("user", u["id"], "signed_in", (u.get("username") or "") + (" (remote)" if _via_tunnel(request) else ""), u["name"])
    resp = RedirectResponse(auth.safe_next(next), status_code=303)
    resp.set_cookie(auth.COOKIE, auth.make_cookie(u["id"]), max_age=auth.MAX_AGE, httponly=True, samesite="lax",
                    secure=auth.cookie_secure(request) or _via_tunnel(request))
    resp.delete_cookie("uid")
    return resp


@app.get("/logout")
@app.post("/logout")
def logout(request: Request):
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE)
    resp.delete_cookie("uid")
    return resp


# ---------------------------------------------------------------- requisitions
@app.get("/requisitions", response_class=HTMLResponse)
def req_list(request: Request):
    rows = db.query("""SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id
                       ORDER BY r.id DESC""")
    return render(request, "requisitions.html", rows=rows, jf=jrf_fields)


@app.get("/requisitions/tracker.csv")
def req_tracker_csv(request: Request):
    """The JRF tracker sheet (company column order). Pay columns stay empty without CTC access."""
    import csv, io
    user = current_user(request)
    rows = db.query("""SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id
                       ORDER BY r.id""")
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=[c[0] for c in jrf_fields.TRACKER_COLUMNS])
    w.writeheader()
    w.writerows(jrf_fields.tracker_rows(rows, show_money=access.can(user, "see_ctc")))
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="JRF-tracker.csv"'})


@app.post("/jd/ai")
async def jd_ai(request: Request):
    """AI job-description helper: the form's fields + a short brief → a full JD written by Claude (JSON reply)."""
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    form = await request.form()
    brief = str(form.get("jd_brief") or "").strip()
    if len(brief) < 15:
        return JSONResponse({"error": "Write a few lines about the role first (at least one sentence)."}, status_code=400)
    if not ranking.claude_ready():
        return JSONResponse({"error": "Add the Claude API key in Settings → Claude AI to use the AI helper."}, status_code=400)
    keys = {"title": "Position title", "department": "Department", "location": "Work location", "role_type": "Role type",
            "role": "Role", "team": "Team", "grade": "Grade", "employment_type": "Employment type",
            "must_have_skills": "Mandatory skills", "nice_to_have_skills": "Nice-to-have skills",
            "headcount": "Headcount", "justification": "Why the role is needed"}
    fields = {label: str(form.get(k) or "").strip() for k, label in keys.items()}
    lo, hi = str(form.get("min_exp") or "").strip(), str(form.get("max_exp") or "").strip()
    if lo or hi:
        fields["Experience"] = db.exp_range(float(lo or 0), float(hi or 0))
    fields["title"] = fields.pop("Position title")
    try:
        out = ranking.jd_from_brief(fields, brief)
    except Exception as e:
        return JSONResponse({"error": f"Claude couldn't write the JD: {e}"}, status_code=502)
    db.log("jrf", 0, "jd_ai_helper", fields["title"] or "JD", actor(user))
    return JSONResponse(out)  # {jd, must_have_skills, nice_to_have_skills}


@app.get("/requisitions/new", response_class=HTMLResponse)
def req_new(request: Request):
    require(current_user(request), "HR")
    return render(request, "requisition_form.html", r=None, jf=jrf_fields)


@app.post("/requisitions")
async def req_create(request: Request, title: str = Form(...), department: str = Form(""), min_exp: float = Form(0),
               max_exp: float = Form(0), must_have_skills: str = Form(""), nice_to_have_skills: str = Form(""),
               headcount: int = Form(1), location: str = Form(""), justification: str = Form(""),
               mpp_code: str = Form(""), action: str = Form("draft")):
    user = current_user(request)
    require(user, "HR")   # owner (29 Nov 2026): only the HR team raises JRFs; approvers view and edit in approval
    form = await request.form()
    rid = db.insert("requisitions", {
        "budget_min": str(form.get("budget_min") or "").strip(), "budget_max": str(form.get("budget_max") or "").strip(),
        "jd_text": str(form.get("jd_text") or "").strip(),
        "title": title, "department": department, "hod_id": user["id"], "min_exp": min_exp, "max_exp": max_exp,
        "must_have_skills": must_have_skills, "nice_to_have_skills": nice_to_have_skills, "headcount": headcount,
        "location": location, "justification": justification, "mpp_code": mpp_code.strip(),
        # every new requisition is at once a JRF draft with HR (owner, 25 Nov 2026); HR edits it and raises it
        "status": "submitted", **jrf_fields.from_form(form)})
    jrf_fields.ensure_no(rid)
    db.log("jrf", rid, "requisition_created", "JRF draft created", actor(user))
    jrf_fill.fill_later(rid, actor(user))
    return back(f"/requisitions/{rid}#jrf", f"Requisition created — JRF draft JRF-{rid} is ready for HR. HR can edit every "
                "field and raise it for approval (HR → Finance → CEO).")


@app.post("/requisitions/from-email")
def req_from_email(request: Request, email_text: str = Form(...), mpp_code: str = Form("")):
    """HR pastes the HOD's requisition email; MITRA Agent reads it and creates the requisition."""
    user = current_user(request)
    require(user, "HR")
    if len(email_text.strip()) < 20:
        return back("/requisitions/new", err="Paste the full HOD email.")
    try:
        rid = agent.requisition_from_email(email_text, actor(user), mpp_code=mpp_code)
    except Exception as e:
        return back("/requisitions/new", err=f"Couldn't read the email: {e}")
    r = db.one("SELECT mpp_code FROM requisitions WHERE id=?", (rid,))
    note = "" if r["mpp_code"] else " No MPP code was found — add it in the JRF."
    return back(f"/requisitions/{rid}", "Requisition created from the HOD email. Check the details." + note)


@app.get("/requisitions/{rid}", response_class=HTMLResponse)
def req_detail(request: Request, rid: int):
    r = db.one("SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id WHERE r.id=?", (rid,))
    if not r:
        raise HTTPException(404, "Requisition not found")
    job = db.one("SELECT * FROM jobs WHERE requisition_id=?", (rid,))
    log = db.query("SELECT * FROM activity_log WHERE entity_type='jrf' AND entity_id=? ORDER BY id DESC", (rid,))
    user = current_user(request)
    return render(request, "requisition_detail.html", r=r, appr_chain=wf.chain("jrf", rid), job=job, log=log,
                  jf=jrf_fields, show_money=access.can(user, "see_ctc"),
                  approver_edit=r["status"] == "jrf_pending" and wf.may_edit_in_approval("jrf", rid, user))


DELETABLE_JRF = ("draft", "submitted", "jrf_pending", "rejected")


@app.post("/requisitions/{rid}/delete")
def req_delete(request: Request, rid: int):
    """Owner (29 Nov 2026): HR deletes a drafted or raised (in approval / rejected) JRF with its approvals. An approved
    JRF (job opening created) is deleted by an Admin under Settings → Job posts, JRFs & candidates."""
    user = current_user(request)
    require(user, "HR")
    r = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    if not r:
        return back("/requisitions", err="JRF not found.")
    if r["status"] not in DELETABLE_JRF:
        return back(f"/requisitions/{rid}", err="This JRF is already approved — an Admin can delete it under Settings → "
                                                "Job posts, JRFs & candidates.")
    text = cleanup.delete_requisition(rid, actor(user))
    return back("/requisitions", text)


@app.post("/requisitions/{rid}/submit")
def req_submit(request: Request, rid: int):
    user = current_user(request)
    require(user, "HR")
    db.update("requisitions", rid, {"status": "submitted", "updated_at": db.now()})
    db.log("jrf", rid, "submitted_to_hr", "", actor(user))
    return back(f"/requisitions/{rid}", "Submitted to HR.")


@app.post("/requisitions/{rid}/draft-jd")
async def req_draft_jd(request: Request, rid: int, role_type: str = Form(""), budget_min: str = Form(""),
                 budget_max: str = Form(""), jd_text: str = Form("")):
    user = current_user(request)
    require(user, "HR")
    db.update("requisitions", rid, {"role_type": role_type, "budget_min": budget_min, "budget_max": budget_max,
                                    **jrf_fields.from_form(await request.form())})
    r = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    try:
        jd = ranking.draft_jd(r)
    except Exception as e:
        return back(f"/requisitions/{rid}", err=f"Could not draft JD: {e}")
    db.update("requisitions", rid, {"jd_text": jd})
    return back(f"/requisitions/{rid}#jrf", "JD drafted — review and edit before submitting.")


@app.post("/requisitions/{rid}/autofill")
def req_autofill(request: Request, rid: int):
    """HR: fill the JRF's empty fields from the job post and the job description (Claude Haiku)."""
    user = current_user(request)
    require(user, "HR")
    done = jrf_fill.fill(rid, actor(user))
    return back(f"/requisitions/{rid}#jrf", ("Filled: " + ", ".join(done) + ". Check them before raising.") if done
                else "Nothing to fill — every field that can be read from the job is already filled.")


@app.post("/requisitions/{rid}/jrf")
async def req_jrf(request: Request, rid: int, role_type: str = Form(...), budget_min: str = Form(""),
            budget_max: str = Form(""), jd_text: str = Form(""), title: str = Form(...),
            min_exp: float = Form(0), max_exp: float = Form(0), must_have_skills: str = Form(""),
            nice_to_have_skills: str = Form(""), location: str = Form(""), mpp_code: str = Form(""),
            headcount: int = Form(1), justification: str = Form(""), action: str = Form("save")):
    user = current_user(request)
    cur = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    in_approval = cur and cur["status"] == "jrf_pending"
    if in_approval:   # owner: the HR / Finance / CEO approvers (and Admin) may edit the whole JRF while it is in approval
        if not wf.may_edit_in_approval("jrf", rid, user):
            raise HTTPException(403, "Only the JRF's approvers (HR head, Finance head, CEO) can edit it while it is in approval.")
        action = "save"
    else:
        require(user, "HR")
    data = {"role_type": role_type, "budget_min": budget_min, "budget_max": budget_max, "jd_text": jd_text,
            "title": title, "min_exp": min_exp, "max_exp": max_exp, "must_have_skills": must_have_skills,
            "nice_to_have_skills": nice_to_have_skills, "location": location,
            "mpp_code": mpp_code.strip(), "headcount": max(1, headcount or 1), "justification": justification,
            "updated_at": db.now()}
    form = await request.form()
    data.update(jrf_fields.from_form(form))
    if "department" in form:
        data["department"] = str(form.get("department") or "").strip()
    if action == "submit":
        if not jd_text.strip():  # take the job post's JD, or let Claude write one, instead of refusing
            db.update("requisitions", rid, dict(data, jd_text=""))
            jrf_fill.fill(rid, actor(user))
            jd_text = (db.one("SELECT jd_text FROM requisitions WHERE id=?", (rid,))["jd_text"] or "").strip()
            data["jd_text"] = jd_text
            if not jd_text:
                return back(f"/requisitions/{rid}#jrf", err="Add a job description before raising the JRF "
                            "(or add the Claude API key so MITRA can write one).")
        if not mpp_code.strip():
            return back(f"/requisitions/{rid}", err="Add the MPP code before raising the JRF.")
        data["status"] = "jrf_pending"
        if not data.get("jrf_no"):
            data["jrf_no"] = f"JRF-{rid}"
        db.update("requisitions", rid, data)
        wf.start_chain("jrf", rid, actor(user))
        return back(f"/requisitions/{rid}", "JRF raised. Approval chain started: HR → Finance → CEO.")
    if in_approval:
        changed = [k for k, v in data.items() if k != "updated_at" and str(cur.get(k) if cur.get(k) is not None else "") != str(v if v is not None else "")]
        db.update("requisitions", rid, data)
        db.log("jrf", rid, "jrf_edited_in_approval", ("Changed: " + ", ".join(changed)) if changed else "No changes", actor(user))
        return back(f"/requisitions/{rid}#jrf", "JRF updated" + (f" ({len(changed)} field(s))" if changed else " (nothing changed)")
                    + " — the approval continues with the new details.")
    data["hr_id"] = user["id"]
    db.update("requisitions", rid, data)
    return back(f"/requisitions/{rid}#jrf", "JRF draft saved. Raise it when it's ready for the three approvals.")


# ---------------------------------------------------------------- jobs
@app.get("/jobs", response_class=HTMLResponse)
def job_list(request: Request):
    rows = db.query("""SELECT j.*, COUNT(a.id) n, SUM(a.rank_status='done') ranked,
                       SUM(a.ai_recommendation IN ('strong_match','good_match')) good
                       FROM jobs j LEFT JOIN applications a ON a.job_id=j.id GROUP BY j.id ORDER BY j.id DESC""")
    return render(request, "jobs.html", rows=rows, zoho_ok=zoho.configured())


@app.get("/jobs/new", response_class=HTMLResponse)
def job_new(request: Request):
    return render(request, "job_form.html", job=None)


@app.post("/jobs")
def job_create(request: Request, title: str = Form(...), department: str = Form(""), location: str = Form(""),
               role_type: str = Form(""), min_exp: float = Form(0), max_exp: float = Form(0),
               must_have_skills: str = Form(""), nice_to_have_skills: str = Form(""), jd_text: str = Form(""),
               zoho_job_id: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    jid = db.insert("jobs", {"title": title, "department": department, "location": location, "role_type": role_type,
                             "min_exp": min_exp, "max_exp": max_exp, "must_have_skills": must_have_skills,
                             "nice_to_have_skills": nice_to_have_skills, "jd_text": jd_text,
                             "zoho_job_id": zoho_job_id.strip() or None})
    db.log("job", jid, "created", "manual", actor(user))
    rid = wf.jrf_draft_for_job(jid, actor(user), hod_id=user["id"])
    return back(f"/jobs/{jid}", f"Job created, with its JRF draft JRF-{rid} for HR (open it from the JRF link at the top "
                "to fill the remaining fields and raise it for approval).")


@app.get("/jobs/{jid}", response_class=HTMLResponse)
def job_detail(request: Request, jid: int, tab: str = "ranked", stage: str = "", rec: str = ""):
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not job:
        raise HTTPException(404, "Job not found")
    sql = """SELECT a.*, c.name, c.email, c.current_title, c.current_company, c.total_exp, c.source
             FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE a.job_id=?"""
    params = [jid]
    if stage:
        sql += " AND a.stage=?"
        params.append(stage)
    if rec:
        sql += " AND a.ai_recommendation=?"
        params.append(rec)
    sql += " ORDER BY (a.ai_score IS NULL), a.ai_score DESC, a.id"
    apps = db.query(sql, params)
    counts = db.one("""SELECT COUNT(*) total, SUM(rank_status='done') done, SUM(rank_status IN ('queued','running')) queued, SUM(rank_status='pending') waiting,
                       SUM(rank_status='error') errors FROM applications WHERE job_id=?""", (jid,))
    return render(request, "job_detail.html", job=job, apps=apps, counts=counts, tab=tab, f_stage=stage, f_rec=rec,
                  appr_chain=wf.chain("job_post", jid), threshold=float(db.get_setting("shortlist_threshold", "70")),
                  claude_ok=ranking.configured(), zoho_ok=zoho.configured(), auto_on=ranking.auto_rank_on(),
                  review_mode=db.get_setting("job_post_review_mode"),
                  log=db.query("SELECT * FROM activity_log WHERE entity_type='job' AND entity_id=? ORDER BY id DESC LIMIT 30", (jid,)))


@app.post("/jobs/{jid}/edit")
def job_edit(request: Request, jid: int, title: str = Form(...), department: str = Form(""), location: str = Form(""),
             role_type: str = Form(""), min_exp: float = Form(0), max_exp: float = Form(0),
             must_have_skills: str = Form(""), nice_to_have_skills: str = Form(""), jd_text: str = Form(""),
             zoho_job_id: str = Form(""), status: str = Form("open")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    db.update("jobs", jid, {"title": title, "department": department, "location": location, "role_type": role_type,
                            "min_exp": min_exp, "max_exp": max_exp, "must_have_skills": must_have_skills,
                            "nice_to_have_skills": nice_to_have_skills, "jd_text": jd_text,
                            "zoho_job_id": zoho_job_id.strip() or None, "status": status})
    db.log("job", jid, "edited", "", actor(user))
    synced = jrf_fill.sync_from_job(jid, actor(user))
    return back(f"/jobs/{jid}?tab=details", "Job updated" + (" (and its JRF draft)" if synced else "") +
                ". Use 'Re-rank all' if you changed the JD.")


@app.post("/jobs/{jid}/linkedin-draft")
def job_linkedin_draft(request: Request, jid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        post = ranking.draft_linkedin_post(db.one("SELECT * FROM jobs WHERE id=?", (jid,)))
    except Exception as e:
        return back(f"/jobs/{jid}?tab=posting", err=str(e))
    db.update("jobs", jid, {"linkedin_post_text": post})
    return back(f"/jobs/{jid}?tab=posting", "LinkedIn post drafted.")


@app.post("/jobs/{jid}/posting")
def job_posting(request: Request, jid: int, linkedin_post_text: str = Form(""), action: str = Form("save"),
                linkedin_url: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    db.update("jobs", jid, {"linkedin_post_text": linkedin_post_text})
    if action == "submit":
        wf.submit_job_post_for_review(jid, actor(user))
        return back(f"/jobs/{jid}?tab=posting", "Sent for human review. After approval it is posted to LinkedIn by your flow.")
    if action == "mark_posted":
        db.update("jobs", jid, {"posting_status": "posted", "linkedin_url": linkedin_url})
        db.log("job", jid, "marked_posted", linkedin_url, actor(user))
        return back(f"/jobs/{jid}?tab=posting", "Marked as posted.")
    return back(f"/jobs/{jid}?tab=posting", "Saved.")


@app.post("/jobs/{jid}/careers")
def job_careers(request: Request, jid: int, action: str = Form(...)):
    """Take a job off the careers website (or put it back). Nothing else changes: applicants stay, LinkedIn untouched."""
    user = current_user(request)
    require(user, "HR")
    if not db.one("SELECT id FROM jobs WHERE id=?", (jid,)):
        return back("/jobs", err="Job not found.")
    if action == "remove":
        careers.unpublish(jid, actor(user))
        return back(f"/jobs/{jid}?tab=posting", "Removed from the careers website. It disappears there within a minute.")
    if action == "vendor_remove":
        careers.vendor_unpublish(jid, actor(user))
        return back(f"/jobs/{jid}?tab=posting", "Removed from the vendor portal.")
    if action == "vendor_show":
        careers.vendor_show(jid, actor(user))
        return back(f"/jobs/{jid}?tab=posting", "Shown on the vendor portal.")
    if action == "show":
        if careers.is_vendor_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,))):
            return back(f"/jobs/{jid}?tab=posting", err="This job's JRF sourcing is Vendor — it goes only to the vendor portal.")
        db.update("jobs", jid, {"careers_published": 1,
                                "careers_published_at": db.one("SELECT careers_published_at FROM jobs WHERE id=?", (jid,))
                                ["careers_published_at"] or db.now()})
        db.log("job", jid, "published_on_careers_site", "put back by hand", actor(user))
        return back(f"/jobs/{jid}?tab=posting", "Shown on the careers website again.")
    return back(f"/jobs/{jid}?tab=posting", err="Unknown action.")


@app.post("/jobs/{jid}/upload")
async def job_upload(request: Request, jid: int, files: list[UploadFile] = File(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    n = 0
    for f in files:
        if not f.filename:
            continue
        data = await f.read()
        safe = os.path.basename(f.filename)
        path = os.path.join(db.UPLOAD_DIR, f"job{jid}_{db.now().replace(':', '').replace(' ', '_')}_{safe}")
        with open(path, "wb") as out:
            out.write(data)
        text = resume_parser.extract_text(safe, data)
        cid = db.insert("candidates", {"name": f"Candidate {os.path.splitext(safe)[0]}", "resume_file": path,
                                       "resume_text": text, "source": "Manual upload"})
        zoho.ensure_application(cid, jid, actor(user))
        n += 1
    note = "" if ranking.configured() else " Add your Claude API key in Settings to rank them."
    return back(f"/jobs/{jid}", f"Uploaded {n} resume(s).{note}")


@app.post("/jobs/{jid}/rank")
def job_rank(request: Request, jid: int, scope: str = Form("unranked")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if not ranking.configured():
        return back(f"/jobs/{jid}", err="Add your Claude API key in Settings first.")
    if scope == "all":
        ids = [r["id"] for r in db.query("SELECT id FROM applications WHERE job_id=?", (jid,))]
    else:
        ids = [r["id"] for r in db.query("SELECT id FROM applications WHERE job_id=? AND rank_status IN "
                                         "('pending','queued','error')", (jid,))]
    ranking.enqueue(ids)
    db.log("job", jid, "ranking_queued", f"{len(ids)} application(s)", actor(user))
    return back(f"/jobs/{jid}", f"Ranking {len(ids)} resume(s) in the background. Refresh to see progress.")


@app.post("/jobs/{jid}/zoho-sync")
def job_zoho_sync(request: Request, jid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        with zoho._sync_lock:
            n = zoho.sync_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,)), actor(user))
    except Exception as e:
        return back(f"/jobs/{jid}", err=f"Zoho sync failed: {e}")
    return back(f"/jobs/{jid}", f"Pulled {n} new candidate(s) from Zoho.")


@app.post("/jobs/{jid}/bulk")
async def job_bulk(request: Request, jid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    form = await request.form()
    ids = [int(i) for i in form.getlist("app_ids")]
    action = form.get("action")
    if form.get("quick"):  # one-click per-row buttons: "shortlisted:12"
        action, one = form.get("quick").split(":")
        ids = [int(one)]
    if action == "shortlist_threshold":
        t = float(db.get_setting("shortlist_threshold", "70"))
        ids = [r["id"] for r in db.query("SELECT id FROM applications WHERE job_id=? AND ai_score>=? AND stage IN "
                                         "('new','ranked')", (jid, t))]
        action = "shortlisted"
    if not ids:
        return back(f"/jobs/{jid}", err="Select at least one candidate.")
    extra = ""
    if action in ("shortlisted", "rejected", "on_hold"):
        fresh = [r["id"] for r in db.query(f"SELECT id FROM applications WHERE stage IN ('new','ranked') AND id IN "
                                           f"({','.join('?' * len(ids))})", ids)] if action == "shortlisted" else []
        for i in ids:
            wf.move_stage(i, action, actor(user), reason="Not shortlisted after ranking" if action == "rejected" else None)
        extra = shortlist.after_shortlist(fresh, actor(user), user["name"].split(" (")[0])
    elif action == "rerank":
        ranking.enqueue(ids)
    return back(f"/jobs/{jid}", f"Updated {len(ids)} candidate(s)." + extra)


# ---------------------------------------------------------------- candidates & applications
@app.get("/candidates", response_class=HTMLResponse)
def cand_list(request: Request, q: str = "", stage: str = ""):
    sql = """SELECT a.*, c.name, c.email, c.current_title, j.title job_title FROM applications a
             JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE 1=1"""
    p = []
    if q:
        sql += " AND (c.name LIKE ? OR c.email LIKE ? OR c.current_title LIKE ? OR j.title LIKE ?)"
        p += [f"%{q}%"] * 4
    if stage:
        sql += " AND a.stage=?"
        p.append(stage)
    sql += " ORDER BY a.updated_at DESC LIMIT 500"
    return render(request, "candidates.html", rows=db.query(sql, p), q=q, f_stage=stage)


@app.get("/applications/{aid}", response_class=HTMLResponse)
def app_detail(request: Request, aid: int):
    a = get_app(aid)
    ctx = dict(
        a=a, ai=json.loads(a["ai_result_json"]) if a["ai_result_json"] else None,
        interviews=db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (aid,)),
        emails=db.query("SELECT * FROM emails WHERE application_id=? ORDER BY id DESC", (aid,)),
        rfa=db.one("SELECT * FROM rfas WHERE application_id=?", (aid,)),
        docs=documents.for_app(aid), doc_sum=documents.summary(aid),
        offer=db.one("SELECT * FROM offers WHERE application_id=?", (aid,)),
        hr_chain=wf.chain("candidate_hr", aid), panel_chain=wf.chain("panel", aid), rfa_chain=wf.chain("rfa", aid),
        panel_reviews=panel_review.for_app(aid), panel_sum=panel_review.summary(aid), hr_chain_on=wf.chain_enabled("candidate_hr"),
        iv_answers=_group(panel_review.answers(aid), "interview_id"),
        feedback_labels={v: k for k, v in panel_review.FEEDBACK_OPTIONS.items()},
        panel_decisions=panel_review.DECISIONS, panel_mail_channel=mailer.default_channel(),
        public_ok=(db.get_setting("public_base_url") or "").startswith("http"),
        log=db.query("SELECT * FROM activity_log WHERE entity_type='application' AND entity_id=? ORDER BY id DESC", (aid,)),
        smtp_ok=mailer.smtp_configured(), flow_ok=bool(flows.url_for("candidate.outreach")),
        draft=None, timeline=engage.timeline(aid),
        wa=whatsapp.status(aid), wa_msgs=whatsapp.messages(aid), recommendations=engage.RECOMMENDATIONS,
        offer_link=offer_letters.public_link(aid),
    )
    if request.query_params.get("draft"):
        ctx["draft"] = ranking.draft_outreach(aid, current_user(request)["name"].split(" (")[0])
    ctx.update(cportal=portal.for_app(aid), portal_url=portal.login_url())
    return render(request, "application.html", **ctx)


def _resume_path(cid):
    c = db.one("SELECT resume_file FROM candidates WHERE id=?", (cid,))
    if not c or not c["resume_file"]:
        raise HTTPException(404, "No resume file stored")
    path = c["resume_file"]
    if not os.path.exists(path):  # moved to another laptop/folder: look in this copy's uploads folder
        path = os.path.join(db.UPLOAD_DIR, os.path.basename(path.replace("\\", "/")))
    if not os.path.exists(path):
        raise HTTPException(404, "Resume file not found in the uploads folder")
    return path


@app.get("/resume/{cid}")
def resume_file(cid: int):
    path = _resume_path(cid)
    return FileResponse(path, filename=os.path.basename(path))


@app.get("/resume/{cid}/view")
def resume_view_file(cid: int):
    """The resume shown inside the candidate page: PDF / image / text inline, DOCX as a read-only HTML page."""
    path = _resume_path(cid)
    k = resume_view.kind(path)
    if k == "docx":
        name = db.one("SELECT name FROM candidates WHERE id=?", (cid,))["name"]
        try:
            page = resume_view.docx_html(path, title=f"Resume — {name}")
        except Exception as e:
            raise HTTPException(422, f"This Word file couldn't be shown ({e}). Use Download instead.")
        # the page is built from the file's text (escaped); no scripts allowed in it
        return HTMLResponse(page, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                                           "X-Content-Type-Options": "nosniff"})
    ext = os.path.splitext(path)[1].lower()
    if k in ("pdf", "image", "text"):
        return FileResponse(path, media_type=resume_view.INLINE_TYPES[ext], filename=os.path.basename(path),
                            content_disposition_type="inline", headers={"X-Content-Type-Options": "nosniff"})
    raise HTTPException(415, f"{ext or 'This'} files can't be shown in the browser. Use Download instead.")


@app.post("/applications/{aid}/stage")
def app_stage(request: Request, aid: int, stage: str = Form(...), reason: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if stage not in wf.STAGE_LABEL:
        raise HTTPException(400, "Unknown stage")
    was = get_app(aid)["stage"]
    wf.move_stage(aid, stage, actor(user), reason=reason or None)
    extra = shortlist.after_shortlist([aid], actor(user), user["name"].split(" (")[0])         if stage == "shortlisted" and was in ("new", "ranked") else ""
    return back(f"/applications/{aid}", f"Moved to {wf.STAGE_LABEL[stage]}." + extra)


@app.post("/applications/{aid}/rerank")
def app_rerank(request: Request, aid: int):
    if not ranking.configured():
        return back(f"/applications/{aid}", err="Add your Claude API key in Settings first.")
    ranking.enqueue([aid])
    return back(f"/applications/{aid}", "Re-ranking in the background — refresh in a few seconds.")


@app.post("/applications/{aid}/outreach")
def app_outreach(request: Request, aid: int, to_email: str = Form(...), subject: str = Form(...),
                 body: str = Form(...), channel: str = Form("smtp")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    status, error = mailer.send(aid, to_email, subject, body, channel)
    if status == "failed":
        return back(f"/applications/{aid}", err=f"Email failed: {error}")
    a = get_app(aid)
    if not a["email"]:
        db.execute("UPDATE candidates SET email=? WHERE id=?", (to_email, a["candidate_id"]))
    if a["stage"] in ("new", "ranked", "shortlisted"):
        wf.move_stage(aid, "contacted", actor(user))
    return back(f"/applications/{aid}", "Email sent." if status == "sent" else "Email logged (send it yourself).")


@app.post("/applications/{aid}/response")
async def app_response(request: Request, aid: int, notice_period_days: str = Form(""), current_ctc: str = Form(""),
                 expected_ctc: str = Form(""), candidate_response: str = Form(""), action: str = Form("save")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    upd = {"notice_period_days": int(notice_period_days) if notice_period_days.strip().isdigit() else None,
           "current_ctc": current_ctc, "expected_ctc": expected_ctc, "candidate_response": candidate_response,
           "updated_at": db.now()}
    form = await request.form()
    for k in ("preferred_location", "availability"):  # also collected by the WhatsApp bot
        if k in form:
            upd[k] = str(form.get(k) or "").strip()[:200]
    db.update("applications", aid, upd)
    a = get_app(aid)
    if a["stage"] in ("new", "ranked", "shortlisted", "contacted"):
        wf.move_stage(aid, "responded", actor(user))
    if action == "request_hr":
        if not wf.chain_enabled("candidate_hr"):   # no HR approval step any more → straight to screening
            wf.move_stage(aid, "screening", actor(user))
            return back(f"/applications/{aid}#screening", "Candidate matches — moved to screening.")
        wf.move_stage(aid, "hr_approval", actor(user))
        wf.start_chain("candidate_hr", aid, actor(user))
        return back(f"/applications/{aid}", "Sent to HR for approval to proceed.")
    if action == "not_matching":
        wf.move_stage(aid, "rejected", actor(user), reason="Notice period / CTC / criteria not matching")
        return back(f"/applications/{aid}", "Marked as not matching.")
    return back(f"/applications/{aid}", "Candidate response saved.")


@app.post("/applications/{aid}/screening")
def app_screening(request: Request, aid: int, screening_notes: str = Form(""), action: str = Form("save")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    db.update("applications", aid, {"screening_notes": screening_notes, "updated_at": db.now()})
    if action == "pass":
        wf.move_stage(aid, "panel_review", actor(user))
        if wf.chain_enabled("panel"):
            wf.start_chain("panel", aid, actor(user))
            return back(f"/applications/{aid}", "Screening passed. Profile sent to panel for review.")
        return back(f"/applications/{aid}#panel", "Screening passed — add the panel's email ids and send the profile for review.")
    if action == "fail":
        wf.move_stage(aid, "rejected", actor(user), reason="Failed manual screening")
        return back(f"/applications/{aid}", "Marked as screening failed.")
    return back(f"/applications/{aid}", "Screening notes saved.")


@app.post("/applications/{aid}/interviews")
def app_interview(request: Request, aid: int, round: int = Form(...), panel_names: str = Form(""),
                  scheduled_at: str = Form(""), mode: str = Form("online"), meeting_link: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if db.one("SELECT id FROM interviews WHERE application_id=? AND round=? AND result='scheduled'", (aid, round)):
        return back(f"/applications/{aid}", err=f"Round {round} is already scheduled.")
    db.insert("interviews", {"application_id": aid, "round": round, "panel_names": panel_names,
                             "scheduled_at": scheduled_at.replace("T", " "), "mode": mode, "meeting_link": meeting_link})
    wf.move_stage(aid, f"interview_{round}", actor(user))
    return back(f"/applications/{aid}", f"Interview round {round} scheduled.")


@app.post("/interviews/{iid}/feedback")
def interview_feedback(request: Request, iid: int, rating: int = Form(...), feedback: str = Form(""),
                       result: str = Form(...), recommendation: str = Form(""), technical_rating: str = Form(""),
                       communication_rating: str = Form(""), culture_rating: str = Form(""),
                       strengths: str = Form(""), concerns: str = Form("")):
    user = current_user(request)
    require(user, "PANEL", "HR", "RECRUITER")
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    if result not in ("passed", "failed", "no_show"):
        return back(f"/applications/{iv['application_id']}#interviews", err="Pick a result.")
    if recommendation and recommendation not in engage.RECOMMENDATIONS:
        recommendation = ""
    num = lambda v: int(v) if str(v).isdigit() and 1 <= int(v) <= 5 else None
    db.update("interviews", iid, {"rating": rating, "feedback": feedback, "result": result,
                                  "recommendation": recommendation or None, "technical_rating": num(technical_rating),
                                  "communication_rating": num(communication_rating), "culture_rating": num(culture_rating),
                                  "strengths": strengths.strip() or None, "concerns": concerns.strip() or None,
                                  "feedback_by": actor(user), "feedback_at": db.now()})
    aid = iv["application_id"]
    db.log("application", aid, f"interview_{iv['round']}_{result}",
           f"Rating {rating}/5 · {engage.RECOMMENDATIONS.get(recommendation, '-')}: {feedback[:300]}", actor(user))
    if result in ("failed", "no_show"):
        wf.move_stage(aid, "rejected", actor(user), reason=f"Interview round {iv['round']} {result}")
    documents.after_interview_result(aid, iv["round"], result, actor(user))
    return back(f"/applications/{aid}", "Feedback saved.")


@app.post("/interviews/{iid}/ask-feedback")
def interview_ask_feedback(request: Request, iid: int):
    """HR: email the interviewers a feedback question with answer buttons (Power Automate)."""
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    iv = db.one("SELECT application_id FROM interviews WHERE id=?", (iid,))
    if not iv:
        raise HTTPException(404, "Interview not found")
    n, msg = panel_review.ask_feedback(iid, actor(user))
    return back(f"/applications/{iv['application_id']}#interviews", msg if n else None, None if n else msg)


@app.post("/interviews/{iid}/decide")
def interview_decide(request: Request, iid: int, action: str = Form(...), note: str = Form("")):
    """HR decides after the interview (owner, 27 Nov 2026): next round, proceed with the candidate now (after round
    1, 2 or 3 → HR discussion + documents on WhatsApp) or not selected."""
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    if not iv:
        raise HTTPException(404, "Interview not found")
    aid = iv["application_id"]
    if action not in ("next", "proceed", "reject"):
        return back(f"/applications/{aid}#interviews", err="Unknown decision.")
    result = "failed" if action == "reject" else "passed"
    fb = (iv.get("feedback") or "").strip()
    if note.strip():
        fb = (fb + ("\n" if fb else "") + f"HR: {note.strip()}")[:4000]
    db.update("interviews", iid, {"result": result, "feedback": fb or f"HR decision: {action}",
                                  "feedback_by": iv.get("feedback_by") or actor(user), "feedback_at": iv.get("feedback_at") or db.now()})
    db.log("application", aid, f"interview_{iv['round']}_{result}", f"HR decision: {action}" + (f" — {note.strip()[:300]}" if note.strip() else ""), actor(user))
    documents.after_interview_result(aid, iv["round"], result, actor(user))
    if action == "reject":
        wf.move_stage(aid, "rejected", actor(user), reason=f"Not selected after interview round {iv['round']}")
        return back(f"/applications/{aid}", "Marked not selected.")
    if action == "proceed":
        return _proceed(aid, user)
    if iv["round"] >= 3:
        return back(f"/applications/{aid}#interviews", "Round 3 passed — proceed with the candidate to collect documents and raise the RFA.")
    return back(f"/applications/{aid}#interviews", f"Round {iv['round']} passed — schedule round {iv['round'] + 1}.")


def _proceed(aid, user):
    """Owner (27 Nov 2026): proceeding asks the candidate for the documents on WhatsApp AND by email, with HR in CC."""
    documents.start_hr_discussion(aid, actor(user))
    wa_ok, wa_msg = whatsapp.request_documents(aid, actor(user))
    em_ok, em_msg = documents.request_documents(aid, actor(user), user["name"].split(" (")[0], cc_extra=user.get("email") or "")
    pt = ""
    cp = portal.for_app(aid)
    if portal.enabled() and not (cp and cp["active"] and cp["sent_at"]):   # not sent at shortlist already
        try:
            _ok, pt = portal.issue(aid, actor(user))
            pt = " " + pt
        except Exception as e:
            pt = f" Portal: error ({e})"
    return back(f"/applications/{aid}#documents", "Proceeding with the candidate → HR discussion & documents. "
                + (f"WhatsApp: asked for the documents. " if wa_ok else f"WhatsApp: {wa_msg}. ")
                + (f"Email: {em_msg} (HR in CC)" if em_ok else f"Email: {em_msg}") + pt)


@app.post("/applications/{aid}/rfa")
async def app_rfa(request: Request, aid: int, proposed_ctc: str = Form(""), proposed_designation: str = Form(""),
            proposed_joining_date: str = Form(""), justification: str = Form(""), docs_later: str = Form(""),
            from_form: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    form = await request.form()
    data = rfa_fields.from_form(form) if "proposed_fixed_ctc" in form else {}
    if data:   # the full RFA form (owner's Excel format)
        rfa_fields.save(aid, data, actor(user))
        v = rfa_fields.values(aid, actor(user))
        proposed_ctc = v.get("proposed_fixed_ctc") or proposed_ctc
        proposed_designation = v.get("proposed_designation") or proposed_designation
        proposed_joining_date = v.get("expected_joining_date") or proposed_joining_date
        justification = v.get("justification") or justification
    try:
        documents.raise_rfa(aid, actor(user), proposed_ctc, proposed_designation, proposed_joining_date, justification,
                            docs_later=bool(docs_later) and user["role"] in ("HR", "ADMIN"))
    except ValueError as e:
        return back(f"/applications/{aid}/rfa/form" if from_form else f"/applications/{aid}#documents", err=str(e))
    return back(f"/applications/{aid}", "RFA raised with all candidate details. Approval chain: HR → Finance → CEO.")


@app.post("/applications/{aid}/rfa/save")
async def app_rfa_save(request: Request, aid: int):
    """Save the RFA form: HR / recruiter before raising, or an approver (HR head, Finance head, CEO, Admin) while the
    RFA is in approval (owner, 27 Nov 2026: all three levels may edit the request)."""
    user = current_user(request)
    in_approval = wf.chain_status("rfa", aid) == "pending"
    if in_approval:
        if not wf.may_edit_in_approval("rfa", aid, user):
            raise HTTPException(403, "Only the RFA's approvers (HR head, Finance head, CEO) can edit it while it is in approval.")
    else:
        require(user, "HR", "RECRUITER")
    data = rfa_fields.from_form(await request.form())
    changed = rfa_fields.save(aid, data, actor(user), during_approval=in_approval)
    if in_approval:
        return back(f"/applications/{aid}/rfa/form", "RFA updated" + (f" ({len(changed)} field(s))" if changed else " (nothing changed)")
                    + " — the approval continues with the new details.")
    return back(f"/applications/{aid}/rfa/form", "RFA form saved as a draft.")


@app.get("/applications/{aid}/rfa/form", response_class=HTMLResponse)
def app_rfa_form(request: Request, aid: int):
    user = current_user(request)
    approver_edit = wf.chain_status("rfa", aid) == "pending" and wf.may_edit_in_approval("rfa", aid, user)
    if not approver_edit:
        require(user, "HR", "RECRUITER", "FINANCE", "CEO")
    a = get_app(aid)
    packet = wf.approval_packet("rfa", aid, show_ctc=True)
    ivs = db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (aid,))
    rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (aid,)) or {}
    lines = []
    for i in ivs:
        if i["feedback"]:
            lines.append(f"Round {i['round']}: {i['result']}, {i['rating'] or '-'}/5"
                         + (f", {engage.RECOMMENDATIONS.get(i.get('recommendation'), '')}" if i.get("recommendation") else "")
                         + (f". Strengths: {i['strengths']}" if i.get("strengths") else "")
                         + (f". Concerns: {i['concerns']}" if i.get("concerns") else ""))
    suggested = (rfa.get("justification") or "").strip() or "\n".join(
        x for x in [a.get("hr_discussion_notes") or "", "Interview feedback:\n" + "\n".join(lines) if lines else "",
                    f"AI match score {a['ai_score']} ({(a['ai_recommendation'] or '').replace('_', ' ')})" if a["ai_score"] is not None else ""] if x)
    passed = sum(1 for i in ivs if i["result"] == "passed")
    return render(request, "rfa_form.html", a=a, p=packet, interviews=ivs, rfa=rfa, suggested=suggested, passed=passed,
                  doc_sum=documents.summary(aid), recommendations=engage.RECOMMENDATIONS,
                  can_raise=a["stage"] == "hr_discussion" or (a["stage"] == "interview_3" and passed >= 3),
                  chain_open=wf.chain_status("rfa", aid) in ("pending",), approver_edit=approver_edit,
                  rf=rfa_fields, rv=rfa_fields.values(aid, actor(user)), show_money=access.can(user, "see_ctc"),
                  rfa_chain=wf.chain("rfa", aid), hr_like=user["role"] in ("HR", "RECRUITER", "ADMIN"))


# ---------------------------------------------------------------- HR discussion & documents
@app.post("/applications/{aid}/hr-discussion")
def app_hr_discussion(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    passed = db.one("SELECT COUNT(*) n FROM interviews WHERE application_id=? AND result='passed'", (aid,))["n"]
    if passed < 1:   # owner (27 Nov 2026): HR may proceed after round 1, 2 or 3
        return back(f"/applications/{aid}", err="At least one interview round must be passed first.")
    return _proceed(aid, user)


@app.post("/applications/{aid}/hr-discussion/save")
async def app_hr_discussion_save(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    documents.save_hr_discussion(aid, dict(await request.form()), actor(user))
    return back(f"/applications/{aid}#documents", "HR discussion saved.")


@app.post("/applications/{aid}/documents/request")
def app_docs_request(request: Request, aid: int, reminder: int = Form(0)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    ok_, msg = documents.request_documents(aid, actor(user), current_user(request)["name"].split(" (")[0],
                                           reminder=bool(reminder))
    return back(f"/applications/{aid}#documents", msg if ok_ else None, None if ok_ else msg)


@app.post("/applications/{aid}/documents/add")
def app_docs_add(request: Request, aid: int, name: str = Form(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    documents.add_document(aid, name, actor(user))
    return back(f"/applications/{aid}#documents", "Document added to the checklist.")


@app.post("/documents/{did}/upload")
async def doc_upload(request: Request, did: int, file: UploadFile = File(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    d = db.one("SELECT application_id FROM candidate_documents WHERE id=?", (did,))
    if not d:
        raise HTTPException(404, "Document not found")
    try:
        documents.save_upload(did, file.filename, await file.read(), actor(user))
    except ValueError as e:
        return back(f"/applications/{d['application_id']}#documents", err=str(e))
    return back(f"/applications/{d['application_id']}#documents", "Document uploaded and pre-checked — HR can verify it now.")


@app.post("/documents/{did}/decide")
def doc_decide(request: Request, did: int, decision: str = Form(...), notes: str = Form("")):
    user = current_user(request)
    require(user, "HR")  # verification is HR's call — the agent only pre-checks
    try:
        aid = documents.decide(did, decision, actor(user), notes)
    except ValueError as e:
        d = db.one("SELECT application_id FROM candidate_documents WHERE id=?", (did,))
        return back(f"/applications/{d['application_id'] if d else ''}#documents", err=str(e))
    return back(f"/applications/{aid}#documents", f"Document marked {decision}.")


@app.get("/documents/{did}/file")
def doc_file(request: Request, did: int):
    require(current_user(request), "HR", "RECRUITER", "FINANCE", "CEO")
    path, name = documents.file_for(did)
    if not path:
        raise HTTPException(404, "File not found")
    return FileResponse(path, filename=name or os.path.basename(path))


@app.post("/applications/{aid}/offer")
def app_offer(request: Request, aid: int, ctc: str = Form(...), designation: str = Form(""),
              joining_date: str = Form("")):
    user = current_user(request)
    require(user, "HR")
    if wf.chain_status("rfa", aid) != "approved":
        return back(f"/applications/{aid}", err="RFA must be fully approved before releasing the offer.")
    existing = db.one("SELECT id FROM offers WHERE application_id=?", (aid,))
    data = {"ctc": ctc, "designation": designation, "joining_date": joining_date, "status": "released"}
    if existing:
        db.update("offers", existing["id"], data)
    else:
        db.insert("offers", dict(data, application_id=aid))
    wf.move_stage(aid, "offer", actor(user))
    offer_letters.ensure_token(aid)
    if db.get_setting("offer_auto_send", "0") == "1":
        ok_, msg = offer_letters.send(aid, actor(user))
        return back(f"/applications/{aid}", f"Offer released. Letter link — {msg}")
    return back(f"/applications/{aid}", "Offer released. Use “Send offer letter” to share the link on WhatsApp and email.")


@app.post("/applications/{aid}/offer/upload")
async def app_offer_upload(request: Request, aid: int, letter: UploadFile = File(...), send_now: str = Form("")):
    """HR uploads the offer letter (after the RFA's 3 levels are approved); 'send_now' mails it (normal mail, attached)
    and shares the accept link on WhatsApp."""
    user = current_user(request)
    require(user, "HR")
    data = await letter.read(offer_letters.MAX_LETTER + 1)
    try:
        offer_letters.save_letter(aid, letter.filename or "", data, actor(user))
    except ValueError as e:
        return back(f"/applications/{aid}#offer", err=str(e))
    if send_now:
        ok_, msg = offer_letters.send(aid, actor(user))
        return back(f"/applications/{aid}#offer", ("Offer letter uploaded and sent — " + msg) if ok_ else None,
                    None if ok_ else "Uploaded, but not sent: " + msg)
    return back(f"/applications/{aid}#offer", "Offer letter uploaded. Use “Send offer letter” to email it and share it on WhatsApp.")


@app.get("/webhooks/offer/{token}/letter")
def offer_public_letter(token: str):
    aid = offer_letters.by_token(token)
    o = db.one("SELECT letter_file, letter_name FROM offers WHERE application_id=?", (aid,)) if aid else None
    if not o or not o["letter_file"] or not os.path.exists(o["letter_file"]):
        raise HTTPException(404, "Not found")
    offer_letters.mark_viewed(aid)
    return FileResponse(o["letter_file"], filename=o["letter_name"] or os.path.basename(o["letter_file"]),
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@app.post("/webhooks/offer/{token}/accept", response_class=HTMLResponse)
def offer_public_accept(token: str):
    aid = offer_letters.by_token(token)
    if not aid:
        raise HTTPException(404, "This link is not valid.")
    first = offer_letters.accept(aid)
    return HTMLResponse(offer_letters.html_page(aid, token, public=True,
                        message="✅ Thank you — you have accepted the offer. Our HR team will be in touch about joining."
                        if first else ""), headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@app.post("/offers/{oid}/seen")
def offer_seen(request: Request, oid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    db.update("offers", oid, {"accept_seen": 1})
    return back(request.headers.get("referer") or "/offers", "Noted.")


@app.post("/applications/{aid}/offer/send")
def app_offer_send(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR")
    ok_, msg = offer_letters.send(aid, actor(user))
    return back(f"/applications/{aid}", msg if ok_ else None, None if ok_ else msg)


@app.get("/applications/{aid}/offer/letter", response_class=HTMLResponse)
def app_offer_letter(request: Request, aid: int):
    require(current_user(request), "HR", "RECRUITER", "FINANCE", "CEO")
    token = offer_letters.ensure_token(aid)
    if not token:
        raise HTTPException(404, "No offer yet")
    return HTMLResponse(offer_letters.html_page(aid, f"/webhooks/offer/{token}"))


@app.get("/webhooks/offer/{token}", response_class=HTMLResponse)
def offer_public(token: str):
    """The candidate's private offer-letter link (through the tunnel). .pdf on the end downloads the PDF."""
    pdf = token.endswith(".pdf")
    aid = offer_letters.by_token(token[:-4] if pdf else token)
    if not aid:
        raise HTTPException(404, "This link is not valid.")
    offer_letters.mark_viewed(aid)
    if pdf:
        return Response(offer_letters.pdf_bytes(aid), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="Offer-letter-{aid}.pdf"',
                                 "Cache-Control": "no-store"})
    return HTMLResponse(offer_letters.html_page(aid, token.split("/")[-1], public=True), headers={"Cache-Control": "no-store",
                                                                             "X-Robots-Tag": "noindex"})


@app.post("/applications/{aid}/offer-status")
def app_offer_status(request: Request, aid: int, status: str = Form(...)):
    user = current_user(request)
    require(user, "HR")
    o = db.one("SELECT id FROM offers WHERE application_id=?", (aid,))
    if not o:
        return back(f"/applications/{aid}", err="No offer yet.")
    upd = {"status": status}
    if status == "joined":
        upd["onboarded_at"] = db.now()
        wf.move_stage(aid, "onboarded", actor(user))
    elif status == "declined":
        wf.move_stage(aid, "withdrawn", actor(user), reason="Offer declined")
    db.update("offers", o["id"], upd)
    db.log("application", aid, f"offer_{status}", "", actor(user))
    return back(f"/applications/{aid}", f"Offer marked {status}.")


# ---------------------------------------------------------------- approvals, interviews, offers
APPROVAL_ORDER = ["jrf", "rfa", "job_post", "panel", "candidate_hr"]


@app.get("/approvals", response_class=HTMLResponse)
def approvals(request: Request, type: str = ""):
    """Owner (29 Nov 2026): approvals grouped by type, with a filter row (All · JRF · RFA · …)."""
    user = current_user(request)
    mine = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                 link=wf.entity_link(a["entity_type"], a["entity_id"]),
                 details=_approval_details(a)) for a in wf.pending_for_user(user)]
    recent = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                   link=wf.entity_link(a["entity_type"], a["entity_id"]))
              for a in db.query("SELECT * FROM approvals WHERE status IN ('approved','rejected') "
                                "ORDER BY decided_at DESC LIMIT 30")]
    all_pending = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                        link=wf.entity_link(a["entity_type"], a["entity_id"]),
                        chain=wf.chain_view(a["entity_type"], a["entity_id"]), people=access.approvers(a["approver_role"]))
                   for a in wf.pending_for_role("ADMIN")]
    types = [t for t in APPROVAL_ORDER if any(x["entity_type"] == t for x in mine + all_pending)] +         sorted({x["entity_type"] for x in mine + all_pending} - set(APPROVAL_ORDER))
    counts = {t: sum(x["entity_type"] == t for x in mine) for t in types}
    if type:
        mine = [x for x in mine if x["entity_type"] == type]
        all_pending = [x for x in all_pending if x["entity_type"] == type]
        recent = [x for x in recent if x["entity_type"] == type]
    groups = [(t, [x for x in mine if x["entity_type"] == t]) for t in types]
    groups = [(t, xs) for t, xs in groups if xs]
    return render(request, "approvals.html", mine=mine, groups=groups, recent=recent, all_pending=all_pending,
                  types=types, counts=counts, f_type=type, type_icon=mydesk.TYPE_ICON)


def _approval_details(a):
    et, eid = a["entity_type"], a["entity_id"]
    if et == "jrf":
        # every JRF field for every approval level (HR, Finance, CEO all decide on the full form)
        r = db.one("SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id WHERE r.id=?", (eid,))
        return jrf_fields.approval_fields(r, show_money=True) if r else []
    if et == "job_post":
        j = db.one("SELECT * FROM jobs WHERE id=?", (eid,))
        return [("LinkedIn post", j["linkedin_post_text"] or "(no post text — JD will be used)")]
    ap = get_app(eid)
    rows = [("AI score", f"{ap['ai_score'] or '-'} ({(ap['ai_recommendation'] or '-').replace('_', ' ')})"),
            ("Notice period", f"{ap['notice_period_days']} days" if ap["notice_period_days"] is not None else "-"),
            ("Current / expected CTC", f"{ap['current_ctc'] or '-'} / {ap['expected_ctc'] or '-'}")]
    if et == "panel":
        rows.append(("Screening notes", ap["screening_notes"] or "-"))
    if et == "rfa":
        rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (eid,))
        ivs = db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (eid,))
        ds = documents.summary(eid)
        rows.append(("Documents", f"{ds['verified']}/{ds['total']} verified" if ds["total"] else "none recorded"))
        if ap.get("hr_discussion_notes"):
            rows.append(("HR discussion", ap["hr_discussion_notes"]))
        rows += [("Proposed CTC", rfa["proposed_ctc"]), ("Designation", rfa["proposed_designation"]),
                 ("Joining", rfa["proposed_joining_date"]), ("Justification", rfa["justification"])]
        rows += [(f"Round {i['round']} ({i['result']})", f"{i['rating'] or '-'}/5 — {i['feedback'] or ''}") for i in ivs]
    return rows


@app.post("/approvals/{apid}/decide")
def approval_decide(request: Request, apid: int, decision: str = Form(...), comments: str = Form("")):
    user = current_user(request)
    try:
        if not access.is_active(user):
            raise PermissionError("This user is deactivated.")
        wf.decide(apid, decision, comments, user["name"], user["role"], approver=user)
    except (ValueError, PermissionError) as e:
        return back(request.headers.get("referer") or "/approvals", err=str(e))   # stay on the page you clicked on
    return back(request.headers.get("referer") or "/approvals", "Decision recorded.")


@app.get("/interviews", response_class=HTMLResponse)
def interviews(request: Request):
    user = current_user(request)
    if panel_only(user):
        up, past = my_interviews(user)
        return render(request, "panel_home.html", upcoming=up, past=past)
    return render(request, "interviews.html", groups=engage.interview_groups(), channel=mailer.default_channel())


@app.get("/offers", response_class=HTMLResponse)
def offers(request: Request):
    rows = db.query("""SELECT o.*, c.name, j.title, a.id aid FROM offers o JOIN applications a ON a.id=o.application_id
                       JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id ORDER BY o.id DESC""")
    rfas = db.query("""SELECT r.*, c.name, j.title, a.id aid FROM rfas r JOIN applications a ON a.id=r.application_id
                       JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                       WHERE r.status='approved' AND a.stage='rfa'""")
    return render(request, "offers.html", rows=rows, rfas=rfas)


# ---------------------------------------------------------------- MITRA Agent
def _agent_page(request, preview=None):
    s = {r["key"]: r["value"] for r in db.query("SELECT * FROM settings")}
    return render(request, "agent.html", s=s, steps=agent.STEPS, wa_steps=whatsapp.STEPS, wa_models=whatsapp.BOT_MODELS,
                  wa_ready=whatsapp.configured(),
                  actions=agent.recent(), inbox=inbox.status(),
                  last_run=db.get_setting("agent_last_run"), preview=preview)


@app.post("/inbox/settings")
def inbox_settings(request: Request, switch: str = Form(""), inbox_folder: str = Form(None),
                   inbox_interval_seconds: str = Form("")):
    """Resume inbox folder: ON/OFF switch, folder path and scan interval."""
    user = current_user(request)
    require(user, "HR", "ADMIN")
    if inbox_folder is not None:
        path = inbox_folder.strip()
        if path and not os.path.isabs(path):
            return back("/agent#inbox", err="Enter a full folder path, e.g. D:\\Resume Inbox")
        db.set_setting("inbox_folder", path)
    if inbox_interval_seconds.strip().isdigit():
        db.set_setting("inbox_interval_seconds", str(max(10, int(inbox_interval_seconds))))
    if switch in ("0", "1"):
        db.set_setting("inbox_enabled", switch)
        db.log("system", 0, "inbox_" + ("on" if switch == "1" else "off"), inbox.folder(), actor(user))
    try:
        inbox.ensure_folders()
    except OSError as e:
        return back("/agent#inbox", err=f"Can't use that folder: {e}")
    if switch == "1":
        return back("/agent#inbox", f"Resume inbox is ON. Drop resumes into the job folders in {inbox.folder()}.")
    return back("/agent#inbox", "Resume inbox is OFF." if switch == "0" else "Saved. Job folders are ready.")


@app.post("/inbox/scan")
def inbox_scan(request: Request):
    require(current_user(request), "HR", "RECRUITER", "ADMIN")
    try:
        n = inbox.scan_once()
    except OSError as e:
        return back("/agent#inbox", err=f"Can't read the inbox folder: {e}")
    return back("/agent#inbox", f"Scanned: {n['imported']} imported, {n['duplicate']} duplicate(s), {n['failed']} failed.")


@app.get("/agent", response_class=HTMLResponse)
def agent_page(request: Request):
    return _agent_page(request)


@app.post("/agent/preview", response_class=HTMLResponse)
def agent_preview(request: Request):
    require(current_user(request), "HR", "RECRUITER")
    res = agent.run_once(dry_run=True)
    if res.get("busy"):
        return back("/agent", err="The agent is running right now — try again in a moment.")
    return _agent_page(request, preview=res["items"])


@app.post("/agent/run")
def agent_run(request: Request, next: str = Form("")):
    user = current_user(request)
    require(user, "HR")
    dest = "/agent/live" if next == "/agent/live" else "/agent"
    if not agent.enabled():
        return back(dest, err="Switch the agent on first.")
    res = agent.run_once()
    if res.get("busy"):
        return back(dest, err="The agent is already running.")
    done = sum(i["status"] == "done" for i in res["items"])
    return back(dest, f"Agent ran: {done} action(s) done.")


@app.post("/agent/switch")
def agent_switch(request: Request, on: str = Form(...), next: str = Form("")):
    user = current_user(request)
    require(user, "HR")
    db.set_setting("agent_enabled", "1" if on == "1" else "0")
    db.log("system", 0, "agent_" + ("on" if on == "1" else "off"), "", actor(user))
    if on == "1":  # switching on opens the live dashboard
        return back("/agent/live", "MITRA Agent is ON — watch it work here.")
    return back("/agent/live" if next == "/agent/live" else "/agent", "MITRA Agent is OFF.")


@app.get("/agent/live", response_class=HTMLResponse)
def agent_live(request: Request):
    return render(request, "agent_live.html")


@app.get("/agent/live.json")
def agent_live_json(request: Request):
    """Read-only numbers for the live dashboard (polled every 3 s)."""
    current_user(request)
    return JSONResponse(live.stats(), headers={"Cache-Control": "no-store"})


@app.post("/agent/settings")
async def agent_settings(request: Request):
    user = current_user(request)
    require(user, "HR")
    form = await request.form()
    for key, _ in agent.STEPS:
        db.set_setting(key, "1" if form.get(key) == "1" else "0")
    db.set_setting("agent_outreach_whatsapp", "1" if form.get("agent_outreach_whatsapp") == "1" else "0")
    for key in ("agent_interval_minutes", "agent_reminder_hours", "doc_due_days", "agent_outreach_per_run"):
        v = (form.get(key) or "").strip()
        if v.isdigit() and int(v) > 0:
            db.set_setting(key, v)
    if form.get("document_checklist") is not None:
        lines = [ln.strip() for ln in form.get("document_checklist").splitlines() if ln.strip()]
        if lines:
            db.set_setting("document_checklist", "\n".join(lines))
    db.log("system", 0, "agent_settings_saved", "", actor(user))
    return back("/agent", "Agent settings saved.")



# ---------------------------------------------------------------- WhatsApp (Meta Cloud API)
@app.get("/webhooks/whatsapp")
def whatsapp_verify(request: Request):
    """Meta's one-time webhook check: echo hub.challenge when hub.verify_token matches Settings."""
    from fastapi.responses import PlainTextResponse
    challenge = whatsapp.provider().verify_subscription(dict(request.query_params))
    if challenge is None:
        raise HTTPException(403, "Verify token does not match Settings → WhatsApp")
    return PlainTextResponse(challenge)


@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request):
    """Incoming WhatsApp messages and delivery statuses. Rejected unless Meta's signature matches the app secret."""
    raw = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}
    if not whatsapp.provider().verify_signature(raw, headers):
        raise HTTPException(401, "Bad or missing signature")
    try:
        payload = json.loads(raw or b"{}")
    except Exception:
        raise HTTPException(400, "Body is not JSON")
    from starlette.concurrency import run_in_threadpool
    n = await run_in_threadpool(whatsapp.handle_webhook, payload)  # on Vercel the bot replies inside this request
    return {"status": "ok", "messages": n}


def _wa_back(aid, ok, info, done):
    return back(f"/applications/{aid}#whatsapp", done if ok else None, None if ok else info)


@app.post("/applications/{aid}/whatsapp/consent")
def wa_consent(request: Request, aid: int, phone: str = Form(""), consent: str = Form("0")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    get_app(aid)
    ok, info = whatsapp.set_consent(aid, phone, consent == "1", actor(user))
    return _wa_back(aid, ok, info, "WhatsApp consent saved." if consent == "1" else "WhatsApp consent removed.")


@app.post("/applications/{aid}/whatsapp/template")
def wa_template(request: Request, aid: int, which: str = Form(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if which not in ("optin", "followup"):
        raise HTTPException(400, "Unknown template")
    ok, info = whatsapp.send_template(aid, which, actor(user))
    return _wa_back(aid, ok, info, f"WhatsApp {'opt-in' if which == 'optin' else 'follow-up'} message {info}.")


@app.post("/applications/{aid}/whatsapp/send")
def wa_send(request: Request, aid: int, text: str = Form(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    ok, info = whatsapp.send_text(aid, text, actor(user))
    return _wa_back(aid, ok, info, f"WhatsApp message {info}.")


@app.post("/applications/{aid}/whatsapp/takeover")
def wa_takeover(request: Request, aid: int, mode: str = Form("human")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if mode == "bot":
        whatsapp.hand_back(aid, actor(user))
        return _wa_back(aid, True, "", "The MITRA bot is answering this chat again.")
    whatsapp.take_over(aid, actor(user))
    return _wa_back(aid, True, "", "You have taken over this chat — the bot stays quiet until you hand it back.")


@app.get("/whatsapp/messages/{mid}/file")
def wa_media(request: Request, mid: int):
    require(current_user(request), "HR", "RECRUITER")
    m = db.one("SELECT * FROM wa_messages WHERE id=?", (mid,))
    if not m or not m["media_path"] or not os.path.exists(m["media_path"]):
        raise HTTPException(404, "File not found")
    return FileResponse(m["media_path"], filename=m["media_name"] or os.path.basename(m["media_path"]))


@app.post("/whatsapp/messages/{mid}/file-as")
def wa_file_as(request: Request, mid: int, doc_id: int = Form(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        aid = whatsapp.file_as_document(mid, doc_id, actor(user))
    except ValueError as e:
        m = db.one("SELECT application_id FROM wa_messages WHERE id=?", (mid,))
        return back(f"/applications/{m['application_id'] if m else 0}#whatsapp", err=str(e))
    return back(f"/applications/{aid}#documents", "File saved as the document — HR still verifies it.")


@app.get("/whatsapp", response_class=HTMLResponse)
def wa_inbox(request: Request, q: str = ""):
    require(current_user(request), "HR", "RECRUITER")
    data = whatsapp.inbox()
    if q.strip():
        k = q.strip().lower()
        data["conversations"] = [cv for cv in data["conversations"]
                                 if k in (cv["name"] or "").lower() or k in (cv["job_title"] or "").lower()
                                 or k.replace(" ", "").lstrip("+") in (cv["phone"] or "")]
    return render(request, "whatsapp_inbox.html", q=q, wa=data, wa_ready=whatsapp.configured(), bot=whatsapp.bot_on(),
                  s_open=whatsapp.open_chat_on())


@app.get("/applications/{aid}/whatsapp/export.txt")
def wa_export(request: Request, aid: int):
    """The complete WhatsApp chat of one candidate as a text file (staff only)."""
    import re
    from fastapi.responses import Response
    require(current_user(request), "HR", "RECRUITER")
    a = get_app(aid)
    lines = [f"WhatsApp chat — {a['name']} — {a['job_title']}",
             f"Exported {db.now()} from MITRA", ""]
    for m in whatsapp.messages(aid, limit=100000):
        who = "Candidate" if m["direction"] == "in" else (m["sent_by"] or "MITRA")
        body = (f"[template {m['template']}] " if m["template"] else "") + (m["body"] or "")
        if m["media_name"]:
            body += f" [file: {m['media_name']}]"
        lines.append(f"{m['created_at']}  {who}: {body}" + (f"  ({m['status']})" if m["direction"] == "out" else ""))
    safe = re.sub(r"[^A-Za-z0-9]+", "-", a["name"] or "candidate").strip("-")
    return Response("\n".join(lines) + "\n", media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="whatsapp-{safe}-{aid}.txt"'})


@app.post("/whatsapp/assign")
def wa_assign(request: Request, phone: str = Form(...), application_id: int = Form(0), link_number: str = Form("0")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        n = whatsapp.assign_number(phone, application_id, actor(user), link_number == "1")
    except ValueError as e:
        return back("/whatsapp#unknown", err=str(e))
    return back(f"/applications/{application_id}#whatsapp", f"{n} message(s) added to this candidate's WhatsApp chat."
                + (" Future messages from this number come here too." if link_number == "1" else ""))


@app.post("/whatsapp/messages/{mid}/move")
def wa_move(request: Request, mid: int, application_id: int = Form(0)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        old = whatsapp.move_message(mid, application_id, actor(user))
    except ValueError as e:
        return back(request.headers.get("referer") or "/whatsapp", err=str(e))
    return back(f"/applications/{application_id}#whatsapp", "Message moved to this candidate's chat."
                + (f" (It was on application #{old}.)" if old and old != application_id else ""))


@app.post("/whatsapp/dismiss")
def wa_dismiss(request: Request, phone: str = Form(...)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    n = whatsapp.dismiss_number(phone, actor(user))
    return back("/whatsapp#unknown", f"Removed {n} message(s) from that number.")


@app.post("/agent/whatsapp")
async def agent_whatsapp_settings(request: Request):
    user = current_user(request)
    require(user, "HR")
    form = await request.form()
    if form.get("switch") in ("0", "1"):
        db.set_setting("agent_whatsapp", form.get("switch"))
        db.log("system", 0, "agent_whatsapp_" + ("on" if form.get("switch") == "1" else "off"), "", actor(user))
        return back("/agent#whatsapp", "WhatsApp bot is ON." if form.get("switch") == "1" else "WhatsApp bot is OFF.")
    for key, _ in whatsapp.STEPS:
        db.set_setting(key, "1" if form.get(key) == "1" else "0")
    for key in ("whatsapp_auto_contact", "whatsapp_open_chat"):
        db.set_setting(key, "1" if form.get(key) == "1" else "0")
    for key in ("whatsapp_auto_contact_per_run", "whatsapp_open_daily_limit"):
        v = (form.get(key) or "").strip()
        if v.isdigit() and int(v) > 0:
            db.set_setting(key, v)
    if form.get("whatsapp_bot_model") in dict(whatsapp.BOT_MODELS):
        db.set_setting("whatsapp_bot_model", form.get("whatsapp_bot_model"))
    if form.get("whatsapp_bot_instructions") is not None:
        db.set_setting("whatsapp_bot_instructions", form.get("whatsapp_bot_instructions").strip()[:2000])
    for key in ("wa_slot_weekdays", "wa_slot_times", "wa_meeting_link"):
        if form.get(key) is not None:
            db.set_setting(key, form.get(key).strip())
    for key in ("wa_slot_count", "wa_slot_min_hours", "wa_interview_minutes"):
        v = (form.get(key) or "").strip()
        if v.isdigit() and int(v) > 0:
            db.set_setting(key, v)
    db.log("system", 0, "agent_whatsapp_settings_saved", "", actor(user))
    return back("/agent#whatsapp", "WhatsApp bot settings saved.")

# ---------------------------------------------------------------- settings
SECRET_KEYS = {"anthropic_api_key", "zoho_client_secret", "zoho_refresh_token", "smtp_password", "flow_api_key",
               "zoho_webhook_token", "whatsapp_access_token", "whatsapp_app_secret", "whatsapp_verify_token",
               "ollama_api_key", "copilot_api_key", "approval_feed_token", "careers_token", "copilot_mail_flow_url", "vendor_token"}


@app.post("/settings/jobs/{jid}/delete")
def settings_delete_job(request: Request, jid: int, confirm_title: str = Form(""), with_candidates: str = Form("")):
    """ADMIN only: delete a job position with its applications (Settings → Job positions)."""
    user = current_user(request)
    require(user, "ADMIN")
    if user["role"] != "ADMIN":
        raise HTTPException(403, "Only the admin can delete job positions.")
    job = db.one("SELECT title FROM jobs WHERE id=?", (jid,))
    if not job:
        return back("/settings?tab=jobs", err=f"Job #{jid} not found.")
    if confirm_title.strip() != str(jid):
        return back("/settings?tab=jobs", err=f"Type the job number {jid} in the box to confirm the delete.")
    try:
        text = cleanup.delete_job(jid, actor(user), with_candidates=with_candidates == "1")
    except Exception as e:
        return back("/settings?tab=jobs", err=f"Couldn't delete the job: {e}")
    return back("/settings?tab=jobs", text)


@app.post("/settings/candidates/{cid}/delete")
def settings_delete_candidate(request: Request, cid: int, confirm_no: str = Form("")):
    """ADMIN only: delete a candidate with all their applications and files (Settings -> Job posts, JRFs & candidates)."""
    user = current_user(request)
    if user["role"] != "ADMIN":
        raise HTTPException(403, "Only the admin can delete candidates.")
    dest = "/settings?tab=jobs#cands-admin"
    if not db.one("SELECT id FROM candidates WHERE id=?", (cid,)):
        return back(dest, err=f"Candidate #{cid} not found.")
    if confirm_no.strip() != str(cid):
        return back(dest, err=f"Type the candidate number {cid} in the box to confirm the delete.")
    try:
        text = cleanup.delete_candidate(cid, actor(user))
    except Exception as e:
        return back(dest, err=f"Couldn't delete the candidate: {e}")
    return back(dest, text)


@app.post("/settings/jrfs/{rid}/delete")
def settings_delete_jrf(request: Request, rid: int, confirm_no: str = Form(""), with_job: str = Form("")):
    """ADMIN only: delete a JRF / requisition and its approvals (Settings → Job positions & JRFs)."""
    user = current_user(request)
    if user["role"] != "ADMIN":
        raise HTTPException(403, "Only the admin can delete JRFs.")
    if not db.one("SELECT id FROM requisitions WHERE id=?", (rid,)):
        return back("/settings?tab=jobs#jrfs-admin", err=f"JRF #{rid} not found.")
    if confirm_no.strip() != str(rid):
        return back("/settings?tab=jobs#jrfs-admin", err=f"Type the JRF number {rid} in the box to confirm the delete.")
    try:
        text = cleanup.delete_requisition(rid, actor(user), with_job=with_job == "1")
    except Exception as e:
        return back("/settings?tab=jobs#jrfs-admin", err=f"Couldn't delete the JRF: {e}")
    return back("/settings?tab=jobs#jrfs-admin", text)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tab: str = "zoho", days: int = 30, purpose: str = "", status: str = "",
                  key: str = "", page: int = 1):
    s = {r["key"]: r["value"] for r in db.query("SELECT * FROM settings")}
    events = db.query("SELECT * FROM flow_events ORDER BY id DESC LIMIT 40") if tab == "log" else []
    extra = _zoho_ctx() if tab == "zoho" else {}
    if tab == "ai":
        extra["u"] = claude_usage.dashboard(days=days if days in (7, 14, 30, 90) else 30, purpose=purpose,
                                            status=status, key=key, page=max(1, page))
        extra["uf"] = {"days": days, "purpose": purpose, "status": status, "key": key}
        extra["models"] = [dict(m, per_resume=models_catalog.cost_per_resume(m["id"])) for m in models_catalog.choices()]
        extra["waiting"] = db.one("SELECT COUNT(*) n FROM applications WHERE rank_status='pending'")["n"]
        state, message = local_llm.status()
        extra["local"] = {"state": state, "message": message, "models": local_llm.installed_models(),
                          "usage": local_llm.usage()}
    status = {"zoho": zoho.configured(), "ai": ranking.configured(), "linkedin": bool(s.get("flow_url_job_post_approved")),
              "email": mailer.smtp_configured() or bool(s.get("flow_url_outreach")), "whatsapp": whatsapp.configured()}
    if tab == "jobs":
        extra["demo_counts"] = demo_load.counts()
        extra["demo_folder"] = demo_load.default_folder()
        extra["jf_status_label"] = jrf_fields.status_label
        extra["jrfs_list"] = db.query("""SELECT r.*, (SELECT j.id FROM jobs j WHERE j.requisition_id=r.id LIMIT 1) job_id,
                                        (SELECT COUNT(*) FROM approvals a WHERE a.entity_type='jrf' AND a.entity_id=r.id
                                         AND a.status='pending') pending FROM requisitions r ORDER BY r.id DESC""")
        cq = (request.query_params.get("cq") or "").strip()
        extra["cq"] = cq
        extra["cands_list"] = [dict(c_, **cleanup.candidate_summary(c_["id"])) for c_ in db.query(
            "SELECT id, name, email, phone, current_title, created_at FROM candidates "
            + ("WHERE name LIKE ? OR email LIKE ? OR phone LIKE ? " if cq else "") + "ORDER BY id DESC LIMIT 200",
            (f"%{cq}%", f"%{cq}%", f"%{cq}%") if cq else ())]
        extra["jobs_list"] = [dict(j, **cleanup.job_summary(j["id"])) for j in
                              db.query("SELECT j.*, r.jrf_no FROM jobs j LEFT JOIN requisitions r ON r.id=j.requisition_id "
                                       "ORDER BY j.id DESC")]
    if tab == "whatsapp":
        extra["wa_unknown"] = db.query("SELECT * FROM wa_messages WHERE application_id IS NULL ORDER BY id DESC LIMIT 20")
    return render(request, "settings.html", s=s, secret_keys=SECRET_KEYS, events=events, tab=tab,
                  outbox_waiting=pa_outbox.waiting(),
                  event_settings=flows.EVENT_SETTING, conn=status,
                  templates_list=db.query("SELECT * FROM email_templates ORDER BY id") if tab == "templates" else [],
                  users_list=db.query("SELECT * FROM users ORDER BY active DESC, role, name") if tab == "users" else [],
                  vendor_accounts=vendor_portal.accounts() if tab == "users" else [],
                  wa_first=whatsapp.FIRST_MESSAGES,
                  access_pending=access.pending() if tab == "users" else None,
                  approver_heads=access.heads() if tab == "users" else [],
                  access_matrix=access.matrix(), access_roles=access.ROLES, access_perm_keys=list(access.PERMISSIONS),
                  **extra)


# ---------------------------------------------------------------- API documentation (Copilot)
@app.get("/api-docs", response_class=HTMLResponse)
def api_docs(request: Request):
    base = (db.get_setting("public_base_url") or str(request.base_url)).rstrip("/")
    groups = {}
    for op in copilot_api.OPERATIONS:
        groups.setdefault(op["group"], []).append(op)
    who = {op["id"]: ([r for r in access.ROLES if r == "ADMIN" or r in access.PERMISSIONS[op["perm"]][1]]
                      if op["perm"] else access.ROLES) for op in copilot_api.OPERATIONS}
    examples = {}
    for op in copilot_api.OPERATIONS:
        body = {k: ("…" if v["type"] == "string" else 1 if v["type"] in ("integer", "number") else True)
                for k, v in (op["body"] or {}).items() if k != "confirmation_token" and v.get("required")}
        examples[op["id"]] = json.dumps(body) if op["body"] is not None else ""
    return render(request, "api_docs.html", groups=groups, base=base, api_base=base + "/api/copilot/v1", who=who,
                  examples=examples, perms=access.PERMISSIONS, roles=access.ROLES, matrix=access.matrix(),
                  api_on=db.get_setting("copilot_api_enabled", "0") == "1",
                  approvals_on=db.get_setting("copilot_allow_approvals", "0") == "1",
                  n_ops=len(copilot_api.OPERATIONS),
                  chain_people=[{"role": r, "people": access.approvers(r)} for r in wf.APPROVAL_CHAINS["rfa"]])


# ---------------------------------------------------------------- users & access
@app.get("/settings/users/template.csv")
def users_template(request: Request):
    from fastapi.responses import Response
    require(current_user(request), "ADMIN")
    return Response("﻿" + access.template_csv(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=mitra-users-and-access.csv"})


@app.post("/settings/users/import")
async def users_import(request: Request, file: UploadFile = File(...)):
    require(current_user(request), "ADMIN")
    try:
        plan = access.parse_sheet(file.filename, await file.read())
    except Exception as e:
        return back("/settings?tab=users", err=f"Couldn't read the sheet: {e}")
    access.save_pending(plan)
    c = plan["counts"]
    return back("/settings?tab=users#preview", f"Sheet read: {c['new']} new, {c['change']} changed, {c['deactivate']} "
                f"deactivated, {c['same']} unchanged, {c['error']} with errors. Check the preview, then apply.")


@app.post("/settings/users/apply")
def users_apply(request: Request, decision: str = Form("apply")):
    user = current_user(request)
    require(user, "ADMIN")
    plan = access.pending()
    if decision != "apply" or not plan:
        db.set_setting("users_import_pending", "")
        return back("/settings?tab=users", "Import discarded.")
    try:
        n = access.apply_plan(plan, actor(user))
    except ValueError as e:
        return back("/settings?tab=users#preview", err=str(e))
    db.set_setting("users_import_pending", "")
    return back("/settings?tab=users", f"Access updated for {n} person(s).")


@app.post("/settings/approvers")
async def settings_approvers(request: Request):
    """Settings → Users & roles → Approvers: the one person who approves each level (HR head, Finance head, CEO)."""
    user = current_user(request)
    require(user, "ADMIN")
    form = await request.form()
    rows = {r: (form.get(f"{r}_name", ""), form.get(f"{r}_email", ""), form.get(f"{r}_backup", "")) for r in access.HEAD_ROLES}
    try:
        changed = access.set_heads(rows, actor(user))
    except ValueError as e:
        return back("/settings?tab=users#approvers", err=str(e))
    return back("/settings?tab=users#approvers", "Approvers saved." + (f" Changed: {'; '.join(changed)}." if changed else ""))


@app.post("/settings/users/save")
async def users_save(request: Request):
    """Add or edit one person (same fields as the sheet)."""
    user = current_user(request)
    require(user, "ADMIN")
    form = await request.form()
    row = {k: (form.get(k) or "").strip() for k in access.COLUMNS}
    row["active"] = "yes" if form.get("active") else "no"
    # editing someone: a blank field keeps the current value, "-" clears it
    cur = db.one("SELECT * FROM users WHERE lower(email)=?", (row["email"].lower(),))
    if cur:
        stored = {"name": cur["name"], "entra_object_id": cur.get("entra_id"), "departments": cur.get("departments"),
                  "approval_limit_lpa": cur.get("approval_limit_lpa"),
                  "can_see_ctc": None if cur.get("can_see_ctc") is None else ("yes" if cur["can_see_ctc"] else "no"),
                  "extra_permissions": cur.get("extra_permissions"), "removed_permissions": cur.get("removed_permissions"),
                  "backup_approver_email": cur.get("backup_email")}
        for k, v in stored.items():
            if row[k] == "" and v not in (None, ""):
                row[k] = f"{v:g}" if isinstance(v, float) else str(v)
    row = {k: ("" if v == "-" else v) for k, v in row.items()}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(access.COLUMNS)
    w.writerow([row[k] for k in access.COLUMNS])
    plan = access.parse_sheet("one.csv", buf.getvalue().encode())
    if plan["errors"]:
        return back("/settings?tab=users#person", err="; ".join(plan["rows"][0]["errors"]))
    if plan["rows"][0]["action"] == "deactivate" and plan["rows"][0]["email"] == (user["email"] or "").lower():
        return back("/settings?tab=users#person", err="You can't deactivate yourself.")
    access.apply_plan(plan, actor(user))
    msg = f"Saved {row['email']}."
    uname, pw = (form.get("login_username") or "").strip(), (form.get("login_password") or "").strip()
    if uname:   # owner (29 Nov 2026): sign-in for the new person + email through Power Automate
        u = db.one("SELECT id FROM users WHERE lower(email)=?", (row["email"].lower(),))
        try:
            auth.set_login(u["id"], uname, pw, actor(user))
            msg += f" Sign-in {uname} set."
            if form.get("send_mail") and pw:
                ok, m = auth.access_mail(u["id"], pw, actor(user))
                msg += (" " + m[0].upper() + m[1:] + ".") if ok else f" Email not sent: {m}."
        except ValueError as e:
            return back("/settings?tab=users#person", err=f"{msg} Sign-in not set: {e}")
    return back("/settings?tab=users", msg)


@app.post("/settings/auto-rank")
def settings_auto_rank(request: Request, on: str = Form(...)):
    """The auto-ranking switch: ON = every new resume is ranked as soon as it arrives."""
    user = current_user(request)
    require(user, "ADMIN", "HR", "RECRUITER")
    db.set_setting("auto_rank", "1" if on == "1" else "0")
    db.log("system", 0, "auto_rank_" + ("on" if on == "1" else "off"), "", actor(user))
    msg = "Auto-ranking is OFF. New resumes wait until you click Rank on a job."
    if on == "1":
        n = ranking.rank_waiting()
        msg = "Auto-ranking is ON." + (f" Ranking {n} waiting resume(s) now." if n else "")
    return back(request.headers.get("referer") or "/settings?tab=ai", msg)


@app.post("/settings/engine")
def settings_engine(request: Request, ranking_engine: str = Form(...), local_llm_model: str = Form(""),
                    local_llm_workers: str = Form("1"), local_llm_url: str = Form("")):
    """Switch ranking/drafting between the Claude API and the local LLM (Ollama)."""
    user = current_user(request)
    require(user, "ADMIN", "HR")
    if ranking_engine not in ("claude", "local"):
        return back("/settings?tab=ai", err="Unknown engine.")
    old = db.get_setting("ranking_engine", "claude")
    db.set_setting("ranking_engine", ranking_engine)
    if local_llm_model.strip():
        db.set_setting("local_llm_model", local_llm_model.strip())
    if local_llm_workers.strip().isdigit():
        db.set_setting("local_llm_workers", str(max(1, min(4, int(local_llm_workers)))))
    if local_llm_url.strip():
        db.set_setting("local_llm_url", local_llm_url.strip())
    if old != ranking_engine:
        db.log("system", 0, "ranking_engine_changed", f"{old} -> {ranking_engine}", actor(user))
    msg = f"Ranking engine: {ranking.engine_label()}."
    if ranking_engine == "local":
        state, info = local_llm.status()
        if state != "ok":
            return back("/settings?tab=ai#engine", err=f"Saved, but the local LLM isn't ready: {info}")
    return back("/settings?tab=ai#engine", msg + " Already-ranked resumes keep their scores.")


@app.post("/settings/model")
def settings_model(request: Request, claude_model: str = Form(...)):
    user = current_user(request)
    require(user, "ADMIN", "HR")
    known = {m["id"] for m in models_catalog.choices()}
    if claude_model not in known:
        return back("/settings?tab=ai", err="Unknown model.")
    old = db.get_setting("claude_model")
    db.set_setting("claude_model", claude_model)
    db.log("system", 0, "claude_model_changed", f"{old} -> {claude_model}", actor(user))
    return back("/settings?tab=ai", f"Ranking model set to {models_catalog.info(claude_model)['label']}. "
                "Already-ranked resumes keep their scores — use 'Re-rank everyone' on a job to re-score with it.")


@app.get("/settings/claude-usage.csv")
def claude_usage_csv(request: Request):
    """Every logged Claude API request, as a spreadsheet-friendly CSV."""
    import csv
    import io
    require(current_user(request), "ADMIN", "HR", "RECRUITER")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=claude_usage.CSV_COLUMNS)
    w.writeheader()
    for r in claude_usage.all_rows():
        w.writerow(r)
    from fastapi.responses import Response
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=claude-api-calls-{db.now()[:10]}.csv"})


@app.post("/settings/templates/{tid}")
def settings_template_save(request: Request, tid: int, subject: str = Form(...), body: str = Form(...)):
    require(current_user(request), "ADMIN", "HR", "RECRUITER")
    db.update("email_templates", tid, {"subject": subject, "body": body})
    return back(f"/settings?tab=templates#t{tid}", "Template saved.")


@app.get("/settings/users/{uid}/edit", response_class=HTMLResponse)
def user_edit_page(request: Request, uid: int):
    """Admin (owner, 29 Nov 2026): one person's role, extra roles, rights and sign-in on one page."""
    user = current_user(request)
    require(user, "ADMIN")
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        raise HTTPException(404, "Person not found")
    defaults = access.role_defaults(access.roles_of(u))
    perms = [(k, lab, note, k in defaults) for k, (lab, _, note) in access.PERMISSIONS.items()]
    return render(request, "user_edit.html", u=u, roles=access.ROLES, extra=set(access._list(u.get("extra_roles"))),
                  perms=perms, effective=access.permissions(u))


@app.post("/settings/users/{uid}/edit")
async def user_edit_save(request: Request, uid: int):
    user = current_user(request)
    require(user, "ADMIN")
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        raise HTTPException(404, "Person not found")
    form = await request.form()
    role = str(form.get("role") or u["role"])
    if role not in access.ROLES:
        return back(f"/settings/users/{uid}/edit", err="Unknown role.")
    me = signed_in(request) or user
    if uid == me["id"] and (role != "ADMIN" or str(form.get("active")) == "0"):
        return back(f"/settings/users/{uid}/edit", err="You can't remove your own Admin role or deactivate yourself.")
    extra = [r for r in form.getlist("extra_roles") if r in access.ROLES and r != role]
    chosen = set(form.getlist("perm")) & set(access.PERMISSIONS)
    defaults = access.role_defaults({role, *extra})
    lim = str(form.get("approval_limit_lpa") or "").strip()
    try:
        limit = float(lim) if lim else None
    except ValueError:
        return back(f"/settings/users/{uid}/edit", err="Approval limit must be a number (LPA).")
    data = {"name": str(form.get("name") or u["name"]).strip()[:120], "email": str(form.get("email") or "").strip().lower() or None,
            "role": role, "extra_roles": ",".join(extra) or None, "departments": str(form.get("departments") or "").strip() or None,
            "approval_limit_lpa": limit, "active": 0 if str(form.get("active")) == "0" else 1, "updated_at": db.now()}
    if role != "ADMIN":
        data.update(extra_permissions=",".join(sorted(chosen - defaults)) or None,
                    removed_permissions=",".join(sorted(defaults - chosen)) or None, can_see_ctc=None)
    db.update("users", uid, data)
    db.log("user", uid, "user_edited", f"{data['name']}: {role}" + (f" + {', '.join(extra)}" if extra else ""), actor(user))
    msg = "Saved."
    uname, pw = str(form.get("username") or "").strip(), str(form.get("password") or "").strip()
    if uname and (uname != (u.get("username") or "") or pw):
        try:
            auth.set_login(uid, uname, pw, actor(user))
        except ValueError as e:
            return back(f"/settings/users/{uid}/edit", err=f"Saved, but sign-in not changed: {e}")
        if form.get("send_mail") and pw:
            ok, m = auth.access_mail(uid, pw, actor(user))
            msg += (" " + m[0].upper() + m[1:] + ".") if ok else f" Email not sent: {m}."
    return back(f"/settings/users/{uid}/edit", msg)


@app.post("/settings/users/{uid}/login")
def settings_user_login(request: Request, uid: int, username: str = Form(""), password: str = Form(""),
                        send_mail: str = Form(""), action: str = Form("save")):
    user = current_user(request)
    require(user, "ADMIN")
    if action == "mail":   # resend the access email (no password in it unless one was typed)
        ok, m = auth.access_mail(uid, password.strip(), actor(user))
        return back("/settings?tab=users#signin", m) if ok else back("/settings?tab=users#signin", err=m)
    try:
        auth.set_login(uid, username, password.strip(), actor(user))
    except ValueError as e:
        return back("/settings?tab=users#signin", err=str(e))
    msg = "Sign-in saved."
    if send_mail and password.strip():
        ok, m = auth.access_mail(uid, password.strip(), actor(user))
        msg += (" " + m[0].upper() + m[1:] + ".") if ok else f" Email not sent: {m}."
    return back("/settings?tab=users#signin", msg)


@app.post("/settings")
async def settings_save(request: Request):
    user = current_user(request)
    require(user, "ADMIN", "HR")
    form = await request.form()
    if ("remote_access_on" in form or "remote_access_url" in form) and user["role"] != "ADMIN":
        return back("/settings" + (form.get("_anchor") or ""), err="Only an Admin can change remote access.")
    _save_settings_form(form)
    return back("/settings" + (form.get("_anchor") or ""), "Settings saved.")


def _save_settings_form(form):
    old_key = db.get_setting("anthropic_api_key")
    _save_fields(form)
    if db.get_setting("anthropic_api_key") and db.get_setting("anthropic_api_key") != old_key:
        n = ranking.rank_waiting()  # key just added/changed: rank everyone who was waiting
        if n:
            db.log("system", 0, "ranking_started", f"{n} waiting applicant(s) queued after API key was saved")


def _save_fields(form):
    for k, v in form.items():
        if k not in db.DEFAULT_SETTINGS:
            continue
        if k in SECRET_KEYS and v == "••••••••":
            continue  # unchanged
        db.set_setting(k, v.strip())
    if "auto_rank" in form.getlist("_checkboxes") and "auto_rank" not in form:
        db.set_setting("auto_rank", "0")
    if "zoho_push_status" in form.getlist("_checkboxes") and "zoho_push_status" not in form:
        db.set_setting("zoho_push_status", "0")


@app.post("/settings/test/{what}")
async def settings_test(request: Request, what: str):
    user = current_user(request)
    require(user, "ADMIN", "HR", "RECRUITER")
    form = await request.form()
    if form and can(user, "ADMIN", "HR"):
        _save_settings_form(form)  # "Test" buttons save the form first
    try:
        if what == "local":
            # Uses a fixed test sentence only — never candidate data.
            t = local_llm.chat_json("You are a test endpoint.", "Reply with the word ok.",
                                    {"type": "object", "properties": {"ok": {"type": "string"}}, "required": ["ok"]},
                                    max_tokens=50, purpose="key_test", detail="Settings → Test local LLM")
            return back("/settings?tab=ai#engine", f"Local LLM works ({local_llm.model()}): replied {t.get('ok')!r}.")
        if what == "claude":
            r = ranking._call("Reply with JSON.", "Say ok.", {"type": "object", "properties": {"ok": {"type": "string"}},
                              "required": ["ok"], "additionalProperties": False}, max_tokens=2000, effort="low",
                              purpose="key_test", detail="Settings → Save & test")
            return back("/settings?tab=ai", f"Saved. Claude API works ({db.get_setting('claude_model')}) - AI ranking is on.")
        if what == "zoho":
            return back("/settings#zoho", zoho.test_connection())
        if what == "zoho_import":
            return back("/jobs", f"Imported {zoho.import_job_openings(actor(current_user(request)))} job opening(s) from Zoho.")
        if what == "zoho_sync":
            return back("/jobs", f"Pulled {zoho.sync_all(actor(current_user(request)))} new candidate(s) from Zoho.")
        if what == "whatsapp_check":
            ok, info = whatsapp.check_connection()
            return back("/settings?tab=whatsapp", info if ok else None, None if ok else f"WhatsApp check: {info}")
        if what == "whatsapp":
            ok, info = whatsapp.test_message(form.get("test_number", "") if form else "")
            return back("/settings?tab=whatsapp", info if ok else None, None if ok else f"WhatsApp test: {info}")
        if what in flows.EVENT_SETTING:
            ok = flows.emit(what, {"test": True, "message": "Test event from MITRA"}, wait=True)
            return back("/settings?tab=linkedin", "Test event delivered." if ok else None,
                        None if ok else "Not delivered — check the URL and the log below.")
    except Exception as e:
        return back("/settings?tab=" + ("ai" if what in ("claude", "local") else "whatsapp" if what.startswith("whatsapp") else "linkedin" if "." in what else "zoho"),
                    err=f"{what} test failed: {e}")
    raise HTTPException(404, "Unknown test")


# ---------------------------------------------------------------- approvals via Power Automate (Standard connectors)
def _rss_response(xml):
    return Response(xml, media_type="application/rss+xml; charset=utf-8", headers={"Cache-Control": "no-store"})


@app.get("/webhooks/approvals/feed")
def approval_feed(token: str = "", claim: str = "", limit: int = 1):
    """RSS of pending approval levels for Power Automate. Off unless Settings turns it on. claim=1 = schedule-trigger
    mode: hands out (and marks) at most `limit` levels so each one reaches Teams once."""
    if not approval_bridge.token_ok(token):
        raise HTTPException(404 if not approval_bridge.enabled() else 401, "Not available")
    return _rss_response(approval_bridge.feed_xml(claim=claim == "1", limit=limit))


@app.get("/webhooks/approvals/{apid}/decide")
@app.post("/webhooks/approvals/{apid}/decide")
def approval_feed_decide(apid: int, token: str = "", decision: str = "", by: str = "", comments: str = "",
                         loop: str = ""):
    """Decision from the flow (RSS 'List all RSS feed items' action). Answers with an RSS feed: the result, plus — with
    loop=1 — the next level of the same request for the flow's Do-until loop."""
    if not approval_bridge.token_ok(token):
        raise HTTPException(404 if not approval_bridge.enabled() else 401, "Not available")
    ok, message = approval_bridge.decide(apid, decision, by, comments)
    flows.log_inbound("approval.decision.rss", {"approval_id": apid, "decision": decision, "by": by},
                      "ok" if ok else "error", message)
    nxt = approval_bridge.next_level(apid) if ok and loop == "1" else None
    return _rss_response(approval_bridge.result_xml(apid, ok, message, nxt))


@app.get("/webhooks/outbox/{kind}")
def outbox_feed(kind: str, token: str = "", claim: str = "", limit: int = 10):
    """RSS of emails ('mail') or interview meetings ('meetings') waiting for Power Automate. Off unless switched on.
    claim=1 = schedule-trigger mode (each item handed out once; retried after 2 h without a done callback)."""
    if kind not in ("mail", "meetings", "linkedin", "panel_mail", "panel_ask"):
        raise HTTPException(404, "Not available")
    if not pa_outbox.token_ok(token):
        raise HTTPException(404 if not pa_outbox.enabled() else 401, "Not available")
    return _rss_response(pa_outbox.feed_xml({"mail": "mail", "meetings": "meeting"}.get(kind, kind),
                                            claim=claim == "1", limit=limit))


@app.get("/webhooks/outbox/{oid}/done")
@app.post("/webhooks/outbox/{oid}/done")
def outbox_done(oid: int, token: str = "", ok: str = "1", error: str = "", link: str = ""):
    if not pa_outbox.token_ok(token):
        raise HTTPException(404 if not pa_outbox.enabled() else 401, "Not available")
    good = str(ok).strip().lower() in ("1", "true", "yes", "ok", "succeeded")
    done_ok, message = pa_outbox.done(oid, good, error, link)
    flows.log_inbound("outbox.done", {"outbox_id": oid, "ok": good}, "ok" if done_ok else "error", message)
    return _rss_response(pa_outbox.result_xml(oid, done_ok, message))


@app.get("/webhooks/outbox/{oid}/answer")
@app.post("/webhooks/outbox/{oid}/answer")
def outbox_answer(oid: int, token: str = "", value: str = "", by: str = ""):
    """Power Automate 'Send email with options': the panelist clicked a button (value) — panel review or interview
    feedback. by = their email (UserEmailAddress)."""
    if not pa_outbox.token_ok(token):
        raise HTTPException(404 if not pa_outbox.enabled() else 401, "Not available")
    ok_, message = panel_review.answer(oid, value, by)
    flows.log_inbound("outbox.answer", {"outbox_id": oid, "value": value}, "ok" if ok_ else "error", message)
    return _rss_response(pa_outbox.result_xml(oid, ok_, message))


# ---------------------------------------------------------------- candidate portal access (HR)
@app.post("/applications/{aid}/portal")
def app_portal(request: Request, aid: int, action: str = Form("send")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if action == "revoke":
        portal.revoke(aid, "revoked by HR", actor(user))
        return back(f"/applications/{aid}#portal", "Candidate portal access revoked.")
    ok, msg = portal.issue(aid, actor(user))
    return back(f"/applications/{aid}#portal", msg) if ok else back(f"/applications/{aid}#portal", err=msg)


# ---------------------------------------------------------------- candidate portal (public, own sign-in)
_portal_fail = {}


def _portal_row(request):
    return portal.from_cookie(request.cookies.get(portal.COOKIE))


@app.get("/portal", response_class=HTMLResponse)
@app.get("/portal/", response_class=HTMLResponse)
def portal_home(request: Request, msg: str = "", err: str = ""):
    row = _portal_row(request)
    if not row:
        return RedirectResponse("/portal/login", status_code=303)
    return templates.TemplateResponse(request, "portal.html", {"v": portal.view(row), "msg": msg, "err": err})


@app.get("/portal/login", response_class=HTMLResponse)
def portal_login_page(request: Request, err: str = ""):
    if _portal_row(request):
        return RedirectResponse("/portal", status_code=303)
    return templates.TemplateResponse(request, "portal_login.html",
                                      {"err": err, "company": db.get_setting("company_name", "Mobily Infotech")})


@app.post("/portal/login")
def portal_login(request: Request, username: str = Form(""), password: str = Form("")):
    ip = auth.client_ip(request)
    now = datetime.now().timestamp()
    fails = [t for t in _portal_fail.get(ip, []) if now - t < 600]
    if len(fails) >= 8:
        return RedirectResponse("/portal/login?err=" + quote("Too many tries — please wait 10 minutes."), 303)
    row = portal.authenticate(username, password)
    if not row:
        _portal_fail[ip] = fails + [now]
        return RedirectResponse("/portal/login?err=" + quote("Wrong user name or password, or your access has ended."), 303)
    _portal_fail.pop(ip, None)
    db.log("application", row["application_id"], "candidate_portal_signed_in", "", "candidate")
    resp = RedirectResponse("/portal", status_code=303)
    resp.set_cookie(portal.COOKIE, portal.make_cookie(row["id"]), max_age=portal.MAX_AGE, httponly=True, samesite="lax",
                    secure=request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https")
    return resp


@app.get("/portal/logout")
def portal_logout():
    resp = RedirectResponse("/portal/login", status_code=303)
    resp.delete_cookie(portal.COOKIE)
    return resp


@app.post("/portal/documents/{doc_id}")
async def portal_upload(request: Request, doc_id: int, file: UploadFile = File(...)):
    row = _portal_row(request)
    if not row:
        return RedirectResponse("/portal/login", status_code=303)
    data = await file.read(8 * 1024 * 1024 + 1)
    try:
        name = portal.upload(row, doc_id, file.filename, data)
    except ValueError as e:
        return RedirectResponse("/portal?err=" + quote(str(e)[:200]), 303)
    return RedirectResponse("/portal?msg=" + quote(f"Thank you — {name} uploaded. HR will check it."), 303)


# ---------------------------------------------------------------- vendor portal inside MITRA (owner, 29 Nov 2026)
_vendor_fail = {}


def _vendor(request):
    return vendor_portal.from_cookie(request.cookies.get(vendor_portal.COOKIE))


def _vendor_ctx(v, **kw):
    return dict(v=v, company=db.get_setting("company_name", "Mobily Infotech"), **kw)


@app.get("/vendor/login", response_class=HTMLResponse)
def vendor_login_page(request: Request, err: str = ""):
    if _vendor(request):
        return RedirectResponse("/vendor", status_code=303)
    return templates.TemplateResponse(request, "vendor_login.html", _vendor_ctx(None, err=err))


@app.post("/vendor/login")
def vendor_login(request: Request, username: str = Form(""), password: str = Form("")):
    ip = auth.client_ip(request)
    now = datetime.now().timestamp()
    fails = [t for t in _vendor_fail.get(ip, []) if now - t < 600]
    if len(fails) >= 8:
        return RedirectResponse("/vendor/login?err=" + quote("Too many tries — please wait 10 minutes."), 303)
    v = vendor_portal.authenticate(username, password)
    if not v:
        _vendor_fail[ip] = fails + [now]
        return RedirectResponse("/vendor/login?err=" + quote("Wrong user name or password."), 303)
    _vendor_fail.pop(ip, None)
    db.log("vendor", v["id"], "vendor_signed_in", v["username"], v["agency"])
    resp = RedirectResponse("/vendor", status_code=303)
    resp.set_cookie(vendor_portal.COOKIE, vendor_portal.make_cookie(v["id"]), max_age=vendor_portal.MAX_AGE,
                    httponly=True, samesite="lax", secure=auth.cookie_secure(request))
    return resp


@app.get("/vendor/logout")
def vendor_logout():
    resp = RedirectResponse("/vendor/login", status_code=303)
    resp.delete_cookie(vendor_portal.COOKIE)
    return resp


@app.get("/vendor", response_class=HTMLResponse)
@app.get("/vendor/", response_class=HTMLResponse)
def vendor_home(request: Request, msg: str = "", err: str = ""):
    v = _vendor(request)
    if not v:
        return RedirectResponse("/vendor/login", status_code=303)
    return templates.TemplateResponse(request, "vendor.html", _vendor_ctx(
        v, jobs=vendor_portal.jobs(v), subs=vendor_portal.submissions(v), sm=vendor_portal.summary(v), msg=msg, err=err))


@app.get("/vendor/jobs/{jid}", response_class=HTMLResponse)
def vendor_job_page(request: Request, jid: int, msg: str = "", err: str = ""):
    v = _vendor(request)
    if not v:
        return RedirectResponse("/vendor/login", status_code=303)
    j = vendor_portal.job(v, jid)
    if not j:
        return RedirectResponse("/vendor?err=" + quote("That job is not open for vendors any more."), 303)
    return templates.TemplateResponse(request, "vendor_job.html", _vendor_ctx(
        v, j=j, subs=vendor_portal.submissions(v, jid), msg=msg, err=err))


@app.post("/vendor/jobs/{jid}/submit")
async def vendor_job_submit(request: Request, jid: int, name: str = Form(""), email: str = Form(""),
                            phone: str = Form(""), whatsapp_ok: str = Form(""), consent: str = Form(""),
                            resume: UploadFile = File(...)):
    v = _vendor(request)
    if not v:
        return RedirectResponse("/vendor/login", status_code=303)
    if not consent:
        return RedirectResponse(f"/vendor/jobs/{jid}?err=" + quote("Please confirm the candidate agreed to be submitted."), 303)
    data = await resume.read(careers.MAX_BYTES + 1)
    try:
        aid, created = vendor_portal.submit(v, jid, name, email, phone, resume.filename or "", data, bool(whatsapp_ok))
    except careers.ApplyError as e:
        return RedirectResponse(f"/vendor/jobs/{jid}?err=" + quote(str(e)), 303)
    m = (f"Thank you — {name.strip()}'s profile has been submitted." if created
         else "This candidate has already applied for this job — we have the profile.")
    return RedirectResponse(f"/vendor/jobs/{jid}?msg=" + quote(m) + "#mine", 303)


# Admin: vendor accounts (Settings → Users & roles)
@app.post("/settings/demo")
def settings_demo(request: Request, action: str = Form(...), folder: str = Form("")):
    """Admin: load the Desktop demo folder (scripts/make_demo_data.py) or remove every demo row."""
    user = current_user(request)
    require(user, "ADMIN")
    try:
        msg = demo_load.load(folder.strip(), actor(user)) if action == "load" else demo_load.remove(actor(user))
    except ValueError as e:
        return back("/settings?tab=jobs#demo", err=str(e))
    return back("/settings?tab=jobs#demo", msg)


@app.get("/vendors", response_class=HTMLResponse)
def vendors_page(request: Request):
    """HR / recruiters / Admin manage the vendor (agency) accounts (owner, 29 Nov 2026)."""
    require(current_user(request), "HR", "RECRUITER")
    return render(request, "vendors.html", vendor_accounts=vendor_portal.accounts(),
                  portal_url=((db.get_setting("public_base_url") or "").rstrip("/") + "/vendor/login"))


@app.post("/settings/vendors")
def settings_vendor_save(request: Request, username: str = Form(""), password: str = Form(""), agency: str = Form(""),
                         contact_name: str = Form(""), email: str = Form(""), action: str = Form("save"), vid: int = Form(0),
                         send_mail: str = Form(""), back_to: str = Form("", alias="back")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    dest = back_to if back_to in ("/vendors",) else "/settings?tab=users#vendors"
    if action in ("disable", "enable") and vid:
        vendor_portal.set_active(vid, action == "enable", actor(user))
        return back(dest, "Vendor account " + ("enabled." if action == "enable" else "disabled."))
    if action == "mail" and vid:
        ok, m = vendor_portal.access_mail(vid, "", actor(user))
        return back(dest, m[0].upper() + m[1:] + ".") if ok else back(dest, err=m)
    try:
        new_id = vendor_portal.save_account(username, password.strip(), agency, contact_name, email, actor(user))
    except ValueError as e:
        return back(dest, err=str(e))
    msg = "Vendor account saved."
    if send_mail:
        ok, m = vendor_portal.access_mail(new_id, password.strip(), actor(user))
        msg += (" " + m[0].upper() + m[1:] + ".") if ok else f" Email not sent: {m}."
    return back(dest, msg)


# ---------------------------------------------------------------- careers website (Vercel server functions)
def _careers_auth(token):
    if not careers.token_ok(token):
        raise HTTPException(404 if not careers.enabled() else 401, "Not available")


@app.get("/webhooks/careers/jobs")
def careers_jobs(token: str = "", x_careers_token: str = Header(None)):
    _careers_auth(x_careers_token or token)
    return JSONResponse({"jobs": careers.jobs()}, headers={"Cache-Control": "no-store"})


@app.post("/webhooks/careers/apply")
async def careers_apply(request: Request, token: str = "", x_careers_token: str = Header(None)):
    _careers_auth(x_careers_token or token)
    form = await request.form()
    up = form.get("resume")
    if up is None or not hasattr(up, "read"):
        return JSONResponse({"ok": False, "error": "Please attach your resume."}, 400)
    data = await up.read(careers.MAX_BYTES + 1)
    try:
        aid, created = careers.apply(int(form.get("job_id") or 0), form.get("name"), form.get("email"), form.get("phone"),
                                     up.filename or "", data,
                                     str(form.get("whatsapp_ok", "")).lower() in ("1", "true", "on", "yes"))
    except careers.ApplyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Unknown job."}, 400)
    flows.log_inbound("careers.apply", {"application_id": aid, "created": created})
    return {"ok": True, "created": created,
            "message": "Thank you — your application has been received." if created
            else "You have already applied for this job — we have your application."}


# ---------------------------------------------------------------- vendor portal (owner, 28 Nov 2026)
def _vendor_auth(token):
    if not careers.vendor_token_ok(token):
        raise HTTPException(404 if not careers.enabled() else 401, "Not available")


@app.get("/webhooks/vendors/jobs")
def vendor_jobs(token: str = "", x_vendor_token: str = Header(None)):
    """Jobs whose JRF sourcing is Vendor (and only those)."""
    _vendor_auth(x_vendor_token or token)
    return JSONResponse({"jobs": careers.vendor_jobs()}, headers={"Cache-Control": "no-store"})


@app.post("/webhooks/vendors/apply")
async def vendor_apply(request: Request, token: str = "", x_vendor_token: str = Header(None)):
    _vendor_auth(x_vendor_token or token)
    form = await request.form()
    up = form.get("resume")
    if up is None or not hasattr(up, "read"):
        return JSONResponse({"ok": False, "error": "Please attach the candidate's resume."}, 400)
    vendor = str(form.get("vendor_name") or "").strip()
    if not vendor:
        return JSONResponse({"ok": False, "error": "Please give your agency / vendor name."}, 400)
    data = await up.read(careers.MAX_BYTES + 1)
    try:
        aid, created = careers.apply(int(form.get("job_id") or 0), form.get("name"), form.get("email"), form.get("phone"),
                                     up.filename or "", data,
                                     str(form.get("whatsapp_ok", "")).lower() in ("1", "true", "on", "yes"),
                                     vendor_name=vendor)
    except careers.ApplyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Unknown job."}, 400)
    flows.log_inbound("vendors.apply", {"application_id": aid, "created": created})
    return {"ok": True, "created": created,
            "message": "Thank you — the candidate's profile has been submitted." if created
            else "This candidate has already applied for this job — we have the profile."}


@app.post("/webhooks/careers/jobs/{jid}/remove")
def careers_remove(jid: int, token: str = "", x_careers_token: str = Header(None), x_careers_by: str = Header(None)):
    """HR removed the job on the careers website (the site checked its own admin key first). Same as
    'Remove from careers website' on the job page: the job, its applicants and history stay in MITRA."""
    _careers_auth(x_careers_token or token)
    j = db.one("SELECT id, careers_published FROM jobs WHERE id=?", (jid,))
    if not j:
        return JSONResponse({"ok": False, "error": "Unknown job."}, 404)
    if j["careers_published"]:
        careers.unpublish(jid, "Careers website (HR)" + (f" — {x_careers_by[:60]}" if x_careers_by else ""))
    flows.log_inbound("careers.remove", {"job_id": jid})
    return {"ok": True, "message": "Removed from the careers website."}


# ---------------------------------------------------------------- inbound: Zoho webhook
@app.post("/webhooks/zoho")
async def zoho_webhook(request: Request, token: str = ""):
    expected = db.get_setting("zoho_webhook_token")
    if not expected or token != expected:
        raise HTTPException(401, "Bad or missing webhook token")
    payload = dict(request.query_params)
    ctype = request.headers.get("content-type", "")
    try:
        if "json" in ctype:
            payload.update(await request.json())
        else:
            payload.update(dict(await request.form()))
    except Exception:
        pass
    flows.log_inbound("zoho.webhook", payload)
    cand_id = payload.get("candidate_id") or payload.get("CANDIDATEID") or payload.get("id")
    zjob = payload.get("job_opening_id") or payload.get("JOBOPENINGID") or payload.get("job_id")
    if not cand_id:
        raise HTTPException(400, "candidate_id missing")
    job = db.one("SELECT * FROM jobs WHERE zoho_job_id=?", (str(zjob),)) if zjob else None
    if not job:
        return {"status": "ignored", "reason": f"No MITRA job linked to Zoho job {zjob}"}
    with zoho._sync_lock:
        app_id, created = zoho.import_candidate(cand_id, job["id"], actor="zoho-webhook")
    return {"status": "ok", "application_id": app_id, "created": created}


# ---------------------------------------------------------------- inbound: Copilot Studio / Power Automate
def check_flow_key(x_api_key):
    expected = db.get_setting("flow_api_key")
    if not expected or x_api_key != expected:
        raise HTTPException(401, "Bad or missing X-API-Key")


@app.post("/api/flows/job-post/{jid}/posted")
async def flow_job_posted(jid: int, request: Request, x_api_key: str = Header(None)):
    check_flow_key(x_api_key)
    body = await request.json()
    flows.log_inbound("job_post.posted", body)
    db.update("jobs", jid, {"posting_status": "posted", "linkedin_url": body.get("linkedin_url", "")})
    db.log("job", jid, "posted_to_linkedin", body.get("linkedin_url", ""), "flow")
    return {"status": "ok"}


@app.post("/api/flows/job-post/{jid}/decision")
async def flow_job_decision(jid: int, request: Request, x_api_key: str = Header(None)):
    check_flow_key(x_api_key)
    body = await request.json()
    flows.log_inbound("job_post.decision", body)
    approved = str(body.get("decision", "")).lower() in ("approve", "approved", "yes")
    db.log("job", jid, "review_decision_from_flow", f"{body.get('decision')} by {body.get('by', '')}: "
                                                    f"{body.get('comments', '')}", "flow")
    if approved:
        db.update("jobs", jid, {"posting_status": "approved"})
        wf.publish_job_post(jid, body.get("by") or "flow")
    else:
        db.update("jobs", jid, {"posting_status": "rejected"})
    return {"status": "ok", "posting_status": "approved" if approved else "rejected"}


@app.post("/api/flows/candidate-reply")
async def flow_candidate_reply(request: Request, x_api_key: str = Header(None)):
    check_flow_key(x_api_key)
    body = await request.json()
    flows.log_inbound("candidate.reply", body)
    if body.get("application_id"):
        a = db.one("SELECT id FROM applications WHERE id=?", (int(body["application_id"]),))
    else:
        a = db.one("""SELECT a.id FROM applications a JOIN candidates c ON c.id=a.candidate_id
                      WHERE lower(c.email)=lower(?) AND (? IS NULL OR a.job_id=?) ORDER BY a.updated_at DESC""",
                   (body.get("email", ""), body.get("job_id"), body.get("job_id")))
    if not a:
        raise HTTPException(404, "No matching application")
    upd = {"candidate_response": body.get("message", ""), "updated_at": db.now()}
    for k in ("notice_period_days", "current_ctc", "expected_ctc"):
        if body.get(k) not in (None, ""):
            upd[k] = body[k]
    db.update("applications", a["id"], upd)
    cur = db.one("SELECT stage FROM applications WHERE id=?", (a["id"],))
    if cur["stage"] in ("new", "ranked", "shortlisted", "contacted"):
        wf.move_stage(a["id"], "responded", "flow")
    return {"status": "ok", "application_id": a["id"]}


@app.get("/api/jobs")
def api_jobs(x_api_key: str = Header(None)):
    check_flow_key(x_api_key)
    return db.query("SELECT id, title, department, location, posting_status, status, zoho_job_id FROM jobs")


@app.get("/api/jobs/{jid}/ranked")
def api_ranked(jid: int, limit: int = 20, x_api_key: str = Header(None)):
    check_flow_key(x_api_key)
    return db.query("""SELECT a.id application_id, c.name, c.email, a.ai_score, a.ai_recommendation, a.ai_summary,
                       a.stage FROM applications a JOIN candidates c ON c.id=a.candidate_id
                       WHERE a.job_id=? AND a.rank_status='done' ORDER BY a.ai_score DESC LIMIT ?""", (jid, limit))


@app.get("/api/approvals/pending")
def api_pending(role: str = "", x_api_key: str = Header(None)):
    check_flow_key(x_api_key)
    rows = wf.pending_for_role(role.upper()) if role else db.query("SELECT * FROM approvals WHERE status='pending'")
    return [dict(r, title=wf.describe_entity(r["entity_type"], r["entity_id"])) for r in rows]


@app.post("/api/approvals/{apid}/decide")
@app.post("/api/flows/approvals/{apid}/decide")  # same, under a path the ngrok tunnel guard lets through
async def api_decide(apid: int, request: Request, x_api_key: str = Header(None)):
    """Lets a Teams approval (via flow) decide an in-app approval level."""
    check_flow_key(x_api_key)
    body = await request.json()
    flows.log_inbound("approval.decision", body)
    ap = db.one("SELECT * FROM approvals WHERE id=?", (apid,))
    if not ap:
        raise HTTPException(404, "Approval not found")
    try:
        wf.decide(apid, str(body.get("decision", "reject")).strip().lower(), body.get("comments", ""),
                  body.get("by", "Teams approver"), ap["approver_role"])
    except (ValueError, PermissionError) as e:
        raise HTTPException(409, str(e))
    return {"status": "ok"}


# ---------------------------------------------------------------- Zoho setup wizard
def _zoho_ctx():
    zs = {k: db.get_setting(k) for k in ("zoho_dc", "zoho_client_id", "zoho_poll_minutes", "zoho_auto_import_jobs",
                                          "zoho_push_status", "zoho_webhook_token", "zoho_last_sync", "zoho_last_error",
                                          "zoho_last_new", "public_base_url", "zoho_push_candidates", "zoho_push_jobs",
                                          "zoho_pull_status")}
    zs["has_secret"] = bool(db.get_setting("zoho_client_secret"))
    step = 3 if zoho.configured() else (2 if zs["zoho_client_id"] and zs["has_secret"] else 1)
    stats = None
    if zoho.configured():
        stats = db.one("""SELECT (SELECT COUNT(*) FROM jobs WHERE zoho_job_id IS NOT NULL) jobs,
                          (SELECT COUNT(*) FROM candidates WHERE zoho_candidate_id IS NOT NULL) candidates""")
    return dict(zs=zs, step=step, zstats=stats, dcs=zoho.DATA_CENTRES, redirect_uri=zoho.redirect_uri(),
                console=zoho.api_console_url(), scopes=zoho.SCOPES)


@app.get("/setup/zoho")
def zoho_setup():
    return RedirectResponse("/settings?tab=zoho", status_code=303)


@app.post("/setup/zoho/credentials")
def zoho_credentials(request: Request, zoho_dc: str = Form(...), zoho_client_id: str = Form(...),
                     zoho_client_secret: str = Form(""), zoho_redirect_uri: str = Form("")):
    require(current_user(request), "ADMIN", "HR")
    db.set_setting("zoho_dc", zoho_dc)
    db.set_setting("zoho_client_id", zoho_client_id.strip())
    if zoho_client_secret.strip() and zoho_client_secret != "••••••••":
        db.set_setting("zoho_client_secret", zoho_client_secret.strip())
    if zoho_redirect_uri.strip():   # owner (30 Nov 2026): no longer tied to the public (ngrok) address
        db.set_setting("zoho_redirect_uri", zoho_redirect_uri.strip())
    return back("/settings?tab=zoho", "Saved. Now click 'Connect to Zoho'.")


@app.get("/zoho/connect")
def zoho_connect(request: Request):
    require(current_user(request), "ADMIN", "HR")
    import secrets
    state = secrets.token_urlsafe(16)
    resp = RedirectResponse(zoho.authorize_url(state), status_code=303)
    resp.set_cookie("zoho_state", state, max_age=900, httponly=True)
    return resp


_DC_BY_HOST = {"accounts.zoho.com": "com", "accounts.zoho.in": "in", "accounts.zoho.eu": "eu",
               "accounts.zoho.com.au": "com.au", "accounts.zoho.jp": "jp", "accounts.zohocloud.ca": "ca",
               "accounts.zoho.sa": "sa"}


@app.get("/zoho/callback")
def zoho_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        return back("/settings?tab=zoho", err=f"Zoho said: {error}")
    if not state or state != request.cookies.get("zoho_state"):
        return back("/settings?tab=zoho", err="Login session expired or mismatched. Click Connect again.")
    host = request.query_params.get("accounts-server", "").replace("https://", "").rstrip("/")
    if host in _DC_BY_HOST and _DC_BY_HOST[host] != db.get_setting("zoho_dc"):
        db.set_setting("zoho_dc", _DC_BY_HOST[host])  # the account lives in another data centre
    try:
        zoho.exchange_code(code)
        msg = "Zoho connected! " + zoho.test_connection()
    except Exception as e:
        return back("/settings?tab=zoho", err=str(e))
    zoho.sync_now_async()
    return back("/settings?tab=zoho", msg + " Importing your job openings and applicants now...")


@app.post("/setup/zoho/code")
def zoho_paste_code(request: Request, code: str = Form(...)):
    require(current_user(request), "ADMIN", "HR")
    try:
        zoho.exchange_code(code, use_redirect=False)
        msg = "Zoho connected! " + zoho.test_connection()
    except Exception as e:
        return back("/settings?tab=zoho", err=str(e))
    zoho.sync_now_async()
    return back("/settings?tab=zoho", msg)


@app.post("/setup/zoho/realtime")
async def zoho_realtime(request: Request):
    require(current_user(request), "ADMIN", "HR")
    form = await request.form()
    db.set_setting("zoho_poll_minutes", form.get("zoho_poll_minutes") or "2")
    db.set_setting("zoho_auto_import_jobs", "1" if form.get("zoho_auto_import_jobs") else "0")
    db.set_setting("zoho_push_status", "1" if form.get("zoho_push_status") else "0")
    for k in ("zoho_push_candidates", "zoho_push_jobs", "zoho_pull_status"):
        db.set_setting(k, "1" if form.get(k) else "0")
    if form.get("zoho_webhook_token") is not None:
        db.set_setting("zoho_webhook_token", form.get("zoho_webhook_token").strip())
    if form.get("public_base_url"):
        db.set_setting("public_base_url", form.get("public_base_url").strip().rstrip("/"))
    zoho.sync_now_async()
    return back("/settings?tab=zoho#live", "Saved.")


@app.post("/setup/zoho/sync-now")
def zoho_sync_now(request: Request):
    user = current_user(request)
    require(user, "ADMIN", "HR", "RECRUITER")
    ref = request.headers.get("referer") or "/settings?tab=zoho"
    if not zoho.configured():
        return back("/settings?tab=zoho", err="Connect Zoho first.")
    try:
        with zoho._sync_lock:  # never run alongside the background poller
            imported = zoho.import_job_openings(actor(user))
            new = zoho.sync_all(actor(user))
        db.set_setting("zoho_last_error", "")
    except Exception as e:
        return back(ref, err=f"Zoho sync failed: {e}")
    return back(ref, f"Synced with Zoho: {imported} new job(s), {new} new applicant(s).")


@app.post("/setup/zoho/disconnect")
def zoho_disconnect(request: Request):
    require(current_user(request), "ADMIN", "HR")
    zoho.disconnect()
    return back("/settings?tab=zoho", "Disconnected from Zoho.")


@app.get("/setup/zoho/diagnostics", response_class=HTMLResponse)
def zoho_diag(request: Request):
    require(current_user(request), "ADMIN", "HR")
    if not zoho.configured():
        return back("/settings?tab=zoho", err="Connect Zoho first.")
    return render(request, "zoho_diag.html", data=json.dumps(zoho.diagnostics(), indent=2)[:200000])


# ---------------------------------------------------------------- candidate tracker
@app.get("/tracker", response_class=HTMLResponse)
def tracker_page(request: Request, job: int = 0, starred: int = 0):
    jobs = db.query("SELECT id, title FROM jobs WHERE status='open' ORDER BY title")
    return render(request, "tracker.html", cols=engage.tracker(job or None, bool(starred)), jobs=jobs,
                  f_job=job, f_starred=starred)


@app.post("/applications/{aid}/star")
def app_star(request: Request, aid: int):
    user = current_user(request)
    on = engage.toggle_star(aid, actor(user))
    return back(request.headers.get("referer") or f"/applications/{aid}",
                "Added to your tracked candidates ⭐" if on else "Removed from tracked candidates.")


@app.post("/applications/{aid}/note")
def app_note(request: Request, aid: int, body: str = Form(...)):
    engage.add_note(aid, body, actor(current_user(request)))
    return back(request.headers.get("referer") or f"/applications/{aid}", "Note added.")


@app.post("/applications/{aid}/move")
def app_move(request: Request, aid: int, stage: str = Form(...)):
    """Quick stage move from the tracker. Approval-gated steps start their approval chain."""
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    if stage not in wf.STAGE_LABEL:
        raise HTTPException(400, "Unknown stage")
    was = get_app(aid)["stage"]
    wf.move_stage(aid, stage, actor(user))
    if stage == "shortlisted" and was in ("new", "ranked"):
        extra = shortlist.after_shortlist([aid], actor(user), user["name"].split(" (")[0])
        return back(request.headers.get("referer") or f"/applications/{aid}", "Moved to Shortlisted." + extra)
    if stage == "hr_approval" and wf.chain_enabled("candidate_hr"):
        wf.start_chain("candidate_hr", aid, actor(user))
    elif stage == "panel_review" and wf.chain_enabled("panel"):
        wf.start_chain("panel", aid, actor(user))
    return back(request.headers.get("referer") or f"/applications/{aid}", f"Moved to {wf.STAGE_LABEL[stage]}.")


# ---------------------------------------------------------------- email compose
@app.get("/applications/{aid}/email", response_class=HTMLResponse)
def app_email(request: Request, aid: int, t: str = "outreach", ai: int = 0):
    user = current_user(request)
    a = get_app(aid)
    recruiter = user["name"].split(" (")[0]
    if ai and t == "outreach":
        d = ranking.draft_outreach(aid, recruiter)
        subject, body = d["subject"], d["body"]
    else:
        iv = db.one("SELECT * FROM interviews WHERE application_id=? ORDER BY id DESC LIMIT 1", (aid,))
        subject, body = engage.render_template(t, aid, recruiter, iv)
    return render(request, "compose.html", a=a, subject=subject, body=body, t=t,
                  templates_list=db.query("SELECT kind, name FROM email_templates ORDER BY id"),
                  channel=mailer.default_channel(), smtp_ok=mailer.smtp_configured(),
                  flow_ok=bool(flows.url_for("candidate.outreach")), claude_ok=ranking.configured())


@app.post("/applications/{aid}/email")
def app_email_send(request: Request, aid: int, to_email: str = Form(...), subject: str = Form(...),
                   body: str = Form(...), channel: str = Form("manual"), kind: str = Form("custom")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    status, error = engage.send_email(aid, to_email, subject, body, channel, kind, actor(user))
    if status == "failed":
        return back(f"/applications/{aid}/email?t={kind}", err=f"Email failed: {error}")
    a = get_app(aid)
    if not a["email"]:
        db.execute("UPDATE candidates SET email=? WHERE id=?", (to_email, a["candidate_id"]))
    if kind in ("outreach", "follow_up") and a["stage"] in ("new", "ranked", "shortlisted"):
        wf.move_stage(aid, "contacted", actor(user))
    elif kind == "rejection" and a["stage"] not in ("rejected", "withdrawn"):
        wf.move_stage(aid, "rejected", actor(user), reason="Rejection email sent")
    return back(f"/applications/{aid}", "Email sent." if status == "sent" else
                "Email queued — Power Automate sends it in the next few minutes." if status == "queued"
                else "Email saved to the log (send it yourself).")


@app.get("/communications", response_class=HTMLResponse)
def communications(request: Request, q: str = "", status: str = ""):
    sql = """SELECT e.*, c.name, j.title job_title, a.id aid FROM emails e
             LEFT JOIN applications a ON a.id=e.application_id LEFT JOIN candidates c ON c.id=a.candidate_id
             LEFT JOIN jobs j ON j.id=a.job_id WHERE 1=1"""
    p = []
    if q:
        sql += " AND (c.name LIKE ? OR e.to_email LIKE ? OR e.subject LIKE ?)"
        p += [f"%{q}%"] * 3
    if status:
        sql += " AND e.status=?"
        p.append(status)
    sql += " ORDER BY e.id DESC LIMIT 300"
    followups = db.query("""SELECT a.id, c.name, j.title job_title, a.stage_changed_at, a.updated_at FROM applications a
                            JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                            WHERE a.stage='contacted' AND COALESCE(a.stage_changed_at, a.updated_at) <= datetime('now','-3 days')
                            ORDER BY a.updated_at LIMIT 20""")
    return render(request, "communications.html", rows=db.query(sql, p), q=q, f_status=status, followups=followups)


# ---------------------------------------------------------------- interview scheduling
@app.get("/applications/{aid}/schedule", response_class=HTMLResponse)
def app_schedule(request: Request, aid: int):
    user = current_user(request)
    a = get_app(aid)
    rnd = engage.next_round(aid)
    preview = engage.render_template("interview_invite", aid, user["name"].split(" (")[0],
                                     {"round": rnd, "scheduled_at": "", "mode": "online", "meeting_link": "",
                                      "panel_names": "", "duration_min": 45})
    last_panel = db.one("SELECT panel_names, panel_emails FROM interviews WHERE application_id IN "
                        "(SELECT id FROM applications WHERE job_id=?) ORDER BY id DESC LIMIT 1", (a["job_id"],))
    people = db.query("SELECT id, name, role, email FROM users WHERE active=1 AND email LIKE '%@%' ORDER BY role, name")
    ps = panel_review.summary(aid)
    if ps["emails"]:   # the panel who reviewed the profile are the interviewers by default
        last_panel = {"panel_names": (last_panel or {}).get("panel_names") or "", "panel_emails": ", ".join(ps["emails"])}
    pref = (a.get("preferred_interview_slot") or "").replace("T", " ")
    return render(request, "schedule.html", a=a, rnd=rnd, preview=preview, last_panel=last_panel, people=people,
                  panel_slots=ps["slots"], pref_date=pref[:10], pref_time=pref[11:16],
                  pa_ok=mailer.pa_ok(), pa_tz=pa_outbox.timezone(),
                  # interview invites: the Power Automate interview flow (Teams meeting) whenever the outbox is on
                  channel=("pa" if mailer.pa_ok() else mailer.default_channel()), smtp_ok=mailer.smtp_configured(),
                  flow_ok=bool(flows.url_for("candidate.outreach")),
                  existing=db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (aid,)))


@app.post("/applications/{aid}/schedule")
async def app_schedule_post(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    raw = await request.form()
    form = dict(raw)
    form["attendee_users"] = raw.getlist("attendee_users")
    if not form.get("date") or not form.get("time"):
        return back(f"/applications/{aid}/schedule", err="Pick a date and time.")
    form["scheduled_at"] = f"{form['date']} {form['time']}"
    if db.one("SELECT 1 FROM interviews WHERE application_id=? AND round=? AND result='scheduled'", (aid, form["round"])):
        return back(f"/applications/{aid}/schedule", err=f"Round {form['round']} is already scheduled — reschedule it instead.")
    iid, msgs = engage.schedule(aid, form, actor(user), user["name"].split(" (")[0])
    return back(f"/applications/{aid}", f"Round {form['round']} scheduled. " + "; ".join(msgs))


@app.post("/interviews/{iid}/reschedule")
async def interview_reschedule(request: Request, iid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    form = dict(await request.form())
    form["scheduled_at"] = f"{form.get('date')} {form.get('time')}"
    msgs = engage.reschedule(iid, form, actor(user), user["name"].split(" (")[0])
    return back(request.headers.get("referer") or "/interviews", "Rescheduled. " + "; ".join(msgs))


@app.post("/interviews/{iid}/cancel")
def interview_cancel(request: Request, iid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    engage.cancel(iid, actor(user))
    return back(request.headers.get("referer") or "/interviews", "Interview cancelled.")


# ---------------------------------------------------------------- insights for leadership (app/insights.py)
INSIGHT_SETTINGS = ("report_weekly_on", "report_weekly_to", "report_weekly_day", "report_weekly_hour", "sla_alerts_on",
                    "sla_days", "qoh_reminders_on", "silver_auto_add", "silver_min_match", "flow_url_report_weekly",
                    "flow_url_sla_breached")


@app.get("/pipeline", response_class=HTMLResponse)
def pipeline_page(request: Request, show: str = "open"):
    user = current_user(request)
    rows = insights.pipeline(include_closed=(show == "all"))
    see_ctc = access.can(user, "see_ctc")
    if see_ctc:
        insights.with_budget(rows)
    return render(request, "pipeline.html", rows=rows, show=show, see_ctc=see_ctc, phases=insights.PHASES,
                  sla_days=insights.sla_thresholds())


@app.get("/pipeline.json")
def pipeline_json(request: Request):
    current_user(request)
    return JSONResponse({"rows": insights.pipeline()}, headers={"Cache-Control": "no-store"})


@app.get("/reports", response_class=HTMLResponse)
def reports_page(request: Request):
    user = current_user(request)
    rep = insights.weekly_report()
    s = {k: db.get_setting(k, db.DEFAULT_SETTINGS.get(k, "")) for k in INSIGHT_SETTINGS}
    return render(request, "reports.html", rep=rep, text=insights.report_text(rep), s=s, weekdays=insights.WEEKDAYS,
                  recipients=insights.report_recipients(), sla_preview=insights.sla_check(dry_run=True),
                  is_admin=user["role"] == "ADMIN", phases=insights.PHASES)


@app.post("/reports/send")
def reports_send(request: Request):
    user = current_user(request)
    require(user, "HR")
    n, err = insights.send_weekly(actor(user))
    return back("/reports", err=err) if err else back("/reports", f"Weekly report sent to {n} recipient(s).")


@app.post("/reports/settings")
async def reports_settings(request: Request):
    user = current_user(request)
    require(user, "ADMIN")
    form = await request.form()
    for k in INSIGHT_SETTINGS:
        if k.endswith("_on") or k == "silver_auto_add":
            db.set_setting(k, "1" if form.get(k) == "1" else "0")
        elif k in form:
            db.set_setting(k, (form.get(k) or "").strip())
    db.log("system", 0, "insight_settings_changed", ", ".join(f"{k}={db.get_setting(k)}" for k in INSIGHT_SETTINGS
                                                               if not k.startswith("flow_url")), actor(user))
    return back("/reports#settings", "Report & alert settings saved.")


@app.get("/reports/time-to-hire", response_class=HTMLResponse)
def reports_tth(request: Request):
    current_user(request)
    return render(request, "time_to_hire.html", t=insights.time_to_hire())


@app.get("/reports/quality", response_class=HTMLResponse)
def reports_quality(request: Request):
    user = current_user(request)
    rows = insights.hires()
    return render(request, "quality.html", rows=rows, links=insights.quality_links(rows),
                  can_review=can(user, "HOD", "HR"))


@app.post("/reports/quality/{aid}")
def reports_quality_save(request: Request, aid: int, milestone: str = Form(...), score: str = Form(...),
                         would_rehire: str = Form(""), comments: str = Form("")):
    user = current_user(request)
    require(user, "HOD", "HR")
    try:
        insights.save_review(aid, milestone, score, would_rehire, comments, actor(user))
    except ValueError as e:
        return back("/reports/quality", err=str(e))
    return back("/reports/quality", "Review saved.")


@app.get("/jobs/{jid}/silver", response_class=HTMLResponse)
def job_silver(request: Request, jid: int):
    current_user(request)
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not job:
        raise HTTPException(404, "Job not found")
    return render(request, "silver.html", job=job, rows=insights.silver_medalists(jid))


@app.post("/jobs/{jid}/silver")
async def job_silver_add(request: Request, jid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    form = await request.form()
    ids = [int(x) for x in form.getlist("candidate_id") if str(x).isdigit()]
    if not ids:
        return back(f"/jobs/{jid}/silver", err="Tick at least one candidate.")
    added = insights.add_silver(jid, ids, actor(user))
    return back(f"/jobs/{jid}", f"{len(added)} silver medalist(s) added to this job (nothing was sent to them).")


# ---------------------------------------------------------------- panel profile review by email (app/panel_review.py)
@app.post("/applications/{aid}/whatsapp/ask-slots")
def app_wa_ask_slots(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    ok_, msg = whatsapp.ask_slots(aid, actor(user))
    return back(f"/applications/{aid}#panel", f"Interview slots offered on WhatsApp ({msg})." if ok_ else None, None if ok_ else msg)


@app.post("/applications/{aid}/panel-review")
def app_panel_review(request: Request, aid: int, panel_emails: str = Form(""), note: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        n, msgs = panel_review.send(aid, panel_emails, note, actor(user))
    except ValueError as e:
        return back(f"/applications/{aid}#panel", err=str(e))
    return back(f"/applications/{aid}#panel", "; ".join(msgs))


def _panel_page(token, done=None, error=None):
    r = panel_review.by_token(token)
    if not r:
        return HTMLResponse("<h1>Link not valid</h1><p>This review link has expired or was replaced. Please ask HR for a new one.</p>", 404)
    ctx = panel_review.public_page(r)
    ctx.update(token=token, done=done, error=error, request=None)
    html = templates.get_template("panel_public.html").render(**ctx)
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex",
                                       "Referrer-Policy": "no-referrer"})


@app.get("/webhooks/panel/{token}", response_class=HTMLResponse)
def panel_public(token: str):
    return _panel_page(token)


@app.post("/webhooks/panel/{token}", response_class=HTMLResponse)
def panel_public_post(token: str, decision: str = Form(""), rating: str = Form(""), comments: str = Form(""),
                      preferred_slots: str = Form(""), name: str = Form("")):
    try:
        panel_review.respond(token, decision, rating, comments, preferred_slots, name)
    except ValueError as e:
        return _panel_page(token, error=str(e))
    flows.log_inbound("panel.review", {"token": token[:6] + "…", "decision": decision})
    return _panel_page(token, done=True)


@app.get("/webhooks/panel/{token}/resume")
def panel_public_resume(token: str):
    r = panel_review.by_token(token)
    if not r:
        raise HTTPException(404, "Link not valid")
    cid = db.one("SELECT candidate_id FROM applications WHERE id=?", (r["application_id"],))["candidate_id"]
    path = _resume_path(cid)
    k = resume_view.kind(path)
    if k == "docx":
        page = resume_view.docx_html(path, title="Resume")
        return HTMLResponse(page, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                                           "Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
    return FileResponse(path, filename=os.path.basename(path), headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
