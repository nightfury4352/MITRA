"""The company's RFA (Request for Approval) form — "RFA - format.xlsx" (owner, 27 Nov 2026).

One list drives the RFA form in the portal, the prefill from MITRA's data, the approval packet (portal + Teams, all
three levels: HR head → Finance head → CEO) and the edits approvers make while the RFA is in approval.
Values are stored as JSON in `rfas.form_json`; the four columns MITRA already used (proposed_ctc, designation,
joining date, justification) are kept in step.
"""
import json
import re
from datetime import datetime

from . import db

SOURCES = ["", "Vendor", "Emp. Referral", "MIT Sourcing", "Onsite Reference"]
GRADES = ["", "A III", "A IV", "B I", "B II", "B III", "B IV", "C I", "C II", "C III", "C IV"]
YES_NO = ["", "Yes", "No"]

# (section, [(key, label, kind, options, money)])
SECTIONS = [
    ("Section I - Candidate Information", [
        ("rfa_no", "RFA #", "text", None, False),
        ("marital_status", "Married / Unmarried", "select", ["", "Married", "Unmarried"], False),
        ("candidate_name", "Candidate Name", "text", None, False),
        ("current_company", "Current Company", "text", None, False),
        ("total_rel_exp", "Total / Rel. Exp", "text", None, False),
        ("current_designation", "Current Designation", "text", None, False),
        ("qualification", "Qualification", "text", None, False),
        ("location", "Location", "text", None, False),
        ("source", "Source", "select", SOURCES, False),
        ("recruiter", "Recruiter", "text", None, False),
    ]),
    ("Section II - Department Information", [
        ("department", "Department", "text", None, False),
        ("team", "Team", "text", None, False),
        ("mit_dh", "MIT DH", "text", None, False),
        ("onsite_sponsor", "Onsite Sponsor", "text", None, False),
        ("mpp_code", "MPP Position Code", "text", None, False),
        ("jrf_approval_date", "JRF Approval Date", "date", None, False),
        ("mit_position_code", "MIT Position Code", "text", None, False),
        ("mit_position_status", "MIT Position Approval Status", "text", None, False),
        ("new_replacement", "New / Replacement", "select", ["", "New", "Replacement"], False),
        ("replacement_info", "Replacement Emp. Information", "text", None, False),
    ]),
    ("Section III - Position Approved to Joining Dates", [
        ("position_approved_date", "Position Code Approved Date", "date", None, False),
        ("interview_date", "Interview Date", "date", None, False),
        ("sourcing_date", "Sourcing Date", "date", None, False),
        ("selection_date", "Selection Date", "date", None, False),
        ("offer_date", "Offer Date", "date", None, False),
        ("joined_date", "Joined Date", "date", None, False),
        ("expected_joining_date", "Expected Joining Date", "date", None, False),
    ]),
    ("Section IV - Interviewer Information", [
        ("l1_interviewer", "Level 1 - Int. Name", "text", None, False),
        ("l1_score", "Level 1 - Overall Score", "text", None, False),
        ("l2_interviewer", "Level 2 - Int. Name", "text", None, False),
        ("l2_score", "Level 2 - Overall Score", "text", None, False),
        ("l3_dh", "Level 3 - DH. Name", "text", None, False),
        ("l3_score", "Level 3 - Overall Score", "text", None, False),
    ]),
    ("Section V - Compensation Details", [
        ("budget_sar_pm", "Approved Budget SAR PM", "text", None, True),
        ("budget_inr_pa", "Approved Budget INR P.A", "text", None, True),
        ("current_fixed_ctc", "Current Fixed CTC", "text", None, True),
        ("budget_utilised_pct", "Budget Utilised %", "text", None, True),
        ("proposed_fixed_ctc", "Proposed Fixed CTC *", "text", None, True),
        ("hike_pct", "% Of Hike", "text", None, True),
        ("current_variable", "Current Variable Pay", "text", None, True),
        ("proposed_variable", "Proposed Variable Pay - Based on Individual & Company Performance", "text", None, True),
        ("proposed_designation", "Proposed Designation", "text", None, False),
        ("proposed_grade", "Proposed Grade", "select", GRADES, False),
        ("project", "Project", "text", None, False),
        ("billed_application", "Billed Application", "text", None, False),
        ("billing_details", "Billing Details", "text", None, False),
        ("billable_status", "Billable Status", "select", YES_NO, False),
        ("relocation", "Relocation", "select", YES_NO, False),
        ("relocation_amount", "Relocation Amount Approx.", "text", None, True),
        ("joining_bonus", "Joining Bonus", "text", None, True),
        ("notice_buyback", "Notice buy Back", "text", None, True),
        ("sourcing_cost", "Sourcing Cost", "text", None, True),
        ("notice_period", "Notice Period", "text", None, False),
    ]),
    ("Section VI - Approver Details", [
        ("prepared_by", "Prepared By", "text", None, False),
        ("prepared_date", "Date", "date", None, False),
        ("justification", "Remarks / justification", "textarea", None, False),
    ]),
]
FIELDS = [f for _, fs in SECTIONS for f in fs]
KEYS = [f[0] for f in FIELDS]
LABELS = {f[0]: f[1] for f in FIELDS}
MONEY = {f[0] for f in FIELDS if f[4]}
NEW_COLUMNS = {"rfas": [("form_json", "TEXT"), ("edited_by", "TEXT"), ("edited_at", "TEXT")],
               "applications": [("preferred_interview_slot", "TEXT")]}


