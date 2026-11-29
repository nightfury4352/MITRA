"""A job post created by hand gets its JRF draft at once (linked requisition, status 'submitted', JRF No); the agent
doesn't start LinkedIn work until that JRF is approved; on approval the job takes the JRF's final details.
Throwaway database, safe mode, Claude simulated, nothing sent."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, ranking, zoho, workflow as wf
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

c = TestClient(app)
with c:
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    c.cookies.set("uid", str(hr["id"]))
    r = c.post("/jobs", data={"title": "TEST SCM Consultant", "department": "Delivery", "location": "Riyadh",
                              "min_exp": "6", "max_exp": "10", "must_have_skills": "Oracle SCM",
                              "nice_to_have_skills": "OTBI", "jd_text": "TEST JD"}, follow_redirects=False)
    jid = int(r.headers["location"].split("/jobs/")[1].split("?")[0])
    assert "JRF draft" in r.headers["location"] or "JRF%20draft" in r.headers["location"], r.headers["location"]
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    req = db.one("SELECT * FROM requisitions WHERE id=?", (job["requisition_id"],))
    assert req and req["status"] == "submitted" and req["jrf_no"] == f"JRF-{req['id']}"
    assert req["title"] == "TEST SCM Consultant" and req["jd_text"] == "TEST JD" and req["must_have_skills"] == "Oracle SCM"
    assert not wf.chain("jrf", req["id"]), "a draft starts no approval"
    assert f"/requisitions/{req['id']}" in c.get(f"/jobs/{jid}").text
    assert wf.jrf_draft_for_job(jid) == req["id"], "never a second JRF for the same job"

    # the agent's 'start work' step leaves the job alone while its JRF isn't approved
    db.set_setting("agent_enabled", "1"); db.set_setting("agent_auto_post", "1"); db.set_setting("agent_auto_jrf", "0")
    ranking.draft_linkedin_post = lambda j: "TEST post"
    run = agent._Run(dry_run=True)
    agent._step_start_work(run)
    assert not [i for i in run.items if i["entity_id"] == jid], run.items

    # approved → job takes the JRF's final details, and the agent may start
    db.update("requisitions", req["id"], {"title": "TEST SCM Lead", "status": "approved"})
    assert wf.create_job_from_requisition(req["id"]) == jid
    assert db.one("SELECT title FROM jobs WHERE id=?", (jid,))["title"] == "TEST SCM Lead"
    assert db.one("SELECT COUNT(*) n FROM jobs WHERE requisition_id=?", (req["id"],))["n"] == 1
    run = agent._Run(dry_run=True)
    agent._step_start_work(run)
    assert [i for i in run.items if i["entity_id"] == jid], run.items
print("Job post → JRF draft OK")
