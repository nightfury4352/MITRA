"""Offer letter: generated from the released offer (HTML page + PDF), shared with the candidate as a private link.

The link is `{public_base_url}/webhooks/offer/{token}` — under /webhooks/ so the candidate can open it through the
ngrok tunnel; the token is long and random (one per offer), so only someone with the link can see the letter.
`/webhooks/offer/{token}.pdf` downloads the PDF. Opening is logged (`letter_viewed_at`).

Sending: WhatsApp (text inside the 24-hour window / text mode; outside it the Meta template named in
`whatsapp_template_offer`, 3 variables: first name, company, link — the owner creates and gets it approved) and email.
`offer_auto_send` (default 0) sends it the moment HR releases the offer; otherwise HR clicks the button.
"""
import html
import secrets
import textwrap
from datetime import datetime

from . import db

NEW_COLUMNS = {"offers": [("public_token", "TEXT"), ("letter_sent_at", "TEXT"), ("letter_viewed_at", "TEXT"),
                          # owner (27 Nov 2026): HR uploads the real offer letter; the candidate accepts it on the page
                          ("letter_file", "TEXT"), ("letter_name", "TEXT"), ("accepted_at", "TEXT"),
                          ("accept_seen", "INTEGER DEFAULT 1")]}
LETTER_TYPES = (".pdf", ".doc", ".docx")
MAX_LETTER = 8 * 1024 * 1024


def save_letter(aid, filename, data, actor):
    """HR uploads the offer letter (PDF / Word, ≤ 8 MB). Stored under uploads/offers. Returns the path."""
    import os
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in LETTER_TYPES:
        raise ValueError("Upload the offer letter as PDF or Word (.pdf, .doc, .docx).")
    if not data:
        raise ValueError("The file is empty.")
    if len(data) > MAX_LETTER:
        raise ValueError("The offer letter must be smaller than 8 MB.")
    o = db.one("SELECT id FROM offers WHERE application_id=?", (aid,))
    if not o:
        raise ValueError("Release the offer first (after the RFA is approved).")
    folder = os.path.join(db.UPLOAD_DIR, "offers")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"offer-{aid}-{secrets.token_hex(4)}{ext}")
    with open(path, "wb") as f:
        f.write(data)
    db.update("offers", o["id"], {"letter_file": path, "letter_name": os.path.basename(filename)[:150]})
    db.log("application", aid, "offer_letter_uploaded", os.path.basename(filename), actor)
    return path


def accept(aid):
    """The candidate clicked Accept on the offer page. Returns True the first time."""
    o = db.one("SELECT id, status FROM offers WHERE application_id=?", (aid,))
    if not o or o["status"] not in ("released",):
        return False
    db.update("offers", o["id"], {"status": "accepted", "accepted_at": db.now(), "accept_seen": 0})
    from . import engage
    db.log("application", aid, "offer_accepted_by_candidate", "Accepted on the offer letter page", "candidate")
    try:
        engage.add_note(aid, "🎉 Candidate has accepted the offer letter.", "candidate")
    except Exception:
        pass
    return True


def accepted_unseen():
    """The 'candidate has accepted offer letter' notifications HR hasn't dismissed yet."""
    return db.query("""SELECT o.id, o.application_id, o.accepted_at, c.name, j.title FROM offers o
                       JOIN applications a ON a.id=o.application_id JOIN candidates c ON c.id=a.candidate_id
                       JOIN jobs j ON j.id=a.job_id WHERE o.status='accepted' AND COALESCE(o.accept_seen,1)=0
                       ORDER BY o.accepted_at DESC""")


def init():
    with db.tx() as c:
        for table, cols in NEW_COLUMNS.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, ddl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    db._cols_cache.clear()


def _offer(aid):
    return db.one("""SELECT o.*, c.name, c.email, c.phone, c.location c_location, j.title job_title, j.location job_location,
                            j.department FROM offers o JOIN applications a ON a.id=o.application_id
                     JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE o.application_id=?""", (aid,))


def ensure_token(aid):
    o = db.one("SELECT id, public_token FROM offers WHERE application_id=?", (aid,))
    if not o:
        return None
    if not o["public_token"]:
        db.update("offers", o["id"], {"public_token": secrets.token_urlsafe(24)})
        o = db.one("SELECT id, public_token FROM offers WHERE application_id=?", (aid,))
    return o["public_token"]


def by_token(token):
    if not token or len(token) < 20:
        return None
    o = db.one("SELECT application_id FROM offers WHERE public_token=?", (token,))
    return o["application_id"] if o else None


