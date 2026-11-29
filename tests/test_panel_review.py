"""Approvals trimmed + panel review by email (owner, 27 Nov 2026):
- the Teams / Power Automate approval feed carries JRF approvals only
- no 'HR approval to proceed' after the candidate's reply, no in-portal panel approval
- HR sends the profile to the panel's email ids → each gets an email (Power Automate outbox) with a private link →
  the panel answers on that page → when the panel says proceed, the interview is scheduled and the Teams invite is
  queued for the Power Automate interview flow with the panel as interviewers

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); nothing is sent anywhere."""
import os, sys, json, re
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, approval_bridge, db, insights, pa_outbox, panel_review, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

tunnel = {"X-Forwarded-For": "1.2.3.4", "ngrok-skip-browser-warning": "1"}
c = TestClient(app)
with c:
    for k, v in (("approval_feed_types", "jrf,rfa"), ("candidate_hr_approval", "0"), ("panel_approval", "0")):
        assert db.get_setting(k) == v, k
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    c.cookies.set("uid", str(admin["id"]))

    # ---- Teams feed: JRF only (owner later added RFA back — that default is checked at the end)
    db.set_setting("approval_feed_types", "jrf")
    rid = db.insert("requisitions", {"title": "TEST Feed Role", "headcount": 1, "status": "jrf_pending", "jd_text": "x"})
    wf.start_chain("jrf", rid)
    jid = db.insert("jobs", {"title": "TEST SCM Consultant", "department": "Delivery", "posting_status": "posted",
                             "must_have_skills": "Oracle SCM"})
    up = os.path.join(db.UPLOAD_DIR, "test_cv_panel.txt")
    open(up, "w", encoding="utf-8").write("Tara Test — Oracle SCM consultant, 7 years")
    cid = db.insert("candidates", {"name": "Tara Test", "email": "tara@example.test", "phone": "+910000000001",
                                   "current_title": "SCM Consultant", "total_exp": 7, "resume_file": up})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "contacted", "ai_score": 81,
                                     "ai_summary": "Strong Oracle SCM", "ai_result_json": json.dumps({"matched_skills": ["Oracle SCM"], "missing_skills": ["WMS"]})})
    other = db.insert("applications", {"candidate_id": db.insert("candidates", {"name": "Rfa Person"}), "job_id": jid, "stage": "rfa"})
    db.insert("rfas", {"application_id": other, "proposed_ctc": "10 LPA"})
    wf.start_chain("rfa", other)
    xml = approval_bridge.feed_xml()
    assert "TEST Feed Role" in xml
    items = re.findall(r"<guid[^>]*>(\d+)</guid>", xml)
    kinds = {db.one("SELECT entity_type FROM approvals WHERE id=?", (int(g),))["entity_type"] for g in items}
    assert kinds == {"jrf"}, kinds
    claimed = re.findall(r"<guid[^>]*>(\d+)</guid>", approval_bridge.feed_xml(claim=True, limit=5))
    assert {db.one("SELECT entity_type FROM approvals WHERE id=?", (int(g),))["entity_type"] for g in claimed} == {"jrf"}
    db.set_setting("approval_feed_types", "jrf,rfa")
    db.execute("UPDATE approvals SET teams_loop_at=NULL")
    kinds = {db.one("SELECT entity_type FROM approvals WHERE id=?", (int(g),))["entity_type"]
             for g in re.findall(r"<guid[^>]*>(\d+)</guid>", approval_bridge.feed_xml())}
    assert kinds == {"jrf", "rfa"}, "owner can add types back"
    db.set_setting("approval_feed_types", "jrf")

    # ---- candidate replied and matches → straight to screening (no HR approval)
    r = c.post(f"/applications/{aid}/response", data={"notice_period_days": "30", "action": "request_hr"}, follow_redirects=False)
    assert r.status_code == 303
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "screening"
    assert not wf.chain("candidate_hr", aid)
    # quick move to hr_approval / panel_review starts no approval either
    c.post(f"/applications/{other}/move", data={"stage": "panel_review"}, follow_redirects=False)
    assert not wf.chain("panel", other)

    # ---- screening passed → panel review stage, no panel approval chain
    c.post(f"/applications/{aid}/screening", data={"screening_notes": "Good comms", "action": "pass"}, follow_redirects=False)
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "panel_review"
    assert not wf.chain("panel", aid)
    page = c.get(f"/applications/{aid}").text
    assert "Send profile to panel" in page and 'name="panel_emails"' in page

    # ---- send to the panel (needs the public address)
    db.set_setting("public_base_url", "")
    r = c.post(f"/applications/{aid}/panel-review", data={"panel_emails": "pia@example.test"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    db.set_setting("public_base_url", "https://mitra.example.test")
    db.set_setting("approval_feed_token", "pa-secret"); db.set_setting("pa_outbox_on", "1")
    assert c.post(f"/applications/{aid}/panel-review", data={"panel_emails": "nope"}, follow_redirects=False).headers["location"].find("err=") > 0
    r = c.post(f"/applications/{aid}/panel-review", data={"panel_emails": "Pia@example.test; raj@example.test, pia@example.test",
                                                         "note": "Check SCM depth"}, follow_redirects=False)
    assert "2%20panelist" in r.headers["location"] or "2 panelist" in r.headers["location"], r.headers["location"]
    revs = panel_review.for_app(aid)
    assert [x["email"] for x in revs] == ["pia@example.test", "raj@example.test"]
    mails = db.query("SELECT * FROM emails WHERE application_id=? AND kind='panel_review'", (aid,))
    assert len(mails) == 2 and all(m["channel"] == "pa" and m["status"] == "queued" for m in mails), mails
    body = mails[0]["body"]
    # with Power Automate on, the panel answers with buttons in the email (owner, 27 Nov 2026) — no link to open
    assert "Tara Test" in body and "Oracle SCM" in body and "Check SCM depth" in body and "/webhooks/panel/" not in body
    assert "tara@example.test" not in body and "+910000000001" not in body, "no candidate contact details to the panel"
    # panel emails have their own queue (mobilyinfotech.in flow), not the normal mail feed
    assert db.one("SELECT COUNT(*) n FROM pa_outbox WHERE kind='panel_ask' AND application_id=?", (aid,))["n"] == 2
    assert db.one("SELECT COUNT(*) n FROM pa_outbox WHERE kind='mail' AND application_id=?", (aid,))["n"] == 0
    pm = c.get("/webhooks/outbox/panel_ask", params={"token": "pa-secret", "claim": "1"}, headers=tunnel)
    assert pm.status_code == 200 and pm.text.count("<item>") == 2 and "Profile review: Tara Test" in pm.text
    tok_pia, tok_raj = revs[0]["token"], revs[1]["token"]

    # ---- the panel's page (through the tunnel)
    p = c.get(f"/webhooks/panel/{tok_pia}", headers=tunnel)
    assert p.status_code == 200 and "Tara Test" in p.text and "TEST SCM Consultant" in p.text and "tara@example.test" not in p.text
    assert c.get(f"/webhooks/panel/{tok_pia}/resume", headers=tunnel).status_code == 200
    assert c.get("/webhooks/panel/not-a-real-token-123456", headers=tunnel).status_code == 404
    assert c.get(f"/applications/{aid}", headers=tunnel).status_code == 403, "MITRA pages stay laptop-only"
    bad = c.post(f"/webhooks/panel/{tok_pia}", data={"decision": "maybe"}, headers=tunnel)
    assert "choose" in bad.text
    ok = c.post(f"/webhooks/panel/{tok_pia}", data={"decision": "proceed", "rating": "4", "comments": "Solid SCM",
                                                   "preferred_slots": "Tue 3-5 pm", "name": "Pia Panel"}, headers=tunnel)
    assert "Thank you" in ok.text
    s = panel_review.summary(aid)
    assert s["responded"] == 1 and s["ok"] and s["slots"] == ["Tue 3-5 pm"]
    page = c.get(f"/applications/{aid}").text
    assert "Panel says proceed" in page and "Solid SCM" in page and "Schedule interview" in page
    assert db.one("SELECT 1 FROM notes WHERE application_id=? AND body LIKE '%Solid SCM%'", (aid,))
    c.post(f"/webhooks/panel/{tok_raj}", data={"decision": "reject", "comments": "Weak WMS"}, headers=tunnel)
    assert not panel_review.summary(aid)["ok"] and "not suitable" in c.get(f"/applications/{aid}").text
    c.post(f"/webhooks/panel/{tok_raj}", data={"decision": "hold", "comments": "Changed my mind"}, headers=tunnel)
    assert panel_review.summary(aid)["ok"], "a panelist may change the answer"

    # sending again to the same person replaces the old link
    c.post(f"/applications/{aid}/panel-review", data={"panel_emails": "raj@example.test"}, follow_redirects=False)
    assert c.get(f"/webhooks/panel/{tok_raj}", headers=tunnel).status_code == 404
    assert len([x for x in panel_review.for_app(aid) if x["email"] == "raj@example.test"]) == 1

    # ---- schedule: panel pre-filled as interviewers, invite via the Power Automate interview flow
    page = c.get(f"/applications/{aid}/schedule").text
    assert "pia@example.test" in page and "Tue 3-5 pm" in page
    assert re.search(r'<option value="pa"[^>]*selected', page), "Power Automate is the default for invites"
    r = c.post(f"/applications/{aid}/schedule", data={
        "round": "1", "date": "2026-12-02", "time": "15:00", "duration_min": "45", "mode": "online", "meeting_link": "",
        "panel_names": "Pia Panel", "panel_emails": "pia@example.test, raj@example.test", "notify_candidate": "1",
        "notify_panel": "1", "channel": "pa"}, follow_redirects=False)
    assert "Teams%20meeting%20queued" in r.headers["location"] or "Teams meeting queued" in r.headers["location"], r.headers["location"]
    m = db.one("SELECT * FROM pa_outbox WHERE kind='meeting' AND application_id=?", (aid,))
    att = json.loads(m["payload"])["attendees"].split(";")
    assert set(att) == {"tara@example.test", "pia@example.test", "raj@example.test"}, att
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "interview_1"

    # default: JRF + RFA (3 levels each) go to the Teams flow, the RFA's approver comes from Settings → Approvers
    db.set_setting("approval_feed_types", "jrf,rfa")
    db.execute("UPDATE approvals SET teams_loop_at=NULL")
    from app import access
    access.set_heads({"HR": ("Hana Head", "hana@example.test", ""), "FINANCE": ("Finn Head", "finn@example.test", ""),
                      "CEO": ("Cleo Head", "cleo@example.test", "")}, "tester")
    xml = approval_bridge.feed_xml()
    rfa_ids = [g for g in re.findall(r"<guid[^>]*>(\d+)</guid>", xml)
               if db.one("SELECT entity_type FROM approvals WHERE id=?", (int(g),))["entity_type"] == "rfa"]
    assert rfa_ids and [x["approver_role"] for x in wf.chain("rfa", other)] == ["HR", "FINANCE", "CEO"]
    assert "<category>hana@example.test</category>" in xml, "the RFA card goes to the HR head from Settings"
    access.set_heads({"HR": ("Hugo New", "hugo@example.test", ""), "FINANCE": ("Finn Head", "finn@example.test", ""),
                      "CEO": ("Cleo Head", "cleo@example.test", "")}, "tester")
    db.execute("UPDATE approvals SET teams_loop_at=NULL")
    xml = approval_bridge.feed_xml()
    assert "hugo@example.test" in xml and "hana@example.test" not in xml, "a changed approver shows up at once"

    # the RFA card in Teams carries everything needed to take the candidate in
    db.execute("UPDATE interviews SET result='passed', rating=4, recommendation='hire', feedback='TEST strong SCM design', "
               "strengths='Oracle SCM', concerns='WMS' WHERE application_id=?", (aid,))
    db.insert("candidate_documents", {"application_id": aid, "name": "TEST Offer letter of last employer", "status": "verified"})
    db.insert("rfas", {"application_id": aid, "proposed_ctc": "18 LPA", "proposed_designation": "Senior Consultant",
                       "proposed_joining_date": "2027-01-05", "justification": "TEST best of 3 finalists"})
    db.execute("UPDATE approvals SET status='approved' WHERE entity_type='rfa'")   # earlier test RFA out of the way
    wf.start_chain("rfa", aid)
    db.execute("UPDATE approvals SET teams_loop_at=NULL")
    xml = approval_bridge.feed_xml()
    for must in ("Tara Test", "tara@example.test", "+910000000001", "Screening notes: Good comms",
                 "Panel review (Pia Panel)", "Solid SCM", "TEST strong SCM design", "18 LPA", "Senior Consultant",
                 "2027-01-05", "TEST best of 3 finalists", "TEST Offer letter of last employer (verified)", "<category>hugo@example.test</category>"):
        assert must in xml, must

    # switches bring the old approvals back
    db.set_setting("panel_approval", "1")
    a3 = db.insert("applications", {"candidate_id": db.insert("candidates", {"name": "Old Way"}), "job_id": jid, "stage": "screening"})
    c.post(f"/applications/{a3}/screening", data={"action": "pass"}, follow_redirects=False)
    assert wf.chain("panel", a3)
print("panel review OK")
