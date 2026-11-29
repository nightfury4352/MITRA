"""AI job-description helper (always Claude, simulated here) and the Power Automate outbox for emails and Teams
interview meetings (Standard connectors: RSS feeds + done callback).

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); Claude is simulated;
nothing is sent anywhere (the outbox only stores rows; no flow reads this database).
"""
import json, os, sys
import xml.etree.ElementTree as ET
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import db, mailer, pa_outbox, ranking

c = TestClient(app)
calls = []


def fake_call(system, content, schema, **kw):
    calls.append({"system": system, "content": content, **kw})
    return {"jd": "About the role\nTEST JD written by the simulated model.",
            "must_have_skills": "Oracle Fusion SCM, Procurement;  Inventory, Oracle Fusion SCM",
            "nice_to_have_skills": "- OTBI\n- BI Publisher"}


def items(xml):
    return ET.fromstring(xml).findall("./channel/item")


with c:
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    c.cookies.set("uid", str(hr["id"]))

    # ------------------------------------------------ AI JD helper
    for page in ("/requisitions/new", "/jobs/new"):
        t = c.get(page).text
        assert "Write it myself" in t and "Create with AI" in t and 'name="jd_brief"' in t, page
    form = {"title": "TEST SCM Consultant", "department": "Delivery", "location": "Riyadh", "min_exp": "6",
            "max_exp": "10", "must_have_skills": "Oracle Fusion SCM", "jd_brief": "short"}
    r = c.post("/jd/ai", data=form); assert r.status_code == 400 and "few lines" in r.json()["error"]
    form["jd_brief"] = "Onsite Oracle SCM consultant leading procurement and inventory for a telecom client."
    r = c.post("/jd/ai", data=form); assert r.status_code == 400 and "Claude API key" in r.json()["error"]
    db.set_setting("anthropic_api_key", "sk-test-not-real"); db.set_setting("ranking_engine", "local")
    ranking._call = fake_call
    r = c.post("/jd/ai", data=form); assert r.status_code == 200, r.text
    assert "TEST JD" in r.json()["jd"]
    assert r.json()["must_have_skills"] == "Oracle Fusion SCM, Procurement, Inventory", r.json()
    assert r.json()["nice_to_have_skills"] == "OTBI, BI Publisher", r.json()
    assert "fills the mandatory and nice-to-have skills" in c.get("/requisitions/new").text
    assert calls[-1]["model"], "the helper always asks Claude (fixed model), even when the local engine is selected"
    assert "TEST SCM Consultant" in calls[-1]["content"] and "telecom client" in calls[-1]["content"]
    assert "6–10 yrs" in calls[-1]["content"] or "6-10" in calls[-1]["content"] or "Experience" in calls[-1]["content"]
    # the requisition form keeps the JD it was given
    r = c.post("/requisitions", data={"title": "TEST JD Role", "jd_text": "Full JD text", "action": "draft"}, follow_redirects=False)
    rid = int(r.headers["location"].split("/requisitions/")[1].split("?")[0])
    assert db.one("SELECT jd_text FROM requisitions WHERE id=?", (rid,))["jd_text"] == "Full JD text"
    assert "Create again with AI" in c.get(f"/requisitions/{rid}").text

    # ------------------------------------------------ Power Automate outbox: OFF by default
    jid = db.insert("jobs", {"title": "TEST Outbox Job", "location": "Pune"})
    cid = db.insert("candidates", {"name": "Tara Test", "email": "tara@example.test"})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "shortlisted"})
    assert db.get_setting("pa_outbox_on") == "0" and mailer.default_channel() != "pa"
    assert c.get("/webhooks/outbox/mail", params={"token": "x"}).status_code == 404
    assert "switch on in Settings" in c.get(f"/applications/{aid}/schedule").text

    db.set_setting("approval_feed_token", "pa-secret"); db.set_setting("pa_outbox_on", "1")
    assert mailer.default_channel() == "pa"
    assert c.get("/webhooks/outbox/mail", params={"token": "nope"}).status_code == 401

    def feed(kind):
        r = c.get(f"/webhooks/outbox/{kind}", params={"token": "pa-secret"})
        assert r.status_code == 200 and "rss" in r.headers["content-type"], r.text[:300]
        return items(r.text)

    def done(oid, **q):
        r = c.get(f"/webhooks/outbox/{oid}/done", params={"token": "pa-secret", **q})
        assert r.status_code == 200
        return items(r.text)[0].findtext("title")

    # an email is queued, listed, and marked sent by the flow
    r = c.post(f"/applications/{aid}/email", data={"to_email": "tara@example.test", "subject": "TEST hello",
                                                    "body": "Hi Tara,\nLine two & more", "channel": "pa", "kind": "outreach"},
               follow_redirects=False)
    assert "queued" in r.headers["location"], r.headers["location"]
    em = db.one("SELECT * FROM emails ORDER BY id DESC LIMIT 1")
    assert em["channel"] == "pa" and em["status"] == "queued"
    it = feed("mail"); assert len(it) == 1
    assert db.one("SELECT feed_seen_at FROM pa_outbox ORDER BY id DESC LIMIT 1")["feed_seen_at"], "first fetch stamped"
    assert feed("mail")[0].findtext("pubDate") == it[0].findtext("pubDate"), "pubDate stable across fetches"
    p = json.loads(it[0].findtext("description"))
    assert p["to"] == "tara@example.test" and p["subject"] == "TEST hello" and "Line two &amp; more" in p["body_html"]
    assert it[0].findtext("title") == "TEST hello"
    assert done(it[0].findtext("guid"), ok="1").startswith("OK")
    assert db.one("SELECT status FROM emails WHERE id=?", (em["id"],))["status"] == "sent"
    assert feed("mail") == [] and done(it[0].findtext("guid")).startswith("NOT RECORDED"), "done only once"

    # interview: date/time, duration, attendees (candidate + panel + picked user + typed email) → one Teams meeting
    page = c.get(f"/applications/{aid}/schedule").text
    assert 'name="attendee_users"' in page and 'name="attendee_emails"' in page and "Teams meeting via Power Automate" in page
    hod = db.one("SELECT * FROM users WHERE role='HOD'")
    db.update("users", hod["id"], {"email": "hod.person@example.test"})
    r = c.post(f"/applications/{aid}/schedule", data={
        "round": "1", "date": "2026-12-02", "time": "15:30", "duration_min": "60", "mode": "online", "meeting_link": "",
        "panel_names": "Pia Panel", "panel_emails": "pia@example.test", "attendee_users": [str(hod["id"])],
        "attendee_emails": "observer@example.test", "notes": "Focus on SCM", "notify_candidate": "1",
        "notify_panel": "1", "channel": "pa"}, follow_redirects=False)
    assert "Teams meeting queued" in r.headers["location"] or "Teams%20meeting%20queued" in r.headers["location"], r.headers["location"]
    m = feed("meetings"); assert len(m) == 1
    p = json.loads(m[0].findtext("description"))
    att = p["attendees"].split(";")
    assert set(att) == {"tara@example.test", "pia@example.test", "hod.person@example.test", "observer@example.test"}, att
    assert p["start"] == "2026-12-02T15:30:00" and p["end"] == "2026-12-02T16:30:00" and p["time_zone"] == "India Standard Time"
    assert p["online"] is True and "Round 1" in p["subject"] or "1" in p["subject"]
    # owner (27 Nov 2026): the Teams invite is the only interview mail — no separate interviewer brief
    assert not [i for i in feed("panel_mail") + feed("mail") if json.loads(i.findtext("description"))["to"] == "pia@example.test"]
    iv = db.one("SELECT * FROM interviews WHERE application_id=?", (aid,))
    assert "observer@example.test" in iv["attendee_emails"] and iv["duration_min"] == 60
    assert done(m[0].findtext("guid"), ok="1", link="https://teams.example.test/join/1").startswith("OK")
    iv = db.one("SELECT * FROM interviews WHERE id=?", (iv["id"],))
    assert iv["meeting_link"] == "https://teams.example.test/join/1" and iv["invite_sent"] == 1
    assert db.one("SELECT status FROM emails WHERE application_id=? AND kind='interview_invite'", (aid,))["status"] == "sent"

    # a failure is recorded
    mid = pa_outbox.queue_mail(aid, "tara@example.test", "TEST fail", "x")
    assert done(mid, ok="0", error="mailbox full").startswith("OK")
    assert db.one("SELECT status, error FROM pa_outbox WHERE id=?", (mid,))["status"] == "failed"

    # switched off → hidden again, and new mail falls back to the log
    db.set_setting("pa_outbox_on", "0")
    assert c.get("/webhooks/outbox/meetings", params={"token": "pa-secret"}).status_code == 404
    st, _ = mailer.send(aid, "tara@example.test", "TEST off", "x", "pa")
    assert st == "logged"
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'"); c.cookies.set("uid", str(admin["id"]))
    assert 'id="outbox"' in c.get("/settings?tab=linkedin").text
print("AI JD helper + Power Automate outbox OK")
