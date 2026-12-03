"""Owner (30 Nov 2026): MITRA on localhost ↔ Zoho Recruit, both ways.

MITRA → Zoho: jobs become job openings, every new MITRA candidate (careers site, vendor portal, upload) becomes a Zoho
candidate with the resume, associated to the job; stage moves update the Zoho status (Zoho's own status names).
Zoho → MITRA: new job openings + applicants (existing), Rejected / On-Hold / Hired decisions, closed job openings.
Demo candidates never go to Zoho. Zoho is simulated (no network); throwaway database in safe mode."""
import json, os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, careers, db, insights, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

calls, ZJOBS, ZCANDS = [], {}, {}
state = {"n": 900, "associate": [], "job_status": "In-progress"}


class Resp:
    def __init__(self, content=b""):
        self.content = content


def fake_req(method, path, **kw):
    calls.append((method, path, kw))
    if method == "POST" and path == "/Job_Openings":
        state["n"] += 1
        ZJOBS[str(state["n"])] = kw["json"]["data"][0]
        return {"data": [{"details": {"id": str(state["n"])}, "status": "success"}]}
    if method == "GET" and path == "/Job_Openings":
        return {"data": [dict(v, id=k, Job_Opening_Status=state["job_status"]) for k, v in ZJOBS.items()], "info": {}}
    if method == "GET" and path == "/Candidates/search":
        hit = [k for k, v in ZCANDS.items() if v.get("Email") == kw["params"]["email"]]
        return {"data": [{"id": hit[0]}]} if hit else {}
    if method == "POST" and path == "/Candidates":
        state["n"] += 1
        ZCANDS[str(state["n"])] = kw["json"]["data"][0]
        return {"data": [{"details": {"id": str(state["n"])}, "status": "success"}]}
    if method == "GET" and path.endswith("/associate"):
        return {"data": state["associate"], "info": {}}
    if method == "GET" and path.startswith("/Candidates/") and path.endswith("/Attachments"):
        return {"data": []}
    if method == "GET" and path.startswith("/Candidates/"):
        cid = path.split("/")[2]
        return {"data": [dict(ZCANDS.get(cid, {}), id=cid)]}
    return {"data": [{"status": "success"}]}


zoho._req = fake_req
zoho.access_token = lambda: "TEST-TOKEN"
zoho.PUSH_INLINE = True
ops = lambda m, p: [c for c in calls if c[0] == m and c[1] == p]

