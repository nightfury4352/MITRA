"""End-to-end hiring chain added 26 Nov 2026: JRF approved → agent drafts the post at once → HR approves → careers
website + LinkedIn outbox → application from the careers website (resume upload) → thank-you email queued → interview
feedback with choices → RFA form with every detail → offer letter link (HTML + PDF) through the tunnel.

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); Claude is simulated; nothing is
sent anywhere (outbox rows only, WhatsApp not configured)."""
import json, os, sys
import xml.etree.ElementTree as ET
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, ranking, zoho, workflow as wf
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

ranking.draft_linkedin_post = lambda j: f"TEST LinkedIn post for {j['title']} #hiring"
tunnel = {"X-Forwarded-For": "1.2.3.4", "ngrok-skip-browser-warning": "1"}
c = TestClient(app)


def items(xml):
    return ET.fromstring(xml).findall("./channel/item")


with c:
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    c.cookies.set("uid", str(hr["id"]))
    db.set_setting("public_base_url", "https://example-tunnel.test")
    db.set_setting("careers_site_url", "https://careers.example.test")
    db.set_setting("approval_feed_token", "pa-secret"); db.set_setting("pa_outbox_on", "1")
    db.set_setting("agent_enabled", "1")

    # ------------------------------------------------ JRF approved → post drafted immediately → HR review
    rid = db.insert("requisitions", {"title": "TEST Careers Role", "department": "Delivery", "location": "Remote",
                                     "jd_text": "TEST JD", "headcount": 1, "status": "jrf_pending"})
    wf.start_chain("jrf", rid)
    for ap in wf.chain("jrf", rid):
        wf.decide(ap["id"], "approve", "", "tester", ap["approver_role"])
    jid = db.one("SELECT id FROM jobs WHERE requisition_id=?", (rid,))["id"]
    j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert j["posting_status"] == "review_pending" and "TEST LinkedIn post" in j["linkedin_post_text"], dict(j)
    assert wf.chain("job_post", jid) and db.one("SELECT 1 FROM activity_log WHERE action='agent_post_drafted_on_approval'")

    # careers API off by default
    assert c.get("/webhooks/careers/jobs", params={"token": "x"}, headers=tunnel).status_code == 404
    db.set_setting("careers_token", "car-secret"); db.set_setting("careers_on", "1")
    assert c.get("/webhooks/careers/jobs", params={"token": "bad"}, headers=tunnel).status_code == 401
    jobs = lambda: c.get("/webhooks/careers/jobs", headers={**tunnel, "X-Careers-Token": "car-secret"}).json()["jobs"]
    assert jobs() == [], "not on the website before HR approves the post"

    # HR approves the job post → website + LinkedIn outbox
    ap = wf.chain("job_post", jid)[0]
    wf.decide(ap["id"], "approve", "", "tester", ap["approver_role"])
    js = jobs(); assert [x["id"] for x in js] == [jid] and js[0]["description"] == "TEST JD"
    li = items(c.get("/webhooks/outbox/linkedin", params={"token": "pa-secret"}).text)
    assert len(li) == 1 and "TEST LinkedIn post" in json.loads(li[0].findtext("description"))["text"]
    assert "https://careers.example.test/?job=" in json.loads(li[0].findtext("description"))["text"]
    r = c.get(f"/webhooks/outbox/{li[0].findtext('guid')}/done",
              params={"token": "pa-secret", "ok": "1", "link": "https://www.linkedin.com/feed/update/test"})
    assert r.status_code == 200
    j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert j["posting_status"] == "posted" and j["linkedin_url"].endswith("/test")

    # ------------------------------------------------ application from the careers website
    resume = ("Asha Applicant\nasha@example.test\n+91 90000 00001\nOracle SCM consultant with 7 years of experience "
              "in procurement and inventory.").encode()
    def apply(**over):
        data = {"job_id": str(jid), "name": "Asha Applicant", "email": "asha@example.test", "phone": "+91 90000 00001",
                "whatsapp_ok": "1", **over}
        return c.post("/webhooks/careers/apply", data=data, files={"resume": ("asha.txt", resume, "text/plain")},
                      headers={**tunnel, "X-Careers-Token": "car-secret"})
    assert apply(email="not-an-email").json()["ok"] is False
    r = c.post("/webhooks/careers/apply", data={"job_id": str(jid), "name": "X", "email": "x@example.test"},
               files={"resume": ("x.exe", b"MZ", "application/octet-stream")}, headers={**tunnel, "X-Careers-Token": "car-secret"})
    assert r.status_code == 400 and "PDF" in r.json()["error"]
    db.set_setting("careers_ack_email", "1")
    r = apply(); assert r.status_code == 200 and r.json()["ok"] and r.json()["created"], r.text
    assert apply().json()["created"] is False, "same email + job → no duplicate"
    a = db.one("""SELECT a.*, c.source, c.resume_file FROM applications a JOIN candidates c ON c.id=a.candidate_id
                  WHERE c.email='asha@example.test'""")
    aid = a["id"]
    assert a["source"] == "careers" and os.path.exists(a["resume_file"]) and a["job_id"] == jid
    mails = [json.loads(i.findtext("description")) for i in items(c.get("/webhooks/outbox/mail", params={"token": "pa-secret"}).text)]
    assert any(m["to"] == "asha@example.test" and "received your application" in m["subject"] for m in mails), mails
    # the public website cannot reach staff pages through the tunnel
    assert c.get(f"/applications/{aid}", headers=tunnel).status_code == 403

    # ------------------------------------------------ interviews with feedback choices
    for rnd in (1, 2, 3):
        iid = db.insert("interviews", {"application_id": aid, "round": rnd, "scheduled_at": f"2026-12-0{rnd} 10:00",
                                       "panel_names": "Pat Panel", "result": "scheduled"})
        wf.move_stage(aid, f"interview_{rnd}", "tester")
        r = c.post(f"/interviews/{iid}/feedback", data={"result": "passed", "recommendation": "strong_hire", "rating": "5",
                                                         "technical_rating": "4", "communication_rating": "5",
                                                         "culture_rating": "4", "strengths": f"R{rnd} strong SCM",
                                                         "concerns": "none", "feedback": f"TEST round {rnd} notes"},
                   follow_redirects=False)
        assert r.status_code in (200, 303)
    iv = db.one("SELECT * FROM interviews WHERE application_id=? AND round=3", (aid,))
    assert iv["recommendation"] == "strong_hire" and iv["technical_rating"] == 4 and iv["feedback_by"]
    page = c.get(f"/applications/{aid}").text
    assert "Feedback across rounds" in page and "Strong hire" in page and "Start RFA form" in page

    # ------------------------------------------------ RFA form with every detail → raise → 3 levels
    db.update("applications", aid, {"current_ctc": "10 LPA", "expected_ctc": "14 LPA", "notice_period_days": 30})
    page = c.get(f"/applications/{aid}/rfa/form").text
    for s in ("10 LPA", "14 LPA", "30 days", "R2 strong SCM", "TEST round 3 notes", "Strong hire", "Documents / HR discussion to follow"):
        assert s in page, s
    r = c.post(f"/applications/{aid}/rfa", data={"proposed_ctc": "13 LPA", "justification": "TEST why", "from_form": "1"},
               follow_redirects=False)
    assert "err=" in r.headers["location"], "without 'documents to follow' it is refused from interview_3"
    r = c.post(f"/applications/{aid}/rfa", data={"proposed_ctc": "13 LPA", "justification": "TEST why", "from_form": "1",
                                                  "docs_later": "1"}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    assert [x["approver_role"] for x in wf.chain("rfa", aid)] == ["HR", "FINANCE", "CEO"]
    txt = wf.packet_text(wf.approval_packet("rfa", aid, show_ctc=True))
    for s in ("Strong hire", "technical 4/5", "R1 strengths", "13 LPA", "10 LPA / 14 LPA", "30 days", "TEST why"):
        assert s in txt, (s, txt)
    for ap in wf.chain("rfa", aid):
        wf.decide(ap["id"], "approve", "", "tester", ap["approver_role"])

    # ------------------------------------------------ offer letter + private link
    r = c.post(f"/applications/{aid}/offer", data={"ctc": "13 LPA", "designation": "SCM Consultant",
                                                    "joining_date": "2027-01-04"}, follow_redirects=False)
    assert r.status_code in (200, 303)
    o = db.one("SELECT * FROM offers WHERE application_id=?", (aid,))
    assert o["public_token"] and len(o["public_token"]) >= 20
    r = c.post(f"/applications/{aid}/offer/send", follow_redirects=False)
    assert "Email" in r.headers["location"] or "email" in r.headers["location"].lower(), r.headers["location"]
    mails = [json.loads(i.findtext("description")) for i in items(c.get("/webhooks/outbox/mail", params={"token": "pa-secret"}).text)]
    assert any("/webhooks/offer/" + o["public_token"] in m["body_text"] for m in mails), "link in the email"
    r = c.get(f"/webhooks/offer/{o['public_token']}", headers=tunnel)
    assert r.status_code == 200 and "13 LPA" in r.text and "Asha Applicant" in r.text and "04 January 2027" in r.text
    r = c.get(f"/webhooks/offer/{o['public_token']}.pdf", headers=tunnel)
    assert r.status_code == 200 and r.content.startswith(b"%PDF-1.4") and r.content.rstrip().endswith(b"%%EOF")
    assert c.get("/webhooks/offer/not-a-real-token-at-all-xx", headers=tunnel).status_code == 404
    assert db.one("SELECT letter_viewed_at FROM offers WHERE id=?", (o["id"],))["letter_viewed_at"]
    assert "View offer letter" in c.get(f"/applications/{aid}").text
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'"); c.cookies.set("uid", str(admin["id"]))
    page = c.get("/settings?tab=linkedin").text
    assert 'id="careers"' in page and "MITRA_CAREERS_TOKEN" in page and "car-secret" not in page, "secret masked"
print("careers → offer chain OK")
