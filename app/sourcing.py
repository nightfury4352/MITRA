"""Find candidates online. Two search engines (setting `search_engine`):

claude (default):
 1. Claude researches the open web with its web search tool (public professional profiles: GitHub, portfolios,
    Stack Overflow, talks/blogs, public LinkedIn pages that show up in search results).
 2. A structured-output call turns the research notes into a clean list of leads with match scores.

ollama:
 1. MITRA builds a few search queries from the job (title, skills, location) and sends them to the Ollama web
    search API (ollama.com, needs a free account + API key). Only job details are sent, never candidate data.
 2. The selected AI engine (local LLM or Claude) reads the numbered results and picks the ones that are about one
    real person. Leads refer to a result NUMBER, so the model can't invent a profile URL.

Leads are suggestions only: a recruiter reviews each link and chooses "Add to job".
"""
import json
import re
import threading
import time
from urllib.parse import urlparse

import httpx

from . import claude_usage, db, mailer, models_catalog, ranking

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


# Ollama path: the model answers with result numbers instead of URLs.
RESULT_LEADS_SCHEMA = {
    "type": "object",
    "properties": {
        "leads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "result_no": {"type": "integer", "description": "the [number] of the search result"},
                    "name": {"type": "string"},
                    "headline": {"type": "string"},
                    "location": {"type": "string"},
                    "summary": {"type": "string"},
                    "skills": {"type": "array", "items": {"type": "string"}},
                    "estimated_experience_years": {"type": "number", "description": "-1 if unknown"},
                    "match_score": {"type": "integer", "description": "0-100 fit to the job"},
                    "match_reasons": {"type": "string"},
                },
                "required": ["result_no", "name", "headline", "location", "summary", "skills",
                             "estimated_experience_years", "match_score", "match_reasons"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["leads"],
    "additionalProperties": False,
}

RESULTS_SYSTEM = """You help a recruiter find potential candidates. You get a job and numbered web search results.
Pick ONLY results that are a page about ONE individual person's professional profile (for example a LinkedIn /in/
page, a GitHub user page, a personal portfolio or blog). Skip job ads, company pages, lists of many people, news and
course pages. Use only facts written in that result; never invent names or details. For each pick give its result
number, the person's name, headline, location ('' if unknown), a 1-2 sentence summary, skills seen, estimated years
of experience (-1 if unknown), a 0-100 match score against the job (skills, experience, location) and the reasons.
Do not use or guess age, gender, religion, ethnicity, health or other protected attributes."""

SEARCH_TIMEOUT = 30
RESULTS_PER_QUERY = 10   # Ollama's maximum
BATCH_LOCAL = 8          # results per local-LLM call (small context window)
MAX_BATCHES_LOCAL = 4    # ≈ 1-2 min each on this laptop

_search_fn = None        # tests replace the web search with a fake (set_search_fn)


def set_search_fn(fn):
    global _search_fn
    _search_fn = fn


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)


def engine():
    return "ollama" if db.get_setting("search_engine", "claude") == "ollama" else "claude"


def engine_label():
    if engine() == "ollama":
        return "Ollama web search + " + ranking.engine_label()
    return "Claude web search"


def ready():
    """(ok, message) — can a search start right now?"""
    if engine() == "ollama":
        if not db.get_setting("ollama_api_key") and _search_fn is None:
            return False, "Add your Ollama API key in Settings → AI engine → Find candidates online."
        if not ranking.configured():
            return False, "Add your Claude API key in Settings, or switch the AI engine to the local LLM."
        return True, ""
    if not db.get_setting("anthropic_api_key"):
        return False, ("Claude web search needs a Claude API key. Add it in Settings, or choose Ollama web search "
                       "under Settings → AI engine → Find candidates online.")
    return True, ""


def ollama_web_search(query, max_results=RESULTS_PER_QUERY, purpose="web_search", job_id=None, detail=""):
    """One Ollama web search → [{"title", "url", "content"}]. Logged in local_llm_calls (model 'ollama-web-search')."""
    if _search_fn is not None:
        return _search_fn(query, max_results)
    if mailer.safe_mode():
        raise RuntimeError("safe mode: real web search blocked")
    key = db.get_setting("ollama_api_key")
    if not key:
        raise RuntimeError("Add your Ollama API key in Settings → AI engine → Find candidates online.")
    url = db.get_setting("ollama_search_url", "https://ollama.com/api/web_search") or "https://ollama.com/api/web_search"
    t0 = time.time()
    row = {"created_at": db.now(), "purpose": purpose, "model": "ollama-web-search", "job_id": job_id,
           "detail": (detail or query)[:200]}
    try:
        r = httpx.post(url, json={"query": query, "max_results": max(1, min(10, int(max_results)))},
                       headers={"Authorization": f"Bearer {key}"}, timeout=SEARCH_TIMEOUT)
        if r.status_code in (401, 403):
            raise RuntimeError("Ollama rejected the API key. Create a new one at ollama.com/settings/keys.")
        if r.status_code == 429:
            raise RuntimeError("Ollama web search limit reached for now. Try again later.")
        r.raise_for_status()
        results = [x for x in (r.json().get("results") or []) if isinstance(x, dict) and x.get("url")]
    except httpx.HTTPError as e:
        err = f"Ollama web search failed: {e}"
        db.insert("local_llm_calls", dict(row, status="error", error=err[:1000],
                                          duration_ms=int((time.time() - t0) * 1000)))
        raise RuntimeError(err)
    except RuntimeError as e:
        db.insert("local_llm_calls", dict(row, status="error", error=str(e)[:1000],
                                          duration_ms=int((time.time() - t0) * 1000)))
        raise
    db.insert("local_llm_calls", dict(row, status="ok", duration_ms=int((time.time() - t0) * 1000)))
    return results


