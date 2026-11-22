"""Workflow + multi-level approval engine."""
from . import db, flows

APPROVAL_CHAINS = {
    "jrf": ["HR", "FINANCE", "CEO"],
    "job_post": ["HR"],
    "candidate_hr": ["HR"],
    "panel": ["PANEL"],
    "rfa": ["HR", "FINANCE", "CEO"],
}

APPROVAL_LABELS = {
    "jrf": "JRF approval",
    "job_post": "Job post review (LinkedIn)",
    "candidate_hr": "HR approval to proceed",
    "panel": "Panel profile review",
    "rfa": "RFA (offer approval)",
}

STAGES = [
    ("new", "New"),
    ("ranked", "Ranked"),
    ("shortlisted", "Shortlisted"),
    ("contacted", "Contacted"),
    ("responded", "Responded"),
    ("hr_approval", "HR Approval"),
    ("screening", "Screening"),
    ("panel_review", "Panel Review"),
    ("interview_1", "Interview R1"),
    ("interview_2", "Interview R2"),
    ("interview_3", "Interview R3"),
    ("hr_discussion", "HR Discussion & Docs"),
    ("rfa", "RFA Approval"),
    ("offer", "Offer Released"),
    ("onboarded", "Onboarded"),
    ("on_hold", "On Hold"),
    ("rejected", "Rejected"),
    ("withdrawn", "Withdrawn"),
]
STAGE_LABEL = dict(STAGES)
ACTIVE_STAGES = [s for s, _ in STAGES if s not in ("on_hold", "rejected", "withdrawn")]

ROLE_LABELS = {"HOD": "Head of Department", "HR": "HR", "FINANCE": "Finance", "CEO": "CEO",
               "RECRUITER": "Recruiter", "PANEL": "Interview Panel", "ADMIN": "Admin"}


# ---------------------------------------------------------------- approvals
def start_chain(entity_type, entity_id, actor="system"):
    """(Re)create the approval chain for an entity; first level becomes pending."""
    # previous decisions stay in activity_log; the approvals table holds the current run only
    db.execute("DELETE FROM approvals WHERE entity_type = ? AND entity_id = ?", (entity_type, entity_id))
    roles = APPROVAL_CHAINS[entity_type]
    for i, role in enumerate(roles, start=1):
        db.insert("approvals", {"entity_type": entity_type, "entity_id": entity_id, "level": i,
                                "approver_role": role, "status": "pending" if i == 1 else "waiting",
                                "pending_since": db.now() if i == 1 else None})
    db.log(entity_type, entity_id, "approval_started", f"Chain: {' -> '.join(roles)}", actor)
    _notify_pending(entity_type, entity_id)


def chain(entity_type, entity_id):
    return db.query("SELECT * FROM approvals WHERE entity_type = ? AND entity_id = ? ORDER BY level",
                    (entity_type, entity_id))


def chain_status(entity_type, entity_id):
    rows = chain(entity_type, entity_id)
    if not rows:
        return "none"
    if any(r["status"] == "rejected" for r in rows):
        return "rejected"
    if all(r["status"] in ("approved", "skipped") for r in rows):
        return "approved"
    return "pending"


def pending_for_role(role):
    if role == "ADMIN":
        return db.query("SELECT * FROM approvals WHERE status = 'pending' ORDER BY created_at")
    return db.query("SELECT * FROM approvals WHERE status = 'pending' AND approver_role = ? "
                    "ORDER BY created_at", (role,))


def within_limit(ap, approver):
    """Finance approving an RFA whose CTC is within that person's approval limit → the chain can finish there."""
    if not approver or ap["entity_type"] != "rfa" or ap["approver_role"] != "FINANCE":
        return None
    limit = approver.get("approval_limit_lpa")
    if not limit:
        return None
    from .access import ctc_lpa
    rfa = db.one("SELECT proposed_ctc FROM rfas WHERE application_id=?", (ap["entity_id"],))
    lpa = ctc_lpa(rfa["proposed_ctc"]) if rfa else None
    return (lpa, float(limit)) if lpa is not None and lpa <= float(limit) else None


