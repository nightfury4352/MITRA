"""Insights for leadership (owner's list, 27 Nov 2026 — every automatic part OFF by default):

1  Weekly leadership report  — /reports, optional Monday email (report_weekly_on) + flow event report.weekly
3  Pipeline                  — /pipeline: each requisition's stage, blocker, "since" date and ETA
4  SLA alerts                — roles open 30/45/60+ days escalate by email (sla_alerts_on) + flow event sla.breached
5  Budget vs actual          — JRF budget against offered / proposed CTC (only for people who may see CTC)
7  Time to hire by stage     — /reports/time-to-hire: where the days go, approvals included
8  Teams summary card        — approval_bridge puts summary() at the top of every Teams approval
9  Silver medalists          — near-miss candidates suggested for a similar job (/jobs/{id}/silver)
10 Quality of hire           — 90-day / 6-month manager scores linked to interview and AI scores (/reports/quality)

Emails go through mailer.default_channel() — the "MITRA emails" Power Automate flow when the outbox is on.
Nothing here ever sends candidate data: report and SLA emails carry counts and role titles only.
"""
import re
import threading
import time
from datetime import datetime, timedelta

from . import db

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sla_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requisition_id INTEGER NOT NULL,
    threshold INTEGER NOT NULL,
    sent_to TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(requisition_id, threshold)
);
CREATE TABLE IF NOT EXISTS quality_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL,
    milestone TEXT NOT NULL,          -- 90d, 180d
    score INTEGER,                    -- 1..5
    would_rehire TEXT,                -- yes, no, maybe
    comments TEXT,
    reviewed_by TEXT,
    reminded_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(application_id, milestone)
);
"""

# Typical days per pipeline stage — only for the ETA estimate on the pipeline page.
ETA_DAYS = {"jrf_draft": 2, "jrf_approval": 3, "job_post": 2, "sourcing": 7, "screening": 5, "interviews": 10,
            "hr_discussion": 5, "rfa": 3, "offer": 5, "joining": 30}
PHASES = [("jrf_draft", "JRF draft (with HR)"), ("jrf_approval", "JRF approval"), ("job_post", "Job post review"),
          ("sourcing", "Sourcing & ranking"), ("screening", "Outreach & screening"), ("interviews", "Interviews"),
          ("hr_discussion", "HR discussion & documents"), ("rfa", "RFA approval"), ("offer", "Offer"),
          ("joining", "Waiting to join"), ("filled", "Filled"), ("closed", "Closed"), ("rejected", "JRF rejected")]
PHASE_LABEL = dict(PHASES)
PHASE_KEYS = [k for k, _ in PHASES]
APP_PHASE = {"new": "sourcing", "ranked": "sourcing", "shortlisted": "screening", "contacted": "screening",
             "responded": "screening", "hr_approval": "screening", "screening": "screening", "panel_review": "screening",
             "interview_1": "interviews", "interview_2": "interviews", "interview_3": "interviews",
             "hr_discussion": "hr_discussion", "rfa": "rfa", "offer": "offer", "onboarded": "filled"}
HIRED_OFFER = ("accepted", "joined")
QOH_MILESTONES = (("90d", 90, "90 days"), ("180d", 182, "6 months"))
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)


# ---------------------------------------------------------------- small helpers
def _dt(s):
    if not s:
        return None
    s = str(s).replace("T", " ")
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def _days(a, b=None):
    """Days from a to b (now); None when unknown or when b is before a (out-of-order / imported data)."""
    a, b = _dt(a), (_dt(b) if b else datetime.now())
    if not (a and b) or b < a:
        return None
    return round((b - a).total_seconds() / 86400, 1)


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 1) if xs else None


def _role_label(role):
    from .workflow import ROLE_LABELS
    return ROLE_LABELS.get(role, role)


def sla_thresholds():
    out = []
    for p in (db.get_setting("sla_days", "30,45,60") or "").split(","):
        try:
            v = int(float(p.strip()))
            if v > 0:
                out.append(v)
        except ValueError:
            pass
    return sorted(set(out)) or [30, 45, 60]


def _lpa(text):
    from .access import ctc_lpa
    return ctc_lpa(text) if text else None


# ---------------------------------------------------------------- 5 budget vs actual
def budget_check(r, job_id=None):
    """{'budget', 'budget_max_lpa', 'offers': [{application_id, name, ctc, lpa, over}], 'over': n} for a requisition."""
    bmax = _lpa(r.get("budget_max")) or _lpa(r.get("budget_min"))
    job_id = job_id or (db.one("SELECT id FROM jobs WHERE requisition_id=? ORDER BY id LIMIT 1", (r["id"],)) or {}).get("id")
    rows = []
    if job_id:
        for a in db.query("""SELECT a.id, c.name, o.ctc offer_ctc, f.proposed_ctc, a.hr_ctc FROM applications a
                             JOIN candidates c ON c.id=a.candidate_id
                             LEFT JOIN offers o ON o.application_id=a.id LEFT JOIN rfas f ON f.application_id=a.id
                             WHERE a.job_id=? AND (o.id IS NOT NULL OR f.id IS NOT NULL OR COALESCE(a.hr_ctc,'')<>'')""",
                          (job_id,)):
            ctc = a["offer_ctc"] or a["proposed_ctc"] or a["hr_ctc"]
            lpa = _lpa(ctc)
            rows.append({"application_id": a["id"], "name": a["name"], "ctc": ctc, "lpa": lpa,
                         "kind": "offer" if a["offer_ctc"] else ("RFA" if a["proposed_ctc"] else "agreed"),
                         "over": bool(bmax and lpa and lpa > bmax)})
    return {"budget": " – ".join(x for x in (r.get("budget_min"), r.get("budget_max")) if x) or "",
            "budget_max_lpa": bmax, "offers": rows, "over": sum(1 for x in rows if x["over"])}


def rfa_budget_line(application_id, amounts=True):
    """One line for the RFA approval: proposed CTC against the JRF budget ('' when unknown). amounts=False leaves the
    figures out (Teams card without candidate details)."""
    a = db.one("""SELECT j.requisition_id rid, f.proposed_ctc FROM applications a JOIN jobs j ON j.id=a.job_id
                  LEFT JOIN rfas f ON f.application_id=a.id WHERE a.id=?""", (application_id,))
    if not a or not a["rid"]:
        return ""
    r = db.one("SELECT * FROM requisitions WHERE id=?", (a["rid"],))
    bmax = _lpa(r.get("budget_max")) or _lpa(r.get("budget_min")) if r else None
    lpa = _lpa(a["proposed_ctc"])
    if not bmax or not lpa:
        return ""
    cap = r.get("budget_max") or r.get("budget_min")
    if lpa > bmax:
        pct = round((lpa - bmax) / bmax * 100)
        return (f"⚠ Over budget: proposed {a['proposed_ctc']} vs JRF budget up to {cap} (+{pct}%)" if amounts
                else f"⚠ Over the JRF budget by {pct}%")
    return f"Within budget: proposed {a['proposed_ctc']} vs JRF budget up to {cap}" if amounts else "Within the JRF budget"


# ---------------------------------------------------------------- 3 pipeline
def _jrf_no(r):
    try:
        from .jrf_fields import jrf_no
        return jrf_no(r) or f"JRF-{r['id']}"
    except Exception:
        return f"JRF-{r['id']}"


def _pending(entity_type, ids):
    if not ids:
        return []
    q = ",".join("?" * len(ids))
    return db.query(f"SELECT * FROM approvals WHERE entity_type=? AND entity_id IN ({q}) AND status='pending' "
                    "ORDER BY COALESCE(pending_since, created_at)", [entity_type, *ids])


def _waiting(ap, what):
    from .access import head
    who = head(ap["approver_role"]) or _role_label(ap["approver_role"])
    return f"Waiting for {_role_label(ap['approver_role'])} approval ({what}) — {who}", ap.get("pending_since") or ap["created_at"]


def snapshot(r):
    """One pipeline row for a requisition: phase, blocker, since, ETA, filled/headcount, days open, SLA level, budget."""
    rid = r["id"]
    job = db.one("SELECT * FROM jobs WHERE requisition_id=? ORDER BY id LIMIT 1", (rid,))
    headcount = int(r.get("headcount") or 1)
    apps = db.query("""SELECT a.id, a.stage, a.stage_changed_at, a.updated_at, a.created_at, o.status offer_status
                       FROM applications a LEFT JOIN offers o ON o.application_id=a.id WHERE a.job_id=?""",
                    (job["id"],)) if job else []
    filled = sum(1 for a in apps if a["offer_status"] in HIRED_OFFER or a["stage"] == "onboarded")
    blocker, since = "", r.get("updated_at") or r["created_at"]
    st = r["status"]
    if st == "rejected":
        phase = "rejected"
    elif st == "closed":
        phase = "closed"
    elif st in ("draft", "submitted"):
        phase, blocker = "jrf_draft", "HR to complete and raise the JRF"
        since = r["created_at"]
    elif st == "jrf_pending":
        phase = "jrf_approval"
        p = _pending("jrf", [rid])
        if p:
            blocker, since = _waiting(p[0], "JRF")
    elif not job:
        phase, blocker = "job_post", "No job post linked to this JRF yet"
    elif job["posting_status"] in ("draft", "review_pending", "rejected"):
        phase = "job_post"
        p = _pending("job_post", [job["id"]])
        if p:
            blocker, since = _waiting(p[0], "job post")
        else:
            blocker = "Job post to be drafted / sent for review" if job["posting_status"] != "rejected" else "Job post was rejected — edit and resend"
    elif filled >= headcount:
        phase = "filled"
    else:
        active = [a for a in apps if a["stage"] in APP_PHASE and a["stage"] != "onboarded"
                  and a["offer_status"] not in HIRED_OFFER]
        if not active:
            phase = "sourcing"
            blocker = "No applicants yet" if not apps else "No active candidates — every applicant is rejected / on hold"
            since = job.get("created_at") or since
        else:
            best = max(active, key=lambda a: PHASE_KEYS.index(APP_PHASE[a["stage"]]))
            phase = APP_PHASE[best["stage"]]
            since = best.get("stage_changed_at") or best["updated_at"] or best["created_at"]
            ids = [a["id"] for a in active]
            for et, what in (("rfa", "RFA"), ("candidate_hr", "candidate review"), ("panel", "panel review")):
                p = _pending(et, ids)
                if p:
                    blocker, since = _waiting(p[0], what)
                    break
            if not blocker:
                q = ",".join("?" * len(ids))
                missing = db.one(f"""SELECT COUNT(*) n, MIN(scheduled_at) first FROM interviews WHERE application_id IN ({q})
                                     AND COALESCE(result,'scheduled')='scheduled' AND scheduled_at < ?""",
                                 [*ids, db.now()])
                if missing and missing["n"]:
                    blocker, since = f"Interview feedback missing ({missing['n']})", missing["first"]
                elif phase == "sourcing":
                    unranked = sum(1 for a in active if a["stage"] == "new")
                    blocker = f"{unranked} applicant(s) not ranked yet" if unranked else "Shortlist the best-ranked applicants"
                elif phase == "screening":
                    blocker = "Candidates to reply / be screened"
                elif phase == "offer":
                    blocker = "Candidate to accept the offer"
    # ETA = days typical for the rest of this phase + every later phase up to the offer being accepted
    eta = None
    if phase in ETA_DAYS:
        idx = PHASE_KEYS.index(phase)
        left = max(0.0, ETA_DAYS[phase] - (_days(since) or 0))
        later = sum(ETA_DAYS[k] for k in PHASE_KEYS[idx + 1:PHASE_KEYS.index("offer") + 1] if k in ETA_DAYS)
        eta = (datetime.now() + timedelta(days=left + later)).strftime("%Y-%m-%d")
    opened = r["created_at"]
    days_open = _days(opened) if phase not in ("filled", "closed", "rejected") else None
    sla = max([t for t in sla_thresholds() if days_open is not None and days_open >= t], default=0)
    return {"id": rid, "title": r["title"], "department": r.get("department") or "", "status": st,
            "jrf_no": _jrf_no(r), "job_id": job["id"] if job else None,
            "phase": phase, "phase_label": PHASE_LABEL[phase], "phase_index": PHASE_KEYS.index(phase),
            "blocker": blocker, "since": (since or "")[:16], "since_days": _days(since),
            "eta": eta, "headcount": headcount, "filled": filled, "applicants": len(apps),
            "opened": (opened or "")[:10], "days_open": days_open, "sla": sla,
            "careers_live": bool(job and job.get("careers_published"))}


def pipeline(include_closed=False):
    rows = db.query("SELECT * FROM requisitions ORDER BY id DESC")
    out = [snapshot(r) for r in rows]
    if not include_closed:
        out = [s for s in out if s["phase"] not in ("closed", "rejected", "filled")]
    return out


def with_budget(rows):
    """Adds budget vs actual to pipeline rows (call only for people who may see CTC)."""
    for s in rows:
        r = db.one("SELECT * FROM requisitions WHERE id=?", (s["id"],))
        s["budget"] = budget_check(r, s["job_id"])
    return rows


# ---------------------------------------------------------------- 7 time to hire by stage
def time_to_hire():
    """Average days per stage (applications, from the stage history), per approval level, and per hire end to end."""
    hist = db.query("""SELECT entity_id, details, created_at FROM activity_log
                       WHERE entity_type='application' AND action='stage_changed' ORDER BY entity_id, id""")
    from .workflow import STAGES, STAGE_LABEL
    by_label = {v: k for k, v in STAGES}
    per_stage, prev = {}, {}
    for h in hist:
        m = re.match(r"(.+?) -> (.+?)(?: \(|$)", h["details"] or "")
        if not m:
            continue
        frm = by_label.get(m.group(1).strip())
        aid = h["entity_id"]
        start = prev.get(aid)
        if frm and start:
            per_stage.setdefault(frm, []).append(_days(start, h["created_at"]))
        elif frm:   # first move: time since the application arrived
            a = db.one("SELECT created_at FROM applications WHERE id=?", (aid,))
            if a:
                per_stage.setdefault(frm, []).append(_days(a["created_at"], h["created_at"]))
        prev[aid] = h["created_at"]
    stages = [{"stage": s, "label": STAGE_LABEL[s], "avg_days": _avg(per_stage.get(s, [])), "n": len(per_stage.get(s, []))}
              for s, _ in STAGES if per_stage.get(s)]
    approvals = []
    from .workflow import APPROVAL_LABELS
    for r in db.query("""SELECT entity_type, approver_role, COALESCE(pending_since, created_at) start, decided_at
                         FROM approvals WHERE decided_at IS NOT NULL AND status IN ('approved','rejected')"""):
        approvals.append(((r["entity_type"], r["approver_role"]), _days(r["start"], r["decided_at"])))
    groups = {}
    for k, d in approvals:
        groups.setdefault(k, []).append(d)
    approval_rows = sorted(({"what": APPROVAL_LABELS.get(et, et), "role": _role_label(role), "avg_days": _avg(ds),
                             "n": len(ds)} for (et, role), ds in groups.items()), key=lambda x: -(x["avg_days"] or 0))
    hires = []
    for o in db.query("""SELECT o.*, a.created_at applied_at, j.requisition_id rid, j.created_at job_at, j.title
                         FROM offers o JOIN applications a ON a.id=o.application_id JOIN jobs j ON j.id=a.job_id
                         WHERE o.status IN ('accepted','joined')"""):
        r = db.one("SELECT created_at FROM requisitions WHERE id=?", (o["rid"],)) if o["rid"] else None
        # clock starts at the JRF (or the job post) — never after the application itself (imported / older data)
        start = min(x for x in ((r or {}).get("created_at") or o["job_at"], o["applied_at"]) if x)
        jrf_done = db.one("SELECT MAX(decided_at) d FROM approvals WHERE entity_type='jrf' AND entity_id=?",
                          (o["rid"],))["d"] if o["rid"] else None
        hires.append({"title": o["title"], "total": _days(start, o["released_at"]),
                      "jrf": _days(start, jrf_done) if jrf_done else None,
                      "to_apply": _days(jrf_done or start, o["applied_at"]),
                      "apply_to_offer": _days(o["applied_at"], o["released_at"])})
    summary = {"hires": len(hires), "avg_total": _avg([h["total"] for h in hires]),
               "avg_jrf": _avg([h["jrf"] for h in hires]), "avg_apply_to_offer": _avg([h["apply_to_offer"] for h in hires])}
    slowest = max(stages, key=lambda s: s["avg_days"] or 0) if stages else None
    return {"stages": stages, "approvals": approval_rows, "hires": hires, "summary": summary, "slowest": slowest}


# ---------------------------------------------------------------- 8 Teams summary card
def summary(entity_type, entity_id, level=None, n=None, role=None):
    """Two-line summary shown at the top of a Teams approval (no candidate data for candidate approvals)."""
    from .workflow import APPROVAL_LABELS, chain
    parts = []
    if entity_type == "jrf":
        r = db.one("SELECT * FROM requisitions WHERE id=?", (entity_id,))
        if r:
            parts.append(f"{r['title']} · {r.get('department') or '-'} · {r.get('headcount') or 1} position(s) · "
                         f"{r.get('location') or '-'} · {db.exp_range(r.get('min_exp'), r.get('max_exp'))}")
            if r.get("budget_max") or r.get("budget_min"):
                parts.append("Budget: " + " – ".join(x for x in (r.get("budget_min"), r.get("budget_max")) if x))
    elif entity_type == "job_post":
        j = db.one("SELECT title, department FROM jobs WHERE id=?", (entity_id,))
        if j:
            parts.append(f"Job post for {j['title']} · {j.get('department') or '-'} — goes to the careers site + LinkedIn when approved")
    else:
        a = db.one("""SELECT a.ai_score, j.title FROM applications a JOIN jobs j ON j.id=a.job_id WHERE a.id=?""",
                   (entity_id,))
        if a:
            parts.append(f"{APPROVAL_LABELS.get(entity_type, entity_type)} for {a['title']}"
                         + (f" · AI score {a['ai_score']:.0f}" if a["ai_score"] is not None else ""))
            if entity_type == "rfa":
                b = rfa_budget_line(entity_id, amounts=True)   # RFA cards carry the full terms (owner, 27 Nov 2026)
                if b:
                    parts.append(b)
    done = [c for c in chain(entity_type, entity_id) if c["status"] in ("approved", "skipped")]
    if done:
        parts.append("Already approved by: " + ", ".join(_role_label(c["approver_role"]) for c in done))
    return "\n".join(parts)


# ---------------------------------------------------------------- 9 silver medalists
SILVER_STAGES = ("interview_1", "interview_2", "interview_3", "hr_discussion", "rfa", "offer")


def _skills(text):
    return [s.strip() for s in re.split(r"[,;\n/|•]+", text or "") if 1 < len(s.strip()) <= 40]


def silver_medalists(job_id, limit=20):
    """Near-miss candidates from OTHER jobs: reached the interviews (or scored ≥ 75) but were not hired, now rejected,
    withdrawn or on hold — ranked by how many of this job's must-have skills their resume shows."""
    job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not job:
        return []
    must = _skills(job.get("must_have_skills"))
    title_words = {w for w in re.findall(r"[a-z]{3,}", (job["title"] or "").lower())} - {"senior", "junior", "lead", "the", "and"}
    rows = db.query("""SELECT a.id app_id, a.stage, a.ai_score, a.rejection_reason, a.job_id old_job_id, a.updated_at,
                              j.title old_title, c.id cid, c.name, c.current_title, c.total_exp, c.resume_text,
                              (SELECT MAX(round) FROM interviews i WHERE i.application_id=a.id) rounds
                       FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                       WHERE a.job_id<>? AND a.stage IN ('rejected','withdrawn','on_hold')
                         AND c.id NOT IN (SELECT candidate_id FROM applications WHERE job_id=?)
                         AND c.id NOT IN (SELECT a2.candidate_id FROM applications a2 JOIN offers o ON o.application_id=a2.id
                                          WHERE o.status IN ('accepted','joined'))""", (job_id, job_id))
    best = {}
    for r in rows:
        if not ((r["rounds"] or 0) >= 1 or (r["ai_score"] or 0) >= 75):
            continue
        text = ((r["resume_text"] or "") + " " + (r["current_title"] or "")).lower()
        matched = [s for s in must if s.lower() in text]
        title_hit = bool(title_words & set(re.findall(r"[a-z]{3,}", ((r["old_title"] or "") + " " + (r["current_title"] or "")).lower())))
        score = len(matched) * 10 + (15 if title_hit else 0) + (r["rounds"] or 0) * 5 + (r["ai_score"] or 0) / 10
        item = {"candidate_id": r["cid"], "name": r["name"], "current_title": r["current_title"], "total_exp": r["total_exp"],
                "from_job": r["old_title"], "from_job_id": r["old_job_id"], "from_application_id": r["app_id"],
                "reached": f"Interview round {r['rounds']}" if r["rounds"] else "Ranked only",
                "ai_score": r["ai_score"], "outcome": r["stage"], "matched": matched, "must_total": len(must),
                "title_match": title_hit, "match": round(score, 1)}
        if r["cid"] not in best or best[r["cid"]]["match"] < item["match"]:
            best[r["cid"]] = item
    min_match = int(float(db.get_setting("silver_min_match", "2") or 2))
    out = [x for x in best.values() if len(x["matched"]) >= min(min_match, len(must)) or (not must and x["title_match"])]
    return sorted(out, key=lambda x: -x["match"])[:limit]


