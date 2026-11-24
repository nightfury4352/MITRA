"""MITRA (Mobily Infotech Recruitment AI) — FastAPI web app."""
import csv
import io
import json
import os
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from . import access, agent, claude_usage, copilot_api, db, documents, engage, flows, inbox, live, local_llm, models_catalog, mailer, ranking, resume_parser, resume_view, sourcing, whatsapp, workflow as wf, zoho  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
app = FastAPI(title="MITRA")
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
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
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("basic "):
                try:
                    given = base64.b64decode(auth[6:]).decode("utf-8", "ignore").split(":", 1)[-1]
                except Exception:
                    given = ""
            if not _s.compare_digest(given.encode(), key.encode()):
                return HTMLResponse("Sign in: any user name, password = the MITRA access key.", 401,
                                    headers={"WWW-Authenticate": 'Basic realm="MITRA", charset="UTF-8"'})
    elif _via_tunnel(request) and not request.url.path.startswith(TUNNEL_OPEN_PATHS):
        # On the laptop: a request that came through a tunnel (ngrok / cloudflared) may only reach the webhooks and
        # the key-protected APIs. Every page stays laptop-only, because MITRA has no login yet.
        return HTMLResponse("<h1>Not available</h1><p>MITRA can only be opened on its own laptop.</p>", 403)
    return await call_next(request)


# Paths a tunnel may reach: each checks its own secret (Meta signature, Zoho token, X-API-Key / Copilot key).
TUNNEL_OPEN_PATHS = ("/webhooks/", "/api/flows/", "/api/copilot/")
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
    sourcing.init()
    engage.init()
    claude_usage.init()
    local_llm.init()
    documents.init()
    agent.init()
    whatsapp.init()
    copilot_api.init()
    db.execute("UPDATE source_searches SET status='error', error='Interrupted by restart' WHERE status='running'")
    if db.HOSTED:
        return  # serverless: no background threads (pollers / watchers / agent loop); buttons still work per request
    ranking.rank_waiting()
    zoho.start_poller()
    agent.start_loop()  # does nothing until the owner switches the agent ON
    inbox.start_watcher()  # does nothing until the resume inbox folder is switched ON


@app.on_event("shutdown")
def shutdown():
    db.close()  # leave mitra.db complete and closed so OneDrive syncs a consistent file


# ---------------------------------------------------------------- helpers
def current_user(request: Request):
    uid = request.cookies.get("uid")
    u = db.one("SELECT * FROM users WHERE id=?", (uid,)) if uid else None
    return u or db.one("SELECT * FROM users WHERE role='ADMIN'") or db.one("SELECT * FROM users LIMIT 1")


def render(request, name, **ctx):
    user = current_user(request)
    ctx.update(request=request, user=user, users=db.query("SELECT * FROM users ORDER BY id"),
               pending_count=len(wf.pending_for_role(user["role"])), msg=request.query_params.get("msg"),
               err=request.query_params.get("err"), path=request.url.path,
               zoho_on=zoho.configured(), ai_on=ranking.configured(), agent_on=agent.enabled(),
               zoho_last_sync=db.get_setting("zoho_last_sync"),
               wa_unmatched=_wa_unmatched())
    return templates.TemplateResponse(request, name, ctx)


def _wa_unmatched():
    try:
        return db.one("SELECT COUNT(DISTINCT phone) n FROM wa_messages WHERE application_id IS NULL")["n"]
    except Exception:
        return 0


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
    return user["role"] == "ADMIN" or user["role"] in roles


def require(user, *roles):
    if not can(user, *roles):
        raise HTTPException(403, f"This action needs role: {', '.join(roles)} (you are acting as {user['role']}).")


def actor(user):
    return f"{user['name']}"


