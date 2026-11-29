"""Resume ranking + outreach drafting with the Claude API or a local LLM (Ollama) — chosen in Settings."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import anthropic

from . import claude_usage, db, local_llm, models_catalog

SYSTEM_PROMPT = """You are an experienced technical recruiter screening resumes for a single job.
Evaluate how well the candidate's resume matches the job description and requirements.

Scoring rules (each sub-score 0-100):
- skills_score: coverage of the must-have skills (heavily weighted) and nice-to-have skills, judged from real evidence in the resume (projects, roles), not just keyword lists.
- experience_score: total and relevant years versus the required range; seniority and scope of past roles. Being far below the minimum should score low; moderately above the maximum is fine unless it clearly signals a seniority mismatch.
- education_score: degrees and certifications relevant to the role (if the job does not need specific education, score most reasonable backgrounds 60-80).
- domain_score: industry/domain and problem-space similarity.
- overall_score: your holistic judgement 0-100.

recommendation must be one of: strong_match (>=80), good_match (65-79), possible (45-64), not_a_fit (<45).

Fairness: ignore and never mention name, gender, age, date of birth, marital status, religion, caste, nationality, photo, disability or any other protected attribute. Do not penalise career gaps without context.
Extract facts only if they are stated in the resume; otherwise use an empty string (or -1 for total_experience_years). Never invent facts.
Keep the summary to 2-3 sentences a busy recruiter can read in five seconds."""

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_score": {"type": "integer"},
        "skills_score": {"type": "integer"},
        "experience_score": {"type": "integer"},
        "education_score": {"type": "integer"},
        "domain_score": {"type": "integer"},
        "recommendation": {"type": "string", "enum": ["strong_match", "good_match", "possible", "not_a_fit"]},
        "summary": {"type": "string"},
        "matched_skills": {"type": "array", "items": {"type": "string"}},
        "missing_skills": {"type": "array", "items": {"type": "string"}},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "concerns": {"type": "array", "items": {"type": "string"}},
        "screening_questions": {"type": "array", "items": {"type": "string"}},
        "candidate_facts": {
            "type": "object",
            "properties": {
                "full_name": {"type": "string"},
                "email": {"type": "string"},
                "phone": {"type": "string"},
                "total_experience_years": {"type": "number", "description": "-1 if not stated"},
                "current_title": {"type": "string"},
                "current_company": {"type": "string"},
                "location": {"type": "string"},
                "notice_period": {"type": "string"},
                "highest_education": {"type": "string"},
            },
            "required": ["full_name", "email", "phone", "total_experience_years", "current_title",
                         "current_company", "location", "notice_period", "highest_education"],
            "additionalProperties": False,
        },
    },
    "required": ["overall_score", "skills_score", "experience_score", "education_score", "domain_score",
                 "recommendation", "summary", "matched_skills", "missing_skills", "strengths", "concerns",
                 "screening_questions", "candidate_facts"],
    "additionalProperties": False,
}

MAX_RESUME_CHARS = 60000  # ~15k tokens; resumes are rarely longer


def engine():
    """'claude' (Claude API) or 'local' (Ollama on this laptop) — Settings → AI engine."""
    return "local" if db.get_setting("ranking_engine", "claude") == "local" else "claude"


def engine_label():
    if engine() == "local":
        return f"Local LLM ({local_llm.model()})"
    return f"Claude API ({models_catalog.info(db.get_setting('claude_model', models_catalog.DEFAULT_MODEL))['label']})"


def configured():
    if engine() == "local":
        return True  # if Ollama isn't running, each call fails with a clear message
    return bool(db.get_setting("anthropic_api_key"))


def auto_rank_on():
    return db.get_setting("auto_rank", "1") == "1"


def _call(system, content, schema, max_tokens=16000, effort=None, purpose="other", model=None, **ref):
    """One structured-output call on the selected engine. Claude: server-side refusal fallback, falls back to a
    plain call if the beta parameter isn't available; every request is logged by claude_usage. Local: Ollama,
    logged in local_llm_calls. model: a fixed Claude model for this call (the WhatsApp bot is pinned to Haiku),
    used whatever engine / model is selected for ranking."""
    if engine() == "local" and not model:
        return local_llm.chat_json(system, content, schema, max_tokens=max_tokens, purpose=purpose, **ref)
    claude_usage.context.set(ref)  # always reset, so a worker thread never carries an old candidate's tag
    model = model or db.get_setting("claude_model", models_catalog.DEFAULT_MODEL)
    caps = models_catalog.info(model)
    output_config = {"format": {"type": "json_schema", "schema": schema}}
    if caps["effort"]:  # e.g. Claude Haiku 4.5 rejects the effort option
        output_config["effort"] = effort or db.get_setting("ranking_effort", "medium")
    kwargs = dict(model=model, max_tokens=max_tokens, system=system, output_config=output_config,
                  messages=[{"role": "user", "content": content}])
    if not caps["fallbacks"]:  # e.g. Haiku has no server-side refusal fallback: plain request
        resp = claude_usage.create(purpose, **kwargs)
    else:
        try:
            resp = claude_usage.create(purpose, beta=True, betas=["server-side-fallback-2026-07-01"],
                                       fallbacks="default", **kwargs)
        except anthropic.BadRequestError as e:
            if "fallback" not in str(e).lower():
                raise
            resp = claude_usage.create(purpose, **kwargs)
    if resp.stop_reason == "refusal":
        raise RuntimeError("The model declined to evaluate this resume.")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("Response was cut off (max_tokens). Try again.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    return json.loads(text)


def job_brief(job):
    return (f"JOB TITLE: {job['title']}\n"
            f"DEPARTMENT: {job['department'] or '-'}\n"
            f"LOCATION: {job['location'] or '-'}\n"
            f"ROLE TYPE: {job['role_type'] or '-'}\n"
            f"REQUIRED EXPERIENCE: {db.exp_range(job['min_exp'], job['max_exp'])}\n"
            f"MUST-HAVE SKILLS: {job['must_have_skills'] or '-'}\n"
            f"NICE-TO-HAVE SKILLS: {job['nice_to_have_skills'] or '-'}\n\n"
            f"JOB DESCRIPTION:\n{job['jd_text'] or '-'}")


def weighted_score(r):
    w = {k: float(db.get_setting(f"weight_{k}", "25") or 0) for k in ("skills", "experience", "education", "domain")}
    total = sum(w.values()) or 1
    return round(sum(r[f"{k}_score"] * v for k, v in w.items()) / total, 1)


def rank_application(app_id):
    a = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
    if not a:
        return
    job = db.one("SELECT * FROM jobs WHERE id=?", (a["job_id"],))
    cand = db.one("SELECT * FROM candidates WHERE id=?", (a["candidate_id"],))
    db.update("applications", app_id, {"rank_status": "running", "rank_error": None})
    try:
        resume = (cand["resume_text"] or "").strip()
        if len(resume) < 50:
            raise RuntimeError("No readable resume text for this candidate.")
        limit = local_llm.MAX_RESUME_CHARS if engine() == "local" else MAX_RESUME_CHARS
        content = [
            {"type": "text", "text": "<job>\n" + job_brief(job) + "\n</job>",
             "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": "<resume>\n" + resume[:limit] + "\n</resume>\n\n"
                                     "Evaluate this resume against the job and return the JSON result."},
        ]
        used = engine_label()
        r = _call(SYSTEM_PROMPT, content, RESULT_SCHEMA, purpose="ranking", application_id=app_id,
                  job_id=job["id"], detail=cand["name"])
        for k in ("overall_score", "skills_score", "experience_score", "education_score", "domain_score"):
            r[k] = max(0, min(100, int(r.get(k) or 0)))  # small local models sometimes go out of range
        r["ranked_by"] = used
        score = weighted_score(r)
        facts = r.get("candidate_facts") or {}
        upd = {"rank_status": "done", "ai_score": score, "ai_recommendation": r["recommendation"],
               "ai_summary": r["summary"], "ai_result_json": json.dumps(r), "ranked_at": db.now(),
               "updated_at": db.now()}
        if a["stage"] == "new":
            upd["stage"] = "ranked"
        db.update("applications", app_id, upd)
        # Fill blanks on the candidate from extracted facts
        cupd = {}
        for col, key in (("email", "email"), ("phone", "phone"), ("current_title", "current_title"),
                         ("current_company", "current_company"), ("location", "location")):
            if not cand[col] and facts.get(key):
                cupd[col] = facts[key]
        if cand["total_exp"] is None and (facts.get("total_experience_years") or -1) >= 0:
            cupd["total_exp"] = facts["total_experience_years"]
        if facts.get("full_name") and (cand["name"].startswith("Candidate ")
                                         or (cand["source"] or "").startswith(("Manual upload", "Folder import"))):
            cupd["name"] = facts["full_name"]
        db.update("candidates", cand["id"], cupd)
        db.log("application", app_id, "ranked", f"Score {score} ({r['recommendation']}) by {used}")
    except Exception as e:
        db.update("applications", app_id, {"rank_status": "error", "rank_error": str(e)[:1000]})
        db.log("application", app_id, "rank_error", str(e)[:1000])


# ---------------------------------------------------------------- background queue
_executor = None
_executor_key = None
_exec_lock = threading.Lock()


def _pool():
    """Claude: parallel workers (Settings). Local LLM: one at a time by default — on a laptop CPU, parallel
    requests only slow each other down."""
    global _executor, _executor_key
    with _exec_lock:
        if engine() == "local":
            workers = max(1, min(4, int(db.get_setting("local_llm_workers", "1") or 1)))
        else:
            workers = max(1, min(16, int(db.get_setting("ranking_workers", "4") or 4)))
        key = (engine(), workers)
        if _executor is None or _executor_key != key:
            if _executor is not None:
                _executor.shutdown(wait=False)  # queued work keeps running; new work goes to the new pool
            _executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rank")
            _executor_key = key
        return _executor


def enqueue(app_ids):
    for i in app_ids:
        db.update("applications", i, {"rank_status": "queued", "rank_error": None})
        _pool().submit(rank_application, i)


def rank_waiting():
    """Queue everything that is waiting for a score: never ranked, interrupted, or failed for lack of a key.
    Called on startup, when an API key is saved and when auto-ranking is switched on. Does nothing while
    auto-ranking is off — then only the manual "Rank" buttons start ranking."""
    if not configured() or not auto_rank_on():
        return 0
    ids = [r["id"] for r in db.query(
        "SELECT id FROM applications WHERE rank_status IN ('pending','queued','running') "
        "OR (rank_status='error' AND (rank_error LIKE '%API key%' OR rank_error LIKE '%api-key%' OR rank_error LIKE '%authentication%'"
        " OR rank_error LIKE '%Ollama%is not running%'))")]
    if ids:
        enqueue(ids)
    return len(ids)


def resume_pending():
    """On startup, re-queue anything that was pending or interrupted."""
    if not configured():
        return
    ids = [r["id"] for r in db.query("SELECT id FROM applications WHERE rank_status IN ('queued','running')")]
    if ids:
        enqueue(ids)


# ---------------------------------------------------------------- outreach drafting
EMAIL_SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
    "required": ["subject", "body"], "additionalProperties": False,
}


def draft_outreach(app_id, recruiter_name):
    a = db.one("SELECT * FROM applications WHERE id=?", (app_id,))
    job = db.one("SELECT * FROM jobs WHERE id=?", (a["job_id"],))
    cand = db.one("SELECT * FROM candidates WHERE id=?", (a["candidate_id"],))
    company = db.get_setting("company_name")
    fallback = {
        "subject": f"Opportunity: {job['title']} at {company}",
        "body": (f"Hi {cand['name'].split(' ')[0]},\n\nI came across your profile and think you could be a great "
                 f"fit for our {job['title']} role ({job['location'] or 'location flexible'}).\n\n"
                 "If you're open to a conversation, could you reply with:\n"
                 "1. Your current notice period\n2. Current and expected CTC\n"
                 "3. Your preferred location / willingness to relocate\n4. A good time for a quick call\n\n"
                 f"Best regards,\n{recruiter_name}\n{company} Talent Acquisition"),
    }
    if not configured():
        return fallback
    try:
        system = ("You write short, warm, professional recruiter outreach emails. Plain text, no markdown, "
                  "under 170 words. Mention 1-2 specific, genuine reasons the candidate fits, based on the summary. "
                  "Always ask the candidate to reply with: notice period, current CTC, expected CTC, "
                  "location preference, and availability for a call. Never mention AI scores or ranking.")
        content = (f"Company: {company}\nRecruiter: {recruiter_name}\n\n" + job_brief(job) +
                   f"\n\nCandidate name: {cand['name']}\nCandidate summary: {a['ai_summary'] or '-'}")
        return _call(system, content, EMAIL_SCHEMA, max_tokens=4000, effort="low", purpose="outreach_email",
                     application_id=app_id, job_id=job["id"], detail=cand["name"])
    except Exception:
        return fallback


LINKEDIN_SCHEMA = {
    "type": "object", "properties": {"post": {"type": "string"}},
    "required": ["post"], "additionalProperties": False,
}


def draft_linkedin_post(job):
    company = db.get_setting("company_name")
    if not configured():
        return (f"We're hiring! {company} is looking for a {job['title']} ({job['location'] or ''}).\n"
                f"Experience: {db.exp_range(job['min_exp'], job['max_exp'])}\nKey skills: {job['must_have_skills']}\n"
                "Interested? Apply or DM us. #hiring #jobs")
    r = _call("Write an engaging LinkedIn hiring post (plain text, 80-150 words, 3-5 hashtags, no markdown). "
              "Include title, location, experience range, 3-5 key skills and a call to apply.",
              f"Company: {company}\n\n" + job_brief(job), LINKEDIN_SCHEMA, max_tokens=4000, effort="low", purpose="linkedin_post",
              job_id=job["id"], detail=job["title"])
    return r["post"]


JD_SCHEMA = {
    "type": "object", "properties": {"jd": {"type": "string"}},
    "required": ["jd"], "additionalProperties": False,
}
JD_AI_FIELDS = ["title", "department", "location", "min_exp", "max_exp", "employment_type", "role", "team", "niche",
                "headcount", "justification"]
JD_AI_SCHEMA = {
    "type": "object",
    "properties": {"jd": {"type": "string"}, "must_have_skills": {"type": "string"},
                   "nice_to_have_skills": {"type": "string"},
                   # owner (29 Nov 2026): Create with AI fills the other JRF fields too
                   "title": {"type": "string"}, "department": {"type": "string"}, "location": {"type": "string"},
                   "min_exp": {"type": "number"}, "max_exp": {"type": "number"},
                   "employment_type": {"type": "string", "enum": ["Permanent", "Contract", "Temporary", "Consultant", "Intern"]},
                   "role": {"type": "string"}, "team": {"type": "string"},
                   "niche": {"type": "string", "enum": ["Niche", "Non Niche"]},
                   "headcount": {"type": "integer"}, "justification": {"type": "string"}},
    "required": ["jd", "must_have_skills", "nice_to_have_skills"] + JD_AI_FIELDS, "additionalProperties": False,
}


def claude_ready():
    """The AI JD helper always uses Claude (not the local engine), so it needs the Claude key."""
    return bool(db.get_setting("anthropic_api_key"))


def jd_from_brief(fields, brief):
    """AI job-description helper: HR types a few lines, Claude writes the full JD. fields = whatever the form has
    (title, department, location, experience, skills, …). Always Claude, logged by claude_usage."""
    company = db.get_setting("company_name") or "our company"
    known = "\n".join(f"{k}: {v}" for k, v in fields.items() if v not in (None, "", "0", 0))
    r = _call("You write job descriptions for a recruitment team. Turn the short brief and the known details into a "
              "clear, inclusive, ready-to-post job description in plain text (no markdown symbols except '-' bullets). "
              "Sections: About the role, Key responsibilities, Must-have requirements, Nice to have, What we offer. "
              "250-450 words. Use only facts from the brief and details; do not invent salary figures, benefits "
              "amounts or client names. Keep the job title exactly as given. Also list the skills from your JD: "
              "must_have_skills = the mandatory skills, nice_to_have_skills = the nice-to-have skills, each a short "
              "comma-separated list of skill names (no sentences), keeping any skills already given in the details. "
              "Also fill the requisition fields: title (a clear position title; keep the given one), department "
              "(e.g. Technology, Enterprise Applications, Data & Analytics, Cloud & Infrastructure, Digital Channels), "
              "location (the city from the brief; Bangalore when none is given), min_exp and max_exp (years, from the "
              "brief or typical for the role), employment_type, role (short role name, e.g. Backend Developer), "
              "team, niche (Niche only for rare skills), headcount (1 unless stated) and justification (one short "
              "sentence on why the role is needed, from the brief). Never invent pay, codes, PO numbers or names.",
              f"Company: {company}\n\nKnown details:\n{known or '-'}\n\nBrief from HR:\n{brief.strip()}",
              JD_AI_SCHEMA, max_tokens=8000, effort="low", purpose="jd_ai_helper",
              model=db.get_setting("claude_model", models_catalog.DEFAULT_MODEL), detail=fields.get("title") or "JD")
    out = {"jd": (r.get("jd") or "").strip(),
           "must_have_skills": _skills(r.get("must_have_skills")),
           "nice_to_have_skills": _skills(r.get("nice_to_have_skills"))}
    f = {}
    for k in JD_AI_FIELDS:
        v = r.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if 0 <= v <= 40:
                f[k] = (int(v) if float(v).is_integer() else round(float(v), 1))
        elif isinstance(v, str) and v.strip():
            f[k] = v.strip()[:300]
    if not f.get("location"):
        f["location"] = "Bangalore"
    if "min_exp" in f and "max_exp" in f and f["max_exp"] < f["min_exp"]:
        f["min_exp"], f["max_exp"] = f["max_exp"], f["min_exp"]
    out["fields"] = f
    return out


def _skills(v):
    """'a, b,  c' or ['a','b'] → 'a, b, c' (no duplicates, max 300 chars)."""
    items = v if isinstance(v, list) else str(v or "").replace(";", ",").replace("\n", ",").split(",")
    out = list(dict.fromkeys(s.strip(" -•\t") for s in items if str(s).strip(" -•\t")))
    return ", ".join(out)[:300]


def draft_jd(req):
    company = db.get_setting("company_name")
    brief = (f"Title: {req['title']}\nDepartment: {req['department']}\nLocation: {req['location']}\n"
             f"Role type: {req['role_type'] or '-'}\nExperience: {db.exp_range(req['min_exp'], req['max_exp'])}\n"
             f"Must-have skills: {req['must_have_skills']}\nNice-to-have: {req['nice_to_have_skills']}\n"
             f"Headcount: {req['headcount']}\nHOD justification: {req['justification']}")
    if not configured():
        return (f"About the role\n{company} is hiring a {req['title']} in {req['department']}.\n\n"
                f"Responsibilities\n- ...\n\nRequirements\n- {db.exp_range(req['min_exp'], req['max_exp'])} of experience\n"
                f"- Skills: {req['must_have_skills']}\n\nNice to have\n- {req['nice_to_have_skills']}")
    r = _call("Write a clear, inclusive job description in plain text (no markdown symbols except '-' bullets). "
              "Sections: About the role, Key responsibilities, Must-have requirements, Nice to have, What we offer. "
              "250-400 words. Do not invent salary figures.",
              f"Company: {company}\n\n{brief}", JD_SCHEMA, max_tokens=8000, effort="low", purpose="jd_draft",
              detail=req["title"])
    return r["jd"]
