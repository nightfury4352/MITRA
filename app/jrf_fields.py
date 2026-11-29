"""The company's JRF (Job Requisition Form) columns, in the order of the JRF tracker sheet.

One list drives the database columns, the HR form, the JRF page, the approval packet (approvers / Teams) and
the CSV tracker download. Columns that already existed in MITRA are mapped to their existing fields.
`money=True` fields are pay details: they are only shown where CTC may be shown (approvers, HR, Finance, CEO).
"""

YES_NO = ["", "Yes", "No"]
SOURCING = ["Mobily Infotech careers website", "Vendor", "Employee referral", "LinkedIn"]   # first = default (owner, 29 Nov 2026)
DEFAULT_SOURCING = SOURCING[0]

# key, label, kind, options, money, help
EXTRA_FIELDS = [
    ("jrf_no", "JRF No", "text", None, False, "Leave empty to use JRF-<number>"),
    ("pay_band", "Pay Band", "text", None, True, ""),
    ("requestor", "Requestor", "text", None, False, "Who asked for the position"),
    ("contract_name", "Contract Name", "text", None, False, ""),
    ("po_number", "PO#", "text", None, False, ""),
    ("cost_centre", "Project / Cost Centre", "text", None, False, ""),
    ("employment_type", "Employment Type", "select", ["", "Permanent", "Contract", "Temporary", "Consultant", "Intern"], False, ""),
    ("billable", "Billable", "select", YES_NO, False, ""),
    ("grade", "Grade", "text", None, False, ""),
    ("position_budgeted", "Position Budgeted", "select", YES_NO, False, ""),
    ("onsite_spoc", "Onsite SPOC", "text", None, False, ""),
    ("mit_position_code", "MIT Position Code", "text", None, False, ""),
    ("delivery_head", "MIT Delivery Head", "text", None, False, ""),
    ("team", "Team", "text", None, False, ""),
    ("new_or_replacement", "New / Replacement", "select", ["", "New", "Replacement"], False, ""),
    ("sourcing_details", "Sourcing Details", "select", SOURCING, False,
     "Vendor → the job is posted only on the vendor portal; anything else → only the Mobily Infotech careers website"),
    ("role", "Role", "text", None, False, ""),
    ("niche", "Niche / Non Niche", "select", ["", "Niche", "Non Niche"], False, ""),
    ("bonus_variable", "Bonus / Variable Pay", "text", None, True, ""),
    ("referral_bonus", "Referral Bonus", "text", None, True, ""),
    ("joining_bonus", "Joining Bonus", "text", None, True, ""),
    ("relocation_allowance", "Relocation Allowance", "text", None, True, ""),
    ("accommodation", "Accommodation", "text", None, True, ""),
    ("notice_buyout", "Notice Period Buy Out", "text", None, True, ""),
    ("remarks", "Remarks", "textarea", None, False, ""),
]
EXTRA_KEYS = [f[0] for f in EXTRA_FIELDS]
MONEY_KEYS = {f[0] for f in EXTRA_FIELDS if f[4]}
LABELS = {f[0]: f[1] for f in EXTRA_FIELDS}
NEW_COLUMNS = [(k, "TEXT") for k in EXTRA_KEYS]

# form sections on the JRF page: (heading, keys)
SECTIONS = [
    ("Position", ["jrf_no", "requestor", "role", "grade", "team", "new_or_replacement", "niche", "employment_type"]),
    ("Contract & cost", ["contract_name", "po_number", "cost_centre", "billable", "position_budgeted", "mit_position_code"]),
    ("People", ["onsite_spoc", "delivery_head", "sourcing_details"]),
    ("Pay & benefits", ["pay_band", "bonus_variable", "referral_bonus", "joining_bonus", "relocation_allowance",
                        "accommodation", "notice_buyout"]),
]


# The JRF form in the order of the company sheet. Built-in fields (title, department, …) sit where the sheet has them.
# Sl.#, Request Raised on and Status are filled by MITRA. "exp" / "budget" are min–max pairs.
CORE = {
    "title": ("Position Title *", "text", None, "e.g. SCM Functional Consultant"),
    "department": ("Department", "text", None, ""),
    "mpp_code": ("MPP Code (Mobily Only)", "text", None, "Needed before the JRF is raised"),
    "location": ("Work Location", "text", None, "e.g. Bengaluru / Riyadh"),
    "must_have_skills": ("Mandatory Skills", "text", None, "comma separated"),
    "experience": ("Years of Experience", "exp", None, ""),
    "budget": ("Budget for the Position", "budget", None, ""),
}
FORM_ORDER = ["jrf_no", "title", "pay_band", "requestor", "contract_name", "po_number", "cost_centre", "department",
              "employment_type", "billable", "grade", "position_budgeted", "onsite_spoc", "mit_position_code",
              "mpp_code", "delivery_head", "team", "location", "new_or_replacement", "sourcing_details", "role", "niche",
              "must_have_skills", "experience", "budget", "bonus_variable", "referral_bonus", "joining_bonus",
              "relocation_allowance", "accommodation", "notice_buyout", "remarks"]


