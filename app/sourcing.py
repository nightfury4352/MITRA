"""Find candidates online with Claude + the web search tool.

Two steps:
 1. Claude researches the open web (public professional profiles: GitHub, portfolios, Stack Overflow,
    talks/blogs, public LinkedIn pages that show up in search results) for people matching the job.
 2. A structured-output call turns the research notes into a clean list of leads with match scores.

Leads are suggestions only: a recruiter reviews each link and chooses "Add to job".
"""
import json
import threading
from urllib.parse import urlparse

from . import claude_usage, db, models_catalog, ranking

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS source_searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER REFERENCES jobs(id),
    instructions TEXT,
    status TEXT DEFAULT 'running',     -- running, done, error
    error TEXT,
    result_count INTEGER DEFAULT 0,
    created_by TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sourced_leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    search_id INTEGER REFERENCES source_searches(id),
    job_id INTEGER REFERENCES jobs(id),
    name TEXT,
    headline TEXT,
    location TEXT,
    profile_url TEXT,
    source_site TEXT,
    summary TEXT,
    skills TEXT,
    est_experience REAL,
    match_score INTEGER,
    match_reasons TEXT,
    link_verified INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new',         -- new, added, dismissed
    application_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

RESEARCH_SYSTEM = """You are a sourcing researcher helping a recruiter find potential candidates for a job.
Use web search to find REAL individual people whose PUBLIC professional footprint matches the role:
GitHub profiles, personal portfolio sites, Stack Overflow, conference talks, technical blogs, open-source
contributions, and public profile pages (for example LinkedIn /in/ pages) that appear in search results.

Rules:
- Only collect public, professional information: name, headline/current role, company, location, skills, notable work, and the profile URL.
- Do not collect personal phone numbers, home addresses, family details, or anything about age, gender, religion, ethnicity, health or other protected attributes.
- Never invent people or URLs. Every person must come from a page you actually found.
- Prefer people whose location fits the job location (or who are clearly open to it) and whose experience fits the required range.
- Search several different ways (skills + location, site-specific searches such as site:github.com, site:linkedin.com/in, relevant communities).
At the end, write a list of the people you found: for each give name, headline, location, profile URL, where you found them, a 1-2 sentence evidence-based summary of why they may fit."""

LEADS_SCHEMA = {
    "type": "object",
    "properties": {
        "leads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "headline": {"type": "string"},
                    "location": {"type": "string"},
                    "profile_url": {"type": "string"},
                    "source_site": {"type": "string"},
                    "summary": {"type": "string"},
                    "skills": {"type": "array", "items": {"type": "string"}},
                    "estimated_experience_years": {"type": "number", "description": "-1 if unknown"},
                    "match_score": {"type": "integer", "description": "0-100 fit to the job"},
                    "match_reasons": {"type": "string"},
                },
                "required": ["name", "headline", "location", "profile_url", "source_site", "summary", "skills",
                             "estimated_experience_years", "match_score", "match_reasons"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["leads"],
    "additionalProperties": False,
}


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)


def start_search(job_id, instructions, max_results, actor):
    sid = db.insert("source_searches", {"job_id": job_id, "instructions": instructions, "created_by": actor})
    threading.Thread(target=_run, args=(sid, job_id, instructions, max_results), daemon=True,
                     name=f"source-{sid}").start()
    return sid


def _norm(url):
    try:
        p = urlparse(url.strip())
        return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/").lower())
    except Exception:
        return url


