"""Insights for leadership (27 Nov 2026): pipeline, weekly report, SLA alerts, budget vs actual, time to hire,
Teams summary card, silver medalists, quality of hire.

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); nothing is sent anywhere."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from app import access, agent, db, insights, ranking, zoho, approval_bridge, workflow as wf
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

ranking.draft_linkedin_post = lambda j: f"TEST post for {j['title']}"
ago = lambda d: (datetime.now() - timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
c = TestClient(app)

with c:
    # every automatic part is OFF by default
    for k in ("report_weekly_on", "sla_alerts_on", "qoh_reminders_on", "silver_auto_add"):
        assert db.get_setting(k) == "0", k
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    db.update("users", admin["id"], {"email": "admin@example.test"})
    access.set_heads({"HR": ("Hana HR", "hana@example.test", ""), "FINANCE": ("Finn Fin", "finn@example.test", ""),
                      "CEO": ("Cleo Chief", "cleo@example.test", "")}, "tester")
    c.cookies.set("uid", str(admin["id"]))

    # ---- requisition 1: JRF waiting at Finance, opened 50 days ago
    r1 = db.insert("requisitions", {"title": "TEST Data Engineer", "department": "Data", "headcount": 1, "location": "Remote",
                                    "jd_text": "TEST JD", "status": "jrf_pending", "budget_min": "15 LPA", "budget_max": "20 LPA",
                                    "must_have_skills": "Python, SQL, Spark"})
    db.execute("UPDATE requisitions SET created_at=? WHERE id=?", (ago(50), r1))
    wf.start_chain("jrf", r1)
    hr = db.one("SELECT * FROM users WHERE lower(email)='hana@example.test'")
    wf.decide(wf.chain("jrf", r1)[0]["id"], "approve", "", "Hana HR", "HR", approver=hr)
    s1 = insights.snapshot(db.one("SELECT * FROM requisitions WHERE id=?", (r1,)))
    assert s1["phase"] == "jrf_approval" and "Finance" in s1["blocker"] and "finn@example.test" in s1["blocker"], s1
    assert s1["sla"] == 45 and s1["eta"], s1

    # ---- requisition 2: approved, job live, a candidate at RFA (over budget), one older hire
    r2 = db.insert("requisitions", {"title": "TEST Java Developer", "department": "Delivery", "headcount": 2,
                                    "status": "approved", "budget_max": "18 LPA", "must_have_skills": "Java, Spring, Kafka"})
    j2 = db.insert("jobs", {"requisition_id": r2, "title": "TEST Java Developer", "department": "Delivery",
                            "posting_status": "posted", "must_have_skills": "Java, Spring, Kafka"})
    cand = lambda n, txt: db.insert("candidates", {"name": n, "email": f"{n.split()[0].lower()}@example.test", "resume_text": txt})
    ca, cb = cand("Asha Test", "Java Spring Kafka 6 years"), cand("Bilal Test", "Java Spring")
    a1 = db.insert("applications", {"candidate_id": ca, "job_id": j2, "stage": "rfa", "ai_score": 82, "created_at": ago(20)})
    a2 = db.insert("applications", {"candidate_id": cb, "job_id": j2, "stage": "onboarded", "ai_score": 78, "created_at": ago(120)})
    db.insert("rfas", {"application_id": a1, "proposed_ctc": "21 LPA", "status": "pending"})
    wf.start_chain("rfa", a1)
    db.insert("offers", {"application_id": a2, "ctc": "17 LPA", "status": "joined", "released_at": ago(100),
                         "onboarded_at": ago(95)})
    db.insert("interviews", {"application_id": a2, "round": 1, "rating": 4, "result": "passed"})
    # stage history for time-to-hire
    for d, txt in ((115, "New -> Shortlisted"), (110, "Shortlisted -> Interview R1"), (104, "Interview R1 -> Offer Released")):
        db.insert("activity_log", {"entity_type": "application", "entity_id": a2, "action": "stage_changed",
                                   "details": txt, "actor": "t", "created_at": ago(d)})
    s2 = insights.snapshot(db.one("SELECT * FROM requisitions WHERE id=?", (r2,)))
    assert s2["phase"] == "rfa" and "RFA" in s2["blocker"] and s2["filled"] == 1, s2

    # ---- 5 budget vs actual
    b = insights.budget_check(db.one("SELECT * FROM requisitions WHERE id=?", (r2,)))
    assert b["over"] == 1 and any(o["over"] and o["ctc"] == "21 LPA" for o in b["offers"]), b
    assert "Over budget" in insights.rfa_budget_line(a1)
    assert "Budget check: ⚠ Over budget" in wf.packet_text(wf.approval_packet("rfa", a1, show_ctc=True))
    page = c.get("/pipeline").text
    assert "TEST Data Engineer" in page and "over budget" in page and "⏰ 45+" in page
    panel = db.one("SELECT * FROM users WHERE role='PANEL'")
    if panel:   # someone who may not see salaries gets no budget column
        db.update("users", panel["id"], {"can_see_ctc": 0})
        c.cookies.set("uid", str(panel["id"]))
        assert "over budget" not in c.get("/pipeline").text
        c.cookies.set("uid", str(admin["id"]))

    # ---- 8 Teams summary card: budget verdict without the amount (candidate details off)
    ap = [x for x in wf.chain("rfa", a1) if x["status"] == "pending"][0]
    item = approval_bridge._item(db.one("SELECT * FROM approvals WHERE id=?", (ap["id"],)), "", db.now())
    assert "SUMMARY" in item["description"] and "Over budget: proposed 21 LPA" in item["description"], item["description"]
    assert "Asha Test" in item["description"], "RFA cards carry the candidate's details (owner, 27 Nov 2026)"
    jrf_item = approval_bridge._item(db.one("SELECT * FROM approvals WHERE entity_type='jrf' AND entity_id=? AND status='pending'", (r1,)), "", db.now())
    assert "Already approved by: HR" in jrf_item["description"] and "Budget: 15 LPA – 20 LPA" in jrf_item["description"]

    # ---- 7 time to hire
    t = insights.time_to_hire()
    assert t["summary"]["hires"] == 1 and any(s["stage"] == "shortlisted" and s["avg_days"] == 5.0 for s in t["stages"]), t["stages"]
    assert any(a["role"] == "HR" for a in t["approvals"])
    assert "Days spent in each candidate stage" in c.get("/reports/time-to-hire").text

    # ---- 4 SLA alerts: OFF sends nothing; dry run shows; ON sends once per threshold
    assert insights.sla_check() == []
    assert any(x["requisition_id"] == r1 for x in insights.sla_check(dry_run=True))
    db.set_setting("sla_alerts_on", "1")
    sent = insights.sla_check()
    mine = [x for x in sent if x["requisition_id"] == r1]
    assert [x["threshold"] for x in mine] == [30, 45], mine
    assert mine[0]["to"] == ["hana@example.test"] and mine[1]["to"] == ["hana@example.test", "finn@example.test"]
    assert insights.sla_check() == [], "each threshold only once"
    mail = db.one("SELECT * FROM emails WHERE subject LIKE '%TEST Data Engineer open%' ORDER BY id DESC")
    assert mail and "Asha" not in mail["body"] and mail["status"] in ("sent", "logged", "queued"), mail

    # ---- 1 weekly report
    rep = insights.weekly_report()
    assert rep["open_roles"] == 2 and rep["pending_approvals"] >= 2
    text = insights.report_text(rep)
    assert "TEST Data Engineer" in text and "Asha" not in text and "21 LPA" not in text, "no candidate data / salaries"
    assert not insights.weekly_due(), "OFF by default"
    db.set_setting("report_weekly_on", "1"); db.set_setting("report_weekly_day", str(datetime.now().weekday()))
    db.set_setting("report_weekly_hour", "0")
    assert insights.weekly_due()
    assert c.post("/reports/send", follow_redirects=False).status_code == 303
    assert not insights.weekly_due(), "sent once this week"
    assert db.one("SELECT * FROM emails WHERE subject LIKE 'MITRA weekly hiring report%'")
    assert "Weekly leadership report" in c.get("/reports").text
    # settings: admin only, switches saved
    rec = db.one("SELECT * FROM users WHERE role='RECRUITER'")
    if rec:
        c.cookies.set("uid", str(rec["id"]))
        assert c.post("/reports/settings", data={"sla_alerts_on": "0"}, follow_redirects=False).status_code == 403
        c.cookies.set("uid", str(admin["id"]))
    c.post("/reports/settings", data={"report_weekly_on": "0", "sla_days": "20,40", "report_weekly_to": "boss@example.test"},
           follow_redirects=False)
    assert db.get_setting("report_weekly_on") == "0" and db.get_setting("sla_alerts_on") == "0"
    assert insights.sla_thresholds() == [20, 40] and insights.report_recipients() == ["boss@example.test"]

    # ---- 10 quality of hire
    h = [x for x in insights.hires() if x["application_id"] == a2][0]
    assert h["milestones"][0]["is_due"] and h["interview_avg"] == 4
    assert insights.qoh_reminders() == 0, "OFF by default"
    db.set_setting("qoh_reminders_on", "1")
    assert insights.qoh_reminders() == 1 and insights.qoh_reminders() == 0, "one reminder per due review"
    assert c.post(f"/reports/quality/{a2}", data={"milestone": "90d", "score": "4", "would_rehire": "yes"},
                  follow_redirects=False).status_code == 303
    assert c.post(f"/reports/quality/{a2}", data={"milestone": "90d", "score": "9"}, follow_redirects=False).headers["location"].find("err=") > 0
    links = insights.quality_links()
    assert any(l["band"] == "AI score 75+" and l["avg_quality"] == 4 for l in links), links
    assert "4/5" in c.get("/reports/quality").text

    # ---- 9 silver medalists: an earlier interviewee for a similar job
    j3 = db.insert("jobs", {"title": "TEST Java Lead", "posting_status": "draft", "must_have_skills": "Java, Spring, Kafka"})
    cs = cand("Sara Silver", "Senior Java engineer, Spring Boot, Kafka streams")
    old = db.insert("applications", {"candidate_id": cs, "job_id": j2, "stage": "rejected", "ai_score": 70})
    db.insert("interviews", {"application_id": old, "round": 2, "result": "failed"})
    weak = db.insert("applications", {"candidate_id": cand("Wes Weak", "Java"), "job_id": j2, "stage": "rejected", "ai_score": 40})
    rows = insights.silver_medalists(j3)
    assert [r["name"] for r in rows] == ["Sara Silver"], rows
    assert rows[0]["matched"] == ["Java", "Spring", "Kafka"]
    assert insights.on_job_live(j3) == [], "OFF by default"
    assert "Sara Silver" in c.get(f"/jobs/{j3}/silver").text
    n_mails = db.one("SELECT COUNT(*) n FROM emails")["n"]
    assert c.post(f"/jobs/{j3}/silver", data={"candidate_id": str(cs)}, follow_redirects=False).status_code == 303
    assert db.one("SELECT 1 FROM applications WHERE job_id=? AND candidate_id=?", (j3, cs))
    assert db.one("SELECT COUNT(*) n FROM emails")["n"] == n_mails, "silver medalists are never messaged"
    assert insights.silver_medalists(j3) == [], "already applied → not suggested again"

    # pages render
    for url in ("/pipeline?show=all", "/reports", "/pipeline.json"):
        assert c.get(url).status_code == 200, url

print("insights OK")