def add_silver(job_id, candidate_ids, actor):
    """Adds the chosen silver medalists to the job as new applications (ranked like any applicant). Sends nothing."""
    from . import zoho
    added = []
    for cid in candidate_ids:
        aid, created = zoho.ensure_application(int(cid), job_id, actor)
        if created:
            db.log("application", aid, "silver_medalist_added", f"Re-considered from an earlier application", actor)
            added.append(aid)
    return added


def on_job_live(job_id, actor="MITRA"):
    """Hook when a job goes live: silver_auto_add=1 adds the best matches (max 10) to it — no message is sent."""
    if db.get_setting("silver_auto_add", "0") != "1":
        return []
    return add_silver(job_id, [x["candidate_id"] for x in silver_medalists(job_id, limit=10)], actor)


# ---------------------------------------------------------------- 10 quality of hire
def hires():
    """Every hire (offer accepted / joined) with join date, interview + AI scores and quality reviews."""
    out = []
    for o in db.query("""SELECT o.*, a.id aid, a.ai_score, c.name, j.title, j.id job_id, j.requisition_id rid, j.department
                         FROM offers o JOIN applications a ON a.id=o.application_id JOIN candidates c ON c.id=a.candidate_id
                         JOIN jobs j ON j.id=a.job_id WHERE o.status IN ('accepted','joined') ORDER BY o.id DESC"""):
        joined = o.get("onboarded_at") or o.get("joining_date")
        ratings = [i["rating"] for i in db.query("SELECT rating FROM interviews WHERE application_id=? AND rating IS NOT NULL",
                                                   (o["aid"],))]
        reviews = {r["milestone"]: r for r in db.query("SELECT * FROM quality_reviews WHERE application_id=?", (o["aid"],))}
        ms = []
        for key, days, label in QOH_MILESTONES:
            due = (_dt(joined) + timedelta(days=days)).strftime("%Y-%m-%d") if _dt(joined) else None
            rv = reviews.get(key)
            ms.append({"key": key, "label": label, "due": due, "review": rv if rv and rv.get("score") else None,
                       "is_due": bool(due and due <= datetime.now().strftime("%Y-%m-%d") and not (rv and rv.get("score")))})
        out.append({"application_id": o["aid"], "name": o["name"], "title": o["title"], "department": o["department"],
                    "rid": o["rid"], "joined": (joined or "")[:10], "status": o["status"], "ai_score": o["ai_score"],
                    "interview_avg": _avg(ratings), "milestones": ms})
    return out