def _run(sid, job_id, instructions, max_results):
    try:
        job = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        claude_usage.context.set({"job_id": job_id, "detail": f"search #{sid}: {job['title']}"})
        # web search needs a model that supports the web_search_20260209 tool (not Haiku) — separate setting
        model = db.get_setting("claude_search_model", models_catalog.DEFAULT_SEARCH_MODEL)
        if not models_catalog.info(model)["web_search"]:
            model = models_catalog.DEFAULT_SEARCH_MODEL
        user_msg = (f"<job>\n{ranking.job_brief(job)}\n</job>\n\n"
                    f"Find up to {max_results} potential candidates for this job."
                    + (f"\n\nExtra instructions from the recruiter: {instructions}" if instructions else ""))
        tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 15}]
        messages = [{"role": "user", "content": user_msg}]
        found_urls, notes = {}, []
        for _ in range(6):  # resume pause_turn a few times at most
            resp = claude_usage.create("online_search", model=model, max_tokens=16000, system=RESEARCH_SYSTEM,
                                       tools=tools, messages=messages, output_config={"effort": "medium"})
            for b in resp.content:
                if b.type == "web_search_tool_result" and isinstance(b.content, list):
                    for r in b.content:
                        url = getattr(r, "url", None)
                        if url:
                            found_urls[_norm(url)] = getattr(r, "title", "")
                elif b.type == "text":
                    notes.append(b.text)
            if resp.stop_reason == "refusal":
                raise RuntimeError("The model declined this search. Try rephrasing the instructions.")
            if resp.stop_reason != "pause_turn":
                break
            messages = [{"role": "user", "content": user_msg}, {"role": "assistant", "content": resp.content}]
        research = "\n".join(notes).strip()
        if not research:
            raise RuntimeError("Web search returned nothing usable. Try broader instructions.")
        extracted = ranking._call(
            "Extract the candidate leads from the research notes into JSON. Only include people that the notes "
            "describe with a profile URL. Score match_score 0-100 against the job (skills, experience, location). "
            "Do not add people or URLs that are not in the notes.",
            f"<job>\n{ranking.job_brief(job)}\n</job>\n\n<research_notes>\n{research[:60000]}\n</research_notes>",
            LEADS_SCHEMA, max_tokens=16000, effort="low", purpose="search_extract",
            job_id=job_id, detail=f"search #{sid}: {job['title']}")
        count = 0
        for lead in extracted.get("leads", [])[:max_results]:
            url = (lead.get("profile_url") or "").strip()
            if not url or db.one("SELECT 1 FROM sourced_leads WHERE job_id=? AND profile_url=?", (job_id, url)):
                continue
            exp = lead.get("estimated_experience_years")
            db.insert("sourced_leads", {
                "search_id": sid, "job_id": job_id, "name": lead.get("name"), "headline": lead.get("headline"),
                "location": lead.get("location"), "profile_url": url, "source_site": lead.get("source_site"),
                "summary": lead.get("summary"), "skills": ", ".join(lead.get("skills") or []),
                "est_experience": exp if isinstance(exp, (int, float)) and exp >= 0 else None,
                "match_score": lead.get("match_score"), "match_reasons": lead.get("match_reasons"),
                "link_verified": 1 if _norm(url) in found_urls else 0})
            count += 1
        db.update("source_searches", sid, {"status": "done", "result_count": count})
        db.log("job", job_id, "online_search_done", f"{count} lead(s)")
    except Exception as e:
        db.update("source_searches", sid, {"status": "error", "error": str(e)[:1000]})
        db.log("job", job_id, "online_search_error", str(e)[:500])


def add_lead_to_job(lead_id, actor):
    """Turn a lead into a candidate + application. The profile summary stands in for a resume until one is uploaded."""
    from . import zoho
    lead = db.one("SELECT * FROM sourced_leads WHERE id=?", (lead_id,))
    if not lead:
        raise ValueError("Lead not found")
    if lead["application_id"]:
        return lead["application_id"]
    profile_text = (f"[Sourced online profile - not a resume]\nName: {lead['name']}\nHeadline: {lead['headline']}\n"
                    f"Location: {lead['location']}\nProfile: {lead['profile_url']} ({lead['source_site']})\n"
                    f"Skills: {lead['skills']}\nEstimated experience: {lead['est_experience'] or 'unknown'} years\n"
                    f"Summary: {lead['summary']}\nWhy they may fit: {lead['match_reasons']}")
    cid = db.insert("candidates", {"name": lead["name"], "current_title": lead["headline"],
                                   "location": lead["location"], "total_exp": lead["est_experience"],
                                   "resume_text": profile_text, "source": f"Online search ({lead['source_site']})"})
    app_id, _ = zoho.ensure_application(cid, lead["job_id"], actor)
    db.update("sourced_leads", lead_id, {"status": "added", "application_id": app_id})
    return app_id
