"""Owner's list of 28 Nov 2026:
- login page with user name + password (demo users admin/ceo/hrhead/hr/finance/recruiter/hod/panel, password = name)
- first WhatsApp message chosen in Settings (presets or own text)
- Shortlist button asks for CTC etc. at once: WhatsApp + email through the Power Automate panel_mail queue
- JRF sourcing = Vendor → job only on the vendor portal (else only on the careers website); vendor applications land
- candidate portal: sign-in sent when HR proceeds, status + document upload, revoked on onboarded / rejected

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); WhatsApp is a fake provider;
nothing is sent anywhere (outbox rows only)."""
import os, sys, re
from types import SimpleNamespace as NS
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, auth, careers, db, insights, portal, whatsapp, workflow as wf, zoho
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


def texts(p):
    return [b["text"]["body"] for b in p.sent if b["type"] == "text"]


tunnel = {"X-Forwarded-For": "1.2.3.4", "ngrok-skip-browser-warning": "1"}

with TestClient(app) as c:
    # ================================================ 1. sign-in
    browser = TestClient(app, client=("127.0.0.1", 50123))   # a real browser on this laptop (login enforced)
    r = browser.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login"), r.headers
    assert "Sign in" in browser.get("/login").text
    for name, role in (("admin", "ADMIN"), ("ceo", "CEO"), ("hrhead", "HR"), ("hr", "HR"), ("finance", "FINANCE"),
                       ("recruiter", "RECRUITER"), ("hod", "HOD"), ("panel", "PANEL")):
        u = db.one("SELECT * FROM users WHERE username=?", (name,))
        assert u and u["role"] == role and u["password_hash"].startswith("pbkdf2$"), name
        assert auth.authenticate(name, name) and not auth.authenticate(name, "wrong")
    r = browser.post("/login", data={"username": "ceo", "password": "nope", "next": "/"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = browser.post("/login", data={"username": "CEO", "password": "ceo", "next": "/approvals"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/approvals" and auth.COOKIE in r.cookies
    page = browser.get("/")
    assert page.status_code == 200 and "Signed in as" in page.text and ">CEO <" in page.text.replace("\n", "")
    assert "View as" not in page.text, "only Admin may view as someone else"
    assert browser.post("/switch-user", data={"user_id": "1"}).status_code == 403
    assert browser.post("/settings/users/1/login", data={"username": "x"}).status_code == 403
    forged = TestClient(app, client=("127.0.0.1", 50124))
    forged.cookies.set(auth.COOKIE, "1.9999999999.forged")
    assert forged.get("/", follow_redirects=False).status_code == 303, "forged cookie refused"
    browser.cookies.clear()
    browser.post("/login", data={"username": "admin", "password": "admin", "next": "/"})
    assert "View as" in browser.get("/").text
    hr_id = db.one("SELECT id FROM users WHERE username='hr'")["id"]
    r = browser.post(f"/settings/users/{hr_id}/login", data={"username": "hr", "password": "n3w-pass"}, follow_redirects=False)
    assert "msg=" in r.headers["location"] and auth.authenticate("hr", "n3w-pass") and not auth.authenticate("hr", "hr")
    browser.post("/logout")
    assert browser.get("/", follow_redirects=False).status_code == 303
    assert c.get("/webhooks/careers/jobs").status_code in (401, 404), "webhooks keep their own secret, no login redirect"
    assert browser.get("/portal/login").status_code == 200, "candidate portal is outside the staff login"
    assert c.get("/", headers=tunnel).status_code == 403, "pages stay laptop-only through the tunnel"

    # ================================================ 1b. remote access through the (Cloudflare) tunnel
    cf = {"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-Proto": "https"}
    remote = TestClient(app, client=("127.0.0.1", 50200), base_url="https://testserver")   # cloudflared: localhost + headers
    assert remote.get("/", headers=cf, follow_redirects=False).status_code == 403, "remote access OFF by default"
    assert remote.get("/login", headers=cf).status_code == 403
    db.set_setting("remote_access_on", "1")
    r = remote.get("/jobs", headers=cf, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert remote.get("/login", headers=cf).status_code == 200
    assert remote.get("/static/style.css", headers=cf).status_code == 200
    r = remote.post("/login", headers=cf, data={"username": "ceo", "password": "ceo", "next": "/"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and auth.COOKIE not in r.cookies, "demo password refused from outside"
    auth.set_login(db.one("SELECT id FROM users WHERE username='ceo'")["id"], "ceo", "Ceo-Strong-Pass-1", "test")
    r = remote.post("/login", headers=cf, data={"username": "ceo", "password": "Ceo-Strong-Pass-1", "next": "/"}, follow_redirects=False)
    assert r.headers["location"] == "/" and auth.COOKIE in r.cookies
    assert "secure" in r.headers["set-cookie"].lower(), "cookie only over https"
    assert remote.get("/", headers=cf).status_code == 200 and "Signed in as" in remote.get("/", headers=cf).text
    assert remote.get("/webhooks/careers/jobs", headers=cf).status_code in (401, 404)
    hrh = TestClient(app); hrh.cookies.set("uid", str(db.one("SELECT id FROM users WHERE username='hrhead'")["id"]))
    r = hrh.post("/settings", data={"remote_access_on": "0", "_anchor": "?tab=users#remote"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and db.get_setting("remote_access_on") == "1", "only Admin switches it"
    db.set_setting("remote_access_on", "0")
    assert remote.get("/", headers=cf, follow_redirects=False).status_code == 403, "OFF again → laptop only"

    # ================================================ setup: WhatsApp fake, outbox on
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE username='hrhead'")["id"]))
    for k, v in {"whatsapp_phone_number_id": "PNID1", "whatsapp_access_token": "TEST-TOKEN-NOT-REAL",
                 "whatsapp_app_secret": "s", "company_name": "Example Co", "whatsapp_message_mode": "text",
                 "approval_feed_token": "pa-secret", "pa_outbox_on": "1", "public_base_url": "https://example-tunnel.test",
                 "careers_on": "1", "careers_token": "car-secret"}.items():
        db.set_setting(k, v)
    fake = FakeMeta()
    whatsapp.set_provider(fake)

    # ================================================ 2. first WhatsApp message presets
    assert whatsapp.first_message_text("Asha", "Example Co", "Java Dev", "auto") is None
    t = whatsapp.first_message_text("Asha", "Example Co", "Java Dev", "friendly")
    assert t.startswith("Hi Asha") and "Java Dev" in t and "YES" in t and "{" not in t
    t = whatsapp.first_message_text("Asha", "Example Co", "Java Dev", "custom", "Hello {first_name} — {job_title} at {company}. Reply YES")
    assert t == "Hello Asha — Java Dev at Example Co. Reply YES"
    assert "First WhatsApp message" in c.get("/settings?tab=whatsapp").text
    c.post("/settings", data={"wa_first_message": "details", "_anchor": "?tab=whatsapp#wa-first"})
    assert db.get_setting("wa_first_message") == "details"

    # ================================================ 3. shortlist → WhatsApp + email (Infotech PA queue)
    jid = db.insert("jobs", {"title": "TEST Java Developer", "status": "open", "jd_text": "TEST JD"})
    cid = db.insert("candidates", {"name": "Asha Testperson", "email": "asha@example.test", "phone": "+91 90000 00011"})
    aid, _ = zoho.ensure_application(cid, jid, "test")
    r = c.post(f"/applications/{aid}/stage", data={"stage": "shortlisted"}, follow_redirects=False)
    loc = r.headers["location"]
    assert "WhatsApp" in loc and "Email" in loc, loc
    first = texts(fake)[-1]
    assert first.startswith("Hi Asha, thanks for your interest in the TEST Java Developer role at Example Co"), first
    ob = db.one("SELECT * FROM pa_outbox WHERE kind='panel_mail' ORDER BY id DESC")
    assert ob and "asha@example.test" in (ob["payload"] if "payload" in ob else str(ob)), dict(ob)
    em = db.one("SELECT * FROM emails WHERE application_id=? ORDER BY id DESC", (aid,))
    assert em["kind"] == "shortlist_details" and em["status"] == "queued" and "Current CTC" in em["body"]
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "contacted"
    # already opted in → the details question itself
    jid2 = db.insert("jobs", {"title": "TEST QA Engineer", "status": "open"})
    cid2 = db.insert("candidates", {"name": "Ravi Testperson", "email": "ravi@example.test", "phone": "+91 90000 00012"})
    aid2, _ = zoho.ensure_application(cid2, jid2, "test")
    whatsapp.set_consent(aid2, "919000000012", True, "test")
    whatsapp._conv_update(aid2, opted_in=1, opted_in_at=db.now(), last_inbound_at=db.now())
    c.post(f"/jobs/{jid2}/bulk", data={"quick": f"shortlisted:{aid2}"})
    assert "shortlisted for the TEST QA Engineer role" in texts(fake)[-2] and "CTC" in texts(fake)[-2]
    assert "portal/login" in texts(fake)[-1], "then the candidate-portal sign-in (29 Nov 2026)"
    # switch OFF → nothing sent
    db.set_setting("shortlist_auto_contact", "0")
    n = len(fake.sent)
    cid3 = db.insert("candidates", {"name": "Off Testperson", "email": "off@example.test", "phone": "+91 90000 00013"})
    aid3, _ = zoho.ensure_application(cid3, jid2, "test")
    c.post(f"/applications/{aid3}/stage", data={"stage": "shortlisted"})
    assert len(fake.sent) == n and db.one("SELECT stage FROM applications WHERE id=?", (aid3,))["stage"] == "shortlisted"
    db.set_setting("shortlist_auto_contact", "1")

    # ================================================ 4. vendor routing
    def make_job(title, sourcing):
        rid = db.insert("requisitions", {"title": title, "status": "approved", "sourcing_details": sourcing})
        return db.insert("jobs", {"title": title, "status": "open", "requisition_id": rid, "jd_text": "TEST JD"})
    jv = make_job("TEST Vendor Role", "Vendor")
    jc = make_job("TEST Careers Role", "Mobily Infotech careers website")
    careers.publish(jv, "test"); careers.publish(jc, "test")
    vj = lambda: c.get("/webhooks/vendors/jobs", headers={**tunnel, "X-Vendor-Token": "car-secret"}).json()["jobs"]
    cj = lambda: c.get("/webhooks/careers/jobs", headers={**tunnel, "X-Careers-Token": "car-secret"}).json()["jobs"]
    assert [j["id"] for j in vj()] == [jv] and jc not in [j["id"] for j in vj()]
    assert jc in [j["id"] for j in cj()] and jv not in [j["id"] for j in cj()]
    assert not db.one("SELECT 1 FROM pa_outbox WHERE kind='linkedin' AND payload LIKE '%TEST Vendor Role%'"), "no LinkedIn for vendor jobs"
    assert c.get("/webhooks/vendors/jobs", headers={**tunnel, "X-Vendor-Token": "bad"}).status_code == 401
    db.set_setting("vendor_token", "ven-secret")
    assert c.get("/webhooks/vendors/jobs", headers={**tunnel, "X-Vendor-Token": "car-secret"}).status_code == 401
    assert c.get("/webhooks/vendors/jobs", headers={**tunnel, "X-Vendor-Token": "ven-secret"}).status_code == 200
    resume = b"Neha Vendorcand\nneha@example.test\nJava developer, 5 years."
    post = lambda job, vendor="Acme Staffing": c.post("/webhooks/vendors/apply", headers={**tunnel, "X-Vendor-Token": "ven-secret"},
        data={"job_id": str(job), "name": "Neha Vendorcand", "email": "neha@example.test", "vendor_name": vendor},
        files={"resume": ("neha.txt", resume, "text/plain")})
    assert post(jc).json()["ok"] is False, "a careers-only job can't take vendor applications"
    assert post(jv, vendor="").status_code == 400
    r = post(jv); assert r.json()["ok"] and r.json()["created"], r.text
    cand = db.one("SELECT * FROM candidates WHERE email='neha@example.test'")
    assert cand["source"] == "vendor" and cand["vendor_name"] == "Acme Staffing"
    r = c.post(f"/jobs/{jv}/careers", data={"action": "show"}, follow_redirects=False)
    assert "err=" in r.headers["location"], "vendor job can't be put on the careers website"
    c.post(f"/jobs/{jv}/careers", data={"action": "vendor_remove"})
    assert c.get("/webhooks/vendors/jobs", headers={**tunnel, "X-Vendor-Token": "ven-secret"}).json()["jobs"] == []
    assert "Vendor" in c.get("/requisitions/new").text

    # ================================================ 5. candidate portal
    ok, msg = portal.issue(aid, "test")
    assert ok and "ashatestperson" in msg, msg
    row = portal.for_app(aid)
    assert row["username"] == "ashatestperson" and row["active"] == 1 and row["sent_at"]
    mail = db.one("SELECT * FROM emails WHERE application_id=? AND kind='portal_access'", (aid,))
    assert mail and "https://example-tunnel.test/portal/login" in mail["body"] and "ashatestperson" in mail["body"]
    db.insert("candidate_documents", {"application_id": aid, "name": "PAN card"})
    db.insert("candidate_documents", {"application_id": aid, "name": "Payslips"})
    cand = TestClient(app, client=("8.8.8.8", 40000))      # the candidate, through the tunnel
    assert cand.get("/portal", headers=tunnel, follow_redirects=False).headers["location"] == "/portal/login"
    r = cand.post("/portal/login", data={"username": "ashatestperson", "password": "bad"}, headers=tunnel, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = cand.post("/portal/login", data={"username": "ashatestperson", "password": "ashatestperson"}, headers=tunnel, follow_redirects=False)
    assert r.headers["location"] == "/portal" and portal.COOKIE in r.cookies
    page = cand.get("/portal", headers=tunnel).text
    assert "Hi Asha" in page and "PAN card" in page and "Profile under review" in page
    assert "ai_score" not in page and "CTC" not in page, "no internal data on the candidate page"
    assert cand.get("/", headers=tunnel).status_code == 403, "candidate can't reach MITRA pages"
    doc = db.one("SELECT id FROM candidate_documents WHERE application_id=? AND name='PAN card'", (aid,))["id"]
    r = cand.post(f"/portal/documents/{doc}", headers=tunnel, files={"file": ("pan.pdf", b"%PDF-1.4 TEST PAN " + b"x" * 3000, "application/pdf")},
                  follow_redirects=False)
    assert "msg=" in r.headers["location"], r.headers
    d = db.one("SELECT * FROM candidate_documents WHERE id=?", (doc,))
    assert d["status"] == "received" and os.path.exists(d["file_path"])
    other = db.insert("candidate_documents", {"application_id": aid2, "name": "PAN card"})
    r = cand.post(f"/portal/documents/{other}", headers=tunnel, files={"file": ("x.pdf", b"%PDF x", "application/pdf")}, follow_redirects=False)
    assert "err=" in r.headers["location"], "can't upload to someone else's checklist"
    # HR page shows the card; revoke on rejected
    assert "Candidate portal" in c.get(f"/applications/{aid}").text
    wf.move_stage(aid, "rejected", "test")
    assert portal.for_app(aid)["active"] == 0
    assert cand.get("/portal", headers=tunnel, follow_redirects=False).headers["location"] == "/portal/login"
    assert not portal.authenticate("ashatestperson", "ashatestperson")
    # same name twice → different user names
    cid4 = db.insert("candidates", {"name": "Asha Testperson", "email": "asha2@example.test"})
    aid4, _ = zoho.ensure_application(cid4, jid2, "test")
    portal.issue(aid4, "test", send=False)
    assert portal.for_app(aid4)["username"] == f"ashatestperson{aid4}"
    # onboarded → revoked too
    wf.move_stage(aid4, "onboarded", "test")
    assert portal.for_app(aid4)["active"] == 0
    ok, msg = portal.issue(aid4, "test")
    assert not ok, "no access for an onboarded candidate"

print("OK login / first message / shortlist / vendor / candidate portal")