def save_review(application_id, milestone, score, would_rehire, comments, by):
    if milestone not in dict((k, l) for k, _, l in QOH_MILESTONES):
        raise ValueError("Unknown review milestone.")
    score = int(score)
    if not 1 <= score <= 5:
        raise ValueError("Score must be 1–5.")
    ex = db.one("SELECT id FROM quality_reviews WHERE application_id=? AND milestone=?", (application_id, milestone))
    data = {"score": score, "would_rehire": would_rehire or "", "comments": (comments or "").strip(), "reviewed_by": by}
    if ex:
        db.update("quality_reviews", ex["id"], data)
    else:
        db.insert("quality_reviews", {"application_id": application_id, "milestone": milestone, **data})
    db.log("application", application_id, "quality_review", f"{milestone}: {score}/5 (rehire: {would_rehire or '-'})", by)


def quality_links(rows=None):
    """Does the process predict good hires? Average quality score by AI-score band and interview-rating band."""
    rows = rows if rows is not None else hires()
    def band_ai(v):
        return None if v is None else ("AI score 75+" if v >= 75 else "AI score 55–74" if v >= 55 else "AI score < 55")
    def band_iv(v):
        return None if v is None else ("Interview avg 4–5" if v >= 4 else "Interview avg 3–3.9" if v >= 3 else "Interview avg < 3")
    groups = {}
    for h in rows:
        q = _avg([m["review"]["score"] for m in h["milestones"] if m["review"]])
        if q is None:
            continue
        for b in (band_ai(h["ai_score"]), band_iv(h["interview_avg"])):
            if b:
                groups.setdefault(b, []).append(q)
    return [{"band": b, "avg_quality": _avg(v), "n": len(v)} for b, v in sorted(groups.items())]


