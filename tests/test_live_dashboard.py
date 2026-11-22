"""Live agent dashboard: page, JSON numbers and the switch redirect. Throwaway DB, safe mode, made-up data."""
import json, os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import db, live

c = TestClient(app)
with c:
    hr = db.one("SELECT id FROM users WHERE role='HR'")["id"]
    c.cookies.set("uid", str(hr))
    s0 = c.get("/agent/live.json").json()
    assert s0["agent"]["on"] is False and s0["agent"]["next_run_in"] is None
    assert [f["label"] for f in s0["funnel"]][:3] == ["Applied", "Ranked", "Shortlisted"] and len(s0["hourly"]) == 12

    jid = db.insert("jobs", {"title": "Live Test Job", "must_have_skills": "Python"})
    cid = db.insert("candidates", {"name": "Lia Example", "email": "lia@example.com", "resume_text": "x" * 80})
    db.log("candidate", cid, "imported_from_inbox", "lia.pdf", "Resume inbox folder")
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "rank_status": "done", "ai_score": 88,
                                     "stage": "contacted", "ranked_at": db.now()})
    db.insert("emails", {"application_id": aid, "to_email": "lia@example.com", "subject": "Hi", "body": "b",
                         "channel": "manual", "status": "logged", "kind": "outreach"})
    db.log("application", aid, "stage_changed", "Shortlisted -> Contacted", "MITRA Agent")
    s = c.get("/agent/live.json").json()
    t = s["today"]
    assert t["resume_imported"] == 1 and t["ranked"] == 1 and t["outreach_email"] == 1, t
    assert s["live"]["strong"] == 1
    assert s["hours_saved_today"] == round((live.MINUTES["resume_imported"] + live.MINUTES["ranked"] + live.MINUTES["outreach_email"]) / 60, 1)
    funnel = {f["label"]: f["n"] for f in s["funnel"]}
    assert funnel["Applied"] == 1 and funnel["Contacted"] == 1 and funnel["Shortlisted"] == 1 and funnel["Responded"] == 0, funnel
    assert s["feed"][0]["who"] == "Lia Example" and "Contacted" in s["feed"][0]["text"] and s["feed"][0]["agent"]
    assert sum(h["n"] for h in s["hourly"]) >= 2

    # switching ON opens the live page and starts the countdown
    r = c.post("/agent/switch", data={"on": "1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/agent/live"), r.headers["location"]
    db.set_setting("agent_last_run", db.now())
    s = c.get("/agent/live.json").json()
    assert s["agent"]["on"] and 0 < s["agent"]["next_run_in"] <= 300
    page = c.get("/agent/live")
    assert page.status_code == 200 and "lv-hero" in page.text and "/agent/live.json" in page.text
    r = c.post("/agent/switch", data={"on": "0", "next": "/agent/live"}, follow_redirects=False)
    assert r.headers["location"].startswith("/agent/live")
    print("live dashboard ok:", json.dumps(s["today"])[:120])
print("ALL OK")