def form_fields():
    """[{key, label, kind, options, help}] in the sheet's order (Sl.#, Raised on and Status are automatic)."""
    extra = {f[0]: f for f in EXTRA_FIELDS}
    out = []
    for k in FORM_ORDER:
        if k in CORE:
            lab, kind, opts, hlp = CORE[k]
        else:
            _, lab, kind, opts, _, hlp = extra[k]
        out.append({"key": k, "label": lab, "kind": kind, "options": opts, "help": hlp})
    return out


STATUS_LABELS = {"draft": "Draft", "submitted": "Draft – with HR", "jrf_pending": "Waiting for approval",
                 "approved": "Approved", "rejected": "Rejected", "closed": "Closed"}


def status_label(s):
    return STATUS_LABELS.get(s or "draft", (s or "").replace("_", " "))


def ensure_no(rid):
    """Every requisition is a JRF draft from the start: give it its JRF No (JRF-<id>) unless one was typed."""
    from . import db
    r = db.one("SELECT jrf_no FROM requisitions WHERE id=?", (rid,))
    if r is not None and not (r["jrf_no"] or "").strip():
        db.update("requisitions", rid, {"jrf_no": f"JRF-{rid}"})


def jrf_no(r):
    return (r.get("jrf_no") or "").strip() or f"JRF-{r['id']}"


def budget(r):
    return " – ".join(x for x in (r.get("budget_min"), r.get("budget_max")) if x)


# The JRF tracker sheet, column by column (label, value function)
TRACKER_COLUMNS = [
    ("Sl.#", None),
    ("Request Raised on", lambda r: (r.get("created_at") or "")[:10]),
    ("Status", lambda r: status_label(r.get("status"))),
    ("JRF No", jrf_no),
    ("Position Title", lambda r: r.get("title")),
    ("Pay Band", lambda r: r.get("pay_band")),
    ("Requestor", lambda r: r.get("requestor") or r.get("hod_name")),
    ("Contract Name", lambda r: r.get("contract_name")),
    ("PO#", lambda r: r.get("po_number")),
    ("Project /Cost Centre", lambda r: r.get("cost_centre")),
    ("Department", lambda r: r.get("department")),
    ("Employment Type", lambda r: r.get("employment_type")),
    ("Billable", lambda r: r.get("billable")),
    ("Grade", lambda r: r.get("grade")),
    ("Position Budgeted", lambda r: r.get("position_budgeted")),
    ("Onsite SPOC", lambda r: r.get("onsite_spoc")),
    ("MIT Position Code", lambda r: r.get("mit_position_code")),
    ("MPP Code (Mobily Only)", lambda r: r.get("mpp_code")),
    ("MIT Delivery Head", lambda r: r.get("delivery_head")),
    ("Team", lambda r: r.get("team")),
    ("Work Location", lambda r: r.get("location")),
    ("New/ Replacement", lambda r: r.get("new_or_replacement")),
    ("Sourcing Details", lambda r: r.get("sourcing_details")),
    ("Role", lambda r: r.get("role")),
    ("Niche/Non Niche", lambda r: r.get("niche")),
    ("Mandatory Skills", lambda r: r.get("must_have_skills")),
    ("Years of Experience", lambda r: _exp(r)),
    ("Budget for the position", budget),
    ("Bonus/ Variable Pay", lambda r: r.get("bonus_variable")),
    ("Referral Bonus", lambda r: r.get("referral_bonus")),
    ("Joining Bonus", lambda r: r.get("joining_bonus")),
    ("Relocation Allowance", lambda r: r.get("relocation_allowance")),
    ("Accommodation", lambda r: r.get("accommodation")),
    ("Notice period buy out", lambda r: r.get("notice_buyout")),
    ("Remarks", lambda r: r.get("remarks")),
]
TRACKER_MONEY = {"Pay Band", "Budget for the position", "Bonus/ Variable Pay", "Referral Bonus", "Joining Bonus",
                 "Relocation Allowance", "Accommodation", "Notice period buy out"}


def _exp(r):
    from . import db
    return db.exp_range(r.get("min_exp"), r.get("max_exp"))


def approval_fields(r, show_money=True):
    """Every JRF field for the approvers (all three levels), in the sheet's order, plus the requisition's own fields.
    Empty fields show '-' so approvers see the whole form. Pay fields only with show_money."""
    rows = []
    for label, fn in TRACKER_COLUMNS:
        if fn is None or label == "Remarks" or (label in TRACKER_MONEY and not show_money):
            continue
        rows.append((label, fn(r)))
    rows += [("Role type", {"ONSITE": "Onsite role", "MIT": "MIT role", "CONTRACT": "Contract role"}.get(
                 r.get("role_type") or "", r.get("role_type"))),
             ("Headcount", r.get("headcount")), ("Nice-to-have Skills", r.get("nice_to_have_skills")),
             ("Justification", r.get("justification")), ("Remarks", r.get("remarks"))]
    return [(k, "-" if v in (None, "") else str(v)) for k, v in rows]


def tracker_rows(rows, show_money=True):
    out = []
    for i, r in enumerate(rows, 1):
        row = {}
        for label, fn in TRACKER_COLUMNS:
            if label in TRACKER_MONEY and not show_money:
                row[label] = ""
            else:
                v = i if fn is None else fn(r)
                row[label] = "" if v is None else str(v)
        out.append(row)
    return out


def from_form(form):
    """Pick the JRF extra fields out of a submitted form (strings, trimmed)."""
    return {k: str(form.get(k, "") or "").strip() for k in EXTRA_KEYS if k in form}