def _manager_emails(rid):
    r = db.one("SELECT hod_id, hr_id FROM requisitions WHERE id=?", (rid,)) if rid else None
    out = []
    for uid in ((r or {}).get("hod_id"), (r or {}).get("hr_id")):
        u = db.one("SELECT email FROM users WHERE id=?", (uid,)) if uid else None
        if u and u.get("email"):
            out.append(u["email"])
    return out or _role_emails("HR")


def qoh_reminders():
    """qoh_reminders_on=1: one reminder per due review to the hiring manager (no candidate data beyond the hire's name)."""
    if db.get_setting("qoh_reminders_on", "0") != "1":
        return 0
    from . import mailer
    n = 0
    base = db.get_setting("public_base_url") or ""
    for h in hires():
        for m in h["milestones"]:
            if not m["is_due"]:
                continue
            ex = db.one("SELECT * FROM quality_reviews WHERE application_id=? AND milestone=?", (h["application_id"], m["key"]))
            if ex and ex.get("reminded_at"):
                continue
            to = ", ".join(_manager_emails(h["rid"]))
            if not to:
                continue
            mailer.send(h["application_id"], to, f"Quality of hire: {m['label']} review for your new {h['title']}",
                        f"Hi,\n\nYour {h['title']} hire joined on {h['joined']}. It's time for the {m['label']} review — "
                        f"one score (1–5), would you hire them again, and a comment.\n\n"
                        f"Open MITRA: {base}/reports/quality\n\nThanks,\nMITRA", mailer.default_channel())
            if ex:
                db.update("quality_reviews", ex["id"], {"reminded_at": db.now()})
            else:
                db.insert("quality_reviews", {"application_id": h["application_id"], "milestone": m["key"], "reminded_at": db.now()})
            n += 1
    return n


