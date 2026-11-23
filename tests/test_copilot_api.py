"""MITRA Copilot API + Users & access: identity, permissions, scope, every operation, approval limits, docs page.

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.com); emails are only logged;
web search and the AI are simulated.
"""
import json, os, sys, time
from datetime import datetime, timedelta
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import access, db, ranking, sourcing, workflow as wf

c = TestClient(app)
B = "/api/copilot/v1"


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text[:800])
    return r.json()


def confirm(method, path, headers, body):
    """Preview → confirm with the token; returns the final reply."""
    first = ok(c.request(method, B + path, headers=headers, json=body))
    assert first["needs_confirmation"], first
    return ok(c.request(method, B + path, headers=headers, json={**body, "confirmation_token": first["confirmation_token"]}))


with c:
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    c.cookies.set("uid", str(admin["id"]))

    # ------------------------------------------------ Users & access sheet
    r = c.get("/settings/users/template.csv"); assert r.status_code == 200 and "approval_limit_lpa" in r.text
    sheet = ("name,email,entra_object_id,role,departments,approval_limit_lpa,can_see_ctc,extra_permissions,removed_permissions,backup_approver_email,active\n"
             "Hana HR,hana.hr@example.com,,HR,,,,,,,yes\n"
             "Faiz Finance,faiz.fin@example.com,,FINANCE,,25,,,,backup.fin@example.com,yes\n"
             "Cleo CEO,cleo.ceo@example.com,,CEO,,,,,,,yes\n"
             "Hari HOD,hari.hod@example.com,,HOD,Analytics,,,,,,yes\n"
             "Pia Panel,pia.panel@example.com,,PANEL,,,,,,,yes\n"
             "Rex Recruiter,rex.rec@example.com,,RECRUITER,,,,,chase_no_reply,,yes\n"
             "Bad Row,not-an-email,,WIZARD,,,,fly,,,yes\n")
    r = c.post("/settings/users/import", files={"file": ("access.csv", sheet.encode(), "text/csv")}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    plan = access.pending(); assert plan["errors"] == 1 and plan["counts"]["new"] == 6
    page = c.get("/settings?tab=users").text; assert "Preview" in page and "unknown permission" in page
    r = c.post("/settings/users/apply", data={"decision": "apply"}, follow_redirects=False)
    assert "err=" in r.headers["location"], "rows with errors block the import"
    sheet = sheet.rsplit("Bad Row", 1)[0]
    c.post("/settings/users/import", files={"file": ("access.csv", sheet.encode(), "text/csv")})
    r = c.post("/settings/users/apply", data={"decision": "apply"}, follow_redirects=False)
    assert "err=" not in r.headers["location"]
    fin = db.one("SELECT * FROM users WHERE email='faiz.fin@example.com'")
    assert fin["approval_limit_lpa"] == 25 and fin["backup_email"] == "backup.fin@example.com"
    rex = db.one("SELECT * FROM users WHERE email='rex.rec@example.com'")
    assert not access.can(rex, "chase_no_reply") and access.can(rex, "reach_out")
    pia = db.one("SELECT * FROM users WHERE email='pia.panel@example.com'")
    assert not access.can(pia, "see_ctc") and access.can(pia, "record_interview_result")
    # single-person edit + matrix on the page
    r = c.post("/settings/users/save", data={"name": "Rex Recruiter", "email": "rex.rec@example.com", "role": "RECRUITER",
                                             "extra_permissions": "publish_job", "active": "1"}, follow_redirects=False)
    rex = db.one("SELECT * FROM users WHERE email='rex.rec@example.com'")
    assert "err=" not in r.headers["location"] and access.can(rex, "publish_job")
    assert not access.can(rex, "chase_no_reply"), "blank fields keep their value when editing"
    c.post("/settings/users/save", data={"email": "rex.rec@example.com", "role": "RECRUITER", "extra_permissions": "-", "active": "1"})
    assert not access.can(db.one("SELECT * FROM users WHERE email='rex.rec@example.com'"), "publish_job"), "'-' clears a field"
    # an Excel sheet works too
    from openpyxl import Workbook
    import io
    wb = Workbook(); ws = wb.active; ws.append(access.COLUMNS); ws.append(["Xavi", "xavi@example.com", "", "RECRUITER", "", "", "", "", "", "", "yes"])
    buf = io.BytesIO(); wb.save(buf)
    c.post("/settings/users/import", files={"file": ("a.xlsx", buf.getvalue(), "application/octet-stream")})
    assert access.pending()["counts"]["new"] == 1
    c.post("/settings/users/apply", data={"decision": "discard"})
    assert not access.pending()
    print("access sheet ok")

    def H(email, oid=None):
        h = {"X-API-Key": "k-123", "X-MITRA-User": email}
        if oid:
            h["X-MITRA-User-Id"] = oid
        return h
    HR, FIN, CEO, HOD, PANEL, REC = (H("hana.hr@example.com", "oid-hana"), H("faiz.fin@example.com"), H("cleo.ceo@example.com"),
                                     H("hari.hod@example.com"), H("pia.panel@example.com"), H("rex.rec@example.com"))

    # ------------------------------------------------ identity
    assert c.get(B + "/me", headers=HR).json()["error"] == "api_off"
    db.set_setting("copilot_api_enabled", "1"); db.set_setting("copilot_api_key", "k-123")
    assert c.get(B + "/me", headers={**HR, "X-API-Key": "nope"}).status_code == 401
    assert c.get(B + "/me", headers=H("stranger@example.com")).json()["error"] == "unknown_user"
    me = ok(c.get(B + "/me", headers=HR)); assert "You're set up as HR" in me["say"]
    assert db.one("SELECT entra_id FROM users WHERE email='hana.hr@example.com'")["entra_id"] == "oid-hana"  # linked
    r = c.get(B + "/me", headers=H("hana.hr@example.com", "oid-someone-else")); assert r.json()["error"] == "id_mismatch"
    r = c.get(B + "/me", headers=H("hana.hr@example.com")); assert r.json()["error"] == "id_mismatch"  # ID now required
    me = ok(c.get(B + "/me", headers=FIN)); assert "approval limit 25 LPA" in me["say"]

    # ------------------------------------------------ data
    j1 = db.insert("jobs", {"title": "Java Backend Developer", "department": "Technology", "location": "Bangalore",
                            "must_have_skills": "Java, Spring Boot", "jd_text": "Java"})
    j2 = db.insert("jobs", {"title": "Data Analyst", "department": "Analytics", "location": "Pune", "must_have_skills": "SQL"})
    def cand(name, score, email, job=j1, stage="ranked"):
        cid = db.insert("candidates", {"name": name, "email": email, "phone": "+91 90000 00001", "resume_text": f"{name} Java Spring Boot"})
        return db.insert("applications", {"candidate_id": cid, "job_id": job, "rank_status": "done", "ai_score": score, "stage": stage,
                                          "expected_ctc": "20 LPA", "ai_summary": "Solid engineer.",
                                          "ai_result_json": json.dumps({"matched_skills": ["Java", "Spring Boot", "REST"], "missing_skills": ["Kafka"]})})
    a1 = cand("Tara Example", 91, "tara@example.com")
    a2 = cand("Vik Example", 84, "vik@example.com")
    a3 = cand("Uma Example", 79, "uma@example.com")
    a4 = cand("Low Example", 40, "low@example.com")
    a5 = cand("Dee Analyst", 88, "dee@example.com", job=j2)

    # ------------------------------------------------ look-ups + scope
    b = ok(c.get(B + "/briefing", headers=HR)); assert "4 strong matches" in b["say"], b["say"]
    assert b["next_actions"][0]["operation"] == "reach_out_top"
    hod = ok(c.get(B + "/jobs", headers=HOD)); assert [x["title"] for x in hod["data"]["jobs"]] == ["Data Analyst"]
    assert c.get(B + "/jobs/top-candidates", headers=HOD, params={"job": "java"}).json()["error"] == "no_job"
    assert c.get(B + f"/applications/{a1}", headers=HOD).json()["error"] == "scope"
    assert c.get(B + "/jobs", headers=PANEL).json()["error"] == "permission"
    t = ok(c.get(B + "/jobs/top-candidates", headers=HR, params={"job": "backend"}))
    assert t["data"]["candidates"][0]["name"] == "Tara Example" and "Tara stands out for Java, Spring Boot" in t["say"]
    f = ok(c.get(B + "/candidates", headers=HR, params={"q": "tara"})); assert f["say"].startswith("Found Tara Example")
    g = ok(c.get(B + f"/applications/{a1}", headers=HR)); assert g["data"]["expected_ctc"] == "20 LPA" and "gap: Kafka" in g["say"]

    # ------------------------------------------------ requisition (HOD, own department) + publish job (HR)
    assert c.post(B + "/requisitions", headers=HOD, json={"title": "ML Engineer", "department": "Technology"}).json()["error"] == "scope"
    r = confirm("POST", "/requisitions", HOD, {"title": "Data Engineer", "headcount": 2, "location": "Pune", "must_have_skills": "SQL"})
    rid = r["data"]["requisition_id"]
    assert db.one("SELECT department, status FROM requisitions WHERE id=?", (rid,)) == {"department": "Analytics", "status": "submitted"}
    assert c.post(B + f"/jobs/{j1}/publish", headers=FIN, json={}).json()["error"] == "permission"
    pv = ok(c.post(B + f"/jobs/{j1}/publish", headers=HR, json={})); assert "We're hiring" in pv["data"]["preview"]["post"]
    r = ok(c.post(B + f"/jobs/{j1}/publish", headers=HR, json={"confirmation_token": pv["confirmation_token"]}))
    assert "published" in r["say"] and db.one("SELECT posting_status FROM jobs WHERE id=?", (j1,))["posting_status"] == "approved"

    # ------------------------------------------------ find online (Ollama search simulated) → best added to the job
    db.set_setting("search_engine", "ollama"); db.set_setting("ollama_api_key", "x")
    db.set_setting("anthropic_api_key", "sk-test"); db.set_setting("auto_rank", "0")  # AI simulated, no real ranking
    sourcing.set_search_fn(lambda q, n: [{"title": "Noor Lead - Java", "url": "https://www.linkedin.com/in/noor-lead", "content": "Java Spring"},
                                         {"title": "Mid Lead", "url": "https://github.com/midlead", "content": "Java"}])
    def fake_call(system, content, schema, **k):
        return {"leads": [{"result_no": 1, "name": "Noor Lead", "headline": "Java Dev", "location": "Bangalore", "summary": "s",
                           "skills": ["Java"], "estimated_experience_years": 5, "match_score": 85, "match_reasons": "Java"},
                          {"result_no": 2, "name": "Mid Lead", "headline": "Dev", "location": "", "summary": "s", "skills": [],
                           "estimated_experience_years": -1, "match_score": 50, "match_reasons": "some"}]}
    ranking._call = fake_call
    r = ok(c.post(B + f"/jobs/{j1}/source", headers=REC, json={"max_results": 10}))
    assert "Anyone scoring 70+" in r["say"]
    for _ in range(50):
        s = ok(c.get(B + f"/jobs/{j1}/source", headers=REC))
        if "Still searching" not in s["say"]:
            break
        time.sleep(0.1)
    assert "found 2 people; 1 strong ones were added" in s["say"], s["say"]
    assert db.one("SELECT 1 FROM candidates WHERE name='Noor Lead'") and not db.one("SELECT 1 FROM candidates WHERE name='Mid Lead'")

    # ------------------------------------------------ reach out: top N with exclude, then single
    pv = ok(c.post(B + f"/jobs/{j1}/reach-out-top", headers=REC, json={"count": 3, "exclude": "Vik"}))
    names = [x["name"] for x in pv["data"]["preview"]["candidates"]]
    assert names == ["Tara Example", "Uma Example"], names  # Vik excluded, Low below 70, Noor not ranked yet
    assert not db.query("SELECT 1 FROM emails WHERE kind='outreach'"), "preview must not send"
    bad = c.post(B + f"/jobs/{j1}/reach-out-top", headers=REC, json={"count": 3, "confirmation_token": pv["confirmation_token"]})
    assert bad.status_code == 409, "token bound to the exact request"
    pv = ok(c.post(B + f"/jobs/{j1}/reach-out-top", headers=REC, json={"count": 3, "exclude": "Vik"}))
    r = ok(c.post(B + f"/jobs/{j1}/reach-out-top", headers=REC, json={"count": 3, "exclude": "Vik", "confirmation_token": pv["confirmation_token"]}))
    assert "contacted 2 of 2" in r["say"]
    assert {x["stage"] for x in db.query("SELECT stage FROM applications WHERE id IN (?,?)", (a1, a3))} == {"contacted"}
    r = confirm("POST", f"/applications/{a2}/reach-out", REC, {"whatsapp": True})
    assert "Contacted" in r["say"] and "WhatsApp opt-in queued" in r["say"]
    assert "Heads-up: an outreach email already went out" in ok(c.post(B + f"/applications/{a2}/reach-out", headers=REC, json={}))["say"]

    # ------------------------------------------------ chase no-replies (Rex had it removed; HR can)
    assert c.post(B + "/follow-ups", headers=REC, json={}).json()["error"] == "permission"
    db.execute("UPDATE applications SET stage_changed_at=? WHERE id IN (?,?)",
               ((datetime.now() - timedelta(days=4)).strftime("%Y-%m-%d %H:%M:%S"), a1, a3))
    r = confirm("POST", "/follow-ups", HR, {"days": 3})
    assert "Followed up with 2" in r["say"]
    assert ok(c.post(B + "/follow-ups", headers=HR, json={"days": 3}))["say"].startswith("Nobody is waiting")

    # ------------------------------------------------ interviews: whole round (direct booking) + results
    for a in (a1, a3):
        db.update("applications", a, {"stage": "interview_1"})
    pv = ok(c.post(B + f"/jobs/{j1}/schedule-round", headers=REC, json={}))
    assert len(pv["data"]["preview"]["plan"]) == 2 and all(p["how"].startswith("booked") for p in pv["data"]["preview"]["plan"])
    r = ok(c.post(B + f"/jobs/{j1}/schedule-round", headers=REC, json={"confirmation_token": pv["confirmation_token"]}))
    ivs = db.query("SELECT * FROM interviews WHERE application_id IN (?,?) AND result='scheduled'", (a1, a3))
    assert len(ivs) == 2 and ivs[0]["scheduled_at"] != ivs[1]["scheduled_at"], "two different slots"
    db.update("interviews", ivs[0]["id"], {"panel_emails": "pia.panel@example.com"})
    panel_app = ivs[0]["application_id"]; other = a3 if panel_app == a1 else a1
    g = ok(c.get(B + f"/applications/{panel_app}", headers=PANEL)); assert "expected_ctc" not in g["data"], "panel can't see CTC"
    assert c.get(B + f"/applications/{other}", headers=PANEL).json()["error"] == "scope"
    r = confirm("POST", f"/applications/{panel_app}/interview-result", PANEL, {"result": "passed", "rating": 4, "feedback": "Good APIs"})
    assert "round 1: passed" in r["say"] and db.one("SELECT stage FROM applications WHERE id=?", (panel_app,))["stage"] == "interview_2"
    r = confirm("POST", f"/applications/{other}/interview-result", HR, {"result": "no-show"})
    assert db.one("SELECT stage FROM applications WHERE id=?", (other,))["stage"] == "rejected"
    # rounds 2 and 3 for the panel candidate → HR discussion + document request
    for rnd in (2, 3):
        slots = ok(c.post(B + f"/applications/{panel_app}/interview", headers=HR, json={}))["data"]["slots"]
        confirm("POST", f"/applications/{panel_app}/interview", HR, {"when": slots[0]["when"]})
        r = confirm("POST", f"/applications/{panel_app}/interview-result", HR, {"result": "passed", "rating": 5})
    assert "HR discussion started" in r["say"], r["say"]
    assert db.one("SELECT stage FROM applications WHERE id=?", (panel_app,))["stage"] == "hr_discussion"
    assert db.one("SELECT 1 FROM emails WHERE application_id=? AND kind='document_request'", (panel_app,))

    # ------------------------------------------------ selection terms → RFA → Finance within limit is final
    r = confirm("POST", f"/applications/{panel_app}/selection", HR, {"ctc": "18 LPA", "designation": "Senior Engineer", "joining_date": "2027-01-01"})
    assert "Terms saved" in r["say"] and db.one("SELECT hr_ctc FROM applications WHERE id=?", (panel_app,))["hr_ctc"] == "18 LPA"
    db.execute("UPDATE candidate_documents SET status='verified' WHERE application_id=?", (panel_app,))
    pv = ok(c.post(B + f"/applications/{panel_app}/selection", headers=HR, json={"ctc": "18 LPA"}))
    assert "(HR → Finance)" in pv["say"] and "CEO" not in pv["data"]["preview"]["approval_route"]
    ok(c.post(B + f"/applications/{panel_app}/selection", headers=HR, json={"ctc": "18 LPA", "confirmation_token": pv["confirmation_token"]}))
    assert db.one("SELECT stage FROM applications WHERE id=?", (panel_app,))["stage"] == "rfa"
    db.set_setting("copilot_allow_approvals", "1")
    ap = db.one("SELECT id FROM approvals WHERE entity_type='rfa' AND entity_id=? AND status='pending'", (panel_app,))["id"]
    assert c.post(B + f"/approvals/{ap}/decision", headers=FIN, json={"decision": "approve"}).json()["error"] == "role"
    confirm("POST", f"/approvals/{ap}/decision", HR, {"decision": "approve"})
    ap = db.one("SELECT id FROM approvals WHERE entity_type='rfa' AND entity_id=? AND status='pending'", (panel_app,))["id"]
    ex = ok(c.post(B + f"/approvals/{ap}/decision", headers=FIN, json={}))
    assert "within your 25 LPA limit" in ex["say"], ex["say"]
    confirm("POST", f"/approvals/{ap}/decision", FIN, {"decision": "approve"})
    assert wf.chain_status("rfa", panel_app) == "approved"
    assert db.one("SELECT status FROM approvals WHERE entity_type='rfa' AND entity_id=? AND approver_role='CEO'", (panel_app,))["status"] == "skipped"
    assert db.one("SELECT status FROM rfas WHERE application_id=?", (panel_app,))["status"] == "approved"

    # ------------------------------------------------ stage, deactivation, notices, audit
    r = confirm("POST", f"/applications/{a4}/stage", REC, {"stage": "rejected", "reason": "No Spring"})
    assert db.one("SELECT stage FROM applications WHERE id=?", (a4,))["stage"] == "rejected"
    c.post("/settings/users/save", data={"name": "Rex Recruiter", "email": "rex.rec@example.com", "role": "RECRUITER"})  # active unticked
    assert c.get(B + "/me", headers=REC).json()["error"] == "inactive"
    appr = {a["email"]: a for a in wf._approvers("FINANCE")}
    assert appr["faiz.fin@example.com"]["backup_email"] == "backup.fin@example.com" and appr["faiz.fin@example.com"]["approval_limit_lpa"] == 25
    assert db.one("SELECT 1 FROM activity_log WHERE actor LIKE 'Copilot (%'")

    # ------------------------------------------------ OpenAPI + docs page
    spec = c.get(B + "/openapi.json").json()
    ops = [op["operationId"] for p in spec["paths"].values() for op in p.values()]
    assert spec["swagger"] == "2.0" and len(ops) == 21 and len(set(ops)) == 21, ops
    assert all(any(p["name"] == "X-MITRA-User-Id" for p in op["parameters"]) for pth in spec["paths"].values() for op in pth.values())
    d = c.get("/api-docs"); assert d.status_code == 200
    for needle in ("MITRA API for Copilot Studio", "reach_out_top", "System.User.Email", "Who can do what", "Invoke-RestMethod"):
        assert needle in d.text, needle
    print("copilot api ok:", len(ops), "operations")
print("ALL OK")