def decide(approval_id, decision, comments, actor_name, actor_role, approver=None):
    """approver: the deciding user's row (optional) — used for Finance approval limits."""
    ap = db.one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    if not ap or ap["status"] != "pending":
        raise ValueError("This approval is not pending.")
    if actor_role not in (ap["approver_role"], "ADMIN"):
        raise PermissionError(f"Only {ap['approver_role']} can decide this level.")
    status = "approved" if decision == "approve" else "rejected"
    db.update("approvals", approval_id, {"status": status, "comments": comments,
                                         "decided_by": f"{actor_name} ({actor_role})", "decided_at": db.now()})
    et, eid = ap["entity_type"], ap["entity_id"]
    db.log(et, eid, f"level_{ap['level']}_{status}", comments or "", actor_name)
    if status == "rejected":
        db.execute("UPDATE approvals SET status='skipped' WHERE entity_type=? AND entity_id=? AND status='waiting'",
                   (et, eid))
        _on_chain_done(et, eid, approved=False, actor=actor_name, comments=comments)
        return
    lim = within_limit(ap, approver)
    if lim:
        db.execute("UPDATE approvals SET status='skipped', comments=? WHERE entity_type=? AND entity_id=? AND status='waiting'",
                   (f"Not needed: {lim[0]:g} LPA is within {actor_name}'s approval limit ({lim[1]:g} LPA)", et, eid))
        db.log(et, eid, "approval_limit_final", f"{lim[0]:g} LPA ≤ {lim[1]:g} LPA", actor_name)
        _on_chain_done(et, eid, approved=True, actor=actor_name, comments=comments)
        return
    nxt = db.one("SELECT * FROM approvals WHERE entity_type=? AND entity_id=? AND status='waiting' "
                 "ORDER BY level LIMIT 1", (et, eid))
    if nxt:
        db.update("approvals", nxt["id"], {"status": "pending", "pending_since": db.now()})
        _notify_pending(et, eid)
    else:
        _on_chain_done(et, eid, approved=True, actor=actor_name, comments=comments)


def _notify_pending(entity_type, entity_id):
    ap = db.one("SELECT * FROM approvals WHERE entity_type=? AND entity_id=? AND status='pending'",
                (entity_type, entity_id))
    if ap:
        flows.emit("approval.requested", {
            "approval_id": ap["id"], "type": entity_type, "type_label": APPROVAL_LABELS[entity_type],
            "entity_id": entity_id, "level": ap["level"], "approver_role": ap["approver_role"],
            "title": describe_entity(entity_type, entity_id),
            "link": f"{db.get_setting('public_base_url')}/approvals",
            # the people to notify in Teams (+ their backups), from Settings → Users & access
            "approvers": _approvers(ap["approver_role"]),
        })


def _approvers(role):
    try:
        from .access import approvers
        return approvers(role)
    except Exception:
        return []


def describe_entity(entity_type, entity_id):
    if entity_type == "jrf":
        r = db.one("SELECT title, department FROM requisitions WHERE id=?", (entity_id,))
        mpp = db.one("SELECT mpp_code FROM requisitions WHERE id=?", (entity_id,)) if r else None
        code = f" · MPP {mpp['mpp_code']}" if mpp and mpp.get("mpp_code") else ""
        return f"JRF #{entity_id}: {r['title']} ({r['department'] or ''}){code}" if r else f"JRF #{entity_id}"
    if entity_type == "job_post":
        j = db.one("SELECT title FROM jobs WHERE id=?", (entity_id,))
        return f"Job post #{entity_id}: {j['title']}" if j else f"Job #{entity_id}"
    a = db.one("SELECT c.name, j.title FROM applications a JOIN candidates c ON c.id=a.candidate_id "
               "JOIN jobs j ON j.id=a.job_id WHERE a.id=?", (entity_id,))
    return f"{a['name']} for {a['title']}" if a else f"Application #{entity_id}"


def entity_link(entity_type, entity_id):
    if entity_type == "jrf":
        return f"/requisitions/{entity_id}"
    if entity_type == "job_post":
        return f"/jobs/{entity_id}"
    return f"/applications/{entity_id}"


