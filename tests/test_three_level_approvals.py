"""JRF and RFA: three levels (HR head → Finance head → CEO), candidate data travels with the approval,
pending approvals + who must approve via the Copilot API, optional approver emails.

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.com); emails are only logged.
"""
import json, os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import db, workflow as wf

c = TestClient(app)
B = "/api/copilot/v1"


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text[:800])
    return r.json()


def confirm(path, headers, body):
    first = ok(c.post(B + path, headers=headers, json=body))
    assert first["needs_confirmation"], first
    return ok(c.post(B + path, headers=headers, json={**body, "confirmation_token": first["confirmation_token"]}))


with c:
    for name, email, role in (("Hema HRHead", "hema.hr@example.com", "HR"), ("Fred FinHead", "fred.fin@example.com", "FINANCE"),
                              ("Carl CEO", "carl.ceo@example.com", "CEO"), ("Rita Rec", "rita.rec@example.com", "RECRUITER")):
        seeded = db.one("SELECT id FROM users WHERE role=? AND email LIKE '%@example.com' AND email NOT LIKE '%.%@%'", (role,))
        if seeded and role != "RECRUITER":   # replace the demo HR / Finance / CEO, as done for the real heads
            db.update("users", seeded["id"], {"name": name, "email": email, "active": 1})
        else:
            db.insert("users", {"name": name, "email": email, "role": role, "active": 1})
    db.set_setting("copilot_api_enabled", "1"); db.set_setting("copilot_api_key", "k-9")
    db.set_setting("copilot_allow_approvals", "1"); db.set_setting("approval_email_notify", "1")
    H = lambda e: {"X-API-Key": "k-9", "X-MITRA-User": e}
    HR, FIN, CEO, REC = H("hema.hr@example.com"), H("fred.fin@example.com"), H("carl.ceo@example.com"), H("rita.rec@example.com")

    # ------------------------------------------------ JRF: 3 levels, details in the packet
    rid = db.insert("requisitions", {"title": "Cloud Architect", "department": "Technology", "headcount": 2, "location": "Riyadh",
                                     "min_exp": 8, "max_exp": 12, "must_have_skills": "AWS, Azure", "justification": "New platform",
                                     "budget_min": "30 LPA", "budget_max": "40 LPA", "status": "jrf_pending"})
    wf.start_chain("jrf", rid)
    assert [r["approver_role"] for r in wf.chain("jrf", rid)] == ["HR", "FINANCE", "CEO"]
    mail = db.one("SELECT * FROM emails WHERE subject LIKE '%Approval needed%' ORDER BY id DESC")
    assert mail and mail["to_email"] == "hema.hr@example.com" and "level 1 of 3" in mail["body"] and "Cloud Architect" in mail["body"]
    assert "30 LPA" in mail["body"], "budget goes to the approver"

    mine = ok(c.get(B + "/approvals", headers=HR))
    assert mine["data"]["count"] == 1 and mine["data"]["approvals"][0]["waiting_for"][0]["name"] == "Hema HRHead"
    assert "level 1/3" in mine["say"] and "Hema HRHead" in mine["say"], mine["say"]
    assert ok(c.get(B + "/approvals", headers=FIN))["data"]["count"] == 0, "Finance: nothing yet"
    allp = ok(c.get(B + "/approvals", headers=FIN, params={"scope": "all"}))
    assert allp["data"]["count"] == 1 and allp["data"]["approvals"][0]["can_decide"] is False
    jid = mine["data"]["approvals"][0]["approval_id"]
    d = ok(c.get(B + f"/approvals/{jid}", headers=HR))
    assert d["data"]["details"]["headcount"] == 2 and [x["role"] for x in d["data"]["chain"]] == ["HR", "FINANCE", "CEO"]
    assert "2 × Cloud Architect in Riyadh" in d["say"], d["say"]

    confirm(f"/approvals/{jid}/decision", HR, {"decision": "approve"})
    m = ok(c.get(B + "/approvals", headers=FIN)); assert m["data"]["count"] == 1 and m["data"]["approvals"][0]["level"] == 2
    assert db.one("SELECT to_email FROM emails WHERE subject LIKE '%Approval needed%' ORDER BY id DESC")["to_email"] == "fred.fin@example.com"
    confirm(f"/approvals/{m['data']['approvals'][0]['approval_id']}/decision", FIN, {"decision": "approve"})
    m = ok(c.get(B + "/approvals", headers=CEO)); assert m["data"]["approvals"][0]["level"] == 3
    d = ok(c.get(B + f"/approvals/{m['data']['approvals'][0]['approval_id']}", headers=CEO))
    assert "HR approved" in d["say"] and "Finance approved" in d["say"], d["say"]
    confirm(f"/approvals/{m['data']['approvals'][0]['approval_id']}/decision", CEO, {"decision": "approve"})
    assert wf.chain_status("jrf", rid) == "approved" and db.one("SELECT 1 FROM jobs WHERE requisition_id=?", (rid,))
    print("jrf 3 levels ok")

    # ------------------------------------------------ RFA: candidate data with the approval, all 3 levels (no limit)
    job = db.one("SELECT id FROM jobs WHERE requisition_id=?", (rid,))["id"]
    cid = db.insert("candidates", {"name": "Zara Example", "email": "zara@example.com", "phone": "+91 90000 00009",
                                   "current_title": "Cloud Lead", "current_company": "Example Co", "total_exp": 10})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": job, "stage": "rfa", "ai_score": 92, "ai_recommendation": "strong_match",
                                     "ai_summary": "Strong cloud lead.", "current_ctc": "28 LPA", "expected_ctc": "36 LPA",
                                     "ai_result_json": json.dumps({"matched_skills": ["AWS", "Azure", "Terraform"], "missing_skills": ["GCP"]})})
    for rnd in (1, 2, 3):
        db.insert("interviews", {"application_id": aid, "round": rnd, "result": "passed", "rating": 4, "feedback": f"R{rnd} good"})
    db.insert("rfas", {"application_id": aid, "proposed_ctc": "35 LPA", "proposed_designation": "Principal Architect",
                       "proposed_joining_date": "2027-02-01", "justification": "Best of 3"})
    wf.start_chain("rfa", aid)
    p = wf.approval_packet("rfa", aid)
    assert p["candidate"]["name"] == "Zara Example" and p["ranking"]["score"] == 92 and len(p["interviews"]) == 3
    assert p["terms"]["proposed_ctc"] == "35 LPA" and p["ctc"]["expected"] == "36 LPA"
    assert "proposed_ctc" not in wf.approval_packet("rfa", aid, show_ctc=False)["terms"]
    mail = db.one("SELECT * FROM emails WHERE subject LIKE '%Approval needed%' ORDER BY id DESC")
    assert "Zara Example" in mail["body"] and "AI score: 92" in mail["body"] and "Interview R3" in mail["body"], mail["body"]

    r = ok(c.get(B + "/approvals", headers=HR, params={"type": "rfa"}))
    assert r["data"]["count"] == 1
    rf = r["data"]["approvals"][0]["approval_id"]
    d = ok(c.get(B + f"/approvals/{rf}", headers=HR))
    assert "score 92" in d["say"] and "passed 3 interview rounds" in d["say"] and "proposed 35 LPA" in d["say"], d["say"]
    assert ok(c.get(B + f"/approvals/{rf}", headers=REC))["data"]["can_decide"] is False
    ex = ok(c.post(B + f"/approvals/{rf}/decision", headers=HR, json={}))
    assert ex["data"]["details"]["candidate"]["name"] == "Zara Example"
    for who in (HR, FIN, CEO):
        nxt = ok(c.get(B + "/approvals", headers=who, params={"type": "rfa"}))["data"]["approvals"][0]
        confirm(f"/approvals/{nxt['approval_id']}/decision", who, {"decision": "approve", "comments": "ok"})
    assert wf.chain_status("rfa", aid) == "approved"
    assert [x["status"] for x in wf.chain_view("rfa", aid)] == ["approved"] * 3, "no limit → all three levels decide"
    assert ok(c.get(B + "/approvals", headers=CEO))["say"].startswith("Nothing is waiting")
    assert c.get(B + "/approvals", headers=HR, params={"type": "wizard"}).json()["error"] == "type"

    # notice OFF → no email
    db.set_setting("approval_email_notify", "0")
    n = db.one("SELECT COUNT(*) n FROM emails")["n"]
    rid2 = db.insert("requisitions", {"title": "QA Lead", "department": "Technology", "status": "jrf_pending"})
    wf.start_chain("jrf", rid2)
    assert db.one("SELECT COUNT(*) n FROM emails")["n"] == n
    print("rfa 3 levels + packet ok")

    # ------------------------------------------------ portal pages
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]))
    page = c.get("/approvals").text
    assert "All pending — who needs to approve" in page and "QA Lead" in page and "Hema HRHead" in page
    docs = c.get("/api-docs").text
    for needle in ("Approval chain (JRF &amp; RFA)", "Fred FinHead", "Carl CEO", "list_pending_approvals", "get_approval"):
        assert needle in docs, needle
    print("pages ok")
print("ALL OK")
