"""Users & access: who may do what (web portal and Copilot API).

Each person has a role (default permissions, PERMISSIONS below) plus optional exceptions from the access sheet:
  departments          only see / act on jobs of these departments (blank = all)
  approval_limit_lpa   Finance: RFAs up to this CTC (in LPA) are final after Finance — the CEO level is skipped
  can_see_ctc          override the role default for seeing salary fields
  extra_permissions    grant individual permissions (keys below)
  removed_permissions  take individual permissions away
  backup_email         gets this person's approval notices too (leave / absence)
  active               0 = no access at all (web identity and Copilot)
  entra_id             Microsoft Entra object ID of the Teams user; when stored, Copilot calls must carry the same ID

The sheet (CSV or Excel) is imported in Settings → Users & access: preview first, then apply.
"""
import csv
import io
import json
import re

from . import db

ROLES = ["HOD", "HR", "FINANCE", "CEO", "RECRUITER", "PANEL", "ADMIN"]
ALL = set(ROLES)

# key: (label, roles that have it by default, scope note shown in the docs)
PERMISSIONS = {
    "briefing": ("Briefing — “what's on my plate”", ALL, "HOD: own departments · Panel: own interviews"),
    "view_pipeline": ("See jobs and candidates", {"HOD", "RECRUITER", "HR", "FINANCE", "CEO", "ADMIN"}, "HOD: own departments"),
    "raise_requisition": ("Raise a requisition", {"HOD", "HR", "ADMIN"}, ""),
    "publish_job": ("Publish a job (LinkedIn post + review)", {"HR", "ADMIN"}, ""),
    "source_candidates": ("Find candidates online", {"RECRUITER", "HR", "ADMIN"}, ""),
    "reach_out": ("Reach out to candidates (single or bulk)", {"RECRUITER", "HR", "ADMIN"}, ""),
    "chase_no_reply": ("Chase candidates who haven't replied", {"RECRUITER", "HR", "ADMIN"}, ""),
    "schedule_interviews": ("Schedule interviews", {"RECRUITER", "HR", "ADMIN"}, ""),
    "update_stage": ("Shortlist, hold or reject", {"RECRUITER", "HR", "ADMIN"}, ""),
    "record_interview_result": ("Record an interview result", {"HOD", "RECRUITER", "HR", "PANEL", "ADMIN"},
                                "HOD: own departments · Panel: own interviews"),
    "selection_terms": ("Record selection terms (CTC, designation, joining)", {"HR", "ADMIN"}, ""),
    "decide_approval": ("Approve / reject (own level only)", {"HR", "FINANCE", "CEO", "PANEL", "ADMIN"},
                        "Finance: RFAs up to the approval limit are final"),
    "see_ctc": ("See salary (current / expected / agreed CTC)", {"HOD", "RECRUITER", "HR", "FINANCE", "CEO", "ADMIN"}, ""),
}

COLUMNS = ["name", "email", "entra_object_id", "role", "departments", "approval_limit_lpa", "can_see_ctc",
           "extra_permissions", "removed_permissions", "backup_approver_email", "active"]

USER_COLUMNS = {"entra_id": "TEXT", "departments": "TEXT", "approval_limit_lpa": "REAL", "can_see_ctc": "INTEGER",
                "extra_permissions": "TEXT", "removed_permissions": "TEXT", "backup_email": "TEXT",
                "active": "INTEGER DEFAULT 1", "updated_at": "TEXT"}


def init():
    with db.tx() as c:
        have = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
        for name, ddl in USER_COLUMNS.items():
            if name not in have:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")


# ================================================================ checks
def _list(text):
    return [x.strip() for x in re.split(r"[,;\n]+", text or "") if x.strip()]


def permissions(u):
    if not u or not is_active(u):
        return set()
    if u["role"] == "ADMIN":
        return set(PERMISSIONS)
    perms = {k for k, (_, roles, _) in PERMISSIONS.items() if u["role"] in roles}
    perms |= {p for p in _list(u.get("extra_permissions")) if p in PERMISSIONS}
    perms -= set(_list(u.get("removed_permissions")))
    if u.get("can_see_ctc") is not None:
        perms = (perms | {"see_ctc"}) if int(u["can_see_ctc"]) else (perms - {"see_ctc"})
    return perms


