"""Claude models TalentFlow can use, with prices and which request options each one accepts.

Prices are USD per million tokens (list prices; the Anthropic Console is the bill).
  fallbacks  — accepts the server-side refusal fallback (`fallbacks="default"`, beta server-side-fallback-2026-07-01)
  effort     — accepts output_config.effort
  web_search — accepts the web_search_20260209 tool (used by "Find candidates online")
"""

MODELS = [
    # id, label, input, output, cache_read, fallbacks, effort, web_search, note
    ("claude-haiku-5-5", "Claude Haiku 5.5 — cheapest (recommended)", 0.10, 0.50, 0.01, False, True, False,
     "Fast and very low cost. Prompts over 100K tokens bill at $0.50 / $2.50 (resumes never get close)."),
    ("claude-haiku-4-5", "Claude Haiku 4.5 — previous Haiku", 1.00, 5.00, 0.10, False, False, False,
     "Older and 10x the price of Haiku 5.5; only for comparison."),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5 — balanced", 2.00, 10.00, 0.10, True, True, True,
     "Stronger judgement on borderline resumes; about 20x Haiku 5.5."),
    ("claude-sonnet-4-6", "Claude Sonnet 4.6", 3.00, 15.00, 0.30, False, True, True, ""),
    ("claude-opus-5-5", "Claude Opus 5.5 — most thorough Opus", 4.00, 20.00, 0.20, True, True, True,
     "Best for senior / niche roles; about 40x Haiku 5.5."),
    ("claude-opus-4-8", "Claude Opus 4.8", 5.00, 25.00, 0.50, False, True, True, ""),
    ("claude-fable-5-2", "Claude Fable 5.2 — most capable", 8.00, 40.00, 0.20, True, True, True,
     "Top capability at the highest price; rarely needed for ranking."),
]

DEFAULT_MODEL = "claude-haiku-5-5"          # smallest credit consumption
DEFAULT_SEARCH_MODEL = "claude-sonnet-5-5"  # cheapest model confirmed for the web search tool

_BY_ID = {m[0]: m for m in MODELS}


def info(model_id):
    m = _BY_ID.get(model_id)
    if not m:  # unknown / custom id: assume the most conservative feature set, Opus-level price for estimates
        return {"id": model_id, "label": model_id, "input": 4.0, "output": 20.0, "cache_read": 0.4,
                "fallbacks": False, "effort": True, "web_search": False, "note": "Custom model id"}
    return {"id": m[0], "label": m[1], "input": m[2], "output": m[3], "cache_read": m[4], "fallbacks": m[5],
            "effort": m[6], "web_search": m[7], "note": m[8]}


def choices():
    return [info(m[0]) for m in MODELS]


def search_choices():
    return [c for c in choices() if c["web_search"]]


def price(model_id, prompt_tokens=0):
    """(input, output, cache_read) per MTok, including Haiku 5.5's long-prompt rate card."""
    i = info(model_id)
    if model_id.startswith("claude-haiku-5-5") and prompt_tokens > 100_000:
        return 0.50, 2.50, 0.05
    return i["input"], i["output"], i["cache_read"]


# typical tokens for one resume ranking (estimated from the 47 imported resumes, thinking not included)
TYPICAL_RANKING = {"input": 3400, "output": 800}


def cost_per_resume(model_id):
    pi, po, _ = price(model_id)
    # thinking adds output tokens; assume ~1,000 extra at medium effort for models that think by default
    out = TYPICAL_RANKING["output"] + (0 if model_id == "claude-haiku-4-5" else 1000)
    return (TYPICAL_RANKING["input"] * pi + out * po) / 1e6
