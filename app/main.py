"""TalentFlow — FastAPI web app."""
import json
import os
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from . import claude_usage, db, engage, flows, models_catalog, mailer, ranking, resume_parser, sourcing, workflow as wf, zoho  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
app = FastAPI(title="TalentFlow")
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
templates.env.globals.update(STAGES=wf.STAGES, STAGE_LABEL=wf.STAGE_LABEL, APPROVAL_LABELS=wf.APPROVAL_LABELS,
                             ROLE_LABELS=wf.ROLE_LABELS)
templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else {}
templates.env.filters["exp"] = lambda r: db.exp_range(r["min_exp"], r["max_exp"])


@app.on_event("startup")
def startup():
    db.init_db()
    sourcing.init()
    engage.init()
    claude_usage.init()
    db.execute("UPDATE source_searches SET status='error', error='Interrupted by restart' WHERE status='running'")
    ranking.rank_waiting()
    zoho.start_poller()


@app.on_event("shutdown")
def shutdown():
    db.close()  # leave talentflow.db complete and closed so OneDrive syncs a consistent file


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
               zoho_on=zoho.configured(), ai_on=ranking.configured(),
               zoho_last_sync=db.get_setting("zoho_last_sync"))
    return templates.TemplateResponse(request, name, ctx)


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
               action: str = Form("draft")):
    user = current_user(request)
    require(user, "HOD", "HR")
    rid = db.insert("requisitions", {
        "title": title, "department": department, "hod_id": user["id"], "min_exp": min_exp, "max_exp": max_exp,
        "must_have_skills": must_have_skills, "nice_to_have_skills": nice_to_have_skills, "headcount": headcount,
        "location": location, "justification": justification,
        "status": "submitted" if action == "submit" else "draft"})
    db.log("jrf", rid, "requisition_created", action, actor(user))
    return back(f"/requisitions/{rid}", "Requisition submitted to HR." if action == "submit" else "Draft saved.")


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
            nice_to_have_skills: str = Form(""), location: str = Form(""), action: str = Form("save")):
    user = current_user(request)
    require(user, "HR")
    data = {"role_type": role_type, "budget_min": budget_min, "budget_max": budget_max, "jd_text": jd_text,
            "title": title, "min_exp": min_exp, "max_exp": max_exp, "must_have_skills": must_have_skills,
            "nice_to_have_skills": nice_to_have_skills, "location": location, "hr_id": user["id"],
            "updated_at": db.now()}
    if action == "submit":
        if not jd_text.strip():
            return back(f"/requisitions/{rid}", err="Add a job description before submitting the JRF.")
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
        offer=db.one("SELECT * FROM offers WHERE application_id=?", (aid,)),
        hr_chain=wf.chain("candidate_hr", aid), panel_chain=wf.chain("panel", aid), rfa_chain=wf.chain("rfa", aid),
        log=db.query("SELECT * FROM activity_log WHERE entity_type='application' AND entity_id=? ORDER BY id DESC", (aid,)),
        smtp_ok=mailer.smtp_configured(), flow_ok=bool(flows.url_for("candidate.outreach")),
        draft=None, timeline=engage.timeline(aid),
    )
    if request.query_params.get("draft"):
        ctx["draft"] = ranking.draft_outreach(aid, current_user(request)["name"].split(" (")[0])
    return render(request, "application.html", **ctx)


@app.get("/resume/{cid}")
def resume_file(cid: int):
    c = db.one("SELECT resume_file FROM candidates WHERE id=?", (cid,))
    if not c or not c["resume_file"]:
        raise HTTPException(404, "No resume file stored")
    path = c["resume_file"]
    if not os.path.exists(path):  # moved to another laptop/folder: look in this copy's uploads folder
        path = os.path.join(db.UPLOAD_DIR, os.path.basename(path.replace("\\", "/")))
    if not os.path.exists(path):
        raise HTTPException(404, "Resume file not found in the uploads folder")
    return FileResponse(path, filename=os.path.basename(path))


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
    data = {"proposed_ctc": proposed_ctc, "proposed_designation": proposed_designation,
            "proposed_joining_date": proposed_joining_date, "justification": justification, "status": "pending"}
    existing = db.one("SELECT id FROM rfas WHERE application_id=?", (aid,))
    if existing:
        db.update("rfas", existing["id"], data)
    else:
        db.insert("rfas", dict(data, application_id=aid))
    wf.move_stage(aid, "rfa", actor(user))
    wf.start_chain("rfa", aid, actor(user))
    return back(f"/applications/{aid}", "RFA raised. Approval chain: HR → Finance → CEO.")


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
    return render(request, "approvals.html", mine=mine, recent=recent)


def _approval_details(a):
    et, eid = a["entity_type"], a["entity_id"]
    if et == "jrf":
        r = db.one("SELECT * FROM requisitions WHERE id=?", (eid,))
        return [("Role type", r["role_type"]), ("Experience", f"{db.exp_range(r['min_exp'], r['max_exp'])}"),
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
        rows += [("Proposed CTC", rfa["proposed_ctc"]), ("Designation", rfa["proposed_designation"]),
                 ("Joining", rfa["proposed_joining_date"]), ("Justification", rfa["justification"])]
        rows += [(f"Round {i['round']} ({i['result']})", f"{i['rating'] or '-'}/5 — {i['feedback'] or ''}") for i in ivs]
    return rows


@app.post("/approvals/{apid}/decide")
def approval_decide(request: Request, apid: int, decision: str = Form(...), comments: str = Form("")):
    user = current_user(request)
    try:
        wf.decide(apid, decision, comments, user["name"], user["role"])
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


# ---------------------------------------------------------------- settings
SECRET_KEYS = {"anthropic_api_key", "zoho_client_secret", "zoho_refresh_token", "smtp_password", "flow_api_key",
               "zoho_webhook_token"}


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
    status = {"zoho": zoho.configured(), "ai": ranking.configured(), "linkedin": bool(s.get("flow_url_job_post_approved")),
              "email": mailer.smtp_configured() or bool(s.get("flow_url_outreach"))}
    return render(request, "settings.html", s=s, secret_keys=SECRET_KEYS, events=events, tab=tab,
                  event_settings=flows.EVENT_SETTING, conn=status,
                  templates_list=db.query("SELECT * FROM email_templates ORDER BY id") if tab == "templates" else [],
                  users_list=db.query("SELECT * FROM users ORDER BY id") if tab == "users" else [], **extra)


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
        if what in flows.EVENT_SETTING:
            ok = flows.emit(what, {"test": True, "message": "Test event from TalentFlow"}, wait=True)
            return back("/settings?tab=linkedin", "Test event delivered." if ok else None,
                        None if ok else "Not delivered — check the URL and the log below.")
    except Exception as e:
        return back("/settings?tab=" + ("ai" if what == "claude" else "linkedin" if "." in what else "zoho"),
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
        return {"status": "ignored", "reason": f"No TalentFlow job linked to Zoho job {zjob}"}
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
    if not ranking.configured():
        return back(f"/jobs/{jid}?tab=online", err="Add your Claude API key in Settings first.")
    if db.one("SELECT 1 FROM source_searches WHERE job_id=? AND status='running'", (jid,)):
        return back(f"/jobs/{jid}?tab=online", err="A search is already running for this job.")
    sourcing.start_search(jid, instructions.strip(), max(5, min(30, max_results)), actor(user))
    return back(f"/jobs/{jid}?tab=online", "Searching the web. This takes 1-3 minutes; the page refreshes by itself.")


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
