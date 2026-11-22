"""Every Claude API request the app makes goes through `create()` here, and every attempt is logged.

How nothing gets missed:
  * a row is written BEFORE the request is sent (status 'in_flight') and completed afterwards — so a call that is
    interrupted by a crash or restart still shows up (marked 'interrupted' on the next start);
  * the SDK's own silent retries are switched off (max_retries=0); this module retries instead and logs every
    attempt as its own row, so retried requests are counted too;
  * failures (bad key, rate limits, overload, network errors, refusals, cut-off answers) are logged with the error;
  * the API key itself is never stored — only a hint (last 4 characters) so usage can be split per key.
Costs are estimates from public list prices; the Anthropic Console (console.anthropic.com → Usage) is the bill.
"""
import contextvars
import time
from datetime import datetime, timedelta

import anthropic

from . import db

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT,
    finished_at TEXT,
    purpose TEXT,                 -- ranking, jd_draft, linkedin_post, outreach_email, online_search, search_extract, key_test
    status TEXT,                  -- in_flight, ok, error, refused, cut_off, interrupted
    attempt INTEGER DEFAULT 1,
    key_hint TEXT,
    model_requested TEXT,
    model_used TEXT,
    endpoint TEXT,                -- messages / beta.messages
    request_id TEXT,
    http_status INTEGER,
    error TEXT,
    stop_reason TEXT,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    web_searches INTEGER DEFAULT 0,
    duration_ms INTEGER,
    cost_usd REAL DEFAULT 0,
    job_id INTEGER,
    application_id INTEGER,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_api_calls_created ON api_calls(created_at);