# ---------------------------------------------------------------- 4 SLA alerts
def _role_emails(role):
    from .access import approvers
    out = []
    for p in approvers(role):
        for e in (p.get("email"), p.get("backup_email")):
            if e and e not in out:
                out.append(e)
    return out


def sla_recipients(level_index):
    """1st threshold → HR head; 2nd → + Finance head; 3rd and later → + CEO."""
    roles = ["HR"] + (["FINANCE"] if level_index >= 1 else []) + (["CEO"] if level_index >= 2 else [])
    out = []
    for role in roles:
        for e in _role_emails(role):
            if e not in out:
                out.append(e)
    return out


def sla_check(dry_run=False):
    """Escalates each open requisition once per threshold it crosses. Returns what it sent (or would send)."""
    from . import flows, mailer
    if db.get_setting("sla_alerts_on", "0") != "1" and not dry_run:
        return []
    th = sla_thresholds()
    base = db.get_setting("public_base_url") or ""
    sent = []
    for s in pipeline():
        if s["days_open"] is None:
            continue
        for i, t in enumerate(th):
            if s["days_open"] < t or db.one("SELECT 1 FROM sla_alerts WHERE requisition_id=? AND threshold=?", (s["id"], t)):
                continue
            to = sla_recipients(i)
            item = {"requisition_id": s["id"], "jrf_no": s["jrf_no"], "title": s["title"], "department": s["department"],
                    "days_open": s["days_open"], "threshold": t, "stage": s["phase_label"], "blocker": s["blocker"],
                    "since": s["since"], "eta": s["eta"], "filled": s["filled"], "headcount": s["headcount"], "to": to}
            sent.append(item)
            if dry_run:
                continue
            db.insert("sla_alerts", {"requisition_id": s["id"], "threshold": t, "sent_to": ", ".join(to)})
            body = (f"{s['jrf_no']} {s['title']} ({s['department'] or '-'}) has been open {s['days_open']:.0f} days "
                    f"(alert level: {t}+ days).\n\nStage: {s['phase_label']}\nBlocker: {s['blocker'] or '-'}"
                    f"\nSince: {s['since'] or '-'}\nFilled: {s['filled']} of {s['headcount']}\nEstimated fill date: {s['eta'] or '-'}"
                    f"\n\nPipeline: {base}/pipeline\n\n— MITRA")
            if to:
                mailer.send(None, ", ".join(to), f"⏰ {s['title']} open {s['days_open']:.0f} days — {s['phase_label']}",
                            body, mailer.default_channel())
            flows.emit("sla.breached", item)
            db.log("requisition", s["id"], "sla_alert", f"{t}+ days → {', '.join(to) or 'nobody set'}", "MITRA")
    return sent


