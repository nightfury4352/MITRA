"""Workflow + multi-level approval engine."""
from . import db, flows

APPROVAL_CHAINS = {
    "jrf": ["HR", "FINANCE", "CEO"],
    "job_post": ["HR"],
    "candidate_hr": ["HR"],
    "panel": ["PANEL"],
    "rfa": ["HR", "FINANCE", "CEO"],
}

def chain_enabled(entity_type):
    """candidate_hr and panel approvals are OFF unless switched back on (owner, 27 Nov 2026)."""
    if entity_type == "candidate_hr":
        return db.get_setting("candidate_hr_approval", "0") == "1"
    if entity_type == "panel":
        return db.get_setting("panel_approval", "0") == "1"
    return True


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


TEAM_REVIEWS = {"job_post": ("HR", "RECRUITER")}   # owner 29 Nov 2026: any HR / recruiter (incl. the HR head) reviews job posts


def may_review(entity_type, user):
    """Team reviews (job posts): anyone in the HR team decides, no named head needed."""
    from .access import roles_of
    team = TEAM_REVIEWS.get(entity_type)
    return bool(team and user and (roles_of(user) & set(team + ("ADMIN",))))


def pending_for_user(user):
    """What this person can decide now: their role's levels — minus levels whose chosen head (Settings) is someone
    else — plus every level they head or cover as backup, plus team reviews (job posts) for the HR team."""
    if user["role"] == "ADMIN":
        return pending_for_role("ADMIN")
    team = [t for t in TEAM_REVIEWS if may_review(t, user)]
    rows = _pending_by_roles(user)
    if team:
        seen = {r["id"] for r in rows}
        rows += [r for r in db.query(f"SELECT * FROM approvals WHERE status='pending' AND entity_type IN "
                                     f"({','.join('?' * len(team))}) ORDER BY created_at", tuple(team)) if r["id"] not in seen]
    return rows


def _pending_by_roles(user):
    from .access import head, head_roles
    email = (user.get("email") or "").strip().lower()
    mine = head_roles(email)
    roles = [r for r in [user["role"]] if not head(r) or r in mine] + [r for r in mine if r != user["role"]]
    if not roles:
        return []
    return db.query(f"SELECT * FROM approvals WHERE status='pending' AND approver_role IN ({','.join('?' * len(roles))}) "
                    "AND entity_type NOT IN ('job_post') ORDER BY created_at", tuple(roles))


def acting_roles(user):
    """Approver roles this person can act as: their own role (unless Settings names another head for it) plus every
    level they head or cover as backup. ADMIN acts as every approver."""
    if user["role"] == "ADMIN":
        return {"HR", "FINANCE", "CEO", "PANEL", "ADMIN"}
    from .access import head, head_roles
    email = (user.get("email") or "").strip().lower()
    mine = set(head_roles(email))
    return {r for r in [user["role"]] if not head(r) or r in mine} | mine