def get_app(app_id):
    a = db.one("""SELECT a.*, c.name, c.email, c.phone, c.current_title, c.current_company, c.location AS c_location,
                  c.total_exp, c.resume_file, c.resume_text, c.source, c.zoho_candidate_id,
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
    resp = render(request, "error.html", status=exc.status_code, detail=exc.detail)
    resp.status_code = exc.status_code
    return resp


# ---------------------------------------------------------------- dashboard
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    user = current_user(request)
    d = engage.dashboard_stats()
    my_approvals = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                         link=wf.entity_link(a["entity_type"], a["entity_id"]))
                    for a in wf.pending_for_role(user["role"])][:6]
    upcoming = db.query("""SELECT i.*, c.name, j.title FROM interviews i JOIN applications a ON a.id=i.application_id
                           JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                           WHERE i.result='scheduled' AND i.scheduled_at >= ? ORDER BY i.scheduled_at LIMIT 5""",
                        (db.now()[:16],))
    activity = db.query("SELECT * FROM activity_log ORDER BY id DESC LIMIT 10")
    return render(request, "dashboard.html", d=d, my_approvals=my_approvals, upcoming=upcoming, activity=activity)


@app.post("/switch-user")
def switch_user(request: Request, user_id: int = Form(...)):
    resp = RedirectResponse(request.headers.get("referer") or "/", status_code=303)
    resp.set_cookie("uid", str(user_id), max_age=60 * 60 * 24 * 365)
    return resp


# ---------------------------------------------------------------- requisitions
@app.get("/requisitions", response_class=HTMLResponse)
def req_list(request: Request):
    rows = db.query("""SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id
                       ORDER BY r.id DESC""")
    return render(request, "requisitions.html", rows=rows)


@app.get("/requisitions/new", response_class=HTMLResponse)
def req_new(request: Request):
    return render(request, "requisition_form.html", r=None)


@app.post("/requisitions")
def req_create(request: Request, title: str = Form(...), department: str = Form(""), min_exp: float = Form(0),
               max_exp: float = Form(0), must_have_skills: str = Form(""), nice_to_have_skills: str = Form(""),
               headcount: int = Form(1), location: str = Form(""), justification: str = Form(""),
               mpp_code: str = Form(""), action: str = Form("draft")):
    user = current_user(request)
    require(user, "HOD", "HR")
    rid = db.insert("requisitions", {
        "title": title, "department": department, "hod_id": user["id"], "min_exp": min_exp, "max_exp": max_exp,
        "must_have_skills": must_have_skills, "nice_to_have_skills": nice_to_have_skills, "headcount": headcount,
        "location": location, "justification": justification, "mpp_code": mpp_code.strip(),
        "status": "submitted" if action == "submit" else "draft"})
    db.log("jrf", rid, "requisition_created", action, actor(user))
    return back(f"/requisitions/{rid}", "Requisition submitted to HR." if action == "submit" else "Draft saved.")


@app.post("/requisitions/from-email")
def req_from_email(request: Request, email_text: str = Form(...), mpp_code: str = Form("")):
    """HR pastes the HOD's requisition email; MITRA Agent reads it and creates the requisition."""
    user = current_user(request)
    require(user, "HOD", "HR")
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
    return render(request, "requisition_detail.html", r=r, appr_chain=wf.chain("jrf", rid), job=job, log=log)


@app.post("/requisitions/{rid}/submit")
def req_submit(request: Request, rid: int):
    user = current_user(request)
    require(user, "HOD")
    db.update("requisitions", rid, {"status": "submitted", "updated_at": db.now()})
    db.log("jrf", rid, "submitted_to_hr", "", actor(user))
    return back(f"/requisitions/{rid}", "Submitted to HR.")


@app.post("/requisitions/{rid}/draft-jd")
def req_draft_jd(request: Request, rid: int, role_type: str = Form(""), budget_min: str = Form(""),
                 budget_max: str = Form(""), jd_text: str = Form("")):
    user = current_user(request)
    require(user, "HR")
    db.update("requisitions", rid, {"role_type": role_type, "budget_min": budget_min, "budget_max": budget_max})
    r = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    try:
        jd = ranking.draft_jd(r)
    except Exception as e:
        return back(f"/requisitions/{rid}", err=f"Could not draft JD: {e}")
    db.update("requisitions", rid, {"jd_text": jd})
    return back(f"/requisitions/{rid}#jrf", "JD drafted — review and edit before submitting.")


@app.post("/requisitions/{rid}/jrf")
def req_jrf(request: Request, rid: int, role_type: str = Form(...), budget_min: str = Form(""),
            budget_max: str = Form(""), jd_text: str = Form(""), title: str = Form(...),
            min_exp: float = Form(0), max_exp: float = Form(0), must_have_skills: str = Form(""),
            nice_to_have_skills: str = Form(""), location: str = Form(""), mpp_code: str = Form(""),
            action: str = Form("save")):
    user = current_user(request)
    require(user, "HR")
    data = {"role_type": role_type, "budget_min": budget_min, "budget_max": budget_max, "jd_text": jd_text,
            "title": title, "min_exp": min_exp, "max_exp": max_exp, "must_have_skills": must_have_skills,
            "nice_to_have_skills": nice_to_have_skills, "location": location, "hr_id": user["id"],
            "mpp_code": mpp_code.strip(), "updated_at": db.now()}
    if action == "submit":
        if not jd_text.strip():
            return back(f"/requisitions/{rid}", err="Add a job description before submitting the JRF.")
        if not mpp_code.strip():
            return back(f"/requisitions/{rid}", err="Add the MPP code before raising the JRF.")
        data["status"] = "jrf_pending"
        db.update("requisitions", rid, data)
        wf.start_chain("jrf", rid, actor(user))
        return back(f"/requisitions/{rid}", "JRF raised. Approval chain started: HR → Finance → CEO.")
    db.update("requisitions", rid, data)
    return back(f"/requisitions/{rid}", "JRF saved.")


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
    return back(f"/jobs/{jid}", "Job created.")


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
                  search_ready=sourcing.ready(), search_label=sourcing.engine_label(),
                  search_slow=sourcing.engine() == "ollama" and ranking.engine() == "local",
                  review_mode=db.get_setting("job_post_review_mode"),
                  leads=db.query("SELECT * FROM sourced_leads WHERE job_id=? AND status!='dismissed' "
                                 "ORDER BY (status='added'), match_score DESC", (jid,)),
                  searches=db.query("SELECT * FROM source_searches WHERE job_id=? ORDER BY id DESC LIMIT 5", (jid,)),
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
    return back(f"/jobs/{jid}?tab=details", "Job updated. Use 'Re-rank all' if you changed the JD.")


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
    if action in ("shortlisted", "rejected", "on_hold"):
        for i in ids:
            wf.move_stage(i, action, actor(user), reason="Not shortlisted after ranking" if action == "rejected" else None)
    elif action == "rerank":
        ranking.enqueue(ids)
    return back(f"/jobs/{jid}", f"Updated {len(ids)} candidate(s).")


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
        log=db.query("SELECT * FROM activity_log WHERE entity_type='application' AND entity_id=? ORDER BY id DESC", (aid,)),
        smtp_ok=mailer.smtp_configured(), flow_ok=bool(flows.url_for("candidate.outreach")),
        draft=None, timeline=engage.timeline(aid),
        wa=whatsapp.status(aid), wa_msgs=whatsapp.messages(aid),
    )
    if request.query_params.get("draft"):
        ctx["draft"] = ranking.draft_outreach(aid, current_user(request)["name"].split(" (")[0])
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
    wf.move_stage(aid, stage, actor(user), reason=reason or None)
    return back(f"/applications/{aid}", f"Moved to {wf.STAGE_LABEL[stage]}.")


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
def app_response(request: Request, aid: int, notice_period_days: str = Form(""), current_ctc: str = Form(""),
                 expected_ctc: str = Form(""), candidate_response: str = Form(""), action: str = Form("save")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    db.update("applications", aid, {
        "notice_period_days": int(notice_period_days) if notice_period_days.strip().isdigit() else None,
        "current_ctc": current_ctc, "expected_ctc": expected_ctc, "candidate_response": candidate_response,
        "updated_at": db.now()})
    a = get_app(aid)
    if a["stage"] in ("new", "ranked", "shortlisted", "contacted"):
        wf.move_stage(aid, "responded", actor(user))
    if action == "request_hr":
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
        wf.start_chain("panel", aid, actor(user))
        return back(f"/applications/{aid}", "Screening passed. Profile sent to panel for review.")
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
                       result: str = Form(...)):
    user = current_user(request)
    require(user, "PANEL", "HR", "RECRUITER")
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iid,))
    db.update("interviews", iid, {"rating": rating, "feedback": feedback, "result": result})
    aid = iv["application_id"]
    db.log("application", aid, f"interview_{iv['round']}_{result}", f"Rating {rating}/5: {feedback[:300]}", actor(user))
    if result in ("failed", "no_show"):
        wf.move_stage(aid, "rejected", actor(user), reason=f"Interview round {iv['round']} {result}")
    return back(f"/applications/{aid}", "Feedback saved.")