# ---------------------------------------------------------------- 1 weekly leadership report
def weekly_report(days=7):
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    q1 = lambda sql, p=(): (db.one(sql, p) or {}).get("n") or 0
    pipe = pipeline()
    blockers = sorted([s for s in pipe if s["blocker"]], key=lambda s: -(s["since_days"] or 0))[:8]
    try:
        spend = db.one("SELECT COALESCE(SUM(cost_usd),0) n FROM api_calls WHERE created_at>=?", (since,))["n"] or 0
    except Exception:
        spend = 0
    tth = time_to_hire()
    return {
        "period_from": since[:10], "period_to": datetime.now().strftime("%Y-%m-%d"),
        "open_roles": len(pipe), "positions_open": sum(max(0, s["headcount"] - s["filled"]) for s in pipe),
        "new_jrfs": q1("SELECT COUNT(*) n FROM requisitions WHERE created_at>=?", (since,)),
        "jrf_pending": sum(1 for s in pipe if s["phase"] == "jrf_approval"),
        "jobs_live": q1("SELECT COUNT(*) n FROM jobs WHERE status='open' AND posting_status IN ('approved','posted')"),
        "applicants": q1("SELECT COUNT(*) n FROM applications WHERE created_at>=?", (since,)),
        "interviews": q1("SELECT COUNT(*) n FROM interviews WHERE scheduled_at>=? AND scheduled_at<=?", (since[:10], db.now())),
        "offers_released": q1("SELECT COUNT(*) n FROM offers WHERE released_at>=?", (since,)),
        "hires": q1("SELECT COUNT(*) n FROM offers WHERE status IN ('accepted','joined') AND released_at>=?", (since,)),
        "joined": q1("SELECT COUNT(*) n FROM offers WHERE status='joined' AND onboarded_at>=?", (since,)),
        "pending_approvals": q1("SELECT COUNT(*) n FROM approvals WHERE status='pending'"),
        "sla": [s for s in pipe if s["sla"]], "blockers": blockers, "pipeline": pipe,
        "ai_spend_usd": round(spend, 2), "avg_time_to_hire": tth["summary"]["avg_total"],
        "slowest_stage": tth["slowest"], "phase_counts": {k: sum(1 for s in pipe if s["phase"] == k) for k in PHASE_KEYS},
    }


