"""Owner's list of 29 Nov 2026 (night):
- interview-panel accounts see only their own interviews (time + Teams link), nothing else
- any HR / recruiter / the HR head reviews the LinkedIn job post; approving puts it on the careers website
- HR and recruiters create vendors; the vendor gets a welcome email through Power Automate

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); nothing is sent anywhere."""
import os, sys
from datetime import datetime, timedelta
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, auth, careers, db, insights, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app


def mk(name, role, email, extra=None):
    uid = db.insert("users", {"name": name, "role": role, "email": email, "active": 1, "extra_roles": extra,
                              "username": name.split()[0].lower(), "password_hash": auth.hash_password("pw-" + name)})
    return db.one("SELECT * FROM users WHERE id=?", (uid,))


with TestClient(app) as c:
    db.set_setting("approval_feed_token", "pa-secret"); db.set_setting("pa_outbox_on", "1")
    db.set_setting("careers_on", "1"); db.set_setting("careers_token", "car-secret")
    db.set_setting("public_base_url", "https://example-tunnel.test")
    head = mk("Hema Headhr", "HR", "hema@example.test"); db.set_setting("approver_head_HR", "hema@example.test")
    hr2 = mk("Neel Hrexec", "HR", "neel@example.test")
    rec = mk("Rita Recruiter", "RECRUITER", "rita@example.test")
    fin = mk("Faiz Finance", "FINANCE", "faiz@example.test")
    pan = mk("Paul Panelist", "PANEL", "paul@example.test")
    def as_(u):
        c.cookies.clear(); c.cookies.set("uid", str(u["id"]))

    # ---------------- interview panel: only their interviews
    jid = db.insert("jobs", {"title": "TEST Java Dev", "status": "open"})
    def cand(name):
        cid = db.insert("candidates", {"name": name, "email": f"{name.split()[0].lower()}@example.test"})
        aid, _ = zoho.ensure_application(cid, jid, "test")
        return aid
    a1, a2 = cand("Kiran Mine"), cand("Lata Notmine")
    when = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 11:00")
    db.insert("interviews", {"application_id": a1, "round": 1, "scheduled_at": when, "result": "scheduled", "duration_min": 45,
                             "mode": "online", "panel_emails": "paul@example.test", "meeting_link": "https://teams.example.test/meet/1"})
    db.insert("interviews", {"application_id": a2, "round": 1, "scheduled_at": when, "result": "scheduled",
                             "panel_emails": "someone@example.test", "meeting_link": "https://teams.example.test/meet/2"})
    as_(pan)
    home = c.get("/").text
    assert "Kiran Mine" in home and "https://teams.example.test/meet/1" in home and "Join Teams meeting" in home
    assert "Lata Notmine" not in home and "meet/2" not in home
    assert "My interviews" in home and "Job posts" not in home and "Candidate tracker" not in home
    assert "Kiran Mine" in c.get("/interviews").text
    for p in ("/jobs", "/candidates", f"/applications/{a1}", "/requisitions", "/approvals", "/settings", "/offers"):
        assert c.get(p).status_code == 403, p
    browser = TestClient(app, client=("127.0.0.1", 51000))     # real browser: every other address is blocked too
    r = browser.post("/login", data={"username": "paul", "password": "pw-Paul Panelist", "next": "/"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    assert browser.get("/").status_code == 200 and browser.get("/requisitions/tracker.csv").status_code == 403
    assert browser.get(f"/resume/1/view").status_code == 403

    # ---------------- job post review: any HR / recruiter, then the careers website
    for title in ("TEST Post A", "TEST Post B", "TEST Post C"):
        j = db.insert("jobs", {"title": title, "status": "open", "jd_text": "TEST JD", "linkedin_post_text": f"Hiring {title}"})
        wf.submit_job_post_for_review(j, "test")
    jobs = {r["title"]: r["id"] for r in db.query("SELECT id, title FROM jobs WHERE title LIKE 'TEST Post %'")}
    for u in (head, hr2, rec):
        mine = {a["entity_id"] for a in wf.pending_for_user(u)}
        assert set(jobs.values()) <= mine, (u["name"], mine)
    assert not [a for a in wf.pending_for_user(fin) if a["entity_type"] == "job_post"]
    feed = lambda: [j["title"] for j in c.get("/webhooks/careers/jobs", headers={"X-Careers-Token": "car-secret"}).json()["jobs"]]
    assert feed() == []
    for u, title in ((rec, "TEST Post A"), (hr2, "TEST Post B"), (head, "TEST Post C")):
        as_(u)
        ap = db.one("SELECT id FROM approvals WHERE entity_type='job_post' AND entity_id=? AND status='pending'", (jobs[title],))
        r = c.post(f"/approvals/{ap['id']}/decide", data={"decision": "approve"}, follow_redirects=False)
        assert "msg=" in r.headers["location"], (u["name"], r.headers["location"])
        assert db.one("SELECT careers_published FROM jobs WHERE id=?", (jobs[title],))["careers_published"] == 1
    assert sorted(feed()) == ["TEST Post A", "TEST Post B", "TEST Post C"], feed()
    as_(rec)
    page = c.get(f"/jobs/{db.insert('jobs', {'title': 'TEST Post D', 'status': 'open'})}?tab=posting")
    assert page.status_code == 200
    as_(fin)
    j = db.insert("jobs", {"title": "TEST Post E", "status": "open"}); wf.submit_job_post_for_review(j, "test")
    ap = db.one("SELECT id FROM approvals WHERE entity_type='job_post' AND entity_id=?", (j,))
    assert "err=" in c.post(f"/approvals/{ap['id']}/decide", data={"decision": "approve"}, follow_redirects=False).headers["location"]

    # ---------------- vendors: HR / recruiter create them, welcome email through Power Automate
    as_(rec)
    assert "Add a vendor" in c.get("/vendors").text and 'href="/vendors"' in c.get("/").text
    n = db.one("SELECT COUNT(*) n FROM pa_outbox")["n"]
    r = c.post("/settings/vendors", data={"agency": "Acme Staffing", "username": "acme", "password": "Acme-Pass-123",
                                          "email": "acme@example.test", "contact_name": "Asha", "send_mail": "1", "back": "/vendors"},
               follow_redirects=False)
    assert r.headers["location"].startswith("/vendors") and "msg=" in r.headers["location"], r.headers["location"]
    ob = db.one("SELECT * FROM pa_outbox ORDER BY id DESC")
    assert db.one("SELECT COUNT(*) n FROM pa_outbox")["n"] == n + 1 and ob["kind"] == "panel_mail"
    assert "acme@example.test" in ob["payload"] and "acme" in ob["payload"] and "Acme-Pass-123" in ob["payload"]
    assert "https://example-tunnel.test/vendor/login" in ob["payload"]
    vid = db.one("SELECT id FROM vendor_accounts WHERE username='acme'")["id"]
    as_(hr2)
    r = c.post("/settings/vendors", data={"action": "mail", "vid": str(vid), "back": "/vendors"}, follow_redirects=False)
    assert "msg=" in r.headers["location"] and db.one("SELECT COUNT(*) n FROM pa_outbox")["n"] == n + 2
    as_(fin)
    assert c.get("/vendors").status_code == 403
    assert c.post("/settings/vendors", data={"agency": "X", "username": "x", "password": "y"}).status_code == 403

print("OK panel view / team job-post review → careers site / vendor welcome email")