def _on_chain_done(entity_type, entity_id, approved, actor, comments=""):
    if entity_type == "jrf":
        if approved:
            db.update("requisitions", entity_id, {"status": "approved", "updated_at": db.now()})
            create_job_from_requisition(entity_id, actor)
        else:
            db.update("requisitions", entity_id, {"status": "rejected", "updated_at": db.now()})
    elif entity_type == "job_post":
        if approved:
            db.update("jobs", entity_id, {"posting_status": "approved"})
            publish_job_post(entity_id, actor)
        else:
            db.update("jobs", entity_id, {"posting_status": "rejected"})
    elif entity_type == "candidate_hr":
        move_stage(entity_id, "screening" if approved else "rejected", actor,
                   reason=None if approved else f"HR rejected: {comments}")
    elif entity_type == "panel":
        move_stage(entity_id, "interview_1" if approved else "rejected", actor,
                   reason=None if approved else f"Panel rejected: {comments}")
    elif entity_type == "rfa":
        rfa = db.one("SELECT id FROM rfas WHERE application_id=?", (entity_id,))
        if rfa:
            db.update("rfas", rfa["id"], {"status": "approved" if approved else "rejected"})
        if not approved:
            move_stage(entity_id, "rejected", actor, reason=f"RFA rejected: {comments}")
    db.log(entity_type, entity_id, "approval_complete" if approved else "approval_rejected", comments or "", actor)


# ---------------------------------------------------------------- jobs
def create_job_from_requisition(req_id, actor="system"):
    r = db.one("SELECT * FROM requisitions WHERE id = ?", (req_id,))
    existing = db.one("SELECT id FROM jobs WHERE requisition_id = ?", (req_id,))
    if existing:
        return existing["id"]
    job_id = db.insert("jobs", {
        "requisition_id": req_id, "title": r["title"], "department": r["department"],
        "location": r["location"], "role_type": r["role_type"], "min_exp": r["min_exp"],
        "max_exp": r["max_exp"], "must_have_skills": r["must_have_skills"],
        "nice_to_have_skills": r["nice_to_have_skills"], "jd_text": r["jd_text"],
    })
    db.log("job", job_id, "created", f"From approved JRF #{req_id}", actor)
    try:
        from . import zoho
        if zoho.configured():
            zid = zoho.create_job_opening(db.one("SELECT * FROM jobs WHERE id=?", (job_id,)))
            if zid:
                db.update("jobs", job_id, {"zoho_job_id": zid})
                db.log("job", job_id, "zoho_job_created", zid, actor)
    except Exception as e:  # never block the workflow on Zoho
        db.log("job", job_id, "zoho_job_error", str(e), actor)
    return job_id


def submit_job_post_for_review(job_id, actor):
    job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    db.update("jobs", job_id, {"posting_status": "review_pending"})
    if db.get_setting("job_post_review_mode") == "flow" and db.get_setting("flow_url_job_post_review"):
        # Teams approval handled by Copilot Studio / Power Automate; it calls back /decision
        flows.emit("job_post.review_requested", job_payload(job))
        db.log("job", job_id, "review_sent_to_flow", "", actor)
    else:
        start_chain("job_post", job_id, actor)


def publish_job_post(job_id, actor):
    job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    ok = flows.emit("job_post.approved", job_payload(job))
    db.log("job", job_id, "linkedin_flow_triggered" if ok else "linkedin_flow_not_configured", "", actor)


def job_payload(job):
    base = db.get_setting("public_base_url")
    return {
        "job_id": job["id"], "title": job["title"], "department": job["department"],
        "location": job["location"], "role_type": job["role_type"],
        "experience": db.exp_range(job["min_exp"], job["max_exp"]),
        "must_have_skills": job["must_have_skills"], "jd_text": job["jd_text"],
        "linkedin_post_text": job["linkedin_post_text"] or "",
        "zoho_job_id": job["zoho_job_id"],
        "callback_posted_url": f"{base}/api/flows/job-post/{job['id']}/posted",
        "callback_decision_url": f"{base}/api/flows/job-post/{job['id']}/decision",
        "company": db.get_setting("company_name"),
    }


# ---------------------------------------------------------------- applications
def move_stage(app_id, stage, actor, reason=None):
    a = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
    if not a:
        return
    data = {"stage": stage, "updated_at": db.now(), "stage_changed_at": db.now()}
    if reason:
        data["rejection_reason"] = reason
    db.update("applications", app_id, data)
    db.log("application", app_id, "stage_changed", f"{STAGE_LABEL.get(a['stage'])} -> {STAGE_LABEL.get(stage)}"
           + (f" ({reason})" if reason else ""), actor)
    flows.emit("stage.changed", {"application_id": app_id, "from": a["stage"], "to": stage, "reason": reason})
    try:
        from . import zoho
        if zoho.configured() and db.get_setting("zoho_push_status") == "1":
            zoho.push_status(app_id, STAGE_LABEL.get(stage, stage))
    except Exception as e:
        db.log("application", app_id, "zoho_status_error", str(e), actor)