def can(u, perm):
    return perm in permissions(u)


def is_active(u):
    return u is not None and (u.get("active") is None or int(u["active"]) == 1)


def departments(u):
    """Lower-case department names the person is limited to; [] = all."""
    return [d.lower() for d in _list(u.get("departments"))] if u else []


def dept_ok(u, department):
    ds = departments(u)
    return not ds or (department or "").strip().lower() in ds


def dept_sql(u, column="j.department"):
    """SQL fragment + params limiting rows to the person's departments."""
    ds = departments(u)
    if not ds:
        return "", []
    return f" AND lower(COALESCE({column},'')) IN ({','.join('?' * len(ds))})", ds


def ctc_lpa(text):
    """'18 LPA' / '18L' / '18,00,000' / '1800000' / '18.5' → 18.0 (lakhs per annum); None if unreadable."""
    t = (text or "").lower().replace(",", "").strip()
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if not m:
        return None
    v = float(m.group(1))
    if "cr" in t:
        return v * 100
    if v >= 10000:          # rupees
        return round(v / 100000, 2)
    return v


def find_identity(email, entra_id=None):
    """(user, problem) for a Copilot caller: active user with this email; the Entra ID must match when stored,
    and is remembered the first time it is seen."""
    email = (email or "").strip().lower()
    u = db.one("SELECT * FROM users WHERE lower(email)=?", (email,)) if email else None
    if not u:
        return None, "unknown_user"
    if not is_active(u):
        return None, "inactive"
    entra_id = (entra_id or "").strip().lower()
    if u.get("entra_id"):
        if not entra_id or entra_id != u["entra_id"].lower():
            return None, "id_mismatch"
    elif entra_id:
        db.update("users", u["id"], {"entra_id": entra_id, "updated_at": db.now()})
        db.log("system", 0, "entra_id_linked", u["email"], "Copilot")
        u = dict(u, entra_id=entra_id)
    return u, None


def approvers(role):
    """Active people who hold an approval role, with their backups (for Teams notices)."""
    out = []
    for u in db.query("SELECT * FROM users WHERE role=? ORDER BY id", (role,)):
        if is_active(u) and can(u, "decide_approval"):
            out.append({"name": u["name"], "email": u["email"], "entra_id": u.get("entra_id"),
                        "backup_email": u.get("backup_email"), "approval_limit_lpa": u.get("approval_limit_lpa")})
    return out


def matrix():
    """Rows for the docs/settings pages: (key, label, scope, {role: bool})."""
    return [(k, lab, note, {r: (r == "ADMIN" or r in roles) for r in ROLES}) for k, (lab, roles, note) in PERMISSIONS.items()]


# ================================================================ access sheet import
def template_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    w.writerow(["Priya Nair", "priya.nair@yourcompany.com", "", "FINANCE", "", "25", "yes", "", "", "ravi.k@yourcompany.com", "yes"])
    w.writerow(["Arun Menon", "arun.menon@yourcompany.com", "", "HOD", "Technology", "", "", "", "", "", "yes"])
    w.writerow(["Panel Member", "panel.member@yourcompany.com", "", "PANEL", "Technology", "", "no", "", "", "", "yes"])
    return buf.getvalue()


def _rows_from_file(filename, data):
    if (filename or "").lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
        rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
    else:
        text = data.decode("utf-8-sig", errors="replace")
        rows = [[v.strip() for v in r] for r in csv.reader(io.StringIO(text))]
    rows = [r for r in rows if any(r)]
    if not rows:
        raise ValueError("The file is empty.")
    head = [re.sub(r"[^a-z_]", "", h.lower().replace(" ", "_")) for h in rows[0]]
    alias = {"entra_id": "entra_object_id", "object_id": "entra_object_id", "backup_email": "backup_approver_email",
             "backup_approver": "backup_approver_email", "approval_limit": "approval_limit_lpa", "work_email": "email",
             "upn": "email", "extra_perms": "extra_permissions", "removed_perms": "removed_permissions"}
    head = [alias.get(h, h) for h in head]
    if "email" not in head or "role" not in head:
        raise ValueError("The sheet needs at least the columns 'email' and 'role' (download the template).")
    return [dict(zip(head, r + [""] * (len(head) - len(r)))) for r in rows[1:]]