def may_edit_in_approval(entity_type, entity_id, user):
    """Owner (27 Nov 2026): while a JRF / RFA is in approval, every approver of its chain (HR head, Finance head, CEO —
    or their backups) and Admin may edit the complete form."""
    ch = chain(entity_type, entity_id)
    if not ch or not any(c["status"] in ("pending", "waiting") for c in ch):
        return False
    return bool(acting_roles(user) & ({c["approver_role"] for c in ch} | {"ADMIN"}))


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
    from .access import head, may_decide_as_head
    h = head(ap["approver_role"])
    if ap["entity_type"] in TEAM_REVIEWS:
        if actor_role != "ADMIN" and not may_review(ap["entity_type"], approver or {"role": actor_role}):
            raise PermissionError("Only the HR team (HR head, HR, recruiters) can review job posts.")
    elif approver is not None and actor_role != "ADMIN" and h:
        # a head is chosen for this level (Settings → Users & roles → Approvers): only that person or their backup
        if not may_decide_as_head(ap["approver_role"], approver.get("email")):
            raise PermissionError(f"Only the {ROLE_LABELS.get(ap['approver_role'], ap['approver_role'])} approver "
                                  f"chosen in Settings ({h}) can decide this level.")
    elif actor_role not in (ap["approver_role"], "ADMIN"):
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
    from . import demo
    if demo.entity(entity_type, entity_id):
        return   # demo data: no Teams / email notice
    ap = db.one("SELECT * FROM approvals WHERE entity_type=? AND entity_id=? AND status='pending'",
                (entity_type, entity_id))
    if ap:
        # approvers are HR / Finance / CEO, who see CTC by default; the packet goes with the request
        packet = approval_packet(entity_type, entity_id, show_ctc=True)
        flows.emit("approval.requested", {
            "approval_id": ap["id"], "type": entity_type, "type_label": APPROVAL_LABELS[entity_type],
            "entity_id": entity_id, "level": ap["level"], "of": len(APPROVAL_CHAINS[entity_type]),
            "approver_role": ap["approver_role"],
            "title": describe_entity(entity_type, entity_id),
            "link": f"{db.get_setting('public_base_url')}/approvals",
            # the people to notify in Teams (+ their backups), from Settings → Users & access
            "approvers": _approvers(ap["approver_role"]),
            "chain": chain_view(entity_type, entity_id),
            "details": packet, "details_text": packet_text(packet),
        })
        _email_approvers(ap, packet)


def chain_view(entity_type, entity_id):
    """Every level with its status and the people who hold (or held) it — 'who needs to approve'."""
    out = []
    for r in chain(entity_type, entity_id):
        people = _approvers(r["approver_role"])
        out.append({"approval_id": r["id"], "level": r["level"], "role": r["approver_role"],
                    "role_label": ROLE_LABELS.get(r["approver_role"], r["approver_role"]), "status": r["status"],
                    "approvers": [{"name": p["name"], "email": p["email"]} for p in people],
                    "decided_by": r.get("decided_by"), "decided_at": r.get("decided_at"), "comments": r.get("comments"),
                    "pending_since": r.get("pending_since") if r["status"] == "pending" else None})
    return out


