"""Outbound events to Copilot Studio agent flows / Power Automate (HTTP trigger)."""
import json
import os
import threading

import httpx

from . import db

EVENT_SETTING = {
    "job_post.review_requested": "flow_url_job_post_review",
    "job_post.approved": "flow_url_job_post_approved",
    "candidate.outreach": "flow_url_outreach",
    "approval.requested": "flow_url_approval_requested",
    "stage.changed": "flow_url_stage_changed",
    "report.weekly": "flow_url_report_weekly",
    "sla.breached": "flow_url_sla_breached",
}


def url_for(event):
    key = EVENT_SETTING.get(event)
    return db.get_setting(key) if key else ""


def emit(event, payload, wait=False):
    """POST {event, data} to the configured flow URL. Returns True if a URL is configured.

    Non-blocking by default so the UI never waits on Microsoft.
    """
    url = url_for(event)
    if not url:
        return False
    from . import demo
    if demo.payload(payload):   # demo data never reaches a flow (app/demo.py)
        return False
    if os.environ.get("MITRA_SAFE_MODE") == "1":  # tests: never call real flows
        db.insert("flow_events", {"direction": "out", "event": event, "payload": json.dumps({"event": event})[:20000],
                                  "status": "safe_mode", "response": "not sent (MITRA_SAFE_MODE)"})
        return False
    body = {"event": event, "data": payload}
    if wait:
        return _send(url, event, body)
    threading.Thread(target=_send, args=(url, event, body), daemon=True).start()
    return True


def _send(url, event, body):
    status, resp = "error", ""
    try:
        headers = {"Content-Type": "application/json", "X-MITRA-Event": event}
        r = httpx.post(url, json=body, headers=headers, timeout=30)
        status = "ok" if r.status_code < 300 else f"http_{r.status_code}"
        resp = r.text[:2000]
    except Exception as e:
        resp = str(e)
    db.insert("flow_events", {"direction": "out", "event": event, "payload": json.dumps(body)[:20000],
                              "status": status, "response": resp})
    return status == "ok"


def log_inbound(event, payload, status="ok", response=""):
    db.insert("flow_events", {"direction": "in", "event": event, "payload": json.dumps(payload)[:20000],
                              "status": status, "response": response})