"""

PURPOSE_LABELS = {
    "ranking": "Resume ranking", "jd_draft": "JD drafting", "linkedin_post": "LinkedIn post drafting",
    "outreach_email": "Outreach email drafting", "online_search": "Online search (web)",
    "search_extract": "Online search (extract)", "key_test": "Key test", "hod_email": "Reading HOD email (agent)",
    "whatsapp_chat": "WhatsApp chat (agent)",
    "other": "Other",
}

# USD per million tokens: (input, output, cache read). Cache writes bill at 1.25x input. Web search: $10 / 1,000.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20), "claude-opus-5": (5.0, 25.0, 0.50), "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-opus-4-7": (5.0, 25.0, 0.50), "claude-opus-4-6": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10), "claude-sonnet-5": (2.0, 10.0, 0.20), "claude-sonnet-4-6": (3.0, 15.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01), "claude-haiku-4-5": (1.0, 5.0, 0.10),  # see models_catalog for tiers
    "claude-fable-5-2": (8.0, 40.0, 0.20), "claude-fable-5-1": (10.0, 50.0, 1.0), "claude-fable-5": (10.0, 50.0, 1.0),
}
WEB_SEARCH_PER_CALL = 0.01

RETRYABLE = (anthropic.RateLimitError, anthropic.InternalServerError, anthropic.APIConnectionError)
MAX_ATTEMPTS = 4

# who is calling (set by callers so each row can link back to a job / candidate)
context = contextvars.ContextVar("claude_call_context", default={})


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)
        if "estimated" not in {r[1] for r in c.execute("PRAGMA table_info(api_calls)").fetchall()}:
            c.execute("ALTER TABLE api_calls ADD COLUMN estimated INTEGER DEFAULT 0")
        c.execute("UPDATE api_calls SET status='interrupted', error='App stopped while this request was in progress "
                  "(it may still have been billed)' WHERE status='in_flight'")
    backfill_untracked_rankings()


def backfill_untracked_rankings():
    """Rankings that finished before this log existed get a reconstructed row, so nothing is missing.
    Time, candidate and job are exact; tokens/cost are estimated (~4 characters per token, thinking not included)."""
    from . import ranking
    rows = db.query("""SELECT a.id, a.job_id, a.ranked_at, a.ai_result_json, c.name, c.resume_text, j.title, j.jd_text,
                       j.must_have_skills, j.nice_to_have_skills
                       FROM applications a JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                       WHERE a.ranked_at IS NOT NULL AND NOT EXISTS (
                         SELECT 1 FROM api_calls x WHERE x.application_id=a.id AND x.purpose='ranking' AND x.status='ok'
                         AND x.created_at <= a.ranked_at)""")
    if not rows:
        return 0
    model = db.get_setting("claude_model", "claude-opus-5-5")
    fixed = len(ranking.SYSTEM_PROMPT) + len(str(ranking.RESULT_SCHEMA)) + 600
    for r in rows:
        chars_in = fixed + len((r["resume_text"] or "")[:ranking.MAX_RESUME_CHARS]) + len(r["jd_text"] or "") \
            + len(r["must_have_skills"] or "") + len(r["nice_to_have_skills"] or "")
        inp, out = chars_in // 4, len(r["ai_result_json"] or "") // 4
        db.insert("api_calls", {
            "created_at": r["ranked_at"], "finished_at": r["ranked_at"], "purpose": "ranking", "status": "ok",
            "attempt": 1, "key_hint": key_hint(db.get_setting("anthropic_api_key")), "model_requested": model,
            "model_used": model, "endpoint": "beta.messages", "http_status": 200, "stop_reason": "end_turn",
            "input_tokens": inp, "output_tokens": out, "cost_usd": estimate_cost(model, inp, out, 0, 0, 0),
            "job_id": r["job_id"], "application_id": r["id"], "detail": r["name"], "estimated": 1,
            "error": None})
    db.log("system", 0, "usage_backfilled", f"{len(rows)} ranking call(s) made before usage tracking was added")
    return len(rows)


def key_hint(key):
    return f"…{key[-4:]}" if key and len(key) >= 8 else "(unknown)"


def price_for(model, prompt_tokens=0):
    from . import models_catalog
    if model and model in {m[0] for m in models_catalog.MODELS}:
        return models_catalog.price(model, prompt_tokens)
    if not model:
        return PRICES["claude-opus-5-5"]
    for name in sorted(PRICES, key=len, reverse=True):  # e.g. a fallback model not in the picker
        if model.startswith(name):
            return PRICES[name]
    return PRICES["claude-opus-5-5"]


def estimate_cost(model, inp, out, cw, cr, searches):
    pi, po, pcr = price_for(model, inp + cw + cr)
    return round((inp * pi + out * po + cw * pi * 1.25 + cr * pcr) / 1e6 + searches * WEB_SEARCH_PER_CALL, 6)


def create(purpose, beta=False, **kwargs):
    """Send one Messages API request (with logged retries). Returns the response or raises the last error."""
    key = db.get_setting("anthropic_api_key")
    if not key:
        raise RuntimeError("Claude API key is not set. Add it in Settings → Claude AI.")
    client = anthropic.Anthropic(api_key=key, max_retries=0, timeout=600)
    ctx = context.get() or {}
    last_err = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        row = db.insert("api_calls", {
            "purpose": purpose, "status": "in_flight", "attempt": attempt, "key_hint": key_hint(key),
            "model_requested": kwargs.get("model"), "endpoint": "beta.messages" if beta else "messages",
            "job_id": ctx.get("job_id"), "application_id": ctx.get("application_id"), "detail": ctx.get("detail")})
        t0 = time.monotonic()
        try:
            api = client.beta.messages if beta else client.messages
            resp = api.create(**kwargs)
        except Exception as e:  # log EVERY failure, retryable or not
            status = getattr(e, "status_code", None)
            db.update("api_calls", row, {
                "status": "error", "finished_at": db.now(), "duration_ms": int((time.monotonic() - t0) * 1000),
                "http_status": status, "error": f"{type(e).__name__}: {str(e)[:900]}",
                "request_id": getattr(getattr(e, "response", None), "headers", {}).get("request-id")
                if getattr(e, "response", None) is not None else None})
            last_err = e
            if isinstance(e, RETRYABLE) and attempt < MAX_ATTEMPTS:
                retry_after = 0
                try:
                    retry_after = float(e.response.headers.get("retry-after", 0))
                except Exception:
                    pass
                time.sleep(max(retry_after, min(2 ** attempt, 30)))
                continue
            raise
        _record_success(row, resp, kwargs.get("model"), t0)
        return resp
    raise last_err


def _record_success(row, resp, model_requested, t0):
    u = getattr(resp, "usage", None)
    g = lambda name: int(getattr(u, name, 0) or 0) if u is not None else 0  # noqa: E731
    stu = getattr(u, "server_tool_use", None) if u is not None else None
    searches = int(getattr(stu, "web_search_requests", 0) or 0) if stu is not None else 0
    inp, out, cw, cr = g("input_tokens"), g("output_tokens"), g("cache_creation_input_tokens"), g("cache_read_input_tokens")
    model_used = getattr(resp, "model", None) or model_requested
    stop = getattr(resp, "stop_reason", None)
    status = {"refusal": "refused", "max_tokens": "cut_off"}.get(stop, "ok")
    db.update("api_calls", row, {
        "status": status, "finished_at": db.now(), "duration_ms": int((time.monotonic() - t0) * 1000),
        "model_used": model_used, "request_id": getattr(resp, "_request_id", None) or getattr(resp, "id", None),
        "stop_reason": stop, "input_tokens": inp, "output_tokens": out, "cache_write_tokens": cw,
        "cache_read_tokens": cr, "web_searches": searches,
        "cost_usd": estimate_cost(model_used, inp, out, cw, cr, searches), "http_status": 200})


# ------------------------------------------------------------------ dashboard numbers
def _sum(where="1=1", params=()):
    r = db.one(f"""SELECT COUNT(*) calls, SUM(status='ok') ok, SUM(status NOT IN ('ok','in_flight')) failed,
                   SUM(status='in_flight') in_flight,
                   COALESCE(SUM(input_tokens),0) inp, COALESCE(SUM(output_tokens),0) outp,
                   COALESCE(SUM(cache_write_tokens),0) cw, COALESCE(SUM(cache_read_tokens),0) cr,
                   COALESCE(SUM(web_searches),0) searches, COALESCE(SUM(cost_usd),0) cost,
                   MIN(created_at) first, MAX(created_at) last
                   FROM api_calls WHERE {where}""", params)
    return {k: (v or 0) if k not in ("first", "last") else v for k, v in r.items()}


def dashboard(days=30, purpose="", status="", key="", page=1, per_page=50):
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m-01")
    d7 = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    d30 = (now - timedelta(days=29)).strftime("%Y-%m-%d")
    totals = {"all": _sum(), "today": _sum("created_at >= ?", (today,)), "week": _sum("created_at >= ?", (d7,)),
              "month": _sum("created_at >= ?", (month,)), "d30": _sum("created_at >= ?", (d30,))}
    counts = {r["d"]: r for r in db.query(
        """SELECT substr(created_at,1,10) d, COUNT(*) calls, COALESCE(SUM(cost_usd),0) cost,
           COALESCE(SUM(input_tokens+output_tokens+cache_write_tokens+cache_read_tokens),0) tokens,
           SUM(status NOT IN ('ok','in_flight')) failed
           FROM api_calls WHERE created_at >= ? GROUP BY d""", ((now - timedelta(days=days - 1)).strftime("%Y-%m-%d"),))}
    daily = []
    for i in range(days - 1, -1, -1):
        d = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        r = counts.get(d) or {"calls": 0, "cost": 0, "tokens": 0, "failed": 0}
        daily.append({"date": d, "label": datetime.strptime(d, "%Y-%m-%d").strftime("%d %b"), "calls": r["calls"],
                      "cost": r["cost"], "tokens": r["tokens"], "failed": r["failed"] or 0})
    by_purpose = db.query("""SELECT purpose, COUNT(*) calls, SUM(status='ok') ok, SUM(status NOT IN ('ok','in_flight')) failed,
                             COALESCE(SUM(input_tokens),0) inp, COALESCE(SUM(output_tokens),0) outp,
                             COALESCE(SUM(cache_read_tokens),0) cr, COALESCE(SUM(web_searches),0) searches,
                             COALESCE(SUM(cost_usd),0) cost, ROUND(AVG(CASE WHEN status='ok' THEN duration_ms END)) avg_ms
                             FROM api_calls GROUP BY purpose ORDER BY cost DESC, calls DESC""")
    by_model = db.query("""SELECT COALESCE(model_used, model_requested) model, COUNT(*) calls, COALESCE(SUM(cost_usd),0) cost
                           FROM api_calls GROUP BY model ORDER BY calls DESC""")
    by_key = db.query("""SELECT key_hint, COUNT(*) calls, COALESCE(SUM(cost_usd),0) cost, MIN(created_at) first,
                         MAX(created_at) last FROM api_calls GROUP BY key_hint ORDER BY last DESC""")
    by_status = db.query("SELECT status, COUNT(*) n FROM api_calls GROUP BY status ORDER BY n DESC")
    where, params = ["1=1"], []
    if purpose:
        where.append("purpose=?"); params.append(purpose)
    if status:
        where.append("status=?"); params.append(status)
    if key:
        where.append("key_hint=?"); params.append(key)
    w = " AND ".join(where)
    total_rows = db.one(f"SELECT COUNT(*) n FROM api_calls WHERE {w}", params)["n"]
    rows = db.query(f"""SELECT a.*, c.name cand_name, j.title job_title FROM api_calls a
                        LEFT JOIN applications ap ON ap.id=a.application_id LEFT JOIN candidates c ON c.id=ap.candidate_id
                        LEFT JOIN jobs j ON j.id=a.job_id WHERE {w.replace('purpose', 'a.purpose').replace('status', 'a.status').replace('key_hint', 'a.key_hint')}
                        ORDER BY a.id DESC LIMIT ? OFFSET ?""", params + [per_page, (page - 1) * per_page])
    budget = float(db.get_setting("claude_monthly_budget", "0") or 0)
    estimated = db.one("SELECT COUNT(*) n, MIN(created_at) a, MAX(created_at) b FROM api_calls WHERE estimated=1")
    return {"totals": totals, "daily": daily, "daily_max": max([d["calls"] for d in daily] + [1]),
            "by_purpose": by_purpose, "by_model": by_model, "by_key": by_key, "by_status": by_status,
            "rows": rows, "total_rows": total_rows, "page": page, "pages": max(1, -(-total_rows // per_page)),
            "budget": budget, "estimated": estimated, "current_key": key_hint(db.get_setting("anthropic_api_key")),
            "labels": PURPOSE_LABELS}


CSV_COLUMNS = ["id", "created_at", "finished_at", "purpose", "status", "attempt", "key_hint", "model_requested", "model_used",
               "endpoint", "request_id", "http_status", "stop_reason", "input_tokens", "output_tokens",
               "cache_write_tokens", "cache_read_tokens", "web_searches", "duration_ms", "cost_usd", "job_id",
               "application_id", "detail", "estimated", "error"]


def all_rows():
    return db.query(f"SELECT {', '.join(CSV_COLUMNS)} FROM api_calls ORDER BY id")
