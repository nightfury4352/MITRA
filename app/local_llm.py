"""Local LLM engine (Ollama) — an alternative to the Claude API for ranking and drafting.

The model runs on this laptop, so resumes never leave it. Every call is logged in `local_llm_calls`
(no cost — it runs on your own hardware). Online candidate search can use Ollama's web search API
(sourcing.py, setting `search_engine`), which also logs here as model 'ollama-web-search'.
"""
import json
import time

import httpx

from . import db

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS local_llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT,
    purpose TEXT,
    model TEXT,
    status TEXT,                  -- ok, error
    error TEXT,
    duration_ms INTEGER,
    prompt_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    application_id INTEGER,
    job_id INTEGER,
    detail TEXT
);
"""

DEFAULT_MODEL = "qwen3:4b"
# CPU-only laptop with little free memory: keep the prompt (~2.5k tokens of resume) and the context window small.
# A bigger window needs more RAM; when Windows has to swap, one resume can take 10+ minutes instead of ~1.5.
MAX_RESUME_CHARS = 9000
NUM_CTX = 6144


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)


def base_url():
    return (db.get_setting("local_llm_url", "http://127.0.0.1:11434") or "http://127.0.0.1:11434").rstrip("/")


def model():
    return db.get_setting("local_llm_model", DEFAULT_MODEL) or DEFAULT_MODEL


def installed_models():
    """Names of models downloaded in Ollama, or [] if Ollama isn't running."""
    try:
        r = httpx.get(base_url() + "/api/tags", timeout=5)
        r.raise_for_status()
        return sorted(m["name"] for m in r.json().get("models", []))
    except Exception:
        return []


def status():
    """('ok' | 'no_model' | 'not_running', message)"""
    try:
        r = httpx.get(base_url() + "/api/version", timeout=5)
        r.raise_for_status()
        version = r.json().get("version", "?")
    except Exception:
        return "not_running", "Ollama is not running. Start it from the Start menu (it normally starts with Windows)."
    names = installed_models()
    m = model()
    if m not in names and f"{m}:latest" not in names:
        return "no_model", f"Ollama {version} is running, but the model '{m}' is not downloaded (ollama pull {m})."
    return "ok", f"Ollama {version} is running with {m}."


def _bounded(schema, max_items=8, max_len=700):
    """Copy of a JSON schema with list and text limits. Small models can otherwise loop on a list until the
    output limit, which is slow on a CPU and leaves half-written JSON."""
    if isinstance(schema, dict):
        out = {k: _bounded(v, max_items, max_len) for k, v in schema.items()}
        if out.get("type") == "array":
            out.setdefault("maxItems", max_items)
        elif out.get("type") == "string" and "enum" not in out:
            out.setdefault("maxLength", max_len)
        return out
    if isinstance(schema, list):
        return [_bounded(v, max_items, max_len) for v in schema]
    return schema


def _text(content):
    if isinstance(content, str):
        return content
    return "\n\n".join(b.get("text", "") for b in content if isinstance(b, dict))


def chat_json(system, content, schema, max_tokens=4000, purpose="other", **ref):
    """One structured call: Ollama constrains the output to `schema` and we parse it."""
    m = model()
    body = {
        "model": m, "stream": False, "think": False, "format": _bounded(schema),
        "messages": [{"role": "system", "content": system + "\nReply with compact JSON only. Keep every list to at most "
                      "6 short items and the summary to 2-3 sentences."},
                     {"role": "user", "content": _text(content)}],
        "options": {"temperature": 0.2, "num_ctx": int(db.get_setting("local_llm_ctx", str(NUM_CTX)) or NUM_CTX),
                    "num_predict": min(max_tokens, 1500), "repeat_penalty": 1.1},
        "keep_alive": "15m",
    }
    t0 = time.time()
    row = {"created_at": db.now(), "purpose": purpose, "model": m, "application_id": ref.get("application_id"),
           "job_id": ref.get("job_id"), "detail": (ref.get("detail") or "")[:200]}
    try:
        timeout = float(db.get_setting("local_llm_timeout", "900") or 900)
        for attempt in (1, 2):  # one retry if the model's JSON comes back broken
            r = httpx.post(base_url() + "/api/chat", json=body, timeout=timeout)
            if r.status_code == 400 and "think" in r.text.lower():  # older Ollama / model without a thinking switch
                body.pop("think")
                r = httpx.post(base_url() + "/api/chat", json=body, timeout=timeout)
            r.raise_for_status()
            data = r.json()
            text = (data.get("message") or {}).get("content", "")
            try:
                result = json.loads(text)
                break
            except json.JSONDecodeError:
                if attempt == 2:
                    raise
                body["options"]["temperature"] = 0.0
        db.insert("local_llm_calls", dict(row, status="ok", duration_ms=int((time.time() - t0) * 1000),
                                          prompt_tokens=data.get("prompt_eval_count") or 0,
                                          output_tokens=data.get("eval_count") or 0))
        return result
    except httpx.ConnectError:
        err = "Local LLM (Ollama) is not running. Start Ollama, or switch the ranking engine to Claude in Settings."
    except json.JSONDecodeError:
        err = "The local model returned text that is not valid JSON. Try again or use a larger model."
    except Exception as e:
        err = f"Local LLM error: {e}"
    db.insert("local_llm_calls", dict(row, status="error", error=err[:1000], duration_ms=int((time.time() - t0) * 1000)))
    raise RuntimeError(err)


def usage(days=30):
    since = db.query("SELECT datetime('now', ?, 'localtime') t", (f"-{int(days)} days",))[0]["t"]
    r = db.one("""SELECT COUNT(*) n, SUM(status='ok') ok, SUM(status='error') errors, AVG(CASE WHEN status='ok'
                  AND purpose='ranking' THEN duration_ms END) avg_rank_ms, SUM(prompt_tokens) pin, SUM(output_tokens) pout
                  FROM local_llm_calls WHERE created_at >= ?""", (since,))
    recent = db.query("SELECT * FROM local_llm_calls ORDER BY id DESC LIMIT 15")
    return {"summary": r, "recent": recent, "days": days}