def approval_packet(entity_type, entity_id, show_ctc=True):
    """The data an approver needs to decide: the JRF, or the candidate with score, interviews, documents and terms.
    Used by the approval notice (flow payload / email), the Copilot API and the docs. CTC only when show_ctc."""
    if entity_type == "jrf":
        r = db.one("SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id WHERE r.id=?",
                   (entity_id,))
        if not r:
            return {}
        p = {"kind": "jrf", "jrf_id": entity_id, "title": r["title"], "department": r["department"],
             "headcount": r["headcount"], "location": r["location"], "role_type": r["role_type"],
             "experience": db.exp_range(r["min_exp"], r["max_exp"]), "mpp_code": r.get("mpp_code"),
             "must_have_skills": r["must_have_skills"], "nice_to_have_skills": r["nice_to_have_skills"],
             "justification": r["justification"], "status": r["status"], "raised_at": r["created_at"]}
        from . import jrf_fields
        p["jrf_no"] = jrf_fields.jrf_no(r)
        # every JRF field (owner: all of them go to all three approval levels), sheet order, '-' when empty
        p["jrf"] = dict(jrf_fields.approval_fields(r, show_money=show_ctc))
        p["jd_text"] = r.get("jd_text") or ""
        if show_ctc:
            p["budget"] = " – ".join(x for x in (r["budget_min"], r["budget_max"]) if x) or None
        return p
    if entity_type == "job_post":
        j = db.one("SELECT id, title, department, linkedin_post_text FROM jobs WHERE id=?", (entity_id,))
        return {"kind": "job_post", "job_id": entity_id, "title": j["title"], "department": j["department"],
                "post_text": j["linkedin_post_text"]} if j else {}
    a = db.one("""SELECT a.*, c.name, c.email, c.phone, c.current_title, c.current_company, c.location c_location,
                         c.total_exp, j.title job_title, j.department FROM applications a
                  JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE a.id=?""", (entity_id,))
    if not a:
        return {}
    import json as _json
    try:
        res = _json.loads(a.get("ai_result_json") or "{}")
    except Exception:
        res = {}
    p = {"kind": entity_type, "application_id": entity_id,
         "candidate": {"name": a["name"], "email": a["email"], "phone": a["phone"], "current_title": a["current_title"],
                       "current_company": a["current_company"], "location": a["c_location"], "total_exp": a["total_exp"],
                       "notice_period_days": a.get("notice_period_days")},
         "job": {"job_id": a["job_id"], "title": a["job_title"], "department": a["department"]},
         "stage": STAGE_LABEL.get(a["stage"], a["stage"]),
         "ranking": {"score": a["ai_score"], "recommendation": a["ai_recommendation"], "summary": a.get("ai_summary"),
                     "matched_skills": (res.get("matched_skills") or [])[:6],
                     "missing_skills": (res.get("missing_skills") or [])[:4]},
         "interviews": [{"round": i["round"], "result": i["result"], "rating": i["rating"], "feedback": i["feedback"],
                         "panel": i["panel_names"], "when": i["scheduled_at"],
                         "recommendation": i.get("recommendation"), "technical": i.get("technical_rating"),
                         "communication": i.get("communication_rating"), "culture": i.get("culture_rating"),
                         "strengths": i.get("strengths"), "concerns": i.get("concerns"), "by": i.get("feedback_by")}
                        for i in db.query("SELECT * FROM interviews WHERE application_id=? ORDER BY round", (entity_id,))]}
    p["candidate"].update(preferred_location=a.get("preferred_location"), availability=a.get("availability"))
    if entity_type == "rfa":
        from . import documents
        ds = documents.summary(entity_id)
        p["documents"] = {"verified": ds["verified"], "total": ds["total"], "all_verified": ds["all_verified"],
                          "missing": ds["missing"], "to_verify": ds["to_verify"]}
        p["hr_discussion_notes"] = a.get("hr_discussion_notes")
        # owner (27 Nov 2026): the RFA approvers get everything needed to take the candidate into the company
        p["documents"]["list"] = [{"name": d["name"], "status": d["status"]} for d in documents.for_app(entity_id)]
        p["candidate"].update(email=a.get("email"), phone=a.get("phone"))
        p["screening_notes"] = a.get("screening_notes")
        p["candidate_reply"] = a.get("candidate_response")
        p["applied_on"] = (a.get("created_at") or "")[:10]
        try:
            from . import panel_review
            p["panel_reviews"] = [{"by": r.get("responder_name") or r["email"], "decision": r.get("decision"),
                                   "rating": r.get("rating"), "comments": r.get("comments")}
                                  for r in panel_review.for_app(entity_id) if r["status"] == "responded"]
        except Exception:
            p["panel_reviews"] = []
        rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (entity_id,)) or {}
        p["terms"] = {"designation": rfa.get("proposed_designation"), "joining_date": rfa.get("proposed_joining_date"),
                      "justification": rfa.get("justification")}
        try:
            from . import rfa_fields
            p["rfa_form"] = rfa_fields.rows(entity_id, show_money=show_ctc)
        except Exception:
            p["rfa_form"] = []
        if show_ctc:
            p["terms"]["proposed_ctc"] = rfa.get("proposed_ctc")
            try:
                from .insights import rfa_budget_line
                p["terms"]["budget_check"] = rfa_budget_line(entity_id)
            except Exception:
                pass
    if show_ctc:
        p["ctc"] = {"current": a.get("current_ctc"), "expected": a.get("expected_ctc")}
    return p


