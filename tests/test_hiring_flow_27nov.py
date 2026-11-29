"""Owner's hiring flow (27 Nov 2026), end to end on a throwaway database (MITRA_DB, safe mode, made-up people):
delete candidates · approvers edit the JRF · approvals follow Settings → Approvers · candidate mails by normal mail ·
panel review + interview feedback by email buttons (Power Automate) · WhatsApp slots after the panel · HR decides
each round, may proceed after round 1 · documents asked on WhatsApp · RFA in the company format, editable by the
three approvers · offer letter upload, candidate accepts, notification, onboarded."""
import os, sys, json, re
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from app import (access, agent, approval_bridge, cleanup, db, documents, insights, mailer, offers, pa_outbox,
                 panel_review, rfa_fields, whatsapp, workflow as wf, zoho)
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

tunnel = {"X-Forwarded-For": "1.2.3.4", "ngrok-skip-browser-warning": "1"}
c = TestClient(app)
as_ = lambda u: c.cookies.set("uid", str(u["id"]))
user = lambda email: db.one("SELECT * FROM users WHERE lower(email)=?", (email,))

with c:
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    rec = db.one("SELECT * FROM users WHERE role='RECRUITER'")
    hr_team = db.one("SELECT * FROM users WHERE role='HR'")
    as_(admin)
    access.set_heads({"HR": ("Hana Head", "hana@example.test", ""), "FINANCE": ("Finn Head", "finn@example.test", ""),
                      "CEO": ("Cleo Chief", "cleo@example.test", "")}, "tester")
    hana, finn, cleo = user("hana@example.test"), user("finn@example.test"), user("cleo@example.test")
    db.set_setting("approval_feed_token", "pa-secret"); db.set_setting("pa_outbox_on", "1")
    db.set_setting("public_base_url", "https://mitra.example.test")

    # ------------------------------------------------ JRF: the three approvers can edit every field during approval
    rid = db.insert("requisitions", {"title": "TEST SCM Consultant", "department": "Delivery", "headcount": 1,
                                     "status": "submitted", "jd_text": "TEST JD", "mpp_code": "MPP-1", "role_type": "MIT",
                                     "budget_max": "20 LPA", "team": "SCM", "grade": "B II", "delivery_head": "Dev Head"})
    wf.start_chain("jrf", rid); db.update("requisitions", rid, {"status": "jrf_pending"})
    form = {"role_type": "MIT", "title": "TEST SCM Consultant (edited by CEO)", "mpp_code": "MPP-1", "headcount": "2",
            "jd_text": "TEST JD", "budget_max": "22 LPA"}
    for who in (cleo, finn, hana):
        as_(who)
        assert "You are an approver of this JRF" in c.get(f"/requisitions/{rid}").text, who["email"]
    as_(cleo)
    r = c.post(f"/requisitions/{rid}/jrf", data=form, follow_redirects=False)
    assert r.status_code == 303 and "JRF%20updated" in r.headers["location"], r.headers["location"]
    row = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    assert row["title"].endswith("(edited by CEO)") and row["headcount"] == 2 and row["status"] == "jrf_pending"
    assert db.one("SELECT 1 FROM activity_log WHERE action='jrf_edited_in_approval' AND entity_id=?", (rid,))
    as_(rec)
    assert c.post(f"/requisitions/{rid}/jrf", data=form, follow_redirects=False).status_code == 403
    assert "You are an approver" not in c.get(f"/requisitions/{rid}").text

    # ------------------------------------------------ approvals follow Settings → Approvers (change → new person)
    lvl1 = wf.chain("jrf", rid)[0]
    assert lvl1["id"] in [a["id"] for a in wf.pending_for_user(hana)]
    access.set_heads({"HR": ("Hugo New", "hugo@example.test", ""), "FINANCE": ("Finn Head", "finn@example.test", ""),
                      "CEO": ("Cleo Chief", "cleo@example.test", "")}, "tester")
    hugo = user("hugo@example.test")
    assert lvl1["id"] in [a["id"] for a in wf.pending_for_user(hugo)]
    assert lvl1["id"] not in [a["id"] for a in wf.pending_for_user(hana)], "old HR head no longer sees it"
    try:
        wf.decide(lvl1["id"], "approve", "", hana["name"], hana["role"], approver=hana); raise AssertionError("old head decided")
    except PermissionError:
        pass
    assert "<category>hugo@example.test</category>" in approval_bridge.feed_xml(), "Teams card goes to the new person"
    for lv, who in zip(wf.chain("jrf", rid), (hugo, finn, cleo)):
        wf.decide(lv["id"], "approve", "", who["name"], who["role"], approver=who)
    assert wf.chain_status("jrf", rid) == "approved"

    # ------------------------------------------------ candidate + application
    jid = db.one("SELECT id FROM jobs WHERE requisition_id=?", (rid,))
    jid = jid["id"] if jid else db.insert("jobs", {"title": "TEST SCM Consultant", "requisition_id": rid, "posting_status": "posted"})
    up = os.path.join(db.UPLOAD_DIR, "test_cv_27nov.txt"); open(up, "w").write("Tara Test, Oracle SCM, 7 years")
    cid = db.insert("candidates", {"name": "Tara Test", "email": "tara@example.test", "phone": "+910000000001",
                                   "current_title": "SCM Consultant", "current_company": "Acme", "total_exp": 7,
                                   "resume_file": up, "source": "careers", "location": "Pune"})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "screening", "ai_score": 80,
                                     "current_ctc": "14 LPA", "expected_ctc": "19 LPA", "notice_period_days": 30})

    # ------------------------------------------------ candidate mails by normal mail (SMTP), not Power Automate
    db.set_setting("smtp_host", "smtp.example.test"); db.set_setting("smtp_from", "hr@example.test")
    n_pa = db.one("SELECT COUNT(*) n FROM pa_outbox WHERE kind='mail'")["n"]
    mailer.send(aid, "tara@example.test", "TEST CTC question", "What is your current CTC?", "pa")
    em = db.one("SELECT * FROM emails ORDER BY id DESC")
    assert em["channel"] in ("smtp", "manual") and db.one("SELECT COUNT(*) n FROM pa_outbox WHERE kind='mail'")["n"] == n_pa, em
    mailer.send(aid, "someone.else@example.test", "TEST internal", "x", "pa")
    assert db.one("SELECT COUNT(*) n FROM pa_outbox WHERE kind='mail'")["n"] == n_pa + 1, "non-candidate mail keeps Power Automate"

    # ------------------------------------------------ panel review: email with answer buttons (no link)
    as_(hr_team)
    c.post(f"/applications/{aid}/screening", data={"screening_notes": "Good comms", "action": "pass"}, follow_redirects=False)
    r = c.post(f"/applications/{aid}/panel-review", data={"panel_emails": "pia@example.test, raj@example.test"}, follow_redirects=False)
    assert "answer%20buttons" in r.headers["location"] or "answer buttons" in r.headers["location"], r.headers["location"]
    asks = db.query("SELECT * FROM pa_outbox WHERE kind='panel_ask' AND application_id=?", (aid,))
    assert len(asks) == 2
    p0 = json.loads(asks[0]["payload"])
    assert p0["options"] == "Proceed to interview,Hold,Not suitable" and "/webhooks/panel/" not in p0["body_text"]
    assert p0["attachments"] and p0["attachments"][0]["Name"].startswith("Resume - Tara Test")
    assert "tara@example.test" not in p0["body_text"]
    feed = c.get("/webhooks/outbox/panel_ask", params={"token": "pa-secret", "claim": "1"}, headers=tunnel).text
    assert feed.count("<item>") == 2
    db.execute("UPDATE pa_outbox SET claimed_at=? WHERE kind='panel_ask'", ((datetime.now() - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S"),))
    assert c.get("/webhooks/outbox/panel_ask", params={"token": "pa-secret", "claim": "1"}, headers=tunnel).text.count("<item>") == 0, \
        "a waiting question is never sent twice"
    assert c.get(f"/webhooks/outbox/{asks[0]['id']}/answer", params={"token": "bad", "value": "Hold"}, headers=tunnel).status_code == 401
    whatsapp_asked = []
    whatsapp.ask_slots = lambda a_, actor: (whatsapp_asked.append(a_), (True, "offered"))[1]
    db.set_setting("wa_slots_after_panel", "1")
    r = c.get(f"/webhooks/outbox/{asks[0]['id']}/answer", params={"token": "pa-secret", "value": "Proceed to interview",
                                                                  "by": "pia@example.test"}, headers=tunnel)
    assert "recorded" in r.text, r.text
    assert panel_review.summary(aid)["ok"] and whatsapp_asked == [aid], "WhatsApp slot question after the panel says proceed"
    assert "Already answered" in c.get(f"/webhooks/outbox/{asks[0]['id']}/answer",
                                       params={"token": "pa-secret", "value": "Hold"}, headers=tunnel).text
    assert db.one("SELECT status FROM emails WHERE kind='panel_review' AND to_email='pia@example.test'")["status"] == "sent"

    # ------------------------------------------------ WhatsApp: the candidate's pick is noted for HR (prefer mode)
    sent = []
    whatsapp.send_text = lambda a_, text, actor: (sent.append(text), (True, "ok"))[1]
    wa_aid = aid
    assert whatsapp._needs_slots(wa_aid, whatsapp._app(wa_aid)), "panel said proceed → slots may be offered"
    whatsapp._book(wa_aid, "2026-12-03 15:00")
    assert db.one("SELECT preferred_interview_slot FROM applications WHERE id=?", (aid,))["preferred_interview_slot"] == "2026-12-03 15:00"
    assert "HR team will confirm" in sent[-1] and not db.one("SELECT 1 FROM interviews WHERE application_id=?", (aid,))
    page = c.get(f"/applications/{aid}/schedule").text
    assert 'value="2026-12-03"' in page and 'value="15:00"' in page and "pia@example.test" in page

    # ------------------------------------------------ HR schedules → Teams meeting via Power Automate (attendees from HR)
    r = c.post(f"/applications/{aid}/schedule", data={"round": "1", "date": "2026-12-03", "time": "15:00", "duration_min": "45",
                                                     "mode": "online", "panel_names": "Pia", "panel_emails": "pia@example.test",
                                                     "attendee_emails": "observer@example.test", "notify_candidate": "1",
                                                     "notify_panel": "1", "channel": "pa"}, follow_redirects=False)
    assert not db.one("SELECT 1 FROM pa_outbox WHERE kind='panel_mail' AND application_id=?", (aid,)), \
        "no separate interviewer brief (the Teams invite is the only interview mail)"
    m = db.one("SELECT * FROM pa_outbox WHERE kind='meeting' AND application_id=?", (aid,))
    assert m and set(json.loads(m["payload"])["attendees"].split(";")) == {"tara@example.test", "pia@example.test", "observer@example.test"}
    iv1 = db.one("SELECT * FROM interviews WHERE application_id=? AND round=1", (aid,))

    # ------------------------------------------------ after the interview: feedback by email buttons, HR decides
    db.update("interviews", iv1["id"], {"scheduled_at": (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")})
    assert panel_review.feedback_due() == 0, "OFF by default"
    db.set_setting("interview_feedback_ask", "1")
    assert panel_review.feedback_due() == 1 and panel_review.feedback_due() == 0, "asked once"
    fq = db.one("SELECT * FROM pa_outbox WHERE kind='panel_ask' AND payload LIKE '%interview_feedback%'")
    assert json.loads(fq["payload"])["options"] == "1,2,3,4,5,6,7,8,9,10", "1–10 score buttons"
    assert "/webhooks/" not in json.loads(fq["payload"])["body_text"], "no feedback link in the mail"
    c.get(f"/webhooks/outbox/{fq['id']}/answer", params={"token": "pa-secret", "value": "8", "by": "pia@example.test"}, headers=tunnel)
    iv1 = db.one("SELECT * FROM interviews WHERE id=?", (iv1["id"],))
    assert iv1["recommendation"] == "hire" and iv1["rating"] == 4 and iv1["result"] == "scheduled", "HR decides the next step, not the email"
    assert "8/10" in c.get(f"/applications/{aid}").text
    page = c.get(f"/applications/{aid}").text
    assert "Interviewer answers" in page and "Proceed with candidate" in page and "schedule round 2" in page

    # HR proceeds right after round 1 → HR discussion + documents asked on WhatsApp
    asked_docs = []
    whatsapp.request_documents = lambda a_, actor: (asked_docs.append(a_), (True, "asked"))[1]
    r = c.post(f"/interviews/{iv1['id']}/decide", data={"action": "proceed", "note": "Strong SCM"}, follow_redirects=False)
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "hr_discussion"
    assert documents.for_app(aid) and asked_docs == [aid]
    dm = db.one("SELECT * FROM emails WHERE application_id=? AND kind='document_request'", (aid,))
    assert dm, "document request email sent together with WhatsApp"
    dq = db.query("SELECT payload FROM pa_outbox WHERE kind='mail' AND application_id=?", (aid,))
    assert dm["channel"] in ("smtp", "manual") or any("hugo@example.test" in json.loads(r["payload"])["cc"] for r in dq), (dict(dm), dq)
    assert documents.hr_cc(hr_team.get("email") or "").startswith("hugo@example.test"), "HR head from Settings in CC"

    # a file sent on WhatsApp is saved as the matching document, then the next one is asked for
    db.set_setting("document_checklist", "PAN card\nLast 3 months' payslips")
    db.execute("DELETE FROM candidate_documents WHERE application_id=?", (aid,))
    for n in ("PAN card", "Last 3 months' payslips"):
        db.insert("candidate_documents", {"application_id": aid, "name": n})
    sent = []
    whatsapp.send_text = lambda a_, text, actor: (sent.append(text), (True, "ok"))[1]
    mp = os.path.join(whatsapp.MEDIA_DIR, "wa_test_payslip.pdf"); open(mp, "wb").write(b"%PDF-1.4 TEST payslip")
    mid = db.insert("wa_messages", {"application_id": aid, "phone": "+910000000001", "direction": "in", "kind": "document",
                                    "media_path": mp, "media_name": "Payslip_Oct.pdf", "status": "received"})
    assert whatsapp.auto_file_document(aid, mid, "", "Payslip_Oct.pdf")
    st = {d["name"]: d["status"] for d in documents.for_app(aid)}
    assert st == {"PAN card": "requested", "Last 3 months' payslips": "received"}, st
    assert "Please send your PAN card next" in sent[-1]
    mp2 = os.path.join(whatsapp.MEDIA_DIR, "wa_test_img.jpg"); open(mp2, "wb").write(b"\xff\xd8TEST")
    mid2 = db.insert("wa_messages", {"application_id": aid, "phone": "+910000000001", "direction": "in", "kind": "image",
                                     "media_path": mp2, "media_name": "IMG_2034.jpg", "status": "received"})
    assert whatsapp.auto_file_document(aid, mid2, "", "IMG_2034.jpg"), "unnamed file → the document asked for last"
    assert all(d["status"] == "received" for d in documents.for_app(aid))
    assert "received all your documents" in sent[-1]
    assert db.one("SELECT 1 FROM activity_log WHERE action='documents_all_received' AND entity_id=?", (aid,))

    # ------------------------------------------------ RFA in the company format, editable by the three approvers
    as_(hr_team)
    v = rfa_fields.values(aid, "HR Person")
    assert v["candidate_name"] == "Tara Test" and v["current_company"] == "Acme" and v["mpp_code"] == "MPP-1"
    assert v["team"] == "SCM" and v["proposed_grade"] == "B II" and v["mit_dh"] == "Dev Head" and v["l1_interviewer"] == "Pia", v
    page = c.get(f"/applications/{aid}/rfa/form").text
    for label in ("Section I - Candidate Information", "Section V - Compensation Details", "Proposed Grade", "Notice buy Back"):
        assert label in page, label
    data = {k: v.get(k, "") for k in rfa_fields.KEYS}
    data.update(proposed_fixed_ctc="18 LPA", current_fixed_ctc="14 LPA", budget_inr_pa="20 LPA", marital_status="Married",
                qualification="B.Tech", docs_later="1")
    r = c.post(f"/applications/{aid}/rfa", data=data, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (aid,))
    saved = json.loads(rfa["form_json"])
    assert rfa["proposed_ctc"] == "18 LPA" and saved["hike_pct"] == "29%" and saved["budget_utilised_pct"] == "90%", saved
    assert [x["approver_role"] for x in wf.chain("rfa", aid)] == ["HR", "FINANCE", "CEO"]
    txt = wf.packet_text(wf.approval_packet("rfa", aid, show_ctc=True))
    assert "RFA FORM" in txt and "Qualification: B.Tech" in txt and "Proposed Fixed CTC *: 18 LPA" in txt
    as_(finn)
    assert "You are an approver of this RFA" in c.get(f"/applications/{aid}/rfa/form").text
    r = c.post(f"/applications/{aid}/rfa/save", data={"proposed_fixed_ctc": "17.5 LPA", "joining_bonus": "50000"}, follow_redirects=False)
    assert "RFA%20updated" in r.headers["location"], r.headers["location"]
    assert db.one("SELECT proposed_ctc FROM rfas WHERE application_id=?", (aid,))["proposed_ctc"] == "17.5 LPA"
    assert db.one("SELECT 1 FROM activity_log WHERE action='rfa_edited_in_approval' AND entity_id=?", (aid,))
    as_(rec)
    assert c.post(f"/applications/{aid}/rfa/save", data={"proposed_fixed_ctc": "99"}, follow_redirects=False).status_code == 403
    assert "rfa" in approval_bridge.feed_types(), "RFA goes through the same Teams flow as the JRF"
    assert "<category>hugo@example.test</category>" in approval_bridge.feed_xml(), "RFA level 1 card goes to the HR head"
    for lv, who in zip(wf.chain("rfa", aid), (hugo, finn, cleo)):
        wf.decide(lv["id"], "approve", "", who["name"], who["role"], approver=who)
    assert wf.chain_status("rfa", aid) == "approved"

    # ------------------------------------------------ offer letter: upload, send, candidate accepts, notification, onboarded
    as_(hr_team)
    c.post(f"/applications/{aid}/offer", data={"ctc": "17.5 LPA", "designation": "Senior Consultant", "joining_date": "2027-01-05"})
    r = c.post(f"/applications/{aid}/offer/upload", files={"letter": ("Offer.pdf", b"%PDF-1.4 TEST offer", "application/pdf")},
               data={"send_now": "1"}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    o = db.one("SELECT * FROM offers WHERE application_id=?", (aid,))
    assert o["letter_file"] and os.path.exists(o["letter_file"]) and o["letter_sent_at"]
    offer_mail = db.one("SELECT * FROM emails WHERE application_id=? AND kind='offer'", (aid,))
    assert offer_mail and "attached" in offer_mail["body"] and offer_mail["channel"] in ("smtp", "manual"), dict(offer_mail)
    tok = o["public_token"]
    pg = c.get(f"/webhooks/offer/{tok}", headers=tunnel).text
    assert "I accept the offer" in pg and "Download your offer letter" in pg
    assert c.get(f"/webhooks/offer/{tok}/letter", headers=tunnel).content.startswith(b"%PDF")
    assert c.post("/webhooks/offer/not-a-real-token-1234567890/accept", headers=tunnel).status_code == 404
    pg = c.post(f"/webhooks/offer/{tok}/accept", headers=tunnel).text
    assert "you have accepted the offer" in pg
    assert db.one("SELECT status FROM offers WHERE application_id=?", (aid,))["status"] == "accepted"
    dash = c.get("/").text
    assert "Tara Test</b></a> has accepted the offer letter" in dash
    c.post(f"/offers/{o['id']}/seen", follow_redirects=False)
    assert "has accepted the offer letter" not in c.get("/").text
    c.post(f"/applications/{aid}/offer-status", data={"status": "joined"})
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "onboarded"

    # ------------------------------------------------ delete a candidate (like a job post)
    other = db.insert("candidates", {"name": "Keep Me", "email": "keep@example.test"})
    db.insert("applications", {"candidate_id": other, "job_id": jid})
    as_(rec)
    assert c.post(f"/settings/candidates/{cid}/delete", data={"confirm_no": str(cid)}, follow_redirects=False).status_code == 403
    as_(admin)
    assert "Keep Me" in c.get("/settings", params={"tab": "jobs"}).text
    assert "err=" in c.post(f"/settings/candidates/{cid}/delete", data={"confirm_no": "x"}, follow_redirects=False).headers["location"]
    letter = o["letter_file"]
    r = c.post(f"/settings/candidates/{cid}/delete", data={"confirm_no": str(cid)}, follow_redirects=False)
    assert "deleted" in r.headers["location"], r.headers["location"]
    assert not db.one("SELECT 1 FROM candidates WHERE id=?", (cid,)) and not db.one("SELECT 1 FROM applications WHERE id=?", (aid,))
    for t in ("interviews", "rfas", "offers", "panel_reviews", "interview_answers", "candidate_documents", "pa_outbox"):
        assert not db.one(f"SELECT 1 FROM {t} WHERE application_id=?", (aid,)), t
    assert not db.one("SELECT 1 FROM approvals WHERE entity_type='rfa' AND entity_id=?", (aid,)), "RFA approvals removed"
    assert not os.path.exists(up) and not os.path.exists(letter), "resume and offer files removed"
    assert db.one("SELECT 1 FROM candidates WHERE id=?", (other,)), "other candidates kept"
print("hiring flow 27 Nov OK")
