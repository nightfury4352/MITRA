import json, sys, os
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from app.main import app
from app import db, workflow as wf
c = TestClient(app)
n_ok = 0
with c:
    # this test covers the full chain incl. the optional approvals (owner switched them off by default on 27 Nov 2026)
    db.set_setting("approval_feed_types", "jrf,job_post,candidate_hr,panel,rfa")
    db.set_setting("candidate_hr_approval", "1"); db.set_setting("panel_approval", "1")
    users = {u["role"]: u["id"] for u in db.query("SELECT * FROM users")}
    def as_(role): c.cookies.set("uid", str(users[role]))
    def ok(r, label):
        global n_ok
        assert r.status_code in (200, 303), (label, r.status_code, r.text[:1500])
        loc = r.headers.get("location", "")
        if "err=" in loc: print("  ERR redirect on", label, loc)
        n_ok += 1
        return r
    for p in ["/", "/requisitions", "/requisitions/new", "/jobs", "/jobs/new", "/candidates", "/approvals", "/interviews", "/offers", "/settings"]:
        ok(c.get(p), "GET " + p)
    as_("HOD")   # owner (29 Nov 2026): only the HR team raises JRFs
    assert c.post("/requisitions", data=dict(title="Python Dev"), follow_redirects=False).status_code == 403
    as_("HR")
    r = ok(c.post("/requisitions", data=dict(title="Python Dev", department="Eng", min_exp=4, max_exp=8, must_have_skills="Python, SQL", headcount=1, location="Blr", justification="new team", action="submit"), follow_redirects=False), "HR create")
    rid = int(r.headers["location"].split("/")[2].split("?")[0])
    as_("HR")
    ok(c.post(f"/requisitions/{rid}/draft-jd", data=dict(role_type="ONSITE"), follow_redirects=False), "draft jd (no key)")
    ok(c.get(f"/requisitions/{rid}"), "req detail HR")
    r = c.post(f"/requisitions/{rid}/jrf", data=dict(role_type="ONSITE", jd_text="JD text here", title="Python Dev", action="submit"), follow_redirects=False)
    assert "err=" in r.headers["location"], "JRF needs an MPP code"
    ok(c.post(f"/requisitions/{rid}/jrf", data=dict(role_type="ONSITE", budget_min="12", budget_max="18", jd_text="JD text here", title="Python Dev", min_exp=4, max_exp=8, mpp_code="MPP-26-001", action="submit"), follow_redirects=False), "raise JRF")
    ok(c.get(f"/requisitions/{rid}"), "req detail")
    for role in ["HR", "FINANCE", "CEO"]:
        as_(role)
        ap = wf.pending_for_role(role)[0]
        ok(c.get("/approvals"), f"approvals page {role}")
        ok(c.post(f"/approvals/{ap['id']}/decide", data=dict(decision="approve", comments=f"ok {role}"), follow_redirects=False), f"{role} approve JRF")
    job = db.one("SELECT * FROM jobs WHERE requisition_id=?", (rid,))
    print("job created:", job["id"], job["title"])
    as_("RECRUITER")
    jid = job["id"]
    files = [("files", ("a.txt", open("sample_resumes/aarav_mehta.txt", "rb").read(), "text/plain")), ("files", ("f.txt", open("sample_resumes/fatima_shaikh.txt", "rb").read(), "text/plain"))]
    ok(c.post(f"/jobs/{jid}/upload", files=files, follow_redirects=False), "upload")
    for t in ["ranked", "posting", "details", "log"]: ok(c.get(f"/jobs/{jid}?tab={t}"), "job tab " + t)
    ok(c.post(f"/jobs/{jid}/linkedin-draft", follow_redirects=False), "linkedin draft")
    ok(c.post(f"/jobs/{jid}/posting", data=dict(linkedin_post_text="We are hiring", action="submit"), follow_redirects=False), "submit post review")
    as_("HR"); ap = wf.pending_for_role("HR")[0]; ok(c.post(f"/approvals/{ap['id']}/decide", data=dict(decision="approve"), follow_redirects=False), "approve post")
    print("posting_status:", db.one("SELECT posting_status FROM jobs WHERE id=?", (jid,))["posting_status"])
    apps = db.query("SELECT id FROM applications WHERE job_id=?", (jid,))
    aid = apps[0]["id"]
    db.update("applications", aid, {"rank_status": "done", "ai_score": 82, "ai_recommendation": "strong_match", "ai_summary": "Great fit", "stage": "ranked",
        "ai_result_json": json.dumps({"overall_score": 85, "skills_score": 90, "experience_score": 80, "education_score": 70, "domain_score": 75, "recommendation": "strong_match", "summary": "Great fit", "matched_skills": ["Python"], "missing_skills": [], "strengths": ["x"], "concerns": [], "screening_questions": ["q1"], "candidate_facts": {"full_name": "Aarav", "total_experience_years": 6}})})
    as_("RECRUITER")
    ok(c.get(f"/jobs/{jid}"), "ranked board")
    ok(c.post(f"/jobs/{jid}/bulk", data=dict(action="shortlist_threshold"), follow_redirects=False), "shortlist threshold")
    ok(c.get(f"/applications/{aid}"), "app detail")
    ok(c.get(f"/applications/{aid}?draft=1"), "draft email")
    ok(c.post(f"/applications/{aid}/outreach", data=dict(to_email="a@x.com", subject="Hi", body="Body", channel="manual"), follow_redirects=False), "outreach")
    ok(c.get(f"/applications/{aid}"), "app detail contacted")
    ok(c.post(f"/applications/{aid}/response", data=dict(notice_period_days="30", current_ctc="10", expected_ctc="14", candidate_response="interested", action="request_hr"), follow_redirects=False), "response->HR")
    ok(c.get(f"/applications/{aid}"), "app detail hr")
    as_("HR"); ap = wf.pending_for_role("HR")[0]; ok(c.get("/approvals"), "HR approvals list"); ok(c.post(f"/approvals/{ap['id']}/decide", data=dict(decision="approve"), follow_redirects=False), "HR approve candidate")
    as_("RECRUITER")
    ok(c.get(f"/applications/{aid}"), "app detail screening")
    ok(c.post(f"/applications/{aid}/screening", data=dict(screening_notes="good", action="pass"), follow_redirects=False), "screening pass")
    as_("PANEL"); ap = wf.pending_for_role("PANEL")[0]; ok(c.post(f"/approvals/{ap['id']}/decide", data=dict(decision="approve"), follow_redirects=False), "panel approve")
    for rnd in (1, 2, 3):
        as_("RECRUITER"); ok(c.get(f"/applications/{aid}"), f"detail before R{rnd}")
        ok(c.post(f"/applications/{aid}/interviews", data=dict(round=rnd, scheduled_at="2026-11-25T10:00", mode="online"), follow_redirects=False), f"schedule R{rnd}")
        iv = db.one("SELECT id FROM interviews WHERE application_id=? AND round=?", (aid, rnd))
        as_("PANEL"); ok(c.post(f"/interviews/{iv['id']}/feedback", data=dict(rating=4, feedback="solid", result="passed"), follow_redirects=False), f"feedback R{rnd}")
    as_("RECRUITER"); r = ok(c.get(f"/applications/{aid}"), "detail after R3"); assert "Proceed with candidate" in r.text
    r = c.post(f"/applications/{aid}/rfa", data=dict(proposed_ctc="14 LPA"), follow_redirects=False)
    assert "err=" in r.headers["location"], "RFA must be blocked before the HR discussion"
    ok(c.post(f"/applications/{aid}/hr-discussion", follow_redirects=False), "selected -> HR discussion")
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "hr_discussion"
    docs = db.query("SELECT * FROM candidate_documents WHERE application_id=?", (aid,))
    assert len(docs) >= 5, docs
    r = c.post(f"/applications/{aid}/rfa", data=dict(proposed_ctc="14 LPA"), follow_redirects=False)
    assert "err=" in r.headers["location"], "RFA must be blocked until documents are verified"
    ok(c.post(f"/applications/{aid}/documents/request", data=dict(reminder=0), follow_redirects=False), "request docs")
    for d in docs[:-1]:
        ok(c.post(f"/documents/{d['id']}/upload", files={"file": ("id.txt", b"Aarav Mehta identity document " * 100, "text/plain")}, follow_redirects=False), "upload doc")
    bad = c.post(f"/documents/{docs[0]['id']}/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")}, follow_redirects=False)
    assert "err=" in bad.headers["location"], "exe upload must be refused"
    r = c.post(f"/documents/{docs[0]['id']}/decide", data=dict(decision="verified"), follow_redirects=False)
    assert r.status_code == 403, "only HR verifies documents"
    as_("HR")
    for d in docs[:-1]:
        ok(c.post(f"/documents/{d['id']}/decide", data=dict(decision="verified"), follow_redirects=False), "verify doc")
    ok(c.post(f"/documents/{docs[-1]['id']}/decide", data=dict(decision="waived", notes="not applicable"), follow_redirects=False), "waive doc")
    ok(c.post(f"/applications/{aid}/hr-discussion/save", data=dict(hr_discussion_notes="agreed", hr_ctc="14 LPA", hr_designation="Dev"), follow_redirects=False), "save HR discussion")
    r = ok(c.get(f"/applications/{aid}"), "detail docs verified"); assert "Raise RFA (HR" in r.text
    as_("RECRUITER")
    ok(c.post(f"/applications/{aid}/rfa", data=dict(proposed_ctc="14 LPA", justification="great"), follow_redirects=False), "raise RFA")
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "rfa"
    for role in ["HR", "FINANCE", "CEO"]:
        as_(role); ok(c.get("/approvals"), "approvals " + role); ap = wf.pending_for_role(role)[0]; ok(c.post(f"/approvals/{ap['id']}/decide", data=dict(decision="approve"), follow_redirects=False), f"{role} approve RFA")
    as_("HR")
    ok(c.get("/offers"), "offers with rfa")
    ok(c.post(f"/applications/{aid}/offer", data=dict(ctc="14 LPA", designation="Dev", joining_date="2026-12-15"), follow_redirects=False), "release offer")
    ok(c.post(f"/applications/{aid}/offer-status", data=dict(status="joined"), follow_redirects=False), "joined")
    print("final stage:", db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"])
    for p in ["/", "/offers", "/interviews", "/candidates", f"/applications/{aid}", "/settings"]: ok(c.get(p), "GET " + p)
    db.set_setting("flow_api_key", "k1")
    print(c.post(f"/api/flows/job-post/{jid}/posted", json={"linkedin_url": "https://li/x"}, headers={"X-API-Key": "k1"}).json())
    print(c.post("/api/flows/candidate-reply", json={"application_id": apps[1]["id"], "notice_period_days": 45, "message": "yes"}, headers={"X-API-Key": "k1"}).json())
    print(c.get(f"/api/jobs/{jid}/ranked", headers={"X-API-Key": "k1"}).json())
    print("bad key:", c.get("/api/jobs", headers={"X-API-Key": "bad"}).status_code)
    db.set_setting("zoho_webhook_token", "t1")
    print(c.post("/webhooks/zoho?token=t1", json={"candidate_id": "1", "job_opening_id": "999"}).json())
    as_("FINANCE"); r = c.post("/jobs", data=dict(title="x")); print("finance create job ->", r.status_code)
    as_("ADMIN"); r = c.post("/settings", data={"company_name": "Acme", "_anchor": "#smtp"}, follow_redirects=False); print("save settings", r.status_code, r.headers["location"], db.get_setting("company_name"))
print("checks passed:", n_ok)
