"""Owner's list of 29 Nov 2026:
- demo data (Desktop folder → Settings → Load demo data) fills every dashboard; demo rows can be moved through MITRA
  but nothing about them is ever sent (email, WhatsApp, Power Automate, Teams approval feed, careers site, agent)
- a new person's sign-in is emailed to them through Power Automate

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test / @example.com); nothing is sent."""
import os, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
from types import SimpleNamespace as NS
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, approval_bridge, auth, careers, db, demo, demo_load, insights, mydesk, whatsapp, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app


class FakeMeta(whatsapp.MetaCloudProvider):
    name, label, offline = "fake", "Fake (tests)", True
    def __init__(self):
        self.sent = []
    def _post(self, url, body):
        self.sent.append(body)
        return NS(status_code=200, text="", json=lambda: {"messages": [{"id": f"wamid.out{len(self.sent)}"}]})


folder = os.path.join(tempfile.mkdtemp(prefix="mitra-demo-"), "MITRA Demo Data")
r = subprocess.run([sys.executable, os.path.join("scripts", "make_demo_data.py"), folder], capture_output=True, text=True)
assert r.returncode == 0, r.stderr
assert os.path.exists(os.path.join(folder, "demo.json")) and os.path.exists(os.path.join(folder, "01 - Java Backend Developer", "Job description.docx"))