def packet_text(packet):
    """Plain-text version of approval_packet() for emails / Teams cards."""
    if not packet:
        return ""
    if packet["kind"] == "jrf":  # the whole JRF: every field, then the job description
        text = "\n".join(f"{k}: {v}" for k, v in (packet.get("jrf") or {}).items())
        jd = (packet.get("jd_text") or "").strip()
        if jd:
            text += "\n\nJob description:\n" + (jd if len(jd) <= 6000 else jd[:6000] + "…")
        return text
    elif packet["kind"] == "job_post":
        rows = [("Job", packet["title"]), ("Post", packet.get("post_text"))]
    else:
        c, rk = packet["candidate"], packet["ranking"]
        rows = [("Candidate", c["name"]), ("Job", packet["job"]["title"]),
                ("Email / phone", " / ".join(x for x in (c.get("email"), c.get("phone")) if x) if packet["kind"] == "rfa" else None),
                ("Applied on", packet.get("applied_on")), ("Current", f"{c['current_title'] or ''} {('@ ' + c['current_company']) if c['current_company'] else ''}".strip()),
                ("Experience", f"{c['total_exp']} yrs" if c["total_exp"] is not None else None),
                ("AI score", f"{rk['score']} ({(rk['recommendation'] or '').replace('_', ' ')})" if rk["score"] is not None else None),
                ("Strengths", ", ".join(rk["matched_skills"])), ("Gaps", ", ".join(rk["missing_skills"]))]
        rows += [("Notice period", f"{c['notice_period_days']} days" if c.get("notice_period_days") is not None else None),
                 ("Location / preferred", " / ".join(x for x in (c.get("location"), c.get("preferred_location")) if x)),
                 ("Availability", c.get("availability"))]
        from .engage import RECOMMENDATIONS
        if packet["kind"] == "rfa":
            rows += [("Candidate's reply", packet.get("candidate_reply")), ("Screening notes", packet.get("screening_notes"))]
            for pr in packet.get("panel_reviews") or []:
                from .panel_review import DECISIONS
                rows.append((f"Panel review ({pr['by']})", " · ".join(x for x in (
                    DECISIONS.get(pr["decision"] or "", pr["decision"] or ""), f"{pr['rating']}/5" if pr.get("rating") else "",
                    pr.get("comments") or "") if x)))
        for i in packet["interviews"]:
            subs = ", ".join(f"{k} {i[k]}/5" for k in ("technical", "communication", "culture") if i.get(k))
            rows.append((f"Interview R{i['round']}",
                         " · ".join(x for x in (i["result"], f"overall {i['rating']}/5" if i["rating"] else "",
                                                RECOMMENDATIONS.get(i.get("recommendation") or "", ""), subs,
                                                f"by {i['by']}" if i.get("by") else "") if x)))
            rows += [(f"  R{i['round']} strengths", i.get("strengths")), (f"  R{i['round']} concerns", i.get("concerns")),
                     (f"  R{i['round']} notes", i["feedback"])]
        if packet.get("terms"):
            t = packet["terms"]
            rows += [("Proposed CTC", t.get("proposed_ctc")), ("Budget check", t.get("budget_check")),
                     ("Designation", t.get("designation")),
                     ("Joining", t.get("joining_date")),
                     ("Documents", f"{packet['documents']['verified']}/{packet['documents']['total']} verified"
                      + (": " + ", ".join(f"{d['name']} ({d['status']})" for d in packet["documents"].get("list") or [])
                         if packet["documents"].get("list") else "")),
                     ("HR discussion", packet.get("hr_discussion_notes")), ("Justification", t.get("justification"))]
        if packet.get("ctc"):
            rows.append(("Current / expected CTC", f"{packet['ctc']['current'] or '-'} / {packet['ctc']['expected'] or '-'}"))
    text = "\n".join(f"{k}: {v}" for k, v in rows if v not in (None, "", []))
    if packet.get("rfa_form"):   # the company's RFA form, section by section (owner, 27 Nov 2026)
        text += "\n\nRFA FORM\n" + "\n".join(
            f"— {sec} —\n" + "\n".join(f"{lab}: {val}" for lab, val in items) for sec, items in packet["rfa_form"])
    return text


