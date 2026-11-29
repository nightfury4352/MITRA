"""Sign-in for MITRA staff (owner, 28 Nov 2026): a login page with a user name and password per person.

* users.username / users.password_hash (PBKDF2-SHA256, salted). Demo accounts are created once (`login_seed_v1`):
  admin, ceo, hrhead, hr, finance, recruiter, hod, panel — password = user name (the owner's choice for now; change
  them in Settings → Users & access → Sign-in).
* The session is a signed cookie (`mitra_session` = user id . expiry . HMAC) — nothing is stored server side.
* An Admin may still "view as" another person (the old switcher), only while signed in as Admin.
* The in-process TestClient (client host "testclient") keeps the old `uid` cookie, so the existing tests run unchanged.
"""
import hashlib
import hmac
import os
import re
import secrets
import time

from . import db

COOKIE = "mitra_session"
MAX_AGE = 60 * 60 * 12          # 12 hours
ITERATIONS = 120_000

# user name, display name, role — the password is the same as the user name (owner, 28 Nov 2026)
DEMO_USERS = [
    ("admin", "Admin", "ADMIN"),
    ("ceo", "CEO", "CEO"),
    ("hrhead", "HR Head", "HR"),
    ("hr", "HR Executive", "HR"),
    ("finance", "Finance Head", "FINANCE"),
    ("recruiter", "Recruiter", "RECRUITER"),
    ("hod", "Hiring Manager (HOD)", "HOD"),
    ("panel", "Interview Panel", "PANEL"),
]

# pages anyone may open without signing in (each public path checks its own secret / candidate login)
OPEN_PREFIXES = ("/login", "/logout", "/static/", "/webhooks/", "/api/", "/portal", "/vendor", "/favicon")


def init():
    with db.tx() as c:
        have = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
        for name, ddl in (("username", "TEXT"), ("password_hash", "TEXT"), ("last_login_at", "TEXT")):
            if name not in have:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_username ON users(lower(username)) WHERE username IS NOT NULL")
    db._cols_cache.clear()
    if not db.get_setting("session_secret"):
        db.set_setting("session_secret", secrets.token_hex(32))
    if db.get_setting("login_seed_v1") != "1":
        seed_demo_users()
        db.set_setting("login_seed_v1", "1")


def seed_demo_users():
    """Creates the demo sign-ins once. An existing Admin user gets the 'admin' sign-in; the others are new users."""
    for username, name, role in DEMO_USERS:
        if db.one("SELECT 1 FROM users WHERE lower(username)=?", (username,)):
            continue
        u = db.one("SELECT id FROM users WHERE role='ADMIN' AND username IS NULL ORDER BY id LIMIT 1") if role == "ADMIN" else None
        uid = u["id"] if u else db.insert("users", {"name": name, "role": role})
        db.update("users", uid, {"username": username, "password_hash": hash_password(username)})
    db.log("system", 0, "login_users_created", ", ".join(u for u, _, _ in DEMO_USERS), "system")


# ---------------------------------------------------------------- passwords
def hash_password(password):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf8"), salt.encode(), ITERATIONS).hex()
    return f"pbkdf2${ITERATIONS}${salt}${dk}"


def check_password(password, stored):
    try:
        _, it, salt, dk = (stored or "").split("$")
        got = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf8"), salt.encode(), int(it)).hex()
        return hmac.compare_digest(got, dk)
    except Exception:
        return False


def authenticate(username, password):
    u = db.one("SELECT * FROM users WHERE lower(username)=?", ((username or "").strip().lower(),))
    if not u or u.get("active") == 0 or not check_password(password or "", u.get("password_hash")):
        return None
    db.update("users", u["id"], {"last_login_at": db.now()})
    return u