@app.post("/applications/{aid}/rfa")
def app_rfa(request: Request, aid: int, proposed_ctc: str = Form(...), proposed_designation: str = Form(""),
            proposed_joining_date: str = Form(""), justification: str = Form("")):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    try:
        documents.raise_rfa(aid, actor(user), proposed_ctc, proposed_designation, proposed_joining_date, justification)
    except ValueError as e:
        return back(f"/applications/{aid}#documents", err=str(e))
    return back(f"/applications/{aid}", "RFA raised. Approval chain: HR → Finance → CEO.")


# ---------------------------------------------------------------- HR discussion & documents
@app.post("/applications/{aid}/hr-discussion")
def app_hr_discussion(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    passed = db.one("SELECT COUNT(*) n FROM interviews WHERE application_id=? AND result='passed'", (aid,))["n"]
    if passed < 3:
        return back(f"/applications/{aid}", err="All 3 interview rounds must be passed first.")
    documents.start_hr_discussion(aid, actor(user))
    return back(f"/applications/{aid}#documents", "Selected → HR discussion. Document checklist created.")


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
    return back(f"/applications/{aid}", "Offer released.")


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
@app.get("/approvals", response_class=HTMLResponse)
def approvals(request: Request):
    user = current_user(request)
    mine = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                 link=wf.entity_link(a["entity_type"], a["entity_id"]),
                 details=_approval_details(a)) for a in wf.pending_for_role(user["role"])]
    recent = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                   link=wf.entity_link(a["entity_type"], a["entity_id"]))
              for a in db.query("SELECT * FROM approvals WHERE status IN ('approved','rejected') "
                                "ORDER BY decided_at DESC LIMIT 30")]
    all_pending = [dict(a, title=wf.describe_entity(a["entity_type"], a["entity_id"]),
                        link=wf.entity_link(a["entity_type"], a["entity_id"]),
                        chain=wf.chain_view(a["entity_type"], a["entity_id"]), people=access.approvers(a["approver_role"]))
                   for a in wf.pending_for_role("ADMIN")]
    return render(request, "approvals.html", mine=mine, recent=recent, all_pending=all_pending)