def init():
    with db.tx() as c:
        for table, cols in NEW_COLUMNS.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, ddl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    db._cols_cache.clear()


def _d(s):
    return (s or "")[:10]


def _num(text):
    from .access import ctc_lpa
    return ctc_lpa(text) if text else None


def computed(v):
    """Budget utilised % and % of hike, always worked out from the CTC fields when they can be read (so they stay
    right after anyone changes a CTC); left as typed when the CTC fields can't be read."""
    prop, cur, bud = _num(v.get("proposed_fixed_ctc")), _num(v.get("current_fixed_ctc")), _num(v.get("budget_inr_pa"))
    out = {}
    if prop and bud:
        out["budget_utilised_pct"] = f"{prop / bud * 100:.0f}%"
    if prop and cur:
        out["hike_pct"] = f"{(prop - cur) / cur * 100:.0f}%"
    return out


def prefill(aid, actor=""):
    """Every field MITRA can fill from the candidate, the job, the JRF, the interviews and the HR discussion."""
    a = db.one("""SELECT a.*, c.name, c.current_company, c.current_title, c.total_exp, c.location c_location, c.source,
                         j.title job_title, j.department job_dept, j.requisition_id
                  FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE a.id=?""",
                  (aid,))
    if not a:
        return {}
    r = db.one("SELECT * FROM requisitions WHERE id=?", (a["requisition_id"],)) if a["requisition_id"] else None
    r = r or {}
    hr = db.one("SELECT name FROM users WHERE id=?", (r.get("hr_id"),)) if r.get("hr_id") else None
    jrf_ok = db.one("SELECT MAX(decided_at) d FROM approvals WHERE entity_type='jrf' AND entity_id=? AND status='approved'",
                    (r.get("id"),))["d"] if r.get("id") else None
    ivs = {i["round"]: i for i in db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (aid,))}
    first_iv = min((i["scheduled_at"] for i in ivs.values() if i.get("scheduled_at")), default="")
    selected = db.one("""SELECT MIN(created_at) d FROM activity_log WHERE entity_type='application' AND entity_id=?
                         AND action='stage_changed' AND details LIKE '%HR Discussion%'""", (aid,))["d"]
    rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (aid,)) or {}
    src = (a.get("source") or "").lower()
    v = {
        "rfa_no": f"RFA-{rfa['id']}" if rfa.get("id") else f"RFA-A{aid}",
        "candidate_name": a["name"], "current_company": a.get("current_company") or "",
        "total_rel_exp": f"{a['total_exp']:g} yrs" if a.get("total_exp") else "",
        "current_designation": a.get("current_title") or "", "location": a.get("c_location") or a.get("preferred_location") or "",
        "source": "Emp. Referral" if "referr" in src else ("Vendor" if "vendor" in src else ("MIT Sourcing" if src else "")),
        "recruiter": (hr or {}).get("name") or actor,
        "department": r.get("department") or a.get("job_dept") or "", "team": r.get("team") or "",
        "mit_dh": r.get("delivery_head") or "", "onsite_sponsor": r.get("onsite_spoc") or "",
        "mpp_code": r.get("mpp_code") or "", "jrf_approval_date": _d(jrf_ok),
        "mit_position_code": r.get("mit_position_code") or "", "new_replacement": r.get("new_or_replacement") or "",
        "position_approved_date": _d(jrf_ok), "interview_date": _d(first_iv), "sourcing_date": _d(a.get("created_at")),
        "selection_date": _d(selected), "expected_joining_date": a.get("hr_joining_date") or "",
        "budget_inr_pa": r.get("budget_max") or r.get("budget_min") or "",
        "current_fixed_ctc": a.get("current_ctc") or "",
        "proposed_fixed_ctc": a.get("hr_ctc") or rfa.get("proposed_ctc") or a.get("expected_ctc") or "",
        "proposed_variable": r.get("bonus_variable") or "",
        "proposed_designation": a.get("hr_designation") or rfa.get("proposed_designation") or a.get("job_title") or "",
        "proposed_grade": r.get("grade") if r.get("grade") in GRADES else "",
        "project": r.get("cost_centre") or r.get("contract_name") or "", "billing_details": r.get("po_number") or "",
        "billable_status": r.get("billable") if r.get("billable") in YES_NO else "",
        "relocation_amount": r.get("relocation_allowance") or "", "joining_bonus": r.get("joining_bonus") or "",
        "notice_buyback": r.get("notice_buyout") or "",
        "notice_period": f"{a['notice_period_days']} days" if a.get("notice_period_days") is not None else "",
        "prepared_by": actor, "prepared_date": datetime.now().strftime("%Y-%m-%d"),
        "justification": rfa.get("justification") or "",
    }
    for rnd, key in ((1, "l1"), (2, "l2"), (3, "l3")):
        iv = ivs.get(rnd)
        if iv:
            v[f"{key}_interviewer" if rnd < 3 else "l3_dh"] = iv.get("panel_names") or iv.get("feedback_by") or ""
            v[f"{key}_score"] = f"{iv['rating']}/5" if iv.get("rating") else ""
    v.update(computed(v))
    return v


