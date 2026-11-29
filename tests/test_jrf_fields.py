"""JRF tracker fields: saved from the JRF form, shown on the JRF page, carried in the approval packet (pay fields only
with CTC access), JRF No given on raise, CSV tracker in the company's column order.

Throwaway database (MITRA_DB) in safe mode; everything is made up; nothing is sent anywhere.
"""
import csv, io, os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import db, jrf_fields, workflow as wf

c = TestClient(app)

with c:
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    c.cookies.set("uid", str(hr["id"]))
    rid = db.insert("requisitions", {"title": "TEST Data Engineer", "department": "Analytics", "headcount": 1,
                                     "status": "submitted"})
    form = {"role_type": "CONTRACT", "budget_min": "10 LPA", "budget_max": "14 LPA", "title": "TEST Data Engineer",
            "min_exp": "3", "max_exp": "6", "must_have_skills": "Python, SQL", "location": "Riyadh",
            "mpp_code": "MPP-T-1", "jd_text": "Build pipelines.",
            "pay_band": "B3", "requestor": "Rana Requestor", "contract_name": "Contract Alpha", "po_number": "PO-778",
            "cost_centre": "CC-42", "employment_type": "Contract", "billable": "Yes", "grade": "G5",
            "position_budgeted": "Yes", "onsite_spoc": "Sam Spoc", "mit_position_code": "MIT-DE-9",
            "delivery_head": "Dina Head", "team": "Data", "new_or_replacement": "Replacement",
            "sourcing_details": "LinkedIn", "role": "Data Engineer", "niche": "Niche",
            "bonus_variable": "10%", "referral_bonus": "20000", "joining_bonus": "50000",
            "relocation_allowance": "1 month", "accommodation": "Company flat", "notice_buyout": "Up to 30 days",
            "remarks": "Urgent for go-live", "action": "save"}

    # new requisition form: every sheet field, saved as a DRAFT by default (no approval starts)
    page = c.get("/requisitions/new").text
    order = ["JRF No", "Position Title", "Pay Band", "Requestor", "Contract Name", "PO#", "Project / Cost Centre",
             "Department", "Employment Type", "Billable", "Grade", "Position Budgeted", "Onsite SPOC", "MIT Position Code",
             "MPP Code (Mobily Only)", "MIT Delivery Head", "Team", "Work Location", "New / Replacement",
             "Sourcing Details", "Role", "Niche / Non Niche", "Mandatory Skills", "Years of Experience",
             "Budget for the Position", "Bonus / Variable Pay", "Referral Bonus", "Joining Bonus",
             "Relocation Allowance", "Accommodation", "Notice Period Buy Out", "Remarks"]
    pos = [page.find(">" + lab) for lab in order]
    assert all(p > 0 for p in pos), [lab for lab, p in zip(order, pos) if p < 0]
    assert pos == sorted(pos), "fields appear in the sheet's order"
    assert "Sl.#" in page and "Request Raised on" in page
    r = c.post("/requisitions", data={"title": "TEST Draft Role", "department": "Ops", "budget_min": "5 LPA",
                                      "budget_max": "7 LPA", "contract_name": "C-Draft", "remarks": "hello",
                                      "min_exp": "1", "max_exp": "2", "headcount": "1"}, follow_redirects=False)
    did = int(r.headers["location"].split("/requisitions/")[1].split("?")[0])
    d = db.one("SELECT * FROM requisitions WHERE id=?", (did,))
    assert d["jrf_no"] == f"JRF-{did}", "a new requisition is a draft JRF with its number"
    assert d["status"] == "submitted" and d["budget_min"] == "5 LPA" and d["contract_name"] == "C-Draft" and d["remarks"] == "hello"
    assert not wf.chain("jrf", did), "a draft starts no approval"
    assert "Draft – with HR" in c.get("/requisitions").text, "a new requisition is at once a JRF draft with HR"

    # HR edits every field (incl. headcount, justification, department); saving keeps it a draft
    r = c.post(f"/requisitions/{did}/jrf", data={"title": "TEST Draft Role 2", "role_type": "MIT", "action": "save",
                                                  "jd_text": "x", "mpp_code": "M-1", "headcount": "3",
                                                  "justification": "new project", "department": "Delivery"},
               follow_redirects=False)
    d = db.one("SELECT * FROM requisitions WHERE id=?", (did,))
    assert d["status"] == "submitted" and not wf.chain("jrf", did)
    assert d["title"] == "TEST Draft Role 2" and d["headcount"] == 3 and d["justification"] == "new project"         and d["department"] == "Delivery"
    assert 'name="headcount"' in c.get(f"/requisitions/{did}").text

    # the form shows the new fields
    page = c.get(f"/requisitions/{rid}").text
    for label in ("Pay Band", "Contract Name", "PO#", "MIT Delivery Head", "Notice Period Buy Out", "Niche / Non Niche"):
        assert label in page, label

    r = c.post(f"/requisitions/{rid}/jrf", data=form, follow_redirects=False); assert r.status_code == 303
    row = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    for k in jrf_fields.EXTRA_KEYS:
        if k in form:
            assert row[k] == form[k], (k, row[k])
    assert row["jrf_no"] in ("", None), "JRF No only given when raised"

    # raise → JRF No assigned, chain starts, packet carries the details
    r = c.post(f"/requisitions/{rid}/jrf", data={**form, "action": "submit"}, follow_redirects=False)
    assert r.status_code == 303 and "err=" not in r.headers["location"], r.headers["location"]
    row = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    assert row["jrf_no"] == f"JRF-{rid}" and row["status"] == "jrf_pending"
    p = wf.approval_packet("jrf", rid, show_ctc=True)
    assert p["jrf_no"] == f"JRF-{rid}" and p["jrf"]["PO#"] == "PO-778" and p["jrf"]["Joining Bonus"] == "50000"
    text = wf.packet_text(p)
    assert "JRF No: JRF-" in text and "Contract Name: Contract Alpha" in text and "Pay Band: B3" in text
    hidden = wf.approval_packet("jrf", rid, show_ctc=False)
    assert "Pay Band" not in hidden["jrf"] and "Joining Bonus" not in hidden["jrf"] and hidden["jrf"]["Team"] == "Data"
    # every JRF field goes to the approvers (all levels), '-' when empty, plus the JD
    for label in ("Position Title", "Department", "Grade", "Onsite SPOC", "MPP Code (Mobily Only)", "Years of Experience",
                  "Budget for the position", "Role type", "Headcount", "Nice-to-have Skills", "Justification", "Remarks"):
        assert label in p["jrf"], label
        assert f"{label}: " in text, label
    if "jd_text" in form and form["jd_text"]:
        assert "Job description:" in text
    assert all(v != "" for v in p["jrf"].values()), "empty fields show '-'"
    hr_user = db.one("SELECT id FROM users WHERE role='HR'")
    c.cookies.set("uid", str(hr_user["id"]))
    page = c.get("/approvals").text
    assert "Onsite SPOC" in page and "MIT Delivery Head" in page, "the Approvals page shows the whole JRF"

    # read-only JRF page shows them
    page = c.get(f"/requisitions/{rid}").text
    assert "Contract Alpha" in page and f"JRF-{rid}" in page and "Up to 30 days" in page

    # list + CSV tracker in the sheet's order
    assert f"JRF-{rid}" in c.get("/requisitions").text
    r = c.get("/requisitions/tracker.csv"); assert r.status_code == 200 and "text/csv" in r.headers["content-type"]
    rows = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
    head = rows[0]
    assert head[0] == "Sl.#" and head[1] == "Request Raised on" and head[-1] == "Remarks" and len(head) == 35, head
    rec = dict(zip(head, [x for x in rows if x and x[3] == f"JRF-{rid}"][0]))
    assert rec["Position Title"] == "TEST Data Engineer" and rec["MPP Code (Mobily Only)"] == "MPP-T-1"
    assert rec["Years of Experience"] and rec["Budget for the position"] == "10 LPA – 14 LPA"
    assert rec["Notice period buy out"] == "Up to 30 days" and rec["Requestor"] == "Rana Requestor"
    assert rec["Status"] == "Waiting for approval"

    # a user without CTC access gets the sheet with pay columns blank
    pan = db.one("SELECT * FROM users WHERE role='PANEL'")
    if pan:
        c.cookies.set("uid", str(pan["id"]))
        rows = list(csv.reader(io.StringIO(c.get("/requisitions/tracker.csv").text.lstrip("﻿"))))
        rec = dict(zip(rows[0], [x for x in rows if x and x[3] == f"JRF-{rid}"][0]))
        assert rec["Pay Band"] == "" and rec["Joining Bonus"] == "" and rec["Contract Name"] == "Contract Alpha"
print("JRF fields OK")