with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='HR'")["id"]))
    assert zoho.redirect_uri() == "http://localhost:8001/zoho/callback", "localhost by default"
    for k, v in {"zoho_client_id": "1000.TEST", "zoho_client_secret": "test-secret", "zoho_refresh_token": "1000.refresh.test",
                 "careers_on": "1", "careers_token": "car-secret", "zoho_push_candidates": "1", "zoho_push_status": "1"}.items():
        db.set_setting(k, v)
    assert zoho.configured()

    # ---------------- MITRA → Zoho: job published → job opening
    jid = db.insert("jobs", {"title": "TEST Zoho Java Dev", "status": "open", "jd_text": "TEST JD\nline 2", "location": "Bangalore",
                             "must_have_skills": "Java", "min_exp": 3, "max_exp": 6})
    careers.publish(jid, "test")
    zjob = db.one("SELECT zoho_job_id FROM jobs WHERE id=?", (jid,))["zoho_job_id"]
    assert zjob and ZJOBS[zjob]["Posting_Title"] == "TEST Zoho Java Dev"

    # ---------------- MITRA → Zoho: careers application → candidate + resume + associate
    r = c.post("/webhooks/careers/apply", headers={"X-Careers-Token": "car-secret", "X-Forwarded-For": "1.2.3.4"},
               data={"job_id": str(jid), "name": "Zara Zohotest", "email": "zara@example.test", "phone": "+91 90000 00031"},
               files={"resume": ("zara.txt", b"Zara Zohotest - Java developer, 5 years", "text/plain")})
    assert r.json()["ok"], r.text
    cand = db.one("SELECT * FROM candidates WHERE email='zara@example.test'")
    assert cand["zoho_candidate_id"] and ZCANDS[cand["zoho_candidate_id"]]["Last_Name"] == "Zohotest"
    assert ZCANDS[cand["zoho_candidate_id"]]["Source"] == "Careers website"
    att = ops("POST", f"/Candidates/{cand['zoho_candidate_id']}/Attachments")
    assert att and att[0][2]["data"]["attachments_category"] == "Resume"
    assoc = ops("PUT", "/Candidates/actions/associate")
    assert assoc and assoc[-1][2]["json"]["data"][0]["jobids"] == [zjob]
    aid = db.one("SELECT id FROM applications WHERE candidate_id=?", (cand["id"],))["id"]
    assert db.one("SELECT zoho_status FROM applications WHERE id=?", (aid,))["zoho_status"] == "New"
    # same email again in another MITRA job → found in Zoho, not duplicated
    jid2 = db.insert("jobs", {"title": "TEST Zoho QA", "status": "open"})
    n_before = len(ZCANDS)
    cid2 = db.insert("candidates", {"name": "Zara Zohotest", "email": "zara@example.test"})
    zoho.ensure_application(cid2, jid2, "test")
    assert len(ZCANDS) == n_before, "existing Zoho candidate linked, not created twice"

    # ---------------- MITRA → Zoho: stage moves use Zoho's status names
    for stage, zs in (("shortlisted", "Qualified"), ("interview_1", "Interview-Scheduled"), ("offer", "Offer-Made")):
        c.post(f"/applications/{aid}/stage", data={"stage": stage})
        last = ops("PUT", "/Candidates/status")[-1][2]["json"]["data"][0]
        assert last["Candidate_Status"] == zs and last["jobids"] == [zjob], (stage, last)

    # ---------------- Zoho → MITRA: decision in Zoho comes back, without bouncing
    n_status = len(ops("PUT", "/Candidates/status"))
    state["associate"] = [{"id": cand["zoho_candidate_id"], "Full_Name": "Zara Zohotest", "Candidate_Status": "Rejected"}]
    zoho.sync_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,)), "test")
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "rejected"
    assert len(ops("PUT", "/Candidates/status")) == n_status, "MITRA does not push the Zoho decision back to Zoho"
    zoho.sync_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,)), "test")   # same status again: nothing changes
    assert db.one("SELECT COUNT(*) n FROM activity_log WHERE entity_id=? AND action='stage_changed' AND actor='Zoho Recruit'", (aid,))["n"] == 1
    # Zoho → MITRA: a new applicant in Zoho is imported
    state["n"] += 1
    ZCANDS[str(state["n"])] = {"First_Name": "Yash", "Last_Name": "Zohoonly", "Email": "yash@example.test"}
    state["associate"].append({"id": str(state["n"]), "Full_Name": "Yash Zohoonly"})
    assert zoho.sync_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,)), "test") == 1
    assert db.one("SELECT 1 FROM candidates WHERE email='yash@example.test'")
    # Zoho → MITRA: job closed in Zoho
    state["job_status"] = "Filled"
    zoho.import_job_openings("test")
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "closed"

    # ---------------- demo candidates never go to Zoho
    from app import demo  # noqa: F401
    djid = db.insert("jobs", {"title": "TEST demo job", "status": "open", "is_demo": 1})
    dcid = db.insert("candidates", {"name": "Dee Demo", "email": "dee@example.com", "is_demo": 1})
    n = len(calls)
    zoho.ensure_application(dcid, djid, "test")
    assert len(calls) == n, "no Zoho call for demo data"

    # ---------------- Settings page shows the switches; saving them works
    page = c.get("/settings?tab=zoho").text
    assert "MITRA → Zoho" in page and "Zoho → MITRA" in page
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]))
    c.post("/setup/zoho/realtime", data={"zoho_poll_minutes": "2", "zoho_push_candidates": "1", "zoho_push_jobs": "1"})
    assert db.get_setting("zoho_push_candidates") == "1" and db.get_setting("zoho_pull_status") == "0"

print("OK Zoho two-way: jobs, candidates + resume, statuses both ways, closed jobs, demo kept out")