def report_text(rep):
    base = db.get_setting("public_base_url") or ""
    lines = [f"MITRA weekly hiring report — {rep['period_from']} to {rep['period_to']}", "",
             f"Open roles: {rep['open_roles']} ({rep['positions_open']} position(s) to fill) · Jobs live: {rep['jobs_live']}",
             f"This week: {rep['new_jrfs']} new JRF(s) · {rep['applicants']} applicant(s) · {rep['interviews']} interview(s) · "
             f"{rep['offers_released']} offer(s) released · {rep['hires']} accepted · {rep['joined']} joined",
             f"Approvals waiting: {rep['pending_approvals']} (JRFs in approval: {rep['jrf_pending']})",
             f"Average time to hire: {rep['avg_time_to_hire'] if rep['avg_time_to_hire'] is not None else '-'} days"
             + (f" · slowest stage: {rep['slowest_stage']['label']} ({rep['slowest_stage']['avg_days']} days)" if rep["slowest_stage"] else ""),
             f"AI spend this week: ${rep['ai_spend_usd']:.2f}", ""]
    if rep["sla"]:
        lines.append("Roles open too long:")
        lines += [f"  • {s['jrf_no']} {s['title']} — {s['days_open']:.0f} days, {s['phase_label']}" for s in rep["sla"]]
        lines.append("")
    if rep["blockers"]:
        lines.append("Top blockers:")
        lines += [f"  • {s['title']}: {s['blocker']} (since {s['since'][:10] or '-'})" for s in rep["blockers"]]
        lines.append("")
    lines.append("Pipeline (role — stage — estimated fill date):")
    lines += [f"  • {s['title']} — {s['phase_label']} — {s['eta'] or '-'}" for s in rep["pipeline"]] or ["  (no open roles)"]
    lines += ["", f"Full report: {base}/reports", "— MITRA"]
    return "\n".join(lines)


