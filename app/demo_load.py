"""Load / remove the demo data (Settings → Job posts, JRFs & candidates → Demo data). See app/demo.py for the rules
that keep it on the laptop, and scripts/make_demo_data.py for the Desktop folder it reads."""
import json
import os
import random
import shutil
from datetime import datetime, timedelta

from . import db


def default_folder():
    return os.path.join(os.path.expanduser("~"), "Desktop", "MITRA Demo Data")


def counts():
    q = lambda sql: (db.one(sql) or {}).get("n") or 0  # noqa: E731
    return {"jobs": q("SELECT COUNT(*) n FROM jobs WHERE is_demo=1"),
            "candidates": q("SELECT COUNT(*) n FROM candidates WHERE is_demo=1")}


def _ts(days_ago, hour=10, minute=0):
    d = datetime.now() - timedelta(days=days_ago)
    return d.replace(hour=hour, minute=minute, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


def _future(days, hour):
    d = datetime.now() + timedelta(days=days)
    return d.replace(hour=hour, minute=0 if hour % 2 else 30, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")


NAMES = {"HR": "HR Head (demo)", "FINANCE": "Finance Head (demo)", "CEO": "CEO (demo)"}


def _chain(entity_type, entity_id, when, pending_level=None, pending_at=None):
    """Approval rows: all approved, or levels before `pending_level` approved, that one pending, later ones waiting."""
    from . import workflow as wf
    for i, role in enumerate(wf.APPROVAL_CHAINS[entity_type], start=1):
        if pending_level and i == pending_level:
            row = {"status": "pending", "pending_since": pending_at}
        elif pending_level and i > pending_level:
            row = {"status": "waiting"}
        else:
            row = {"status": "approved", "decided_by": NAMES.get(role, role), "decided_at": when, "comments": "Looks good"}
        db.insert("approvals", dict(row, entity_type=entity_type, entity_id=entity_id, level=i, approver_role=role,
                                    created_at=when))


def load(folder, actor):
    """Reads demo.json (scripts/make_demo_data.py) and creates demo JRFs, jobs, candidates and their history.
    Every row gets is_demo=1. Returns a summary."""
    from . import documents, workflow as wf
    from .engage import STAGE_ORDER
    folder = folder or default_folder()
    path = os.path.join(folder, "demo.json")
    if not os.path.exists(path):
        raise ValueError(f"demo.json not found in {folder}")
    if counts()["jobs"]:
        raise ValueError("Demo data is already loaded — remove it first to load it again.")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rnd = random.Random(7)
    vendor = db.one("SELECT id, agency FROM vendor_accounts WHERE username='vendor'")
    dest_dir = os.path.join(db.UPLOAD_DIR, "demo")
    os.makedirs(dest_dir, exist_ok=True)
    checklist = documents.checklist() or ["PAN card", "Address proof", "Education certificates", "Payslips"]
    n_c = 0
    for ji, j in enumerate(data["jobs"]):
        made = _ts(70 - ji * 4)
        rid = db.insert("requisitions", {
            "title": j["title"], "department": j["department"], "location": j["location"], "min_exp": j["min_exp"],
            "max_exp": j["max_exp"], "must_have_skills": j["must"], "nice_to_have_skills": j["nice"],
            "headcount": j["headcount"], "justification": "Demo: new project demand", "role_type": "Permanent",
            "jd_text": j["jd"], "status": "approved", "jrf_no": f"DEMO-JRF-{ji + 1:02d}", "sourcing_details": j["sourcing"],
            "employment_type": "Permanent", "new_or_replacement": "New", "is_demo": 1, "created_at": made, "updated_at": made})
        _chain("jrf", rid, _ts(66 - ji * 4))
        review = ji == 6   # one job post still waiting for HR's review (portal only)
        vendor_job = j["sourcing"] == "Vendor"
        jid = db.insert("jobs", {
            "requisition_id": rid, "title": j["title"], "department": j["department"], "location": j["location"],
            "role_type": "Permanent", "min_exp": j["min_exp"], "max_exp": j["max_exp"], "must_have_skills": j["must"],
            "nice_to_have_skills": j["nice"], "jd_text": j["jd"], "status": "open", "is_demo": 1,
            "posting_status": "review_pending" if review else "posted",
            "linkedin_post_text": f"We're hiring: {j['title']} in {j['location']}! #hiring #MobilyInfotech",
            "careers_published": 0 if (review or vendor_job) else 1, "vendor_published": 1 if vendor_job and not review else 0,
            "careers_published_at": _ts(62 - ji * 4), "vendor_published_at": _ts(62 - ji * 4), "created_at": _ts(64 - ji * 4)})
        if review:
            db.insert("approvals", {"entity_type": "job_post", "entity_id": jid, "level": 1, "approver_role": "HR",
                                    "status": "pending", "pending_since": _ts(1), "created_at": _ts(1)})
        for ci, c in enumerate(j["candidates"]):
            n_c += 1
            src_file = os.path.join(folder, j["folder"], c["resume"])
            dest = os.path.join(dest_dir, f"demo_{jid}_{c['resume']}")
            if os.path.exists(src_file):
                shutil.copyfile(src_file, dest)
            applied = _ts(c["days_ago"], 9 + ci % 8, (ci * 7) % 60)
            cid = db.insert("candidates", {
                "name": c["name"], "email": c["email"], "phone": c["phone"], "current_title": c["current_title"],
                "current_company": c["current_company"], "location": c["location"], "total_exp": c["total_exp"],
                "resume_file": dest if os.path.exists(dest) else None, "resume_text": c["resume_text"],
                "source": c["source"], "is_demo": 1, "created_at": applied,
                "vendor_name": (vendor or {}).get("agency") if c["source"] == "vendor" else None})
            if c["source"] == "vendor" and vendor:
                db.update("candidates", cid, {"vendor_account_id": vendor["id"]})
            stage, score = c["stage"], c["score"]
            rec = ("strong_match" if score >= 82 else "good_match" if score >= 68 else "possible" if score >= 52 else "not_a_fit")
            far = STAGE_ORDER.index(stage) if stage in STAGE_ORDER else 1
            replied = far >= STAGE_ORDER.index("responded")
            changed = _ts(max(0, c["days_ago"] // 3))
            aid = db.insert("applications", {
                "candidate_id": cid, "job_id": jid, "stage": stage, "rank_status": "done", "ai_score": score,
                "ai_recommendation": rec, "ranked_at": applied, "created_at": applied, "updated_at": changed,
                "stage_changed_at": changed,
                "ai_summary": (f"{c['total_exp']} years · strong in {', '.join(c['skills'][:3])}. "
                               f"{'Meets the must-have skills.' if score >= 68 else 'Some must-have skills missing.'} (demo score)"),
                "notice_period_days": c["notice_days"] if replied else None,
                "current_ctc": c["current_ctc"] if replied else None, "expected_ctc": c["expected_ctc"] if replied else None,
                "preferred_location": c["location"] if replied else None,
                "rejection_reason": "Skills gap for this role" if stage == "rejected" else None,
                "screening_notes": "Good communication; relevant project experience." if far >= STAGE_ORDER.index("screening") else None})
            path_stages = STAGE_ORDER[:far + 1] if stage in STAGE_ORDER else ["new", "ranked", "screening", stage]
            step = max(1, c["days_ago"] // max(1, len(path_stages)))
            for k in range(1, len(path_stages)):
                db.insert("activity_log", {"entity_type": "application", "entity_id": aid, "action": "stage_changed",
                                           "details": f"{wf.STAGE_LABEL.get(path_stages[k - 1])} -> {wf.STAGE_LABEL.get(path_stages[k])}",
                                           "actor": "HR (demo)", "created_at": _ts(max(0, c["days_ago"] - k * step), 11, k * 3 % 60)})
            _interviews(aid, stage, ci, rnd)
            if stage in ("hr_discussion", "rfa", "offer", "onboarded"):
                for di, dname in enumerate(checklist):
                    st = "verified" if stage != "hr_discussion" or di < len(checklist) - 3 else "requested"
                    db.insert("candidate_documents", {"application_id": aid, "name": dname, "status": st,
                                                      "verified_by": "HR (demo)" if st == "verified" else None,
                                                      "verified_at": _ts(3) if st == "verified" else None})
                db.update("applications", aid, {"docs_requested_at": _ts(6), "hr_ctc": c["expected_ctc"],
                                                 "hr_designation": j["title"]})
            if stage in ("rfa", "offer", "onboarded"):
                db.insert("rfas", {"application_id": aid, "proposed_ctc": c["expected_ctc"], "proposed_designation": j["title"],
                                   "status": "pending" if stage == "rfa" else "approved",
                                   "justification": "Strong interviews; fits the budget (demo)", "created_at": _ts(5)})
                if stage == "rfa":
                    _chain("rfa", aid, _ts(4), pending_level=2 if ji % 2 else 3, pending_at=_ts(2))
                else:
                    _chain("rfa", aid, _ts(9))
            if stage in ("offer", "onboarded"):
                accepted = stage == "onboarded" or ci % 2 == 0
                db.insert("offers", {"application_id": aid, "ctc": c["expected_ctc"], "designation": j["title"],
                                     "joining_date": (datetime.now() + timedelta(days=20)).strftime("%Y-%m-%d") if stage == "offer" else _ts(3)[:10],
                                     "status": "joined" if stage == "onboarded" else "released", "released_at": _ts(8),
                                     "accepted_at": _ts(6) if accepted else None, "accept_seen": 1,
                                     "onboarded_at": _ts(2) if stage == "onboarded" else None})
    rid = db.insert("requisitions", {"title": "Cloud Security Architect", "department": "Cloud & Infrastructure",
                                     "location": "Bangalore", "min_exp": 8, "max_exp": 14, "headcount": 1,
                                     "must_have_skills": "Azure security, IAM, Zero Trust, SIEM", "status": "jrf_pending",
                                     "jrf_no": "DEMO-JRF-09", "justification": "Demo: new security programme",
                                     "sourcing_details": "Mobily Infotech careers website", "is_demo": 1,
                                     "created_at": _ts(2), "updated_at": _ts(1)})
    _chain("jrf", rid, _ts(1), pending_level=1, pending_at=_ts(1))
    db.log("system", 0, "demo_data_loaded", f"{len(data['jobs'])} jobs, {n_c} candidates from {folder}", actor)
    return f"Demo data loaded: {len(data['jobs'])} job posts, {n_c} candidates and 1 JRF in approval."


def _interviews(aid, stage, ci, rnd):
    done = {"interview_2": 1, "interview_3": 2, "hr_discussion": 3, "rfa": 3, "offer": 3, "onboarded": 3}.get(stage, 0)
    failed = stage == "rejected" and ci % 2 == 1
    if failed:
        done = 1
    recs = ["hire", "strong_hire", "hire"]
    for r in range(1, done + 1):
        db.insert("interviews", {"application_id": aid, "round": r, "scheduled_at": _ts(20 - r * 5, 11)[:16],
                                 "duration_min": 45, "mode": "online", "panel_names": "Interview panel (demo)",
                                 "result": "failed" if failed else "passed", "rating": 2 if failed else rnd.choice([4, 4, 5]),
                                 "recommendation": "no_hire" if failed else recs[r - 1],
                                 "technical_rating": 2 if failed else rnd.choice([4, 5]), "communication_rating": rnd.choice([3, 4, 5]),
                                 "culture_rating": rnd.choice([4, 5]), "strengths": "Solid fundamentals, clear communication",
                                 "concerns": "Needs more depth in system design" if failed else "",
                                 "feedback": "Demo feedback", "feedback_by": "Panel (demo)", "feedback_at": _ts(20 - r * 5, 13)})
    nxt = {"interview_1": 1, "interview_2": 2, "interview_3": 3}.get(stage)
    if nxt:
        db.insert("interviews", {"application_id": aid, "round": nxt, "scheduled_at": _future(ci % 6, 10 + ci % 6),
                                 "duration_min": 45, "mode": "online", "panel_names": "Interview panel (demo)",
                                 "result": "scheduled", "meeting_link": ""})


def remove(actor):
    """Deletes every demo row: candidates, applications and everything under them, demo jobs, JRFs and approvals."""
    from . import cleanup
    aids = [r["id"] for r in db.query("SELECT a.id FROM applications a JOIN candidates c ON c.id=a.candidate_id "
                                      "WHERE c.is_demo=1 OR a.job_id IN (SELECT id FROM jobs WHERE is_demo=1)")]
    jobs = [r["id"] for r in db.query("SELECT id FROM jobs WHERE is_demo=1")]
    reqs = [r["id"] for r in db.query("SELECT id FROM requisitions WHERE is_demo=1")]
    files = [r["resume_file"] for r in db.query("SELECT resume_file FROM candidates WHERE is_demo=1") if r["resume_file"]]
    with db.tx() as c:
        if aids:
            cleanup._delete_applications(c, aids)
        for ids, et in ((jobs, "job_post"), (reqs, "jrf")):
            if ids:
                q = ",".join("?" * len(ids))
                c.execute(f"DELETE FROM approvals WHERE entity_type=? AND entity_id IN ({q})", (et, *ids))
        c.execute("DELETE FROM candidates WHERE is_demo=1")
        c.execute("DELETE FROM jobs WHERE is_demo=1")
        c.execute("DELETE FROM requisitions WHERE is_demo=1")
    for f in files:
        try:
            os.remove(f)
        except OSError:
            pass
    db.log("system", 0, "demo_data_removed", f"{len(jobs)} jobs, {len(aids)} applications", actor)
    return f"Demo data removed: {len(jobs)} job posts and {len(aids)} applications."