def _yes(v):
    v = (v or "").strip().lower()
    if v in ("yes", "y", "true", "1"):
        return 1
    if v in ("no", "n", "false", "0"):
        return 0
    return None


def parse_sheet(filename, data):
    """→ {"rows": [{email, action, changes, record, errors}], "errors": n}. Nothing is written."""
    plan, seen = [], set()
    for i, r in enumerate(_rows_from_file(filename, data), start=2):
        errs = []
        email = (r.get("email") or "").strip().lower()
        role = (r.get("role") or "").strip().upper()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            errs.append("email is missing or not valid")
        if email in seen:
            errs.append("email appears twice in the sheet")
        seen.add(email)
        if role not in ROLES:
            errs.append(f"role must be one of {', '.join(ROLES)}")
        bad = [p for p in _list(r.get("extra_permissions")) + _list(r.get("removed_permissions")) if p not in PERMISSIONS]
        if bad:
            errs.append("unknown permission(s): " + ", ".join(bad))
        limit = (r.get("approval_limit_lpa") or "").strip()
        if limit and ctc_lpa(limit) is None:
            errs.append("approval_limit_lpa must be a number (lakhs)")
        backup = (r.get("backup_approver_email") or "").strip().lower()
        if backup and "@" not in backup:
            errs.append("backup_approver_email is not an email")
        active = _yes(r.get("active"))
        record = {"name": (r.get("name") or "").strip() or email.split("@")[0].replace(".", " ").title(),
                  "email": email, "role": role, "entra_id": (r.get("entra_object_id") or "").strip().lower() or None,
                  "departments": ", ".join(_list(r.get("departments"))) or None,
                  "approval_limit_lpa": ctc_lpa(limit) if limit else None,
                  "can_see_ctc": _yes(r.get("can_see_ctc")),
                  "extra_permissions": ", ".join(_list(r.get("extra_permissions"))) or None,
                  "removed_permissions": ", ".join(_list(r.get("removed_permissions"))) or None,
                  "backup_email": backup or None, "active": 1 if active is None else active}
        cur = db.one("SELECT * FROM users WHERE lower(email)=?", (email,)) if email else None
        if cur and not record["entra_id"]:
            record["entra_id"] = cur.get("entra_id")  # blank in the sheet keeps the ID linked from Teams
        changes = []
        if cur:
            for k, v in record.items():
                old = cur.get(k)
                if (old if old not in ("",) else None) != v and not (k == "active" and (old is None and v == 1)):
                    changes.append(f"{k}: {old if old not in (None, '') else '—'} → {v if v not in (None, '') else '—'}")
        action = "error" if errs else ("new" if not cur else ("change" if changes else "same"))
        if not errs and cur and record["active"] == 0 and is_active(cur):
            action = "deactivate"
        plan.append({"line": i, "email": email, "name": record["name"], "role": role, "action": action,
                     "changes": changes, "errors": errs, "record": record})
    return {"rows": plan, "errors": sum(1 for p in plan if p["errors"]),
            "counts": {a: sum(1 for p in plan if p["action"] == a) for a in ("new", "change", "deactivate", "same", "error")}}


def apply_plan(plan, actor):
    if plan["errors"]:
        raise ValueError("Fix the rows with errors first, then upload again.")
    n = 0
    for p in plan["rows"]:
        rec = dict(p["record"], updated_at=db.now())
        cur = db.one("SELECT id FROM users WHERE lower(email)=?", (p["email"],))
        if p["action"] == "same":
            continue
        if cur:
            db.update("users", cur["id"], rec)
        else:
            db.insert("users", rec)
        db.log("system", 0, f"user_{p['action']}", f"{p['email']} ({p['role']})", actor)
        n += 1
    return n


def save_pending(plan):
    db.set_setting("users_import_pending", json.dumps(plan))


def pending():
    try:
        return json.loads(db.get_setting("users_import_pending", "") or "null")
    except Exception:
        return None