def public_link(aid):
    o = db.one("SELECT public_token FROM offers WHERE application_id=?", (aid,))
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    return f"{base}/webhooks/offer/{o['public_token']}" if o and o["public_token"] and base else ""


def _date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%d %B %Y")
    except (TypeError, ValueError):
        return s or "to be agreed"


def paragraphs(aid):
    """(kind, text) blocks of the letter — one source for the HTML page and the PDF."""
    o = _offer(aid)
    company = db.get_setting("company_name", "Our Company")
    first = (o["name"] or "").split(" ")[0] or "there"
    released = (o["released_at"] or db.now())[:10]
    return [
        ("title", f"{company}"),
        ("small", f"Date: {_date(released)}"),
        ("small", f"Ref: OFFER-{o['id']:04d}"),
        ("p", f"Dear {o['name']},"),
        ("h", f"Offer of employment — {o['designation'] or o['job_title']}"),
        ("p", f"Hi {first}, we are delighted to offer you the position of {o['designation'] or o['job_title']} at {company}"
              + (f" in the {o['department']} team" if o["department"] else "") + ", on the terms below."),
        ("kv", f"Designation: {o['designation'] or o['job_title']}"),
        ("kv", f"Annual CTC: {o['ctc'] or 'as discussed'}"),
        ("kv", f"Date of joining: {_date(o['joining_date'])}"),
        ("kv", f"Work location: {o['job_location'] or 'as discussed'}"),
        ("p", "This offer is subject to satisfactory background and reference checks and the documents you have shared "
              "with us. A detailed appointment letter with the full terms and conditions will be issued on joining."),
        ("p", "Please confirm your acceptance by replying to our Talent Acquisition team (WhatsApp or email) within "
              "7 days of this letter."),
        ("p", "We look forward to welcoming you to the team."),
        ("p", "Warm regards,"),
        ("p", f"Talent Acquisition\n{company}"),
        ("small", "This letter was generated by MITRA, the recruitment system of " + company + "."),
    ]


def html_page(aid, token, public=False, message=""):
    o = db.one("SELECT status, letter_file, letter_name, accepted_at FROM offers WHERE application_id=?", (aid,)) or {}
    blocks = []
    for kind, text in paragraphs(aid):
        t = html.escape(text).replace("\n", "<br>")
        blocks.append({"title": f"<h1>{t}</h1>", "small": f"<p class=s>{t}</p>", "h": f"<h2>{t}</h2>",
                       "kv": f"<p class=kv>{t}</p>"}.get(kind, f"<p>{t}</p>"))
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>Offer letter</title><meta name=robots content=noindex><style>"
            "body{font:16px/1.55 Segoe UI,Arial,sans-serif;background:#eef2f7;color:#14233c;margin:0;padding:16px}"
            ".paper{max-width:720px;margin:0 auto;background:#fff;border-radius:12px;padding:28px 26px;box-shadow:0 4px 18px #0001}"
            "h1{margin:0 0 6px;color:#0b2a5b;font-size:24px}h2{font-size:18px;margin:22px 0 8px}.s{color:#5b6b82;font-size:13px;margin:2px 0}"
            ".kv{margin:4px 0;padding:6px 10px;background:#f2f6fb;border-radius:6px}.bar{max-width:720px;margin:0 auto 12px;display:flex;gap:8px}"
            "a.b{background:#0b5cff;color:#fff;text-decoration:none;padding:10px 16px;border-radius:22px;font-weight:600}"
            "@media print{.bar{display:none}body{background:#fff}.paper{box-shadow:none}}</style></head><body>"
            "<div class=bar>"
            + (f"<a class=b href='{html.escape(token)}/letter'>⬇ Download your offer letter</a>" if o.get("letter_file")
               else f"<a class=b href='{html.escape(token)}.pdf'>⬇ Download PDF</a>")
            + "</div>"
            + (f"<div class=bar><p style='margin:0;font-weight:600;color:#0f9d58'>{html.escape(message)}</p></div>" if message else "")
            + (("<div class=bar><form method=post action='" + html.escape(token) + "/accept' onsubmit=\"return confirm('Accept this offer?')\">"
                "<button class=b style='border:0;cursor:pointer;font:inherit;font-weight:600'>✅ I accept the offer</button></form></div>")
               if public and o.get("status") == "released" else "")
            + ("<div class=bar><p style='margin:0;font-weight:600;color:#0f9d58'>✅ You accepted this offer on "
               + html.escape((o.get("accepted_at") or "")[:16]) + ". Welcome aboard!</p></div>" if o.get("status") in ("accepted", "joined") and not message else "")
            + ("<div class=paper>" + "".join(blocks) + "</div>" if not o.get("letter_file")
               else "<div class=paper><p>Your offer letter is attached above — please download and read it, then accept it on this page.</p></div>")
            + "</body></html>")