def values(aid, actor=""):
    """Saved form values (prefilled for empty fields)."""
    rfa = db.one("SELECT form_json FROM rfas WHERE application_id=?", (aid,)) or {}
    saved = {}
    try:
        saved = json.loads(rfa.get("form_json") or "{}")
    except Exception:
        pass
    base = prefill(aid, actor)
    return {k: (saved.get(k) if (saved.get(k) or "") != "" else base.get(k, "")) for k in KEYS}


def from_form(form):
    return {k: str(form.get(k) or "").strip()[:4000] for k in KEYS if k in form}


def save(aid, data, actor, during_approval=False):
    """Store the form (and keep proposed CTC / designation / joining date / justification in step)."""
    rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (aid,))
    old = {}
    try:
        old = json.loads((rfa or {}).get("form_json") or "{}")
    except Exception:
        pass
    merged = dict(old, **data)
    merged.update({k: v for k, v in computed(merged).items()})
    cols = {"form_json": json.dumps(merged, ensure_ascii=False), "proposed_ctc": merged.get("proposed_fixed_ctc", ""),
            "proposed_designation": merged.get("proposed_designation", ""),
            "proposed_joining_date": merged.get("expected_joining_date", ""), "justification": merged.get("justification", "")}
    if during_approval:
        cols.update(edited_by=actor, edited_at=db.now())
    if rfa:
        db.update("rfas", rfa["id"], cols)
    else:
        db.insert("rfas", dict(cols, application_id=aid, status="draft"))
    if during_approval:
        changed = [LABELS[k] for k in data if str(old.get(k, "")) != str(data[k])]
        db.log("application", aid, "rfa_edited_in_approval", ("Changed: " + ", ".join(changed)) if changed else "No changes", actor)
        return changed
    return []


def rows(aid, show_money=True):
    """(section, [(label, value)]) for the approval packet / Teams card / approver view."""
    v = values(aid)
    out = []
    for sec, fs in SECTIONS:
        items = [(lab, v.get(k) or "-") for k, lab, _, _, money in fs if show_money or not money]
        out.append((sec, items))
    return out


def text(aid, show_money=True):
    lines = []
    for sec, items in rows(aid, show_money):
        lines.append(f"— {sec} —")
        lines += [f"{lab}: {val}" for lab, val in items]
    return "\n".join(lines)
