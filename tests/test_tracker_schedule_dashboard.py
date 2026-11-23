"""Tests for tracker, compose, scheduling (+ics), notes, communications, settings hub, dashboard, auto-rank on key save."""
import os, sys, json
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from app.main import app
from app import db, ranking, engage, mailer

c = TestClient(app)
with c:
    users = {u["role"]: u["id"] for u in db.query("SELECT * FROM users")}
    c.cookies.set("uid", str(users["RECRUITER"]))
    def ok(r, label):
        assert r.status_code in (200, 303), (label, r.status_code, r.text[:2500])
        loc = r.headers.get("location", "")
        if "err=" in loc: print("  ERR", label, loc)
        return r
    # data
    jid = db.insert("jobs", {"title": "Data Engineer", "location": "Pune", "min_exp": 3, "max_exp": 6, "jd_text": "Python, Spark"})
    ids = []
    for i, (nm, sc, rec) in enumerate([("Asha Rao", 86, "strong_match"), ("Vikas N", 71, "good_match"), ("Zed Q", 30, "not_a_fit")]):
        cid = db.insert("candidates", {"name": nm, "email": f"c{i}@x.com", "resume_text": "x" * 80, "source": "Zoho Recruit"})
        ids.append(db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "ranked", "rank_status": "done",
                                              "ai_score": sc, "ai_recommendation": rec, "ai_summary": "summary"}))
    pend_cid = db.insert("candidates", {"name": "Waiting W", "resume_text": "y" * 80})
    pend = db.insert("applications", {"candidate_id": pend_cid, "job_id": jid})
    for p in ["/", "/tracker", f"/tracker?job={jid}", "/tracker?starred=1", "/communications", "/interviews",
              "/settings", "/settings?tab=zoho", "/settings?tab=ai", "/settings?tab=linkedin", "/settings?tab=email",
              "/settings?tab=ranking", "/settings?tab=templates", "/settings?tab=users", "/settings?tab=log",
              f"/applications/{ids[0]}", f"/jobs/{jid}", "/jobs", "/candidates"]:
        ok(c.get(p), p)
    r = c.get("/setup/zoho", follow_redirects=False); assert r.headers["location"] == "/settings?tab=zoho"
    t = c.get("/tracker").text
    assert "Asha Rao" in t and "Vikas N" in t and "Zed Q" not in t, "tracker shows only good matches"
    print("pages + tracker filter ok")

    a0 = ids[0]
    ok(c.post(f"/applications/{a0}/star", follow_redirects=False), "star")
    assert db.one("SELECT starred FROM applications WHERE id=?", (a0,))["starred"] == 1
    assert "Asha Rao" in c.get("/tracker?starred=1").text and "Vikas N" not in c.get("/tracker?starred=1").text
    ok(c.post(f"/applications/{a0}/move", data={"stage": "shortlisted"}, follow_redirects=False), "move")
    # compose (templates + rendering)
    r = ok(c.get(f"/applications/{a0}/email?t=outreach"), "compose")
    assert "Hi Asha" in r.text and "Data Engineer" in r.text
    ok(c.post(f"/applications/{a0}/email", data={"to_email": "c0@x.com", "subject": "Hi", "body": "B", "channel": "manual", "kind": "outreach"}, follow_redirects=False), "send outreach")
    assert db.one("SELECT stage FROM applications WHERE id=?", (a0,))["stage"] == "contacted"
    assert db.one("SELECT kind, sent_by FROM emails ORDER BY id DESC")["kind"] == "outreach"
    ok(c.post(f"/applications/{a0}/note", data={"body": "Called, interested"}, follow_redirects=False), "note")
    r = c.get(f"/applications/{a0}"); assert "Called, interested" in r.text and "✉️ Hi" in r.text
    print("compose/notes/timeline ok")
    # schedule with invites (smtp channel will fail without config -> use manual/log)
    ok(c.get(f"/applications/{a0}/schedule"), "schedule page")
    r = ok(c.post(f"/applications/{a0}/schedule", data={"round": "1", "date": "2026-11-25", "time": "11:30", "duration_min": "60",
           "mode": "online", "meeting_link": "https://teams/x", "panel_names": "Arjun", "panel_emails": "arjun@x.com, priya@x.com",
           "notify_candidate": "1", "notify_panel": "1", "channel": "manual"}, follow_redirects=False), "schedule post")
    print("schedule ->", r.headers["location"][:200])
    iv = db.one("SELECT * FROM interviews WHERE application_id=?", (a0,))
    assert iv["duration_min"] == 60 and iv["invite_sent"] == 1
    mails = db.query("SELECT to_email, kind, subject FROM emails WHERE application_id=? ORDER BY id", (a0,))
    print("emails:", [(m["to_email"], m["kind"]) for m in mails])
    print("invite subject:", mails[1]["subject"])
    assert db.one("SELECT stage FROM applications WHERE id=?", (a0,))["stage"] == "interview_1"
    data = engage.ics(dict(iv), a0, "Interview", "line1\nline2").decode()
    assert "DTSTART:20261125T113000" in data and "DTEND:20261125T123000" in data, data
    print("ics ok")
    ok(c.get("/interviews"), "interviews page")
    ok(c.post(f"/interviews/{iv['id']}/reschedule", data={"date": "2026-11-26", "time": "15:00", "notify_candidate": "1", "channel": "manual"}, follow_redirects=False), "reschedule")
    assert db.one("SELECT scheduled_at FROM interviews WHERE id=?", (iv["id"],))["scheduled_at"] == "2026-11-26 15:00"
    ok(c.post(f"/interviews/{iv['id']}/cancel", follow_redirects=False), "cancel")
    # rejection template marks rejected
    ok(c.post(f"/applications/{ids[2]}/email", data={"to_email": "c2@x.com", "subject": "S", "body": "B", "channel": "manual", "kind": "rejection"}, follow_redirects=False), "reject mail")
    assert db.one("SELECT stage FROM applications WHERE id=?", (ids[2],))["stage"] == "rejected"
    # templates editing
    c.cookies.set("uid", str(users["ADMIN"]))
    tid = db.one("SELECT id FROM email_templates WHERE kind='follow_up'")["id"]
    ok(c.post(f"/settings/templates/{tid}", data={"subject": "FU {job_title}", "body": "Hi {first_name}"}, follow_redirects=False), "tpl save")
    assert engage.render_template("follow_up", ids[1], "Sneha")[0] == "FU Data Engineer"
    # dashboard numbers
    d = engage.dashboard_stats()
    print("kpis:", {k: d["k"][k] for k in ("open_jobs", "applicants", "applicants_7d", "good_matches", "interviews_week", "emails_7d")})
    print("funnel:", d["funnel"]); print("match:", d["match"]); print("today bucket:", d["days"][-1])
    assert d["days"][-1]["n"] >= 4
    # applicant ageing buckets (days since applying, still in the pipeline)
    from datetime import datetime as _dt, timedelta as _td
    before = {b["label"]: b["n"] for b in d["ageing"]}
    jid = db.one("SELECT job_id FROM applications WHERE id=?", (ids[1],))["job_id"]
    for age in (20, 75, 120, 200):
        cid = db.insert("candidates", {"name": f"Aged {age}", "email": f"aged{age}@example.com"})
        db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "ranked",
                                   "created_at": (_dt.now() - _td(days=age)).strftime("%Y-%m-%d %H:%M:%S")})
    cid = db.insert("candidates", {"name": "Aged rejected", "email": "agedr@example.com"})
    db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "rejected",
                               "created_at": (_dt.now() - _td(days=200)).strftime("%Y-%m-%d %H:%M:%S")})
    after = {b["label"]: b["n"] for b in engage.dashboard_stats()["ageing"]}
    assert list(after) == ["0–15 days", "16–30 days", "31–60 days", "61–90 days", "91–150 days", "150+ days"]
    assert {k: after[k] - before[k] for k in after} == {"0–15 days": 0, "16–30 days": 1, "31–60 days": 0,
                                                        "61–90 days": 1, "91–150 days": 1, "150+ days": 1}, after
    page = c.get("/").text
    assert "Applicant ageing" in page and "150+" in page
    ok(c.get("/"), "dashboard render")
    # auto-rank on key save
    queued = []
    ranking.enqueue = lambda ids_: queued.extend(ids_)
    r = ok(c.post("/settings", data={"anthropic_api_key": "sk-ant-test", "_anchor": "?tab=ai"}, follow_redirects=False), "save key")
    print("queued after key save:", queued, "expected to include", pend)
    assert pend in queued
    # saving again with the mask doesn't re-queue
    queued.clear(); c.post("/settings", data={"anthropic_api_key": "••••••••", "_anchor": "?tab=ai"}); assert not queued
    print("ALL OK")
