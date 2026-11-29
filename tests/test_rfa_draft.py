"""RFA draft after interview round 2: off by default, drafted once, no approvals until HR raises it.

Throwaway database (MITRA_DB from the test runner), safe mode, made-up candidate.
"""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import agent, db, documents, workflow as wf

c = TestClient(app)
with c:
    users = {u["role"]: u["id"] for u in db.query("SELECT * FROM users")}
    def as_(role): c.cookies.set("uid", str(users[role]))
    assert db.get_setting("rfa_draft_after_round2") == "0", "new automatic feature must default OFF"

    rid = db.insert("requisitions", {"title": "Test Consultant", "department": "QA", "hod_id": users["HOD"], "status": "approved",
                                     "budget_min": "12 LPA", "budget_max": "18 LPA", "mpp_code": "MPP-T-1"})
    jid = db.insert("jobs", {"requisition_id": rid, "title": "Test Consultant", "department": "QA", "location": "Pune", "role_type": "ONSITE"})
    def make(name):
        cid = db.insert("candidates", {"name": name, "email": f"{name.lower()}@example.test", "total_exp": 6.5,
                                       "current_title": "Analyst", "current_company": "Acme Test"})
        return db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "interview_1", "current_ctc": "10 LPA",
                                          "expected_ctc": "15 LPA", "notice_period_days": 30, "ai_score": 81,
                                          "ai_recommendation": "strong_match", "ai_summary": "Good fit"})
    def interview(aid, rnd, result="passed"):
        iid = db.insert("interviews", {"application_id": aid, "round": rnd, "panel_names": f"Panel {rnd}"})
        as_("PANEL")
        r = c.post(f"/interviews/{iid}/feedback", data=dict(rating=4, feedback=f"good in round {rnd}", result=result), follow_redirects=False)
        assert r.status_code == 303, r.text[:500]

    # switch OFF: nothing is drafted
    a0 = make("Offcase")
    interview(a0, 1); interview(a0, 2)
    assert not db.one("SELECT id FROM rfas WHERE application_id=?", (a0,)), "switch is off"

    db.set_setting("rfa_draft_after_round2", "1")
    a1 = make("Testcand")
    interview(a1, 1)
    assert not db.one("SELECT id FROM rfas WHERE application_id=?", (a1,)), "round 1 alone drafts nothing"
    interview(a1, 2)
    rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (a1,))
    assert rfa and rfa["status"] == "draft", rfa
    assert rfa["proposed_ctc"] == "15 LPA" and rfa["proposed_designation"] == "Test Consultant" and rfa["proposed_joining_date"]
    j = rfa["justification"]
    for bit in ("DRAFT", "Testcand", "6.5 yrs", "Analyst at Acme Test", "MPP-T-1", "12 LPA – 18 LPA", "current CTC 10 LPA",
                "expected CTC 15 LPA", "30 days", "Round 1 (Panel 1): passed, rating 4/5", "Round 2 (Panel 2)", "81/100"):
        assert bit in j, (bit, j)
    assert not db.query("SELECT id FROM approvals WHERE entity_type='rfa'"), "a draft starts no approval chain"
    assert db.one("SELECT stage FROM applications WHERE id=?", (a1,))["stage"] != "rfa", "a draft doesn't move the stage"

    # passing round 2 again (or round 3) never creates a second RFA
    interview(a1, 3)
    assert db.one("SELECT COUNT(*) n FROM rfas WHERE application_id=?", (a1,))["n"] == 1

    as_("HR")
    page = c.get(f"/applications/{a1}").text
    assert "Prepared automatically after interview round 2" in page and "Nothing has gone for approval" in page

    # rejected after round 2 → no draft; agent catch-up drafts one recorded elsewhere (e.g. Teams) without the hook
    a2 = make("Rejectcand")
    db.insert("interviews", {"application_id": a2, "round": 2, "result": "passed"})
    db.update("applications", a2, {"stage": "rejected"})
    a3 = make("Teamscand")
    db.insert("interviews", {"application_id": a3, "round": 2, "result": "passed", "rating": 5})
    run = agent._Run(False)
    agent._step_rfa_draft(run)
    assert db.one("SELECT status FROM rfas WHERE application_id=?", (a3,))["status"] == "draft"
    assert not db.one("SELECT id FROM rfas WHERE application_id=?", (a2,)), "rejected candidates get no draft"

    # HR raises it later: same row, now pending with the HR → Finance → CEO chain
    db.update("applications", a1, {"stage": "hr_discussion"})
    db.insert("candidate_documents", {"application_id": a1, "name": "ID proof", "status": "verified"})
    documents.raise_rfa(a1, "HR", "15 LPA", "Test Consultant", rfa["proposed_joining_date"], j)
    rfa2 = db.one("SELECT * FROM rfas WHERE application_id=?", (a1,))
    assert rfa2["id"] == rfa["id"] and rfa2["status"] == "pending"
    assert [r["approver_role"] for r in wf.chain("rfa", a1)] == ["HR", "FINANCE", "CEO"]
print("ALL OK")