def _approval_details(a):
    et, eid = a["entity_type"], a["entity_id"]
    if et == "jrf":
        r = db.one("SELECT * FROM requisitions WHERE id=?", (eid,))
        return [("MPP code", r.get("mpp_code") or "-"), ("Role type", r["role_type"]),
                ("Experience", f"{db.exp_range(r['min_exp'], r['max_exp'])}"),
                ("Headcount", r["headcount"]), ("Budget", f"{r['budget_min']} – {r['budget_max']}"),
                ("Location", r["location"]), ("Justification", r["justification"])]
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
        return back("/approvals", err=str(e))
    return back(request.headers.get("referer") or "/approvals", "Decision recorded.")


@app.get("/interviews", response_class=HTMLResponse)
def interviews(request: Request):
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
               "ollama_api_key", "copilot_api_key"}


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
        extra["search_models"] = models_catalog.search_choices()
        extra["waiting"] = db.one("SELECT COUNT(*) n FROM applications WHERE rank_status='pending'")["n"]
        state, message = local_llm.status()
        extra["local"] = {"state": state, "message": message, "models": local_llm.installed_models(),
                          "usage": local_llm.usage()}
    status = {"zoho": zoho.configured(), "ai": ranking.configured(), "linkedin": bool(s.get("flow_url_job_post_approved")),
              "email": mailer.smtp_configured() or bool(s.get("flow_url_outreach")), "whatsapp": whatsapp.configured()}
    if tab == "whatsapp":
        extra["wa_unknown"] = db.query("SELECT * FROM wa_messages WHERE application_id IS NULL ORDER BY id DESC LIMIT 20")
    return render(request, "settings.html", s=s, secret_keys=SECRET_KEYS, events=events, tab=tab,
                  event_settings=flows.EVENT_SETTING, conn=status,
                  templates_list=db.query("SELECT * FROM email_templates ORDER BY id") if tab == "templates" else [],
                  users_list=db.query("SELECT * FROM users ORDER BY active DESC, role, name") if tab == "users" else [],
                  access_pending=access.pending() if tab == "users" else None,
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
    return back("/settings?tab=users", f"Saved {row['email']}.")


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
def settings_model(request: Request, claude_model: str = Form(...), claude_search_model: str = Form("")):
    user = current_user(request)
    require(user, "ADMIN", "HR")
    known = {m["id"] for m in models_catalog.choices()}
    if claude_model not in known:
        return back("/settings?tab=ai", err="Unknown model.")
    old = db.get_setting("claude_model")
    db.set_setting("claude_model", claude_model)
    if claude_search_model in {m["id"] for m in models_catalog.search_choices()}:
        db.set_setting("claude_search_model", claude_search_model)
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


@app.post("/settings")
async def settings_save(request: Request):
    user = current_user(request)
    require(user, "ADMIN", "HR")
    form = await request.form()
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
        if what == "ollama_search":
            # A fixed test query only — never candidate or job data.
            res = sourcing.ollama_web_search("Ollama web search API", max_results=1, purpose="key_test",
                                             detail="Settings → Test Ollama web search")
            return back("/settings?tab=ai#search", f"Ollama web search works: {len(res)} result(s) for a test query.")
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
        return back("/settings?tab=" + ("ai" if what in ("claude", "local", "ollama_search") else "whatsapp" if what.startswith("whatsapp") else "linkedin" if "." in what else "zoho"),
                    err=f"{what} test failed: {e}")
    raise HTTPException(404, "Unknown test")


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
async def api_decide(apid: int, request: Request, x_api_key: str = Header(None)):
    """Lets a Teams approval (via flow) decide an in-app approval level."""
    check_flow_key(x_api_key)
    body = await request.json()
    flows.log_inbound("approval.decision", body)
    ap = db.one("SELECT * FROM approvals WHERE id=?", (apid,))
    if not ap:
        raise HTTPException(404, "Approval not found")
    try:
        wf.decide(apid, body.get("decision", "reject"), body.get("comments", ""),
                  body.get("by", "Teams approver"), ap["approver_role"])
    except (ValueError, PermissionError) as e:
        raise HTTPException(409, str(e))
    return {"status": "ok"}


# ---------------------------------------------------------------- Zoho setup wizard
def _zoho_ctx():
    zs = {k: db.get_setting(k) for k in ("zoho_dc", "zoho_client_id", "zoho_poll_minutes", "zoho_auto_import_jobs",
                                          "zoho_push_status", "zoho_webhook_token", "zoho_last_sync", "zoho_last_error",
                                          "zoho_last_new", "public_base_url")}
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
                     zoho_client_secret: str = Form(""), public_base_url: str = Form("")):
    require(current_user(request), "ADMIN", "HR")
    db.set_setting("zoho_dc", zoho_dc)
    db.set_setting("zoho_client_id", zoho_client_id.strip())
    if zoho_client_secret.strip() and zoho_client_secret != "••••••••":
        db.set_setting("zoho_client_secret", zoho_client_secret.strip())
    if public_base_url.strip():
        db.set_setting("public_base_url", public_base_url.strip().rstrip("/"))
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