def _email_approvers(ap, packet):
    """Optional email notice to the people holding the pending level (setting approval_email_notify, default OFF)."""
    if db.get_setting("approval_email_notify", "0") != "1":
        return
    people = _approvers(ap["approver_role"])
    to = [p["email"] for p in people if p.get("email")] + [p["backup_email"] for p in people if p.get("backup_email")]
    if not to:
        return
    from . import mailer
    n = len(APPROVAL_CHAINS[ap["entity_type"]])
    title = describe_entity(ap["entity_type"], ap["entity_id"])
    body = (f"Approval needed — {APPROVAL_LABELS[ap['entity_type']]}, level {ap['level']} of {n} "
            f"({ROLE_LABELS.get(ap['approver_role'])}).\n\n{title}\n\n{packet_text(packet)}\n\n"
            f"Approve or reject in MITRA: {db.get_setting('public_base_url')}/approvals "
            f"(or ask the MITRA agent in Teams: \"what approvals are waiting for me?\").")
    try:
        status, err = mailer.send(None, ", ".join(dict.fromkeys(to)), f"[MITRA] Approval needed: {title}", body,
                                  "smtp" if mailer.smtp_configured() else "manual")
        if err:
            raise RuntimeError(err)
        db.log(ap["entity_type"], ap["entity_id"], "approval_email", f"Level {ap['level']} notice to {', '.join(to)}", "system")
    except Exception as e:  # a failed notice must never block the approval chain
        db.log(ap["entity_type"], ap["entity_id"], "approval_email_failed", str(e)[:300], "system")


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
            job_id = create_job_from_requisition(entity_id, actor)
            try:   # MITRA agent: draft the LinkedIn / careers post for HR review immediately (if the agent is on)
                from . import agent
                agent.start_work_now(job_id)
            except Exception as e:
                db.log("jrf", entity_id, "agent_post_draft_error", str(e), actor)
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
def jrf_draft_for_job(job_id, actor="system", hod_id=None):
    """A job post created by hand gets its JRF at once: a requisition with the job's details, status 'submitted'
    (= JRF draft with HR, JRF No given), linked to the job. HR completes it and raises it (HR → Finance → CEO).
    Returns the requisition id (the existing one if the job already has a JRF)."""
    j = db.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not j:
        return None
    if j["requisition_id"]:
        return j["requisition_id"]
    rid = db.insert("requisitions", {
        "title": j["title"], "department": j["department"], "location": j["location"], "role_type": j["role_type"],
        "min_exp": j["min_exp"], "max_exp": j["max_exp"], "must_have_skills": j["must_have_skills"],
        "nice_to_have_skills": j["nice_to_have_skills"], "jd_text": j["jd_text"], "headcount": 1,
        "hod_id": hod_id, "status": "submitted"})
    from . import jrf_fields
    jrf_fields.ensure_no(rid)
    db.update("jobs", job_id, {"requisition_id": rid})
    db.log("jrf", rid, "jrf_draft_from_job", f"JRF draft for job post #{job_id}", actor)
    db.log("job", job_id, "jrf_draft_created", f"JRF-{rid}", actor)
    from . import jrf_fill
    jrf_fill.fill_later(rid, actor)  # fill the remaining fields from the job + Claude
    return rid


def create_job_from_requisition(req_id, actor="system"):
    r = db.one("SELECT * FROM requisitions WHERE id = ?", (req_id,))
    existing = db.one("SELECT id FROM jobs WHERE requisition_id = ?", (req_id,))
    if existing:  # job post made first (its JRF draft was created with it): bring it in line with the approved JRF
        upd = {k: r[k] for k in ("title", "department", "location", "role_type", "min_exp", "max_exp",
                                 "must_have_skills", "nice_to_have_skills", "jd_text") if r[k] not in (None, "")}
        if upd:
            db.update("jobs", existing["id"], upd)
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
    from . import careers
    careers.publish(job_id, actor)  # careers website + LinkedIn via the Power Automate outbox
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
    try:   # candidate portal: onboarded / rejected / withdrawn → access ends (owner, 28 Nov 2026)
        from . import portal
        portal.on_stage(app_id, stage, actor)
    except Exception as e:
        db.log("application", app_id, "candidate_portal_error", str(e)[:300], actor)
    try:
        from . import zoho
        if zoho.configured() and db.get_setting("zoho_push_status") == "1" and actor != "Zoho Recruit":
            zoho.push_status(app_id)   # MITRA stage -> Zoho's own status name (zoho.STATUS_MAP)
    except Exception as e:
        db.log("application", app_id, "zoho_status_error", str(e), actor)
