"""Settings → Approvers (HR head / Finance head / CEO) and "Remove from careers website" on a job (26 Nov 2026).

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); Claude is simulated; nothing is
sent anywhere."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import access, agent, db, ranking, zoho, workflow as wf
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

ranking.draft_linkedin_post = lambda j: f"TEST post for {j['title']}"
tunnel = {"X-Forwarded-For": "1.2.3.4", "ngrok-skip-browser-warning": "1"}
c = TestClient(app)

with c:
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    for u, mail in ((admin, "admin@example.test"), (hr, "hr.team@example.test")):
        db.update("users", u["id"], {"email": mail, "active": 1})
    hr = db.one("SELECT * FROM users WHERE id=?", (hr["id"],))

    # ---------------------------------------------------------------- approvers box
    c.cookies.set("uid", str(hr["id"]))
    assert c.post("/settings/approvers", data={"HR_email": "x@example.test"}, follow_redirects=False).status_code == 403
    c.cookies.set("uid", str(admin["id"]))
    page = c.get("/settings", params={"tab": "users"}).text
    assert "HR head" in page and "Finance head" in page and 'name="CEO_email"' in page
    r = c.post("/settings/approvers", data={"HR_email": "not-an-email"}, follow_redirects=False)
    assert "not+an+email" in r.headers["location"] or "not%20an%20email" in r.headers["location"] or "err=" in r.headers["location"]
    assert access.head("HR") == ""

    form = {"HR_name": "Hema Head", "HR_email": "Hema.Head@example.test", "HR_backup": "hema.cover@example.test",
            "FINANCE_name": "Farid Fin", "FINANCE_email": "farid@example.test", "FINANCE_backup": "",
            "CEO_name": "Cyra Chief", "CEO_email": "cyra@example.test", "CEO_backup": ""}
    assert c.post("/settings/approvers", data=form, follow_redirects=False).status_code == 303
    assert access.head("HR") == "hema.head@example.test"
    hema = db.one("SELECT * FROM users WHERE lower(email)='hema.head@example.test'")
    assert hema and hema["role"] == "HR" and hema["active"] == 1 and hema["backup_email"] == "hema.cover@example.test"
    assert [p["email"] for p in access.approvers("HR")] == ["hema.head@example.test"], "only the chosen head is asked"
    assert [p["email"] for p in access.approvers("FINANCE")] == ["farid@example.test"]
    assert 'value="hema.head@example.test"' in c.get("/settings", params={"tab": "users"}).text

    # the Teams feed asks only the heads (+ backup)
    rid = db.insert("requisitions", {"title": "TEST Heads Role", "department": "Delivery", "location": "Remote",
                                     "jd_text": "TEST JD", "headcount": 1, "status": "jrf_pending"})
    wf.start_chain("jrf", rid)
    from app import approval_bridge
    lvl1 = wf.chain("jrf", rid)[0]
    assert approval_bridge._item(db.one("SELECT * FROM approvals WHERE id=?", (lvl1["id"],)), "", db.now())["categories"] \
        == ["hema.head@example.test", "hema.cover@example.test"]

    # portal: another HR person can't decide the HR level any more; the head, her backup and Admin can
    assert lvl1["id"] not in [a["id"] for a in wf.pending_for_user(hr)]
    try:
        wf.decide(lvl1["id"], "approve", "", hr["name"], "HR", approver=hr); raise AssertionError("HR team member decided")
    except PermissionError as e:
        assert "hema.head@example.test" in str(e)
    assert lvl1["id"] in [a["id"] for a in wf.pending_for_user(hema)]
    cover = {"role": "RECRUITER", "email": "hema.cover@example.test", "name": "Cover"}
    assert lvl1["id"] in [a["id"] for a in wf.pending_for_user(cover)], "backup sees the head's level"
    wf.decide(lvl1["id"], "approve", "", hema["name"], hema["role"], approver=hema)
    # Teams path (no user row) still works for the head's level
    lvl2 = wf.chain("jrf", rid)[1]
    ok, msg = approval_bridge.decide(lvl2["id"], "Approve", "farid@example.test", "")
    assert ok, msg
    lvl3 = wf.chain("jrf", rid)[2]
    wf.decide(lvl3["id"], "approve", "", admin["name"], "ADMIN", approver=admin)   # Admin can always decide

    # clearing a head → everyone with the role approves again
    form["FINANCE_email"] = ""
    c.post("/settings/approvers", data=form, follow_redirects=False)
    assert access.head("FINANCE") == "" and len(access.approvers("FINANCE")) >= 1

    # ---------------------------------------------------------------- careers website: remove / show again
    db.set_setting("careers_token", "car-secret"); db.set_setting("careers_on", "1")
    jid = db.one("SELECT id FROM jobs WHERE requisition_id=?", (rid,))["id"]
    if not wf.chain("job_post", jid):
        wf.submit_job_post_for_review(jid, "tester")
    ap = wf.chain("job_post", jid)[0]
    wf.decide(ap["id"], "approve", "", hema["name"], "HR", approver=hema)
    jobs = lambda: [j["id"] for j in c.get("/webhooks/careers/jobs", headers={**tunnel, "X-Careers-Token": "car-secret"}).json()["jobs"]]
    assert jobs() == [jid]
    c.cookies.set("uid", str(hr["id"]))
    assert "Remove from careers website" in c.get(f"/jobs/{jid}", params={"tab": "posting"}).text
    assert c.post(f"/jobs/{jid}/careers", data={"action": "remove"}, follow_redirects=False).status_code == 303
    assert jobs() == [], "removed job is gone from the website"
    r = c.post("/webhooks/careers/apply", data={"job_id": str(jid), "name": "Late Applicant", "email": "late@example.test"},
               files={"resume": ("cv.txt", b"Late Applicant late@example.test", "text/plain")},
               headers={**tunnel, "X-Careers-Token": "car-secret"})
    assert r.json()["ok"] is False and "no longer open" in r.json()["error"]
    page = c.get(f"/jobs/{jid}", params={"tab": "posting"}).text
    assert "Show on careers website again" in page
    c.post(f"/jobs/{jid}/careers", data={"action": "show"}, follow_redirects=False)
    assert jobs() == [jid]

    # an application from the website lands in the job and is queued for ranking (auto-ranking ON)
    db.set_setting("auto_rank", "1"); db.set_setting("anthropic_api_key", "sk-test-not-real")
    queued = []
    ranking.enqueue = lambda ids: queued.extend(ids)
    r = c.post("/webhooks/careers/apply", data={"job_id": str(jid), "name": "Ravi Applicant", "email": "ravi@example.test"},
               files={"resume": ("cv.txt", b"Ravi Applicant ravi@example.test Delivery lead 8 years", "text/plain")},
               headers={**tunnel, "X-Careers-Token": "car-secret"})
    assert r.json()["ok"] and r.json()["created"], r.text
    a = db.one("SELECT a.id FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE c.email='ravi@example.test'")
    assert a and queued == [a["id"]], (queued, a)

    # removed from the careers website itself (HR key checked by the site; MITRA checks the careers token)
    assert c.post(f"/webhooks/careers/jobs/{jid}/remove", headers=tunnel).status_code in (401, 403)
    r = c.post(f"/webhooks/careers/jobs/{jid}/remove", headers={**tunnel, "X-Careers-Token": "car-secret", "X-Careers-By": "careers website"})
    assert r.json()["ok"] and jobs() == [], r.text
    assert db.one("SELECT 1 FROM jobs WHERE id=?", (jid,)), "the job stays in MITRA"
    assert db.one("SELECT 1 FROM applications WHERE job_id=?", (jid,)), "applicants stay"
    assert c.post("/webhooks/careers/jobs/999999/remove", headers={**tunnel, "X-Careers-Token": "car-secret"}).status_code == 404
    c.post(f"/jobs/{jid}/careers", data={"action": "show"}, follow_redirects=False)
    assert jobs() == [jid]

    # only HR / Admin may remove
    rec = db.one("SELECT * FROM users WHERE role='RECRUITER'")
    if rec:
        c.cookies.set("uid", str(rec["id"]))
        assert c.post(f"/jobs/{jid}/careers", data={"action": "remove"}, follow_redirects=False).status_code == 403

print("approver heads + careers remove OK")