# ---------------------------------------------------------------- find candidates online
@app.get("/find", response_class=HTMLResponse)
def find_page(request: Request, job: int = 0):
    if job:
        return RedirectResponse(f"/jobs/{job}?tab=online", status_code=303)
    jobs = db.query("SELECT id, title, location FROM jobs WHERE status='open' ORDER BY id DESC")
    searches = db.query("""SELECT s.*, j.title FROM source_searches s JOIN jobs j ON j.id=s.job_id
                           ORDER BY s.id DESC LIMIT 20""")
    return render(request, "find.html", jobs=jobs, searches=searches)


@app.post("/jobs/{jid}/source")
def job_source(request: Request, jid: int, instructions: str = Form(""), max_results: int = Form(15)):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    ok, why = sourcing.ready()
    if not ok:
        return back(f"/jobs/{jid}?tab=online", err=why)
    if db.one("SELECT 1 FROM source_searches WHERE job_id=? AND status='running'", (jid,)):
        return back(f"/jobs/{jid}?tab=online", err="A search is already running for this job.")
    sourcing.start_search(jid, instructions.strip(), max(5, min(30, max_results)), actor(user))
    slow = sourcing.engine() == "ollama" and ranking.engine() == "local"
    return back(f"/jobs/{jid}?tab=online", f"Searching the web with {sourcing.engine_label()}. This takes "
                + ("5-10 minutes on the local LLM" if slow else "1-3 minutes") + "; the page refreshes by itself.")


@app.post("/leads/{lid}/{action}")
def lead_action(request: Request, lid: int, action: str):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    lead = db.one("SELECT * FROM sourced_leads WHERE id=?", (lid,))
    if not lead:
        raise HTTPException(404, "Lead not found")
    if action == "add":
        sourcing.add_lead_to_job(lid, actor(user))
        return back(f"/jobs/{lead['job_id']}?tab=online", f"{lead['name']} added to the job and sent for ranking.")
    if action == "dismiss":
        db.update("sourced_leads", lid, {"status": "dismissed"})
        return back(f"/jobs/{lead['job_id']}?tab=online")
    raise HTTPException(400, "Unknown action")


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
    wf.move_stage(aid, stage, actor(user))
    if stage == "hr_approval":
        wf.start_chain("candidate_hr", aid, actor(user))
    elif stage == "panel_review":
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
    return back(f"/applications/{aid}", "Email sent." if status == "sent" else "Email saved to the log (send it yourself).")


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
    return render(request, "schedule.html", a=a, rnd=rnd, preview=preview, last_panel=last_panel,
                  channel=mailer.default_channel(), smtp_ok=mailer.smtp_configured(),
                  flow_ok=bool(flows.url_for("candidate.outreach")),
                  existing=db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (aid,)))


@app.post("/applications/{aid}/schedule")
async def app_schedule_post(request: Request, aid: int):
    user = current_user(request)
    require(user, "HR", "RECRUITER")
    form = dict(await request.form())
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