with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE username='admin'")["id"]))
    for k, v in {"whatsapp_phone_number_id": "PNID1", "whatsapp_access_token": "TEST-TOKEN-NOT-REAL", "whatsapp_app_secret": "s",
                 "whatsapp_message_mode": "text", "approval_feed_token": "pa-secret", "pa_outbox_on": "1",
                 "approval_feed_on": "1", "careers_on": "1", "careers_token": "car-secret", "agent_enabled": "1",
                 "agent_auto_outreach": "1", "whatsapp_auto_contact": "1", "public_base_url": "https://example-tunnel.test"}.items():
        db.set_setting(k, v)
    fake = FakeMeta()
    whatsapp.set_provider(fake)

    # ---------------- load
    assert "Load demo data" in c.get("/settings?tab=jobs").text
    r = c.post("/settings/demo", data={"action": "load", "folder": folder}, follow_redirects=False)
    assert "msg=" in r.headers["location"], r.headers
    n = demo_load.counts()
    assert n["jobs"] == 8 and n["candidates"] >= 100, n
    assert "err=" in c.post("/settings/demo", data={"action": "load", "folder": folder}, follow_redirects=False).headers["location"]
    stages = {r["stage"] for r in db.query("SELECT stage FROM applications")}
    assert {"ranked", "shortlisted", "interview_1", "interview_2", "hr_discussion", "offer", "onboarded", "rejected"} <= stages, stages
    assert db.one("SELECT COUNT(*) n FROM interviews WHERE result='scheduled'")["n"] >= 8
    assert db.one("SELECT COUNT(*) n FROM offers")["n"] >= 2 and db.one("SELECT COUNT(*) n FROM approvals WHERE status='pending'")["n"] >= 2
    a0 = db.one("SELECT c.resume_file FROM candidates c WHERE is_demo=1 LIMIT 1")
    assert a0["resume_file"] and os.path.exists(a0["resume_file"])

    # ---------------- pages look full
    home = c.get("/").text
    assert "Hiring at a glance" in home and "Java Backend Developer" in home
    for p in ("/jobs", "/candidates", "/tracker", "/interviews", "/offers", "/pipeline", "/reports/time-to-hire", "/approvals"):
        assert c.get(p).status_code == 200, p
    aid = db.one("SELECT a.id FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE c.is_demo=1 AND a.stage='ranked'")["id"]
    assert "🧪 Demo" in c.get(f"/applications/{aid}").text

    # ---------------- nothing leaves: approval feed, careers site, flows, agent
    feed = c.get("/webhooks/approvals/feed", params={"token": "pa-secret"}).text
    assert "DEMO" not in feed and "Cloud Security" not in feed and not ET.fromstring(feed).findall("./channel/item"), feed[:300]
    assert c.get("/webhooks/careers/jobs", headers={"X-Careers-Token": "car-secret", "X-Forwarded-For": "1.2.3.4"}).json()["jobs"] == []
    assert demo.payload({"application_id": aid}) and not demo.payload({"application_id": 999999})

    # ---------------- HR moves a demo candidate: works, but every message is only logged
    n_out = db.one("SELECT COUNT(*) n FROM pa_outbox")["n"]
    r = c.post(f"/applications/{aid}/stage", data={"stage": "shortlisted"}, follow_redirects=False)
    from urllib.parse import unquote
    assert "Moved to Shortlisted" in unquote(r.headers["location"]), r.headers["location"]
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] in ("shortlisted", "contacted")
    assert fake.sent == [], "no WhatsApp message to a demo candidate"
    assert db.one("SELECT COUNT(*) n FROM pa_outbox")["n"] == n_out, "nothing queued for Power Automate"
    em = db.one("SELECT * FROM emails WHERE application_id=? ORDER BY id DESC", (aid,))
    assert em and em["status"] == "logged" and em["error"] == demo.NOTE
    wa = db.one("SELECT * FROM wa_messages WHERE application_id=? ORDER BY id DESC", (aid,))
    assert wa and wa["status"] == "logged"
    run = agent.run_once(dry_run=False) if hasattr(agent, "run_once") else None
    assert fake.sent == [] and db.one("SELECT COUNT(*) n FROM pa_outbox")["n"] == n_out, "agent leaves demo candidates alone"
    # desks of every role show the data
    for uname in ("ceo", "hrhead", "hr", "recruiter", "finance"):
        u = db.one("SELECT * FROM users WHERE username=?", (uname,))
        d = mydesk.desk(u)
        assert d["numbers"], uname
    hrd = mydesk.desk(db.one("SELECT * FROM users WHERE username='hrhead'"))
    assert hrd["approvals"] >= 2 and hrd["tasks"], hrd

    # ---------------- remove
    r = c.post("/settings/demo", data={"action": "remove"}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    assert demo_load.counts() == {"jobs": 0, "candidates": 0}
    assert db.one("SELECT COUNT(*) n FROM applications")["n"] == 0 and not os.path.exists(a0["resume_file"])

    # ---------------- sign-in email through Power Automate
    r = c.post("/settings/users/save", data={"name": "Pooja Newhire", "email": "pooja@example.test", "role": "RECRUITER",
                                             "active": "1", "login_username": "pooja", "login_password": "Pooja-Pass-2026",
                                             "send_mail": "1"}, follow_redirects=False)
    assert "Sign-in pooja set" in r.headers["location"].replace("%20", " "), r.headers["location"]
    ob = db.one("SELECT * FROM pa_outbox WHERE kind='panel_mail' ORDER BY id DESC")
    assert ob and "pooja@example.test" in ob["payload"] and "pooja" in ob["payload"] and "Pooja-Pass-2026" in ob["payload"]
    assert auth.authenticate("pooja", "Pooja-Pass-2026")
    uid = db.one("SELECT id FROM users WHERE username='pooja'")["id"]
    db.set_setting("remote_access_on", "1"); db.set_setting("remote_access_url", "https://mitra-demo.trycloudflare.com")
    n_ob = db.one("SELECT COUNT(*) n FROM pa_outbox")["n"]
    r = c.post(f"/settings/users/{uid}/login", data={"username": "pooja", "password": "Another-Pass-77", "send_mail": "1"},
               follow_redirects=False)
    assert "msg=" in r.headers["location"] and db.one("SELECT COUNT(*) n FROM pa_outbox")["n"] == n_ob + 1
    last = db.one("SELECT payload FROM pa_outbox ORDER BY id DESC")["payload"]
    assert "https://mitra-demo.trycloudflare.com/login" in last
    ok, m = auth.access_mail(db.one("SELECT id FROM users WHERE username='ceo'")["id"], "", "test")
    assert not ok and "no email" in m

print("OK demo data / guards / sign-in email")