def mark_viewed(aid):
    o = db.one("SELECT id, letter_viewed_at FROM offers WHERE application_id=?", (aid,))
    if o and not o["letter_viewed_at"]:
        db.update("offers", o["id"], {"letter_viewed_at": db.now()})
        db.log("application", aid, "offer_letter_opened", "", "candidate")


# ------------------------------------------------------------------ minimal PDF (text only, Helvetica, A4)
def _pdf_escape(s):
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf_bytes(aid):
    lines = []  # (font, size, text, gap_before)
    for kind, text in paragraphs(aid):
        font, size, width, gap = {"title": ("F2", 20, 50, 0), "h": ("F2", 13, 75, 14), "small": ("F1", 9, 110, 2),
                                  "kv": ("F1", 11, 90, 3)}.get(kind, ("F1", 11, 90, 10))
        first = True
        for para in text.split("\n"):
            for w in textwrap.wrap(para, width) or [""]:
                lines.append((font, size, w, gap if first else 0))
                first = False
    pages, cur, y = [], [], 790
    for font, size, text, gap in lines:
        y -= gap + size * 1.45
        if y < 60:
            pages.append(cur)
            cur, y = [], 790 - size * 1.45
        cur.append(f"BT /{font} {size} Tf 56 {y:.1f} Td ({_pdf_escape(text)}) Tj ET")
    pages.append(cur)
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]
    kids = []
    for content in pages:
        stream = "\n".join(content).encode("latin-1", "replace")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {len(objs)} 0 R "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        body = o if isinstance(o, bytes) else o.encode("latin-1")
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


# ------------------------------------------------------------------ sending the link
def send(aid, actor):
    """WhatsApp + email with the private link. Returns (ok, message)."""
    ensure_token(aid)
    link = public_link(aid)
    if not link:
        return False, "Set the public address (Settings → public_base_url, the ngrok https address) first."
    o = _offer(aid)
    company = db.get_setting("company_name", "Our Company")
    first = (o["name"] or "").split(" ")[0] or "there"
    text = (f"Hi {first}, congratulations! 🎉 Your offer letter for {o['designation'] or o['job_title']} at {company} "
            f"is ready. Open it, download it and accept it here: {link}")
    results, sent = [], False
    from . import whatsapp
    conv = whatsapp.conversation(aid)
    if conv and conv["opted_in"]:
        tmpl = db.get_setting("whatsapp_template_offer")
        if not whatsapp.text_mode() and not whatsapp.in_window(conv) and tmpl:
            ok, msg = whatsapp.send_named_template(aid, tmpl, [first, company, link], text, actor)
        else:
            ok, msg = whatsapp.send_text(aid, text, actor)
        results.append(f"WhatsApp: {'sent' if ok else msg}")
        sent = sent or ok
    else:
        results.append("WhatsApp: candidate has not opted in")
    if o["email"]:
        from . import engage, mailer
        body = (f"Hi {first},\n\nCongratulations! We're delighted to offer you the position of "
                f"{o['designation'] or o['job_title']} at {company}.\n\n"
                + ("Your offer letter is attached. " if o.get("letter_file") else "")
                + f"Please open it and accept the offer here:\n{link}\n\n"
                f"Warm regards,\nTalent Acquisition\n{company}")
        att = []
        if o.get("letter_file"):
            import os
            try:
                ext = os.path.splitext(o["letter_file"])[1].lower()
                mime = {".pdf": "application/pdf", ".doc": "application/msword",
                        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}.get(ext, "application/octet-stream")
                att = [(o.get("letter_name") or f"Offer letter{ext}", open(o["letter_file"], "rb").read(), mime)]
            except OSError:
                att = []
        status, err = engage.send_email(aid, o["email"], f"Your offer letter: {o['designation'] or o['job_title']} at {company}",
                                        body, mailer.default_channel(), "offer", actor, attachments=att or None)
        results.append(f"Email: {status}{(' — ' + err) if err else ''}")
        sent = sent or status not in ("failed",)
    if sent:
        db.update("offers", o["id"], {"letter_sent_at": db.now()})
    db.log("application", aid, "offer_letter_sent" if sent else "offer_letter_not_sent", "; ".join(results), actor)
    return sent, "; ".join(results)