def set_login(uid, username, password, actor):
    """Settings → Users & access → Sign-in: give a person a user name and (new) password."""
    username = re.sub(r"[^a-z0-9._-]", "", (username or "").strip().lower())[:40]
    if not username:
        raise ValueError("User name: letters, digits, dot, dash or underscore.")
    other = db.one("SELECT id FROM users WHERE lower(username)=? AND id<>?", (username, uid))
    if other:
        raise ValueError(f"The user name '{username}' is already taken.")
    data = {"username": username}
    if password:
        if len(password) < 3:
            raise ValueError("The password must have at least 3 characters.")
        data["password_hash"] = hash_password(password)
    db.update("users", uid, data)
    db.log("user", uid, "login_set", username + (" (new password)" if password else ""), actor)


# ---------------------------------------------------------------- session cookie
def _sign(text):
    key = (db.get_setting("session_secret") or "").encode()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:40]


def make_cookie(uid):
    body = f"{uid}.{int(time.time()) + MAX_AGE}"
    return f"{body}.{_sign(body)}"


def user_from_cookie(value):
    try:
        uid, exp, sig = (value or "").split(".")
        if int(exp) < time.time() or not hmac.compare_digest(sig, _sign(f"{uid}.{exp}")):
            return None
    except Exception:
        return None
    u = db.one("SELECT * FROM users WHERE id=?", (int(uid),))
    return u if u and u.get("active") != 0 else None


def is_test_client(request):
    return bool(request.client) and request.client.host == "testclient"


def needs_login(path):
    return not path.startswith(OPEN_PREFIXES)


def session_user(request):
    return user_from_cookie(request.cookies.get(COOKIE))


def safe_next(url):
    url = url or "/"
    return url if url.startswith("/") and not url.startswith("//") and not url.startswith("/login") else "/"


def cookie_secure(request):
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def access_mail(uid, password, actor):
    """Owner (29 Nov 2026): a new person / new sign-in → email them their user name, password and the MITRA address
    through Power Automate (the mobilyinfotech.in mail flow when the outbox is on). Returns (ok, message)."""
    from . import mailer
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not u or not (u.get("email") or "").strip():
        return False, "no email address for this person — add it under Users & access"
    if not u.get("username"):
        return False, "give the person a user name first"
    company = db.get_setting("company_name", "Mobily Infotech")
    remote = (db.get_setting("remote_access_url") or "").rstrip("/")
    where = (f"{remote}/login" if remote and remote_on() else "http://localhost:8001/login (on the MITRA laptop)")
    first = (u["name"] or "").split(" ")[0]
    lines = [f"Hi {first},", "", f"You now have access to MITRA, the {company} recruitment assistant.", "",
             f"Sign in here: {where}", f"User name: {u['username']}",
             f"Password: {password}" if password else "Password: the one your MITRA Admin gave you",
             f"Your role: {u['role'].title()}", "",
             "Please keep these details to yourself."
             + (" The address can change; your Admin will send you the new one if it does." if remote else ""),
             "", "Regards,", f"{company} Talent Acquisition"]
    body = "\n".join(lines)
    channel = "pa_panel" if mailer.pa_ok() else mailer.default_channel()
    status, error = mailer.send(None, u["email"], "Your MITRA sign-in", body, channel)
    db.log("user", uid, "access_email_" + ("sent" if status in ("sent", "queued") else status), u["email"], actor)
    if status == "failed":
        return False, f"email failed — {error}"
    return True, {"queued": "sign-in email queued for Power Automate (Outlook)", "sent": "sign-in email sent"}.get(
        status, "sign-in email logged only (no mail route set up)")


def remote_on():
    """Settings → Users & roles → Remote access (default OFF): signed-in people may use MITRA through the tunnel
    (Cloudflare / ngrok address). OFF = every page stays on this laptop."""
    return db.get_setting("remote_access_on", "0") == "1"


def weak_password(user, password):
    """The demo password (= user name) or anything shorter than 8 characters is not allowed from outside."""
    pw = password or ""
    return len(pw) < 8 or pw.strip().lower() == (user.get("username") or "").lower()


def client_ip(request):
    """The visitor's address: Cloudflare / ngrok put it in a header (the socket only sees the local tunnel)."""
    for h in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
        v = request.headers.get(h)
        if v:
            return v.split(",")[0].strip()
    return request.client.host if request.client else "?"


def env_flag():
    return os.environ.get("MITRA_LOGIN", "1") != "0"