def report_recipients():
    to = [e.strip() for e in re.split(r"[,;\s]+", db.get_setting("report_weekly_to", "") or "") if "@" in e]
    if to:
        return to
    out = []
    for role in ("HR", "FINANCE", "CEO"):
        for e in _role_emails(role):
            if e not in out:
                out.append(e)
    return out


def send_weekly(actor="MITRA"):
    """Sends the report now (to report_weekly_to, else the three approver heads). Returns (n_recipients, error)."""
    from . import flows, mailer
    rep = weekly_report()
    to = report_recipients()
    if not to:
        return 0, "Nobody to send to — add emails under Reports → Settings or set the approvers in Settings → Users."
    text = report_text(rep)
    mailer.send(None, ", ".join(to), f"MITRA weekly hiring report — {rep['period_to']}", text, mailer.default_channel())
    flows.emit("report.weekly", {"to": to, "text": text, **{k: v for k, v in rep.items() if k not in ("pipeline", "blockers", "sla", "slowest_stage")}})
    db.set_setting("report_weekly_last", datetime.now().strftime("%G-W%V"))
    db.log("system", 0, "weekly_report_sent", f"to {', '.join(to)}", actor)
    return len(to), None


def weekly_due(now=None):
    now = now or datetime.now()
    if db.get_setting("report_weekly_on", "0") != "1":
        return False
    day = int(db.get_setting("report_weekly_day", "0") or 0)
    hour = int(db.get_setting("report_weekly_hour", "9") or 9)
    return now.weekday() == day and now.hour >= hour and db.get_setting("report_weekly_last") != now.strftime("%G-W%V")


# ---------------------------------------------------------------- background loop
_loop = {"started": False}


def tick():
    if weekly_due():
        send_weekly()
    sla_check()
    qoh_reminders()
    try:
        from . import panel_review
        panel_review.feedback_due()
    except Exception as e:
        db.log("system", 0, "interview_feedback_ask_error", str(e)[:300], "MITRA")


def start_loop():
    """Every 15 minutes: weekly report (if due), SLA alerts, quality-of-hire reminders — each only when switched ON."""
    if _loop["started"]:
        return
    _loop["started"] = True

    def loop():
        time.sleep(60)
        while True:
            try:
                tick()
            except Exception as e:
                try:
                    db.log("system", 0, "insights_error", str(e)[:500], "MITRA")
                except Exception:
                    pass
            time.sleep(900)

    threading.Thread(target=loop, daemon=True, name="mitra-insights").start()