def _skills(text, n=3):
    return [s.strip() for s in re.split(r"[,;/\n]+", text or "") if s.strip()][:n]


def search_queries(job, instructions=""):
    """A few web searches built from the job only (title, skills, location) — never candidate data."""
    title = (job["title"] or "").strip()
    loc = (job["location"] or "").strip()
    sk = _skills(job["must_have_skills"])
    two = " ".join(sk[:2])
    q = [f'site:linkedin.com/in "{title}" {loc}',
         f"site:github.com {two} {loc}" if two else f"site:github.com {title} {loc}",
         f'"{title}" {" ".join(sk)} {loc} profile',
         f"{title} {loc} portfolio OR resume"]
    if instructions:
        q.insert(1, f"{title} {instructions[:120]}")
    return [re.sub(r"\s+", " ", x).strip() for x in q][:5]


def _host(url):
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""


def _run_ollama(sid, job, instructions, max_results):
    found = []                          # ordered unique results
    seen = set()
    errors = []
    for q in search_queries(job, instructions):
        try:
            for r in ollama_web_search(q, job_id=job["id"], detail=f"search #{sid}: {q}"):
                k = _norm(r["url"])
                if k not in seen:
                    seen.add(k)
                    found.append(r)
        except RuntimeError as e:
            errors.append(str(e))
            if "API key" in str(e) or "limit" in str(e):
                break                   # every next query would fail the same way
    if not found:
        raise RuntimeError(errors[0] if errors else "Web search returned nothing. Try broader instructions.")
    local = ranking.engine() == "local"
    brief = ranking.job_brief(job)
    if local:
        brief = brief[:2500]
    size = BATCH_LOCAL if local else len(found)
    batches = [found[i:i + size] for i in range(0, len(found), size)][:MAX_BATCHES_LOCAL if local else 1]
    leads = []
    for b_no, batch in enumerate(batches):
        offset = b_no * size
        listing = "\n\n".join(
            f"[{offset + i + 1}] URL: {r['url']}\nTITLE: {(r.get('title') or '')[:200]}\n"
            f"TEXT: {(r.get('content') or '')[:500 if local else 1500]}" for i, r in enumerate(batch))
        extra = f"\n\nExtra instructions from the recruiter: {instructions}" if instructions else ""
        out = ranking._call(RESULTS_SYSTEM, f"<job>\n{brief}\n</job>{extra}\n\n<search_results>\n{listing}\n"
                            "</search_results>", RESULT_LEADS_SCHEMA, max_tokens=4000 if local else 16000,
                            effort="low", purpose="search_extract", job_id=job["id"],
                            detail=f"search #{sid}: {job['title']}")
        for lead in out.get("leads", []):
            n = lead.get("result_no")
            if not isinstance(n, int) or not (offset < n <= offset + len(batch)):
                continue                # not one of this batch's results → dropped (no invented URLs)
            r = found[n - 1]
            leads.append(dict(lead, profile_url=r["url"], source_site=_host(r["url"])))
        if len(leads) >= max_results:
            break
    leads.sort(key=lambda x: -(x.get("match_score") or 0))
    return leads[:max_results], {_norm(r["url"]) for r in found}


_auto_add = {}  # search id → (min match score, actor): leads at/above the score are added to the job when found


def start_search(job_id, instructions, max_results, actor, auto_add_min=None):
    sid = db.insert("source_searches", {"job_id": job_id, "instructions": instructions, "created_by": actor})
    if auto_add_min:
        _auto_add[sid] = (float(auto_add_min), actor)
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
        if engine() == "ollama":
            leads, found = _run_ollama(sid, job, instructions, max_results)
            _save_leads(sid, job_id, leads, found, max_results)
            return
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
        _save_leads(sid, job_id, extracted.get("leads", []), found_urls, max_results)
    except Exception as e:
        db.update("source_searches", sid, {"status": "error", "error": str(e)[:1000]})
        db.log("job", job_id, "online_search_error", str(e)[:500])


def _save_leads(sid, job_id, leads, found_urls, max_results):
    count, added = 0, 0
    auto = _auto_add.pop(sid, None)
    for lead in leads[:max_results]:
        url = (lead.get("profile_url") or "").strip()
        if not url or db.one("SELECT 1 FROM sourced_leads WHERE job_id=? AND profile_url=?", (job_id, url)):
            continue
        exp = lead.get("estimated_experience_years")
        score = lead.get("match_score")
        lid = db.insert("sourced_leads", {
            "search_id": sid, "job_id": job_id, "name": lead.get("name"), "headline": lead.get("headline"),
            "location": lead.get("location"), "profile_url": url, "source_site": lead.get("source_site"),
            "summary": lead.get("summary"), "skills": ", ".join(lead.get("skills") or []),
            "est_experience": exp if isinstance(exp, (int, float)) and exp >= 0 else None,
            "match_score": max(0, min(100, score)) if isinstance(score, (int, float)) else None,
            "match_reasons": lead.get("match_reasons"),
            "link_verified": 1 if _norm(url) in found_urls else 0})
        count += 1
        if auto and isinstance(score, (int, float)) and score >= auto[0]:
            add_lead_to_job(lid, auto[1])  # ranked like any applicant (if auto-ranking is ON)
            added += 1
    db.update("source_searches", sid, {"status": "done", "result_count": count})
    db.log("job", job_id, "online_search_done", f"{count} lead(s) via {engine_label()}"
           + (f"; {added} added to the job" if auto else ""))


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
