"""Owner's list of 29 Nov 2026:
- vendor portal inside MITRA (/vendor): own sign-in, vendor-sourced jobs only, submit candidates, own submissions with
  status (shortlisted, interview scheduled, offer released, joined); Admin manages vendor accounts
- JRF sourcing defaults to the Mobily Infotech careers website; only Vendor goes to the vendor portal
- role dashboards ('My desk') and approvals grouped by type
- simple login page with vendor / candidate sign-in links

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); nothing is sent anywhere."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, careers, db, insights, mydesk, vendor_portal, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

tunnel = {"X-Forwarded-For": "1.2.3.4", "CF-Connecting-IP": "203.0.113.7"}

with TestClient(app) as c:
    admin = db.one("SELECT id FROM users WHERE username='admin'")["id"]
    c.cookies.set("uid", str(admin))
    db.set_setting("careers_on", "1"); db.set_setting("careers_token", "car-secret")

    # ---------------- simple login page with the two other sign-ins
    page = TestClient(app, client=("127.0.0.1", 50300)).get("/login").text
    assert "/vendor/login" in page and "/portal/login" in page and "Hiring, from a job request" not in page

    # ---------------- sourcing default
    r1 = db.insert("requisitions", {"title": "TEST Blank Sourcing", "status": "approved"})
    assert db.one("SELECT sourcing_details FROM requisitions WHERE id=?", (r1,))["sourcing_details"] == "Mobily Infotech careers website"
    r2 = db.insert("requisitions", {"title": "TEST Vendor Sourcing", "status": "approved", "sourcing_details": "Vendor"})
    assert db.one("SELECT sourcing_details FROM requisitions WHERE id=?", (r2,))["sourcing_details"] == "Vendor"
    jc = db.insert("jobs", {"title": "TEST Careers Job", "status": "open", "requisition_id": r1, "jd_text": "TEST JD"})
    jv = db.insert("jobs", {"title": "TEST Vendor Job", "status": "open", "requisition_id": r2, "jd_text": "TEST vendor JD",
                            "must_have_skills": "Java, Spring"})
    careers.publish(jc, "test"); careers.publish(jv, "test")
    assert db.one("SELECT careers_published, vendor_published FROM jobs WHERE id=?", (jc,)) == {"careers_published": 1, "vendor_published": 0}
    assert db.one("SELECT careers_published, vendor_published FROM jobs WHERE id=?", (jv,)) == {"careers_published": 0, "vendor_published": 1}
    form = c.get("/requisitions/new").text
    assert '<option value="Mobily Infotech careers website"' in form and '<option value="">' not in form.split('name="sourcing_details"')[1][:300]

    # ---------------- vendor accounts + sign-in
    assert db.one("SELECT * FROM vendor_accounts WHERE username='vendor'")["agency"] == "Demo Vendor"
    r = c.post("/settings/vendors", data={"agency": "Acme Staffing", "username": "acme", "password": "acme-pass-123"}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    c.post("/settings/vendors", data={"agency": "Other Agency", "username": "other", "password": "other-pass-123"})
    assert "Acme Staffing" in c.get("/settings?tab=users").text
    hr = TestClient(app); hr.cookies.set("uid", str(db.one("SELECT id FROM users WHERE username='hr'")["id"]))
    pnl = TestClient(app); pnl.cookies.set("uid", str(db.insert("users", {"name": "Pan Test", "role": "PANEL"})))
    assert pnl.post("/settings/vendors", data={"agency": "X", "username": "x", "password": "y"}).status_code == 403

    v = TestClient(app, client=("8.8.4.4", 41000))    # a vendor on the internet, through the tunnel
    assert v.get("/vendor", headers=tunnel, follow_redirects=False).headers["location"] == "/vendor/login"
    assert v.get("/vendor/login", headers=tunnel).status_code == 200
    assert v.get("/", headers=tunnel).status_code == 403, "vendors never reach MITRA's staff pages"
    r = v.post("/vendor/login", headers=tunnel, data={"username": "acme", "password": "nope"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = v.post("/vendor/login", headers=tunnel, data={"username": "acme", "password": "acme-pass-123"}, follow_redirects=False)
    assert r.headers["location"] == "/vendor"
    home = v.get("/vendor", headers=tunnel).text
    assert "TEST Vendor Job" in home and "TEST Careers Job" not in home and "Welcome, Acme Staffing" in home
    assert v.get(f"/vendor/jobs/{jc}", headers=tunnel, follow_redirects=False).status_code == 303, "careers job hidden"
    assert "Java, Spring" in v.get(f"/vendor/jobs/{jv}", headers=tunnel).text

    # ---------------- submit + status tracking
    resume = ("Vikram Vendorcand\nvikram@example.test\nJava developer, 6 years, Spring Boot.").encode()
    def submit(client, name, email, consent="1"):
        return client.post(f"/vendor/jobs/{jv}/submit", headers=tunnel, follow_redirects=False,
                           data={"name": name, "email": email, "consent": consent},
                           files={"resume": ("cv.txt", resume, "text/plain")})
    assert "err=" in submit(v, "Vikram Vendorcand", "vikram@example.test", consent="").headers["location"]
    r = submit(v, "Vikram Vendorcand", "vikram@example.test")
    assert "msg=" in r.headers["location"], r.headers
    cand = db.one("SELECT * FROM candidates WHERE email='vikram@example.test'")
    acme = db.one("SELECT id FROM vendor_accounts WHERE username='acme'")["id"]
    assert cand["source"] == "vendor" and cand["vendor_name"] == "Acme Staffing" and cand["vendor_account_id"] == acme
    aid = db.one("SELECT id FROM applications WHERE candidate_id=?", (cand["id"],))["id"]
    assert "Received — under review" in v.get("/vendor", headers=tunnel).text
    wf.move_stage(aid, "shortlisted", "test")
    assert "Shortlisted" in v.get("/vendor", headers=tunnel).text
    db.insert("interviews", {"application_id": aid, "round": 1, "scheduled_at": "2030-01-05 11:00", "result": "scheduled"})
    wf.move_stage(aid, "interview_1", "test")
    assert "Interview round 1 on 2030-01-05 11:00" in v.get("/vendor", headers=tunnel).text
    db.execute("UPDATE interviews SET result='passed' WHERE application_id=?", (aid,))
    db.insert("offers", {"application_id": aid, "status": "released", "released_at": db.now()})
    wf.move_stage(aid, "offer", "test")
    page = v.get("/vendor", headers=tunnel).text
    assert "Offer released" in page and "ai_score" not in page
    wf.move_stage(aid, "onboarded", "test")
    assert "Joined" in v.get("/vendor", headers=tunnel).text

    # another agency never sees Acme's candidate
    o = TestClient(app, client=("8.8.4.5", 41001))
    o.post("/vendor/login", headers=tunnel, data={"username": "other", "password": "other-pass-123"})
    assert "Vikram" not in o.get("/vendor", headers=tunnel).text and "TEST Vendor Job" in o.get("/vendor", headers=tunnel).text
    # disabled account is signed out
    c.post("/settings/vendors", data={"action": "disable", "vid": str(acme)})
    assert v.get("/vendor", headers=tunnel, follow_redirects=False).headers["location"] == "/vendor/login"

    # ---------------- approvals grouped by type + role desks
    rid = db.insert("requisitions", {"title": "TEST Approve Me", "status": "jrf_pending"})
    wf.start_chain("jrf", rid)
    page = c.get("/approvals").text
    assert "📝 JRF approval" in page and 'href="/approvals?type=jrf"' in page
    only = c.get("/approvals?type=rfa").text
    assert "TEST Approve Me" not in only.split("All pending")[0]
    ceo = db.one("SELECT * FROM users WHERE username='ceo'")
    d = mydesk.desk(ceo)
    assert d["title"] == "CEO" and not d["full"] and {n["label"] for n in d["numbers"]} >= {"Open positions", "JRFs waiting for approval"}
    hrh = db.one("SELECT * FROM users WHERE username='hrhead'")
    dh = mydesk.desk(hrh)
    assert dh["full"] and any(g["type"] == "jrf" for g in dh["groups"]), dh["groups"]
    ceo_c = TestClient(app); ceo_c.cookies.set("uid", str(ceo["id"]))
    home = ceo_c.get("/").text
    assert "Waiting for your approval" in home and "Hiring at a glance" not in home
    rec = TestClient(app); rec.cookies.set("uid", str(db.one("SELECT id FROM users WHERE username='recruiter'")["id"]))
    home = rec.get("/").text
    assert "Your to-do" in home and "Hiring at a glance" in home

print("OK vendor portal / sourcing default / desks / grouped approvals / login page")
