#!/usr/bin/env python3
"""Jobpult: jobs and internships in Finland for students, graduates and early-career people, in every field.

    python3 server.py            # opens http://localhost:8765
    python3 server.py --no-browser

It listens on 127.0.0.1 and keeps its data in data/jobdesk.db (git-ignored). On the server the same
holds, with Caddy in front for HTTPS and the login (see deploy/). Paths and port: config.py.
"""

import hashlib
import json
import re
import sys
import threading
import secrets
import uuid
import webbrowser
from datetime import date, datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from pathlib import Path
from urllib.parse import urlparse

sys.dont_write_bytecode = True      # no __pycache__ folders in the repo
APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))

import config
import base64     # noqa: E402
import cv_docx   # noqa: E402
import cv_latex  # noqa: E402
import cv_pdf    # noqa: E402
import auth     # noqa: E402
import db       # noqa: E402
import ics      # noqa: E402
import match    # noqa: E402
import public   # noqa: E402
import scraper  # noqa: E402
import search   # noqa: E402
import skills   # noqa: E402
import language  # noqa: E402
import mailer   # noqa: E402
import messages  # noqa: E402
import tasks    # noqa: E402
from core import fields as core_fields  # noqa: E402
from core import batch, cv_import, cv_intelligence, cv_repo, documents, draft, finnish, fit, jobmeta, jobpage, llm, rank  # noqa: E402
from core import places as core_places  # noqa: E402
from core import totp  # noqa: E402

STATIC = APP / "static"
# The system account (user 1, "Jobpult") that owns the shared listings and news. It has no email address,
# so nobody can sign in as it; administrators are ordinary accounts with is_admin set (scripts/create_admin.py).
SHARED_DATA_OWNER = db.SYSTEM_USER

ROUTES = []


def route(method, pattern):
    def register(fn):
        ROUTES.append((method, re.compile(f"^{pattern}$"), fn))
        return fn
    return register


CV_CONTENT_FIELDS = {
    "target_role", "full_name", "email", "phone", "location", "summary", "education",
    "experience", "skills", "projects", "hobbies", "references", "certifications", "languages", "links",
}
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
BODY_ERROR = "The request body must be a JSON object."

# Sign-in emails are limited per address and per network address, so the form can't be used to flood
# someone's inbox or to run up the email bill: (key) -> recent request times
LINK_REQUESTS = {}
LINK_REQUESTS_LOCK = threading.Lock()
LINK_WINDOW = 60 * 60
LINK_LIMIT_PER_EMAIL = 5
LINK_LIMIT_PER_IP = 30


def _allowed(key, limit):
    """Record one request for key; False when key already made limit requests in the last LINK_WINDOW."""
    now_time = datetime.now(timezone.utc).timestamp()
    with LINK_REQUESTS_LOCK:
        recent = [t for t in LINK_REQUESTS.get(key, []) if now_time - t < LINK_WINDOW]
        if len(recent) >= limit:
            LINK_REQUESTS[key] = recent
            return False
        LINK_REQUESTS[key] = recent + [now_time]
        return True


def client_ip(h):
    """The visitor's address. Behind Caddy every request comes from 127.0.0.1, so the address Caddy adds
    to X-Forwarded-For is used: the LAST entry, because earlier entries can be written by the visitor."""
    direct = h.client_address[0]
    forwarded = h.headers.get("X-Forwarded-For", "")
    if direct in ("127.0.0.1", "::1") and forwarded:
        return forwarded.split(",")[-1].strip()
    return direct


def coded(message):
    """A message the page shows (not an error): the English text plus its code, for the page to translate."""
    key, values = messages.identify(message)
    return {"message": message, "code": key, "vars": values}


def _account_user(user):
    """What the pages know about the signed-in member, including the interface language and theme they chose
    (None until chosen: the browser's own choice is used until then)."""
    return {**{key: user[key] for key in ("id", "name", "email", "is_admin")}, **db.display_preferences(user["id"])}


def _set_login_cookie(h, user_id):
    token, expires = auth.new_session(user_id)
    h.auth_cookie = auth.cookie(token, secure=config.SECURE_COOKIE)
    return expires


# ---------------------------------------------------------------- helpers

def job_text(job):
    # Title and ad only: company and place names would add noise ("Worker Oy", "Teollisuuskatu")
    return " ".join(job.get(k) or "" for k in ("title", "ad_text"))


def cv_roles(user_id):
    roles = []
    for cv in db.list_cvs(user_id):
        content = cv["content"]
        source = " ".join(
            [cv["title"], content.get("target_role", ""), content.get("summary", ""),
             content.get("skills", ""), content.get("education", ""), content.get("experience", ""),
             content.get("projects", ""), content.get("hobbies", ""), content.get("certifications", "")]
        )
        words = {
            word: word for word in match.tokens(source)
            if len(word) > 2 and word not in match.STOPWORDS and match.stem(word) not in match.STOP_STEMS
        }
        roles.append({
            "id": cv["id"], "slug": f"cv-{cv['id']}", "title": cv["title"],
            "language": cv["language"], "keywords": words,
            "_signature": (cv["id"], hash(frozenset(words))),     # changes when the CV's words change
        })
    return roles


# Match results by (ad text, title, the exact CVs), so a list loaded again doesn't redo the matching. Editing
# a CV or an ad changes the key; the oldest entries go when the cache is full.
MATCH_CACHE = {}
MATCH_CACHE_SIZE = 20_000
MATCH_CACHE_LOCK = threading.Lock()


def cached_match(text, roles, title):
    key = (hash(text), title, tuple(r.get("_signature") or (r["slug"], len(r["keywords"])) for r in roles))
    with MATCH_CACHE_LOCK:
        if key in MATCH_CACHE:
            return MATCH_CACHE[key]
    scores = match.match(text, roles, title)
    with MATCH_CACHE_LOCK:
        if len(MATCH_CACHE) >= MATCH_CACHE_SIZE:
            for old in list(MATCH_CACHE)[:MATCH_CACHE_SIZE // 10]:
                del MATCH_CACHE[old]
        MATCH_CACHE[key] = scores
    return scores


def enrich(job, roles, f=None):
    text = job_text(job)
    scores = cached_match(text, roles, job.get("title") or "")
    best = scores[0] if scores else {"slug": "", "score": 0, "words": []}
    use_cv = job.get("app_cv_role") or (best["slug"] if best["score"] >= 20 else "")
    days_left = None
    if job.get("deadline"):
        try:
            days_left = (date.fromisoformat(job["deadline"]) - date.today()).days
        except ValueError:
            pass
    cv = next((role for role in roles if role["slug"] == use_cv), None)
    best_cv = next((role for role in roles if role["slug"] == best["slug"]), None)
    best = {**best, "slug": best_cv["title"] if best_cv else ""}
    blockers = match.blockers(" ".join(job.get(k) or "" for k in ("title", "ad_text")), f) if f else []
    # use_cv is the CV's title, for display; use_cv_slug is its slug, for code that looks roles up
    return {**job, "status": job.get("status") or "", "is_new": bool(job.get("is_new")), "match": best, "blockers": blockers,
            "use_cv": cv["title"] if cv else "",
            "use_cv_slug": cv["slug"] if cv else "",
            "use_cv_id": cv.get("id") if cv else None,
            "cv_ready": cv is not None, "use_cv_link": "",
            "use_cv_language": cv["language"] if cv else "",
            "days_left": days_left, "has_ad_text": bool(job.get("ad_text"))}


FINNISH_LEVELS = ("none", "basic", "intermediate", "fluent")


def user_preferences(user):
    return json.loads(db.get_user(user["id"])["preferences_json"] or "{}")


def user_fields(user, preferences=None):
    """The member's chosen career field ids, in display order; every field (config.DEFAULT_FIELDS, "all"
    by default) until they choose."""
    chosen = (preferences if preferences is not None else user_preferences(user)).get("fields")
    default = scraper.default_field_ids()
    if not (isinstance(chosen, list) and chosen):
        return default
    return [i for i in scraper.TAXONOMY.field_ids() if i in chosen] or default


def can_see(job, user, owner_key="user_id", fields=None):
    """Private jobs: only the member who collected them. Shared jobs: members whose fields they belong to."""
    if job.get("private"):
        return job.get(owner_key) == user["id"]
    return bool(scraper.relevant_fields(job, fields if fields is not None else user_fields(user)))


def visible_applications(user):
    """The member's applications for jobs they can still see."""
    fields = user_fields(user)
    return [application for application in db.list_applications(user["id"])
            if can_see(application, user, "job_owner", fields)]


def _text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def finnish_text(job):
    """What the Finnish classifier reads: the title and the saved ad (public job text only)."""
    return f"{job.get('title') or ''}\n{job.get('ad_text') or ''}".strip()


def finnish_for(job, stored):
    """The stored LLM classification when it was made from the current ad text, else the
    keyword baseline (core.finnish.fallback)."""
    text = finnish_text(job)
    saved = stored.get(job["id"])
    if saved and saved["text_hash"] == _text_hash(text):
        return {k: v for k, v in saved.items() if k not in ("text_hash", "created_at")}
    return finnish.fallback(text)


def safe_application(application):
    return {key: value for key, value in application.items()
            if key not in {"contact_name", "contact_phone", "category", "ad_text", "job_owner"}}


# ---------------------------------------------------------------- state and jobs

@route("GET", "/api/auth/me")
def api_auth_me(h, m):
    return {"user": _account_user(h.user) if h.user else None}


def _invite_login_enabled():
    """Use invitation-code sign-in while magic-link SMTP is not configured (JOBDESK_EMAIL_BACKEND=log)."""
    return mailer.backend() == "log"


@route("GET", "/api/auth/config")
def api_auth_config(h, m):
    """What the sign-in page needs to know before anyone is signed in."""
    return {
        "open_signup": config.OPEN_SIGNUP,
        "dev_email": mailer.backend() == "log",
        "invite_login": _invite_login_enabled(),
    }


@route("POST", "/api/auth/invite")
def api_auth_invite(h, m):
    """Sign in or create an account with an invitation code (used while magic-link SMTP is not configured)."""
    if not _invite_login_enabled():
        return h.error(400, "Invitation code sign-in is disabled; use the sign-in link.")
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Enter your email address.")
    email, name, invite = (body.get(key, "") if isinstance(body.get(key, ""), str) else None
                           for key in ("email", "name", "invite"))
    if email is None or name is None or invite is None:
        return h.error(400, "Enter your email address.")
    email, name, invite = email.strip().lower(), name.strip(), invite.strip()
    if not EMAIL_RE.fullmatch(email) or len(email) > 254 or len(name) > 100 or len(invite) > 128:
        return h.error(400, "Enter a valid email address (and a name of up to 100 characters).")
    if not invite:
        return h.error(400, "That invitation is invalid, expired or already used.")
    if not _allowed("ip:" + client_ip(h), LINK_LIMIT_PER_IP) or not _allowed("email:" + email, LINK_LIMIT_PER_EMAIL):
        return h.error(429, "Too many sign-in emails requested. Try again in an hour.")
    user = db.get_user_by_email(email)
    if user is None:
        if not name:
            return h.error(400, "Enter your name to create an account.")
        try:
            user_id = db.create_user(name, email, invite)
        except ValueError as error:
            return h.error(400, str(error))
        user = db.get_user(user_id)
    else:
        if not user["is_active"]:
            return h.error(400, "This account is closed.")
        if not db.use_invitation(invite, user["id"]):
            return h.error(400, "That invitation is invalid, expired or already used.")
    if user["is_admin"]:
        if not db.totp_secret(user["id"]):
            return h.error(403, "This administrator account has no authenticator set up. Create the administrator "
                                "again with scripts/create_admin.py.")
        return {"needs_code": True, "ticket": _new_totp_ticket(user["id"])}
    _set_login_cookie(h, user["id"])
    h.user = user
    return {"user": _account_user(user)}


SENT = "If that address can receive email, a sign-in link is on its way. It works once, for 15 minutes."


@route("POST", "/api/auth/link")
def api_auth_link(h, m):
    """Email a magic link. Existing account: a sign-in link. New address with a name: a link that creates
    the account when it is opened (so nobody can create an account with someone else's address).
    The answer is the same whether or not the address has an account, so the form can't reveal who uses Jobpult."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Enter your email address.")
    email, name, invite = (body.get(key, "") if isinstance(body.get(key, ""), str) else None
                           for key in ("email", "name", "invite"))
    if email is None or name is None or invite is None:
        return h.error(400, "Enter your email address.")
    email, name, invite = email.strip().lower(), name.strip(), invite.strip()
    if not EMAIL_RE.fullmatch(email) or len(email) > 254 or len(name) > 100 or len(invite) > 128:
        return h.error(400, "Enter a valid email address (and a name of up to 100 characters).")
    if not _allowed("ip:" + client_ip(h), LINK_LIMIT_PER_IP) or not _allowed("email:" + email, LINK_LIMIT_PER_EMAIL):
        return h.error(429, "Too many sign-in emails requested. Try again in an hour.")
    user = db.get_user_by_email(email)
    sent = {"ok": True, "message": SENT, "code": "auth.sent"}
    if user and not user["is_active"]:
        return sent
    new_account = user is None
    if new_account and (not name or (not config.OPEN_SIGNUP and not invite)):
        return {"ok": True, "message": SENT + " New here? Choose “Create an account” and add your name"
                + ("." if config.OPEN_SIGNUP else " and invitation code."),
                "code": "auth.sent_new" if config.OPEN_SIGNUP else "auth.sent_invite"}
    token = secrets.token_urlsafe(32)
    db.create_login_link(token, email, name if new_account else "", invite if new_account else "")
    # The email is in the member's saved language, or the language of the page they asked from
    requested = body.get("language") if isinstance(body.get("language"), str) else None
    lang = messages.language_of(user, requested)
    try:
        mailer.send(email, messages.text(lang, "signin.subject_new" if new_account else "signin.subject"),
                    mailer.sign_in_text(f"{config.PUBLIC_URL}/#/auth?token={token}", new_account, lang))
    except mailer.MailError as error:
        print("Email error:", error)
        return h.error(503, "The sign-in email couldn't be sent right now. Try again in a few minutes.")
    return sent


@route("POST", "/api/auth/verify")
def api_auth_verify(h, m):
    """Open a magic link: the page posts the token (a GET would let email scanners use links up)."""
    body = h.json()
    token = body.get("token") if isinstance(body, dict) else None
    link = db.use_login_link(token) if isinstance(token, str) and 20 <= len(token) <= 100 else None
    if not link:
        return h.error(400, "This link is invalid, expired or already used. Ask for a new one.")
    user = db.get_user_by_email(link["email"])
    if user is None:
        try:
            user_id = db.create_user(link["name"] or link["email"].split("@")[0], link["email"],
                                     None if config.OPEN_SIGNUP else link["invite"])
        except ValueError as error:
            return h.error(400, str(error))
        user = db.get_user(user_id)
    if not user["is_active"]:
        return h.error(400, "This account is closed.")
    if user["is_admin"]:
        # Administrators also need a code from their authenticator app: the link proves the inbox, the code
        # proves the phone. No session yet; the page asks for the code and posts it with this ticket.
        if not db.totp_secret(user["id"]):
            return h.error(403, "This administrator account has no authenticator set up. Create the administrator "
                                "again with scripts/create_admin.py.")
        return {"needs_code": True, "ticket": _new_totp_ticket(user["id"])}
    _set_login_cookie(h, user["id"])
    h.user = user
    return {"user": _account_user(user)}


# Administrator sign-in, second step: ticket hash -> {"user_id", "expires", "attempts"}. Kept in memory: a restart
# only means asking for a new link. A ticket allows TOTP_ATTEMPTS codes in TOTP_TICKET_SECONDS.
TOTP_TICKETS = {}
TOTP_LOCK = threading.Lock()
TOTP_TICKET_SECONDS = 5 * 60
TOTP_ATTEMPTS = 5


def _new_totp_ticket(user_id):
    ticket = secrets.token_urlsafe(32)
    now_time = datetime.now(timezone.utc).timestamp()
    with TOTP_LOCK:
        for key in [k for k, v in TOTP_TICKETS.items() if v["expires"] < now_time]:
            del TOTP_TICKETS[key]
        TOTP_TICKETS[db._hash_token(ticket)] = {"user_id": user_id, "expires": now_time + TOTP_TICKET_SECONDS,
                                                "attempts": 0}
    return ticket


@route("POST", "/api/auth/code")
def api_auth_code(h, m):
    """The administrator's authenticator code, after the magic link. Signs in when it matches."""
    body = h.json()
    ticket = body.get("ticket") if isinstance(body, dict) else None
    code = body.get("code") if isinstance(body, dict) else None
    if not isinstance(ticket, str) or not isinstance(code, str) or len(ticket) > 100 or len(code) > 20:
        return h.error(400, "Enter the six-digit code from your authenticator app.")
    key = db._hash_token(ticket)
    now_time = datetime.now(timezone.utc).timestamp()
    with TOTP_LOCK:
        entry = TOTP_TICKETS.get(key)
        if not entry or entry["expires"] < now_time:
            TOTP_TICKETS.pop(key, None)
            return h.error(400, "This sign-in has expired. Ask for a new link.")
        entry["attempts"] += 1
        if entry["attempts"] > TOTP_ATTEMPTS:
            del TOTP_TICKETS[key]
            return h.error(429, "Too many wrong codes. Ask for a new link.")
        user_id = entry["user_id"]
    step = totp.verify(db.totp_secret(user_id), code)
    if step is None or not db.use_totp_step(user_id, step):
        return h.error(400, "That code didn't work. Check the time on your phone and enter the newest code.")
    with TOTP_LOCK:
        TOTP_TICKETS.pop(key, None)
    user = db.get_user(user_id)
    if not user or not user["is_active"] or not user["is_admin"]:
        return h.error(400, "This account is closed.")
    _set_login_cookie(h, user_id)
    h.user = user
    return {"user": _account_user(user)}


@route("POST", "/api/auth/logout")
def api_auth_logout(h, m):
    if h.session_token:
        db.delete_session(db._hash_token(h.session_token))
    h.auth_cookie = auth.cookie("", max_age=0, secure=config.SECURE_COOKIE)
    h.user = None
    return {"ok": True}


@route("GET", "/api/account/export")
def api_account_export(h, m):
    user = db.get_user(h.user["id"])
    data = {
        "account": {"name": user["name"], "email": user["email"]},
        "preferences": json.loads(user["preferences_json"] or "{}"),
        "cvs": db.list_cvs(h.user["id"]),
        "applications": [safe_application(item) for item in visible_applications(h.user)],
        "fit_evaluations": [{"job_id": f["job_id"], "cv_id": f["cv_id"], "created_at": f["created_at"], **f["result"]}
                            for f in db.list_fits(h.user["id"])],
        "application_documents": [{"job_id": d["job_id"], "language": d["language"], "letter": d["letter"],
                                   "email": d["email"], "updated_at": d["updated_at"]}
                                  for d in db.list_all_documents(h.user["id"])],
        "saved_searches": [{"name": s["name"], "query": s["query"], "alerts": bool(s["alerts"]),
                            "created_at": s["created_at"]} for s in db.list_saved_searches(h.user["id"])],
        "saved_companies": db.list_saved_companies(h.user["id"]),
        # The CV PDFs stored for this account (made when the member viewed or downloaded a CV), as base64
        "cv_pdfs": [{"cv_id": int(path.name.split("-", 1)[0]), "file": path.name,
                     "pdf_base64": base64.b64encode(path.read_bytes()).decode("ascii")}
                    for path in cv_pdf.cached_files(h.user["id"])],
        "news_reading_list": [
            {"id": item["id"], "title": item["title"], "url": item["url"],
             "is_read": bool(item["is_read"]), "is_saved": bool(item["is_saved"])}
            for item in db.list_news(h.user["id"]) if item["is_read"] or item["is_saved"]
        ],
    }
    return (json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
            "application/json; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="jobpult-account-data.json"'})


@route("GET", "/api/account/invitations")
def api_list_invitations(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    return {"invitations": db.list_invitations(h.user["id"])}


@route("POST", "/api/account/invitations")
def api_create_invitation(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    token, expires = auth.new_invitation()
    db.create_invitation(h.user["id"], token, expires.isoformat(timespec="seconds"))
    return {"code": token, "expires_at": expires.isoformat(timespec="seconds")}


@route("GET", "/api/cvs")
def api_list_cvs(h, m):
    return {"cvs": db.list_cvs(h.user["id"])}


@route("GET", "/api/cvs/example")
def api_cv_example(h, m):
    return {"cv": cv_latex.example_cv()}


@route("GET", "/api/cvs/example.pdf")
def api_cv_example_pdf(h, m):
    try:
        pdf = cv_pdf.compile_pdf(cv_pdf.render_tex(cv_latex.example_cv()))
    except FileNotFoundError:
        return h.error(
            503, "Formatted PDF building is not available on this server. Install the Jobpult LaTeX packages and try again.",
        )
    except cv_pdf.PdfBuildError as error:
        return h.error(422, str(error))
    return (
        pdf,
        "application/pdf",
        {"Content-Disposition": 'inline; filename="Example_CV.pdf"'},
    )


@route("GET", r"/api/cvs/(\d+)/formatted\.pdf")
def api_build_user_cv(h, m):
    cv_id = int(m.group(1))
    user_id = h.user["id"]
    cv = db.get_cv(cv_id, user_id)
    if not cv:
        return h.error(404, "CV not found.")
    # A member's own CV: the default Jobpult layout (cv_pdf), from the cache unless the CV changed.
    # ?download=1 saves it; otherwise the browser shows it (the preview).
    try:
        pdf = cv_pdf.build(cv, user_id)
    except FileNotFoundError:
        return h.error(
            503, "Formatted PDF building is not available on this server. Install the Jobpult LaTeX packages and try again.",
        )
    except ValueError as error:
        return h.error(400, str(error))
    except cv_pdf.PdfBuildError as error:
        return h.error(422, str(error))
    disposition = "attachment" if "download=1" in (urlparse(h.path).query or "") else "inline"
    return (
        pdf, "application/pdf",
        {"Content-Disposition": f'{disposition}; filename="{cv_pdf.download_name(cv)}"',
         "Cache-Control": "private, no-store"},
    )


@route("GET", r"/api/cvs/(\d+)/combined\.pdf")
def api_build_combined_cv(h, m):
    cv_id = int(m.group(1))
    user_id = h.user["id"]
    cv = db.get_cv(cv_id, user_id)
    if not cv:
        return h.error(404, "CV not found.")
    twin = db.get_cv(cv["pair_id"], user_id) if cv.get("pair_id") else None
    try:
        pdf, filename = cv_pdf.build_combined(cv, twin, user_id)
    except FileNotFoundError:
        return h.error(
            503, "Formatted PDF building is not available on this server. Install the Jobpult LaTeX packages and try again.",
        )
    except ValueError as error:
        return h.error(400, str(error))
    except cv_pdf.PdfBuildError as error:
        return h.error(422, str(error))
    disposition = "attachment" if "download=1" in (urlparse(h.path).query or "") else "inline"
    return (
        pdf, "application/pdf",
        {"Content-Disposition": f'{disposition}; filename="{filename}"',
         "Cache-Control": "private, no-store"},
    )


@route("GET", r"/api/cvs/(\d+)/layout-check")
def api_cv_layout_check(h, m):
    cv_id = int(m.group(1))
    user_id = h.user["id"]
    cv = db.get_cv(cv_id, user_id)
    if not cv:
        return h.error(404, "CV not found.")
    try:
        _, info = cv_pdf.build_with_info(cv, user_id)
    except FileNotFoundError:
        return h.error(
            503, "Formatted PDF building is not available on this server. Install the Jobpult LaTeX packages and try again.",
        )
    except ValueError as error:
        return h.error(400, str(error))
    except cv_pdf.PdfBuildError as error:
        return h.error(422, str(error))
    return info


@route("POST", r"/api/cvs/(\d+)/pair")
def api_pair_cv(h, m):
    cv_id = int(m.group(1))
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, BODY_ERROR)
    pair_id = body.get("pair_id")
    if pair_id is not None and (not isinstance(pair_id, int) or isinstance(pair_id, bool)):
        return h.error(400, "Choose one of your own CVs.")
    language_order = body.get("language_order")
    try:
        updated = db.set_cv_pair(h.user["id"], cv_id, pair_id, language_order=language_order)
    except KeyError:
        return h.error(404, "CV not found.")
    except ValueError as error:
        return h.error(400, str(error))
    return {"cv": updated}


@route("POST", r"/api/cvs/(\d+)/share")
def api_share_cv(h, m):
    cv_id = int(m.group(1))
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        return h.error(400, "Choose on or off.")
    try:
        token = db.set_cv_share(h.user["id"], cv_id, body["enabled"])
    except KeyError:
        return h.error(404, "CV not found.")
    return {"enabled": bool(token), "token": token, "url": f"/r/{token}" if token else ""}


@route("POST", r"/api/cvs/(\d+)/photo")
def api_cv_photo_flag(h, m):
    cv_id = int(m.group(1))
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("show_photo"), bool):
        return h.error(400, "Choose on or off.")
    try:
        shown = db.set_cv_photo_flag(h.user["id"], cv_id, body["show_photo"])
    except KeyError:
        return h.error(404, "CV not found.")
    return {"show_photo": shown}


def _clean_master_facts(raw):
    if not isinstance(raw, dict):
        raise ValueError("Master facts must be text (and at most 50 not-held items).")
    out = {}
    for key in db.MASTER_SYNC_FIELDS:
        val = raw.get(key, "")
        if val is None:
            val = ""
        if not isinstance(val, str) or len(val) > 2000:
            raise ValueError("Master facts must be text (and at most 50 not-held items).")
        out[key] = val.strip()
    not_held_raw = raw.get("not_held", [])
    if isinstance(not_held_raw, str):
        not_held_raw = [line.strip() for line in re.split(r"[\n,]+", not_held_raw) if line.strip()]
    if not isinstance(not_held_raw, list) or len(not_held_raw) > 50 or not all(
            isinstance(x, str) and len(x.strip()) <= 120 for x in not_held_raw):
        raise ValueError("Master facts must be text (and at most 50 not-held items).")
    out["not_held"] = list(dict.fromkeys(x.strip() for x in not_held_raw if x.strip()))
    return out


def _user_master_facts(user):
    saved = (user_preferences(user).get("master_facts") or {})
    out = {k: saved.get(k, "") for k in db.MASTER_SYNC_FIELDS}
    out["not_held"] = list(saved.get("not_held") or [])
    return out


@route("GET", "/api/account/master-facts")
def api_get_master_facts(h, m):
    return {"master_facts": _user_master_facts(h.user), "has_photo": cv_pdf.has_photo(h.user["id"])}


@route("POST", "/api/account/master-facts")
def api_save_master_facts(h, m):
    try:
        cleaned = _clean_master_facts(h.json())
    except ValueError as error:
        return h.error(400, str(error))
    preferences = {**user_preferences(h.user), "master_facts": cleaned}
    db.update_user_preferences(h.user["id"], preferences)
    return {"master_facts": cleaned}


@route("POST", "/api/cvs/sync-facts")
def api_sync_master_facts(h, m):
    body = h.json()
    facts = _user_master_facts(h.user)
    if isinstance(body, dict) and any(k in body for k in db.MASTER_SYNC_FIELDS):
        try:
            facts = _clean_master_facts({**facts, **body})
        except ValueError as error:
            return h.error(400, str(error))
        preferences = {**user_preferences(h.user), "master_facts": facts}
        db.update_user_preferences(h.user["id"], preferences)
    updated = db.sync_master_facts_to_cvs(h.user["id"], facts)
    return {"ok": True, "updated": updated, "master_facts": facts}


@route("POST", "/api/account/photo")
def api_upload_photo(h, m):
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("data_base64"), str) or not body["data_base64"].strip():
        return h.error(400, "Upload a JPEG or PNG photo (up to 2 MB).")
    try:
        raw = base64.b64decode(body["data_base64"], validate=True)
    except (ValueError, TypeError):
        return h.error(400, "Could not read this photo. Upload a valid JPEG or PNG image.")
    try:
        cv_pdf.save_photo(h.user["id"], raw)
    except ValueError as error:
        return h.error(400, str(error))
    return {"ok": True, "has_photo": True}


@route("POST", "/api/account/photo/delete")
def api_delete_photo(h, m):
    cv_pdf.remove_photo(h.user["id"])
    return {"ok": True, "has_photo": False}


@route("GET", r"/api/cvs/(\d+)/formatted\.docx")
def api_build_user_cv_docx(h, m):
    cv = db.get_cv(int(m.group(1)), h.user["id"])
    if not cv:
        return h.error(404, "CV not found.")
    docx = cv_docx.build_cv_docx(cv)
    return (
        docx,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        {"Content-Disposition": f'attachment; filename="{cv_docx.docx_filename(cv)}"',
         "Cache-Control": "private, no-store"},
    )


@route("GET", r"/api/cvs/(\d+)/revisions")
def api_cv_revisions(h, m):
    cv = db.get_cv(int(m.group(1)), h.user["id"])
    if not cv:
        return h.error(404, "CV not found.")
    return {"cv_id": cv["id"], "revisions": db.list_cv_revisions(h.user["id"], cv["id"])}


def _validated_cv(body):
    if not isinstance(body, dict):
        raise ValueError("CV details must be an object.")
    title = body.get("title", "")
    language = body.get("language", "")
    content = body.get("content")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 100:
        raise ValueError("Give this CV a title (up to 100 characters).")
    if language not in {"fi", "en"}:
        raise ValueError("Choose Finnish or English.")
    if not isinstance(content, dict) or set(content) - CV_CONTENT_FIELDS:
        raise ValueError("CV content contains an unknown field.")
    clean = {}
    for field in CV_CONTENT_FIELDS:
        value = content.get(field, "")
        if not isinstance(value, str) or len(value) > 20_000:
            raise ValueError(f"{field.replace('_', ' ').capitalize()} must be text of at most 20,000 characters.")
        clean[field] = value.strip()
    if not clean["full_name"]:
        raise ValueError("Add your name to the CV.")
    return title.strip(), language, clean


@route("POST", "/api/cvs")
def api_create_cv(h, m):
    try:
        title, language, content = _validated_cv(h.json())
    except ValueError as error:
        return h.error(400, str(error))
    cv_id = db.save_cv(h.user["id"], title, language, content)
    # Auto-seed shared master facts on the member's first CV so they never type contact details twice
    prefs = user_preferences(h.user)
    if not prefs.get("master_facts"):
        seeded = {k: content.get(k, "") for k in db.MASTER_SYNC_FIELDS}
        seeded["not_held"] = []
        if any(seeded[k] for k in db.MASTER_SYNC_FIELDS):
            db.update_user_preferences(h.user["id"], {**prefs, "master_facts": seeded})
    return {"id": cv_id}


@route("POST", r"/api/cvs/(\d+)")
def api_update_cv(h, m):
    try:
        title, language, content = _validated_cv(h.json())
        cv_id = db.save_cv(h.user["id"], title, language, content, int(m.group(1)))
    except ValueError as error:
        return h.error(400, str(error))
    except KeyError:
        return h.error(404, "CV not found.")
    return {"id": cv_id}


@route("POST", r"/api/cvs/(\d+)/delete")
def api_delete_cv(h, m):
    try:
        db.delete_cv(int(m.group(1)), h.user["id"])
    except KeyError:
        return h.error(404, "CV not found.")
    return {"ok": True}


@route("GET", "/api/state")
def api_state(h, m):
    user = h.user
    roles = cv_roles(user["id"])
    preferences = user_preferences(user)
    fields = user_fields(user, preferences)
    settings = llm_settings()
    return {
        "facts": {}, "facts_warning": None,
        "roles": [{"slug": role["slug"], "title": role["title"]} for role in roles],
        "statuses": db.STATUSES,
        "job_types": list(dict.fromkeys(scraper.category_for([i]) for i in fields)),
        "fields": [{"id": f["id"], "label_en": f["en"], "label_fi": f["fi"], "category": scraper.category_for([f["id"]])}
                   for f in scraper.TAXONOMY.fields],
        "regions": core_places.load().regions,
        "user_fields": fields,
        "finnish_level": preferences.get("finnish_level") or "none",
        "llm_opt_in": preferences.get("llm_opt_in") is True,
        "llm": {"mode": settings.mode, "model": settings.model if settings.live else ""},
        "latest_check": db.latest_check(SHARED_DATA_OWNER), "scrape": SCRAPE.copy(),
        "classify": CLASSIFY.copy() if user["is_admin"] else None,
        "user": {"id": user["id"], "name": user["name"], "email": user["email"],
                 "is_admin": bool(user["is_admin"]), **db.display_preferences(user["id"])},
        "onboarding": _onboarding_state(user, preferences, roles),
        "preferences": preferences,
    }


def _onboarding_state(user, preferences, roles):
    """Whether the member should see the card-based onboarding flow and where they left off.
    Administrators never see member onboarding; returning members who already chose fields or created a CV
    before onboarding existed are treated as already onboarded."""
    raw = preferences.get("onboarding")
    ob = raw if isinstance(raw, dict) else {}
    completed_at = ob.get("completed_at") or None
    step = ob.get("step")
    if user.get("is_admin") or completed_at:
        needed = False
    elif step is None and (preferences.get("fields") or roles):
        needed = False
    else:
        needed = True
    return {
        "needed": needed,
        "step": int(step) if isinstance(step, int) and 0 <= step <= 5 else 0,
        "completed_at": completed_at,
        "goals": ob.get("goals") if isinstance(ob.get("goals"), dict) else {},
        "cv_reminder_dismissed": bool(ob.get("cv_reminder_dismissed")),
    }


def job_details(job, finnish_result=None):
    """The details read from the ad (core/jobmeta.py) in the shape the pages use: the tag lists, place names,
    and whether a member without Finnish can apply. An AI Finnish check of the current ad text, when there is
    one, wins over the keyword rules."""
    places = core_places.load()
    details = db.tags_of(job)
    level = job.get("lang_fi") or "unclear"
    if finnish_result and finnish_result.get("method") == "llm" and finnish_result.get("level") in jobmeta.LANGUAGE_LEVELS:
        level = finnish_result["level"]
    details["lang_fi"] = level
    details["finnish_not_required"] = jobmeta.finnish_not_required({**job, "lang_fi": level})
    details["municipality"] = places.name(job.get("municipality_code") or "")
    details["region"] = places.name(job.get("region_code") or "", "en")
    details["attribution"] = (scraper.SOURCE_BY_NAME.get(job.get("source") or "") or {}).get("attribution", "")
    return details


def listed_jobs(user, fields=None):
    """The jobs a member can see. Closed listings (deadline passed, or gone from their feed) are left out,
    except those the member is tracking."""
    fields = fields if fields is not None else user_fields(user)
    return [job for job in db.list_jobs(user["id"]) if can_see(job, user, fields=fields)
            and (job.get("listing_status") != "expired" or job.get("status"))]


class JobPresenter:
    """Turns stored job rows into what the pages get (no private columns; fields, Finnish, details, fit,
    CV match). Built once per request: it loads the member's CV roles, fits and AI Finnish checks."""

    def __init__(self, user, fields=None):
        self.user = user
        self.fields = fields if fields is not None else user_fields(user)
        self.roles = cv_roles(user["id"])
        self.stored = db.finnish_levels(finnish.PROMPT_VERSION)
        self.fits = db.latest_fits(user["id"])
        self.cv_hashes = ({cv["id"]: fit.content_hash(cv["content"]) for cv in db.list_cvs(user["id"])}
                          if self.fits else {})

    def finnish(self, job):
        return finnish_for(job, self.stored)

    def __call__(self, job):
        safe = {key: value for key, value in job.items()
                if key not in {"user_id", "external_id", "contact_name", "contact_phone"}}
        matched = scraper.relevant_fields(job, self.fields)
        safe["fields"] = matched
        if matched:     # show the job under the member's own field, e.g. a Valtiolle job as "IT"
            safe["category"] = scraper.category_for(matched)
        safe.pop("field_ids", None)
        safe["languages"] = language.detect(job.get("title"), job.get("ad_text"))
        safe["finnish"] = self.finnish(job)
        safe.update(job_details(job, safe["finnish"]))
        safe.pop("tags", None)
        f = self.fits.get(job["id"])
        safe["fit"] = {"suitability": f["suitability"], "method": f["method"],
                       "stale": f["ad_hash"] != fit.content_hash(finnish_text(job)) or
                                f["cv_hash"] != self.cv_hashes.get(f["cv_id"])} if f else None
        return enrich(safe, self.roles)


HOME_PICKS = 8
LIST_LEAVE_OUT = {"ad_text", "contact_name", "contact_phone"}       # pages that list jobs never show these


def _is_mine(job):
    return bool(job.get("private") or job.get("status"))


# A CV comparison is a rating, not a number; for ordering picks it counts like a match score of this size
RATING_SCORE = {"strong": 90, "possible": 70, "stretch": 50, "weak": 30}


def _pick_score(job):
    fit_result = job.get("fit")
    if fit_result and not fit_result["stale"]:
        return RATING_SCORE.get(fit_result["suitability"], 50)
    return (job.get("match") or {}).get("score", 0)


@route("GET", "/api/jobs")
def api_jobs(h, m):
    """The jobs a member can see. ?scope=mine: only theirs (saved, tracked or collected), for My jobs, the
    Tracker, Account and drafting. ?scope=home: theirs plus the best-matching open ads, for Home. Without a
    scope: every visible job; Discover uses /api/search instead."""
    from urllib.parse import parse_qs
    scope = (parse_qs(urlparse(h.path).query).get("scope") or [""])[0]
    fields = user_fields(h.user)
    present = JobPresenter(h.user, fields)
    jobs = listed_jobs(h.user, fields)
    if scope == "mine":
        jobs = [job for job in jobs if _is_mine(job)]
    shown = [present(job) for job in jobs]
    extra = {}
    if scope == "home":
        mine = [job for job in shown if _is_mine(job)]
        open_ads = [job for job in shown if not _is_mine(job)
                    and (job.get("days_left") is None or job["days_left"] >= 0)]
        open_ads.sort(key=lambda job: -_pick_score(job))
        extra["open_total"] = len([job for job in shown if not job.get("private")
                                   and job.get("listing_status") != "expired"])
        shown = mine + open_ads[:HOME_PICKS]
    if scope in ("mine", "home"):
        shown = [{k: v for k, v in job.items() if k not in LIST_LEAVE_OUT} for job in shown]
    return {"jobs": shown, "latest_check": db.latest_check(SHARED_DATA_OWNER), **extra}


# ---------------------------------------------------------------- search (Discover)
SEARCH_PAGE_SIZE = 25
search_filters = search.parse_filters


@route("GET", "/api/search")
def api_search(h, m):
    """Discover: open jobs in every career field that pass the filters in the address, newest first (or by
    deadline), a page at a time, with counts of what the results contain (for the filter labels). Without
    a field in the address the member's chosen fields are the filter (none chosen: every field)."""
    f = search_filters(urlparse(h.path).query)
    every_field = scraper.TAXONOMY.field_ids()
    if f["field"] is None:
        chosen = user_fields(h.user)
        f["field"] = [] if set(chosen) >= set(every_field) else chosen
        f["field_default"] = True
    present = JobPresenter(h.user, every_field)
    # Discover lists open shared ads; saved and closed ones are in My jobs
    jobs = [job for job in listed_jobs(h.user, every_field)
            if job.get("listing_status") != "expired" and not job.get("private")]
    results, facets = search.run(
        jobs, f, lambda job: job_details(job, present.finnish(job))["finnish_not_required"])
    shown, page, pages = search.page_of(results, f["page"], SEARCH_PAGE_SIZE)
    cards = [{k: v for k, v in present(job).items() if k not in LIST_LEAVE_OUT} for job in shown]
    return {"jobs": cards, "total": len(results), "page": page, "pages": pages,
            "filters": {"field_default": False, **f, "page": page}, "facets": facets, "latest_check": db.latest_check(SHARED_DATA_OWNER)}


# ---------------------------------------------------------------- saved searches and alerts
ALERT_JOBS_PER_SEARCH = 10


def discover_matches(user, f):
    """The open shared jobs a Discover search finds for this member (as GET /api/search, unpaged)."""
    every_field = scraper.TAXONOMY.field_ids()
    f = dict(f)
    if f["field"] is None:
        chosen = user_fields(user)
        f["field"] = [] if set(chosen) >= set(every_field) else chosen
    stored = db.finnish_levels(finnish.PROMPT_VERSION)
    jobs = [job for job in listed_jobs(user, every_field)
            if job.get("listing_status") != "expired" and not job.get("private")]
    results, _ = search.run(jobs, f, lambda job: job_details(job, finnish_for(job, stored))["finnish_not_required"])
    return results


def _search_name(f):
    return public.describe({**f, "field": f["field"] or []})[0] + (f' matching "{f["q"]}"' if f["q"] else "")


@route("GET", "/api/searches")
def api_searches(h, m):
    return {"searches": db.list_saved_searches(h.user["id"]), "limit": db.SAVED_SEARCH_LIMIT}


@route("POST", "/api/searches")
def api_save_search(h, m):
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("query", ""), str):
        return h.error(400, "Send the search to save.")
    f = search.parse_filters(body.get("query", ""))
    query = search.to_query(f)
    name = body.get("name") if isinstance(body.get("name"), str) and body["name"].strip() else _search_name(f)
    if len(name.strip()) > 120:
        return h.error(400, "Give the search a name of up to 120 characters.")
    try:
        search_id = db.add_saved_search(h.user["id"], name.strip(), query, body.get("alerts", True) is not False)
    except ValueError as error:
        return h.error(400, str(error))
    return {"ok": True, "id": search_id, "searches": db.list_saved_searches(h.user["id"])}


@route("POST", r"/api/searches/(\d+)")
def api_update_search(h, m):
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Send what to change.")
    name, alerts = body.get("name"), body.get("alerts")
    if (name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 120)) or \
            (alerts is not None and not isinstance(alerts, bool)):
        return h.error(400, "The name must be 1–120 characters and alerts yes or no.")
    db.update_saved_search(int(m.group(1)), h.user["id"], name.strip() if name else None, alerts)
    return {"ok": True, "searches": db.list_saved_searches(h.user["id"])}


@route("POST", r"/api/searches/(\d+)/delete")
def api_delete_search(h, m):
    db.delete_saved_search(int(m.group(1)), h.user["id"])
    return {"ok": True, "searches": db.list_saved_searches(h.user["id"])}


def _alert_link(job):
    if public.is_public(job):
        return config.PUBLIC_URL.rstrip("/") + public.job_path(job)
    return job.get("url") or f"{config.PUBLIC_URL.rstrip('/')}/#/jobs"


def _email_date(iso, lang):
    """A deadline in an email: "2026-12-05" -> "5 Dec 2026" / "5.12.2026"."""
    try:
        day = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)
    return f"{day.day}.{day.month}.{day.year}" if lang == "fi" else f"{day.day} {day.strftime('%b')} {day.year}"


def send_search_alerts():
    """One email per member whose saved searches (with alerts on) found jobs added since their last alert.
    Returns how many emails were sent."""
    base = config.PUBLIC_URL.rstrip("/")
    places = core_places.load()
    sent = 0
    for user_id, searches in db.alert_searches().items():
        user = db.get_user(user_id)
        lang = messages.language_of(user)            # the member's saved interface language
        say = lambda key, **values: messages.text(lang, key, **values)      # noqa: E731
        sections, total, done = [], 0, []
        for saved in searches:
            f = search.parse_filters(saved["query"])
            fresh = [job for job in discover_matches(user, f) if job["id"] > saved["notified_up_to"]]
            newest = max([saved["notified_up_to"]] + [job["id"] for job in fresh])
            done.append((saved["id"], newest))
            if not fresh:
                continue
            total += len(fresh)
            fresh.sort(key=lambda job: -job["id"])
            lines = [say("alert.search", name=saved["name"], count=len(fresh))]
            for job in fresh[:ALERT_JOBS_PER_SEARCH]:
                where = places.name(job.get("municipality_code") or "") or job.get("location") or ""
                bits = [job.get("company") or "", where,
                        say("alert.closes", date=_email_date(job["deadline"], lang)) if job.get("deadline") else ""]
                lines.append(f"- {job['title']}" + (f" ({', '.join(b for b in bits if b)})" if any(bits) else ""))
                lines.append(f"  {_alert_link(job)}")
            if len(fresh) > ALERT_JOBS_PER_SEARCH:
                lines.append("  " + say("alert.more", count=len(fresh) - ALERT_JOBS_PER_SEARCH))
            lines.append("  " + say("alert.all", url=f"{base}/#/jobs?{saved['query']}"))
            sections.append("\n".join(lines))
        if sections:
            greeting = say("alert.greeting", name=user["name"]) if user.get("name") else say("alert.greeting_plain")
            text = (f"{greeting}\n\n{say('alert.intro')}\n\n" + "\n\n".join(sections)
                    + "\n\n" + say("alert.footer", url=f"{base}/#/jobs") + "\n")
            try:
                mailer.send(user["email"], say("alert.subject_one") if total == 1 else say("alert.subject_other", count=total), text)
            except Exception as error:      # try again after the next check; the others still get theirs
                print(f"Alert email to member {user_id} failed: {error}")
                continue
            sent += 1
        for search_id, newest in done:
            db.mark_alerted(search_id, newest)
    return sent


PREVIEW_LIMIT_PER_USER = 60     # job pages read per member per hour ("Read this link")


def find_saved_url(user, url):
    """A job this member can already see with the same address (written any way), or None.
    Their own saved copy comes first, then a shared listing."""
    key = jobpage.canonical_url(url)
    if not key:
        return None
    fields = user_fields(user)
    same = [job for job in db.list_jobs(user["id"])
            if job.get("url") and jobpage.canonical_url(job["url"]) == key and can_see(job, user, fields=fields)]
    same.sort(key=lambda job: (not job.get("private"), job["id"]))
    return same[0] if same else None


def _duplicate(job):
    return {"id": job["id"], "title": job["title"], "company": job.get("company", ""),
            "private": bool(job.get("private")), "status": job.get("status") or ""}


def _valid_job_url(url):
    parsed_url = urlparse(url)
    return (len(url) <= 2048 and parsed_url.scheme in {"http", "https"} and parsed_url.hostname and
            not parsed_url.username and not parsed_url.password and not re.search(r"[\x00-\x20]", url))


@route("POST", "/api/jobs/preview")
def api_preview_job(h, m):
    """Read a job ad's page and return its details for the member to check before saving.
    Nothing is stored. When the page can't be read, readable is false and the reason says why,
    so the member can paste the details instead."""
    body = h.json()
    url = body.get("url", "").strip() if isinstance(body, dict) and isinstance(body.get("url"), str) else ""
    if not url or not _valid_job_url(url):
        return h.error(400, "Use a public job link beginning with http:// or https://.")
    existing = find_saved_url(h.user, url)
    if existing:
        return {"readable": False, "duplicate": _duplicate(existing),
                "reason": "This job is already on your list." if existing.get("private") or existing.get("status")
                else "This job is already in the shared listings. Save it from there."}
    if not _allowed(("preview", h.user["id"]), PREVIEW_LIMIT_PER_USER):
        return h.error(429, f"You've read {PREVIEW_LIMIT_PER_USER} links in the last hour. "
                            "Paste the details instead, or try again later.")
    if not scraper.is_public_http_url(url):
        return h.error(400, "That address isn't a public web page.")
    if not scraper.ROBOTS.allowed(url):
        return {"readable": False, "url": url,
                "reason": "This site asks automated tools not to read its pages (robots.txt). "
                          "Fill in the details yourself: with the bookmarklet, select the ad text first."}
    html = scraper.fetch_page(url)
    if not html:
        return {"readable": False, "url": url,
                "reason": "The page couldn't be read (it may need a sign-in, or the site didn't answer). "
                          "Fill in the details yourself."}
    found = jobpage.extract(html, url)
    if not found["title"]:
        return {"readable": False, "url": url, "reason": "No job title was found on that page. Fill it in yourself."}
    matched = scraper.relevant_fields({**found, "source": "Community"})
    return {"readable": True, "url": url, **found,
            "category": scraper.category_for(matched) if matched else ""}


@route("POST", "/api/jobs")
def api_add_job(h, m):
    body = h.json()
    text_fields = ("url", "title", "company", "location", "deadline", "posted", "ad_text")
    if not isinstance(body, dict) or any(
        key in body and not isinstance(body[key], str) for key in text_fields
    ):
        return h.error(400, "Job details must be text.")
    title = body.get("title", "").strip()
    url = body.get("url", "").strip()
    if not title or len(title) > 200:
        return h.error(400, "A job title of 1–200 characters is needed.")
    if len(url) > 2048 or len(body.get("company", "")) > 200 or len(body.get("location", "")) > 200:
        return h.error(400, "The link, company or location is too long.")
    if url and not _valid_job_url(url):
        return h.error(400, "Use a public job link beginning with http:// or https://.")
    if len(body.get("ad_text", "")) > 20_000:
        return h.error(400, "The public job description must be 20,000 characters or fewer.")
    member_fields = user_fields(h.user)
    matched = scraper.relevant_fields({**body, "source": "Community"}, member_fields)
    share = body.get("share") is True
    if share and not matched:
        labels = " or ".join(scraper.TAXONOMY.name(i).lower() for i in member_fields)
        return h.error(400, f"Only {labels} opportunities can be shared here. "
                            "You can still save it for yourself, or choose more fields under Profile.")
    existing = find_saved_url(h.user, url) if url else None
    if existing and not existing.get("private"):
        # Already a shared listing (or shared by someone else): save that one instead of making a copy
        if not existing.get("status"):
            db.set_status(existing["id"], "Saved", {}, h.user["id"])
        return {"id": existing["id"], "existing": True}
    jid = scraper.jobly_id(url)
    external = f"jobly-{jid}" if jid else (jobpage.canonical_url(url) or f"manual-{uuid.uuid4().hex[:12]}")
    fields = {key: body.get(key, "").strip() for key in text_fields}
    fields.update(url=url, title=title)
    matched_any = matched or scraper.relevant_fields({**body, "source": "Community"})
    fields["category"] = scraper.category_for(matched_any)
    if share:      # shared with members in the same field (the old community listings)
        fields.update(source="Community", external_id=external, private=False)
    else:          # the default: a job this member collects for themselves; nobody else sees it
        fields.update(source="Saved", external_id=f"private-{h.user['id']}-{external}", private=True)
        if existing:      # their own copy, saved earlier under the link written another way: update it
            fields.update(source=existing["source"], external_id=existing["external_id"])
    fields["contact_name"] = ""
    fields["contact_phone"] = ""
    job_id = db.add_manual(fields, h.user["id"], field_ids=scraper.classify_job(
        {**fields, "source": "Community"}, "general", ()), meta=scraper.job_meta(fields))
    if not (existing or {}).get("status"):
        db.set_status(job_id, "Saved", {}, h.user["id"])     # it appears under Saved in My jobs and the Tracker
    _maybe_queue_cv_match(h.user, job_id)
    return {"id": job_id, "existing": bool(existing)}


@route("POST", r"/api/jobs/(\d+)/fetch")
def api_fetch_ad(h, m):
    job = db.get_job(int(m.group(1)), h.user["id"])
    if not job or not job["url"]:
        return h.error(404, "This job has no link to read.")
    if not can_see(job, h.user):
        return h.error(404, "This job is not in your fields.")
    if not scraper.is_public_http_url(job["url"]):
        return h.error(400, "Reading an ad requires a public HTTP or HTTPS address.")
    text = scraper.fetch_ad_text(job["url"])
    if not text:
        return h.error(502, "Couldn't read the ad page.")
    db.update_job_ad_text(job["id"], text)
    return {"ok": True, "chars": len(text)}


@route("POST", r"/api/jobs/(\d+)/status")
def api_job_status(h, m):
    job_id = int(m.group(1))
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Choose an application status.")
    status = (body.get("status") or "").strip()
    job = db.get_job(job_id, h.user["id"])
    if not job or not can_see(job, h.user):
        return h.error(404, "No such job.")
    roles = cv_roles(h.user["id"])
    e = enrich(job, roles)
    cv_id = body.get("cv_id") or e["use_cv_id"]
    if cv_id is not None and not db.get_cv(int(cv_id), h.user["id"]):
        return h.error(400, "Choose one of your own CVs.")
    cv = db.get_cv(int(cv_id), h.user["id"]) if cv_id is not None else None
    contact = " ".join(x for x in (job["contact_name"], job["contact_phone"]) if x)
    try:
        app_id = db.set_status(job_id, status, {
            "cv_role": f"cv-{cv['id']}" if cv else "",
            "employer_link": "",
            "contact": contact,
        }, h.user["id"])
    except ValueError as err:
        return h.error(400, str(err))
    if app_id and cv_id is not None:
        db.update_application(app_id, {"cv_role": f"cv-{int(cv_id)}", "employer_link": ""}, h.user["id"])
    if status == "Saved":
        _maybe_queue_cv_match(h.user, job_id)
    return {"application_id": app_id}


@route("POST", "/api/account/fields")
def api_update_account_fields(h, m):
    """The member's career fields (taxonomy/fields.json) and their own Finnish level, used for jobs, Match,
    What to study and the shortlist order."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Choose at least one field and your Finnish level.")
    fields, level = body.get("fields"), body.get("finnish_level")
    if (not isinstance(fields, list) or not fields
            or not all(isinstance(i, str) and i in scraper.TAXONOMY.by_id for i in fields)):
        return h.error(400, "Choose at least one field.")
    if level not in FINNISH_LEVELS:
        return h.error(400, "Choose your Finnish level.")
    preferences = {**user_preferences(h.user), "fields": [i for i in scraper.TAXONOMY.field_ids() if i in fields],
                   "finnish_level": level}
    db.update_user_preferences(h.user["id"], preferences)
    return {"fields": preferences["fields"], "finnish_level": level}


@route("POST", "/api/account/ai")
def api_update_account_ai(h, m):
    """The member's explicit opt-in to sending their CV facts to the AI service for drafting.
    Off by default; turning it off takes effect for the next request."""
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("llm_opt_in"), bool):
        return h.error(400, "Choose on or off.")
    preferences = {**user_preferences(h.user), "llm_opt_in": body["llm_opt_in"]}
    db.update_user_preferences(h.user["id"], preferences)
    return {"llm_opt_in": preferences["llm_opt_in"]}


@route("POST", "/api/account/display")
def api_update_account_display(h, m):
    """Interface language and theme. Either may be sent alone; they apply right away and follow the member
    to other devices. Emails and calendar files use the saved language."""
    body = h.json()
    if not isinstance(body, dict) or not ({"language", "theme"} & body.keys()):
        return h.error(400, "Send what to change.")
    try:
        db.set_display_preferences(h.user["id"], language=body.get("language"), theme=body.get("theme"))
    except ValueError as error:
        return h.error(400, str(error))
    return db.display_preferences(h.user["id"])


@route("POST", "/api/account/onboarding")
def api_update_account_onboarding(h, m):
    """Save progress through the card-based onboarding flow, resume state, goals and completion."""
    body = h.json()
    if not isinstance(body, dict) or not (
        {"step", "finnish_level", "fields", "goals", "complete", "reset", "cv_reminder_dismissed"} & body.keys()
    ):
        return h.error(400, "Send onboarding progress to save.")
    preferences = {**user_preferences(h.user)}
    ob = dict(preferences.get("onboarding")) if isinstance(preferences.get("onboarding"), dict) else {}

    if body.get("reset") is True:
        ob = {"step": 0, "completed_at": None, "goals": ob.get("goals") if isinstance(ob.get("goals"), dict) else {}}
        preferences["onboarding"] = ob
        db.update_user_preferences(h.user["id"], preferences)
        return _onboarding_state(h.user, preferences, cv_roles(h.user["id"]))

    if "step" in body:
        step = body["step"]
        if isinstance(step, bool) or not isinstance(step, int) or not (0 <= step <= 5):
            return h.error(400, "Invalid onboarding step.")
        ob["step"] = step

    if "finnish_level" in body:
        level = body["finnish_level"]
        if level not in FINNISH_LEVELS:
            return h.error(400, "Choose your Finnish level.")
        preferences["finnish_level"] = level

    if "fields" in body:
        fields = body["fields"]
        if (not isinstance(fields, list) or not fields
                or not all(isinstance(i, str) and i in scraper.TAXONOMY.by_id for i in fields)):
            return h.error(400, "Choose at least one field.")
        preferences["fields"] = [i for i in scraper.TAXONOMY.field_ids() if i in fields]

    if "goals" in body:
        goals = body["goals"]
        if not isinstance(goals, dict):
            return h.error(400, "Invalid job preferences.")
        levels = goals.get("levels", [])
        types = goals.get("types", [])
        modes = goals.get("modes", [])
        region = goals.get("region", "")
        no_finnish = goals.get("no_finnish", False)
        region_codes = {r["code"] for r in core_places.load().regions}
        if (not isinstance(levels, list) or not all(x in jobmeta.LEVELS for x in levels)
                or not isinstance(types, list) or not all(x in jobmeta.EMPLOYMENT_TYPES for x in types)
                or not isinstance(modes, list) or not all(x in jobmeta.WORK_MODES for x in modes)
                or not isinstance(region, str) or (region and region not in region_codes)
                or not isinstance(no_finnish, bool)):
            return h.error(400, "Invalid job preferences.")
        ob["goals"] = {
            "levels": [x for x in jobmeta.LEVELS if x in levels],
            "types": [x for x in jobmeta.EMPLOYMENT_TYPES if x in types],
            "modes": [x for x in jobmeta.WORK_MODES if x in modes],
            "region": region,
            "no_finnish": no_finnish,
        }

    if "cv_reminder_dismissed" in body:
        if not isinstance(body["cv_reminder_dismissed"], bool):
            return h.error(400, "Choose on or off.")
        ob["cv_reminder_dismissed"] = body["cv_reminder_dismissed"]

    if body.get("complete") is True:
        if not preferences.get("fields") or preferences.get("finnish_level") not in FINNISH_LEVELS:
            return h.error(400, "Choose your fields and Finnish level before finishing setup.")
        ob["completed_at"] = db.now()
        ob["step"] = 5

    preferences["onboarding"] = ob
    db.update_user_preferences(h.user["id"], preferences)
    return _onboarding_state(h.user, preferences, cv_roles(h.user["id"]))


# ---------------------------------------------------------------- shortlist: many ads at once

SHORTLIST_MAX_ADS = 20          # per request: each ad is one AI call in live mode
SHORTLIST_MAX_URLS = 10         # links are fetched one by one, with the robots.txt check
SHORTLIST_DAILY_LIMIT = config.AI_DAILY_LIMIT   # ads per member per day in live mode: a pilot cost guard
SHORTLIST_USAGE = {}            # (user id, date) -> ads classified with the AI today
SHORTLIST_LOCK = threading.Lock()


def _take_ai_quota(user_id, count):
    """Reserve count AI classifications for today; False when the member's daily limit would be passed."""
    key = (user_id, date.today().isoformat())
    with SHORTLIST_LOCK:
        if SHORTLIST_USAGE.get(key, 0) + count > SHORTLIST_DAILY_LIMIT:
            return False
        SHORTLIST_USAGE[key] = SHORTLIST_USAGE.get(key, 0) + count
        return True


def classify_ads(ads, settings):
    """{ad id: Finnish result}. Live: the AI (4 at a time); a failed call falls back to the keyword rule.
    Mock: the keyword rule (core.finnish.fallback), as on the Jobs page."""
    def one(ad):
        if not settings.live:
            return finnish.fallback(ad["ad_text"])
        try:
            return finnish.classify(ad["ad_text"], settings)
        except (llm.LLMError, ValueError) as error:
            print(f"  ! Finnish level for {ad['id']}: {error}")
            result = finnish.fallback(ad["ad_text"])
            return {**result, "explanation_en": "The AI service failed for this ad, so the keyword rule was used. "
                                                + result["explanation_en"]}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4 if settings.live else 1) as pool:
        return dict(zip([ad["id"] for ad in ads], pool.map(one, ads)))


@route("POST", "/api/shortlist")
def api_shortlist(h, m):
    """Rank a batch of ads for this member: Finnish level with the quoted sentence, skill matches and
    reasons. Only the ads' text goes to the AI service (live mode); skills and Finnish level stay here."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, BODY_ERROR)
    texts = {key: body.get(key, "") for key in ("ads_text", "csv_text", "urls_text")}
    skills = body.get("skills", [])
    if not all(isinstance(value, str) for value in texts.values()):
        return h.error(400, "Ads, CSV and links must be text.")
    if not isinstance(skills, list) or len(skills) > 30 or \
            not all(isinstance(skill, str) and len(skill) <= 100 for skill in skills):
        return h.error(400, "Give up to 30 skills, each up to 100 characters.")
    if texts["csv_text"].strip():
        parsed = batch.fill_from_urls(batch.parse_csv(texts["csv_text"]), scraper.fetch_ad_text)
    elif texts["urls_text"].strip():
        links = batch.split_urls(texts["urls_text"])
        parsed = batch.fetch_urls(links[:SHORTLIST_MAX_URLS], scraper.fetch_ad_text)
        if len(links) > SHORTLIST_MAX_URLS:
            parsed["errors"].append({"item": "links", **coded(f"Only the first {SHORTLIST_MAX_URLS} links were read.")})
    else:
        parsed = batch.parse_pasted(texts["ads_text"])
    ads, errors = parsed["ads"], parsed["errors"]
    if len(ads) > SHORTLIST_MAX_ADS:
        errors.append({"item": "input", **coded(f"Only the first {SHORTLIST_MAX_ADS} ads were checked.")})
        ads = ads[:SHORTLIST_MAX_ADS]
    if not ads:
        return {"rows": [], "errors": errors or [{"item": "input", **coded("Paste at least one ad.")}],
                "method": ""}
    settings = llm_settings()
    if settings.live and not _take_ai_quota(h.user["id"], len(ads)):
        return h.error(429, f"You've checked {SHORTLIST_DAILY_LIMIT} ads with the AI today, the pilot's daily "
                            "limit. Try again tomorrow.")
    level = user_preferences(h.user).get("finnish_level") or "none"
    rows = rank.rank(ads, [s.strip() for s in skills if s.strip()], classify_ads(ads, settings), level)
    text_of = {ad["id"]: ad["ad_text"] for ad in ads}
    rows = [{**row, "ad_text": text_of[row["id"]]} for row in rows]     # for "Draft an answer" on each row
    return {"rows": rows, "errors": errors, "method": "llm" if settings.live else "baseline_v1",
            "finnish_level": level}


# ---------------------------------------------------------------- "Was this right?" (pilot accuracy)

@route("POST", "/api/finnish/feedback")
def api_finnish_feedback(h, m):
    """A student's verdict on one Finnish result: right, or wrong with the level the ad really states."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, BODY_ERROR)
    level, vote, correct = body.get("level_shown"), body.get("vote"), body.get("correct_level", "")
    method, evidence, job_id = body.get("method"), body.get("evidence", ""), body.get("job_id")
    if level not in db.FINNISH_LEVELS or vote not in ("right", "wrong") or \
            (correct and correct not in db.FINNISH_LEVELS) or method not in ("llm", "baseline_v1", "mock"):
        return h.error(400, "Choose right or wrong (and, if wrong, what the ad really says).")
    if not isinstance(evidence, str) or len(evidence) > 2000 or \
            (job_id is not None and (not isinstance(job_id, int) or isinstance(job_id, bool))):
        return h.error(400, "Invalid feedback.")
    db.save_finnish_feedback(h.user["id"], {
        "job_id": job_id, "method": method, "prompt_version": finnish.PROMPT_VERSION if method == "llm" else "",
        "level_shown": level, "vote": vote, "correct_level": correct if vote == "wrong" else "",
        "evidence": evidence})
    return {"ok": True}


@route("GET", "/api/finnish/feedback/summary")
def api_finnish_feedback_summary(h, m):
    """Administrator: how often students said each kind of result was right, for the pilot report."""
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    rows = db.finnish_feedback_summary()
    by_method = {}
    for row in rows:
        counts = by_method.setdefault(row["method"], {"right": 0, "wrong": 0})
        counts[row["vote"]] += row["n"]
    accuracy = {method: {**c, "share_right": c["right"] / (c["right"] + c["wrong"])} for method, c in by_method.items()}
    return {"rows": rows, "by_method": accuracy}


# ---------------------------------------------------------------- delete account

@route("POST", "/api/account/delete")
def api_account_delete(h, m):
    """Delete the signed-in account and everything personal in it (see db.delete_user). The member types
    their email address to confirm, so a slip of the mouse can't delete an account."""
    body = h.json()
    confirm = body.get("confirm_email") if isinstance(body, dict) else None
    user = db.get_user(h.user["id"])
    if not isinstance(confirm, str) or confirm.strip().lower() != (user["email"] or "").lower():
        return h.error(400, "Type your email address exactly to confirm.")
    try:
        db.delete_user(user["id"])
    except ValueError as error:
        return h.error(400, str(error))
    h.auth_cookie = auth.cookie("", max_age=0, secure=config.SECURE_COOKIE)
    h.user = None
    return {"ok": True}


# ---------------------------------------------------------------- grounded application answers

@route("POST", "/api/draft")
def api_draft(h, m):
    """Draft the answer to one application question from one of the member's own CVs.

    In live mode the CV facts (never name, email, phone, location or links), the question and the
    ad text go to the AI service, and only when the member has opted in. Mock mode needs no opt-in:
    nothing leaves the server. The draft is returned for editing; nothing is sent anywhere else."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, BODY_ERROR)
    cv_id, job_id = body.get("cv_id"), body.get("job_id")
    question, ad_text = body.get("question"), body.get("ad_text", "")
    word_limit, language = body.get("word_limit", 150), body.get("language", "en")
    def whole(value):      # bool is a subclass of int in Python: {"cv_id": true} must not mean CV 1
        return isinstance(value, int) and not isinstance(value, bool)
    if not whole(cv_id) or (job_id is not None and not whole(job_id)):
        return h.error(400, "Choose one of your CVs (and optionally a job).")
    if not isinstance(question, str) or not isinstance(ad_text, str) or not whole(word_limit):
        return h.error(400, "The question and ad must be text and the word limit a whole number.")
    cv = db.get_cv(cv_id, h.user["id"])
    if not cv:
        return h.error(404, "CV not found.")
    if job_id is not None:
        job = db.get_job(job_id, h.user["id"])
        if not job or not can_see(job, h.user):
            return h.error(404, "No such job.")
        ad_text = finnish_text(job)
    settings = llm_settings()
    if settings.live and user_preferences(h.user).get("llm_opt_in") is not True:
        return h.error(403, "AI drafting sends facts from your CV to an AI service, so it is off until you turn it "
                            "on under Account → AI with your CV.")
    try:
        not_held = _user_master_facts(h.user).get("not_held") or []
        result = draft.draft_answer(ad_text, question, cv["content"], word_limit, language, settings, not_held=not_held)
    except ValueError as error:
        return h.error(400, str(error))
    except llm.LLMError as error:
        return h.error(502, f"The AI service couldn't draft an answer: {error}")
    return result


# ---------------------------------------------------------------- fit evaluation (Shortlist a job)

FIT_TASK = "fit"


def _cv_for_job(user, job, cv_id=None):
    """The CV to evaluate a job against: the one asked for, else the one chosen for this application, else the
    best-matching CV, else the most recently edited one. None when the member has no CV yet."""
    if cv_id is not None:
        return db.get_cv(cv_id, user["id"])
    roles = cv_roles(user["id"])
    chosen = enrich(job, roles).get("use_cv_id")
    cv = db.get_cv(chosen, user["id"]) if chosen else None
    if cv:
        return cv
    cvs = db.list_cvs(user["id"])
    return cvs[0] if cvs else None


def _fit_plan(user, job, cv):
    """How this job would be evaluated now, and the cache key that identifies that evaluation.
    The AI is used only in live mode AND when the member opted in to sending CV facts; otherwise the rules."""
    settings = llm_settings()
    use_ai = settings.live and user_preferences(user).get("llm_opt_in") is True
    ad_text = finnish_text(job)
    method = "llm" if use_ai else "rules"
    return {"settings": settings, "use_ai": use_ai, "ad_text": ad_text, "method": method,
            "key": fit.cache_key(ad_text, cv["content"], method),
            "ad_hash": fit.content_hash(ad_text), "cv_hash": fit.content_hash(cv["content"])}


def _run_fit_task(user_id, payload):
    """Worker: evaluate one job against one CV and store the result (skipped if it is already stored)."""
    user = db.get_user(user_id)
    job = db.get_job(payload["job_id"], user_id)
    cv = db.get_cv(payload["cv_id"], user_id)
    if not user or not job or not cv:
        raise tasks.TaskError("The job or the CV no longer exists.")
    plan = _fit_plan(user, job, cv)
    if db.cached_fit(user_id, job["id"], plan["key"]):
        return
    try:
        result = fit.evaluate(plan["ad_text"], cv["content"], plan["settings"], use_ai=plan["use_ai"])
    except ValueError as error:
        raise tasks.TaskError(str(error)) from error
    except llm.LLMError as error:
        raise tasks.TaskError("The AI service couldn't evaluate this job. Try again later.") from error
    db.save_fit(user_id, job["id"], cv["id"], plan["key"], plan["ad_hash"], plan["cv_hash"], result)


tasks.register(FIT_TASK, _run_fit_task)


def _fit_view(user, job, stored):
    """An evaluation for the page, with whether the ad or the CV has changed since it was made."""
    if not stored:
        return None
    cv = db.get_cv(stored["cv_id"], user["id"])
    stale = (not cv or stored["ad_hash"] != fit.content_hash(finnish_text(job))
             or stored["cv_hash"] != fit.content_hash(cv["content"]))
    return {**stored["result"], "cv_id": stored["cv_id"], "cv_title": cv["title"] if cv else "",
            "created_at": stored["created_at"], "stale": stale}


@route("POST", r"/api/jobs/(\d+)/evaluate")
def api_evaluate_job(h, m):
    """Evaluate how well a job fits one of the member's CVs. {"shortlist": true} also moves the job to Shortlisted.
    A stored evaluation for the same ad, CV and method is returned at once; otherwise the work is queued
    and the page asks GET /api/jobs/<id>/fit until it is done."""
    body = h.json()
    body = body if isinstance(body, dict) else {}
    cv_id = body.get("cv_id")
    if cv_id is not None and (not isinstance(cv_id, int) or isinstance(cv_id, bool)):
        return h.error(400, "Choose one of your CVs.")
    job = db.get_job(int(m.group(1)), h.user["id"])
    if not job or not can_see(job, h.user):
        return h.error(404, "No such job.")
    if body.get("shortlist") is True:
        current = next((j.get("status") for j in db.list_jobs(h.user["id"]) if j["id"] == job["id"]), "") or ""
        if current in ("", "Saved", "Not a fit"):
            db.set_status(job["id"], "Shortlisted", {}, h.user["id"])
    cv = _cv_for_job(h.user, job, cv_id)
    if not cv:
        if cv_id is not None:
            return h.error(404, "CV not found.")
        return {"needs_cv": True, **coded("Add a CV under My CVs, and this job can be compared with it.")}
    plan = _fit_plan(h.user, job, cv)
    if len(plan["ad_text"]) < 40:
        return {"needs_text": True, **coded("This job has too little text to compare with your CV. "
                                            "Use “read full ad”, or add the description.")}
    stored = db.cached_fit(h.user["id"], job["id"], plan["key"])
    if stored:
        return {"evaluation": _fit_view(h.user, job, stored)}
    if plan["use_ai"] and not _take_ai_quota(h.user["id"], 1):
        return h.error(429, f"You've used today's {SHORTLIST_DAILY_LIMIT} AI checks. Try again tomorrow.")
    task_id, _ = tasks.submit(h.user["id"], FIT_TASK, f"{job['id']}:{plan['key']}", {"job_id": job["id"], "cv_id": cv["id"]})
    return {"task": db.get_task(task_id, h.user["id"])}


@route("GET", r"/api/jobs/(\d+)/fit")
def api_job_fit(h, m):
    job = db.get_job(int(m.group(1)), h.user["id"])
    if not job or not can_see(job, h.user):
        return h.error(404, "No such job.")
    stored = db.latest_fit(h.user["id"], job["id"])
    task = db.latest_task(h.user["id"], FIT_TASK, f"{job['id']}:")
    if task and stored and task["status"] == "done":
        task = None
    return {"evaluation": _fit_view(h.user, job, stored), "task": task}


# ---------------------------------------------------------------- Prepare: tailored CV, cover letter, email

DOCS_TASK = "documents"
TEXT_LIMIT = 200          # one-line fields
LETTER_TEXT_LIMIT = 6000  # a paragraph, the address, the email body


def _master_cv(user, preferences=None):
    """The member's main CV (chosen on the Prepare page), else their most recently edited CV."""
    preferences = preferences if preferences is not None else user_preferences(user)
    chosen = preferences.get("master_cv_id")
    cv = db.get_cv(chosen, user["id"]) if isinstance(chosen, int) else None
    if cv:
        return cv
    tailored = db.tailored_cv_ids(user["id"])
    cvs = [cv for cv in db.list_cvs(user["id"]) if cv["id"] not in tailored]
    return cvs[0] if cvs else None


def _my_jobs(user):
    fields = user_fields(user)
    return [job for job in db.list_jobs(user["id"])
            if (job.get("private") or job.get("status")) and can_see(job, user, fields=fields)]


@route("GET", "/api/prepare")
def api_prepare(h, m):
    preferences = user_preferences(h.user)
    master = _master_cv(h.user, preferences)
    order = {status: i for i, status in enumerate(["Shortlisted", "Saved", "Applied", "Interview", "Offer"])}
    jobs = sorted(_my_jobs(h.user), key=lambda j: (order.get(j.get("status") or "Saved", 9), -j["id"]))
    return {
        "jobs": [{"id": j["id"], "title": j["title"], "company": j.get("company") or "", "status": j.get("status") or ""}
                 for j in jobs if (j.get("status") or "") not in ("Rejected", "Not a fit")],
        "cvs": [{"id": cv["id"], "title": cv["title"], "language": cv["language"]} for cv in db.list_cvs(h.user["id"])
                if cv["id"] not in db.tailored_cv_ids(h.user["id"])],
        "master_cv_id": master["id"] if master else None,
        "profile": {key: (preferences.get("profile") or {}).get(key, "") for key in documents.PROFILE_FIELDS},
        "profile_labels": {key: labels[0] for key, labels in documents.PROFILE_FIELDS.items()},
        "finnish_level": preferences.get("finnish_level") or "none",
    }


@route("POST", "/api/prepare/profile")
def api_prepare_profile(h, m):
    """The master profile: which CV is the main one, and practical details letters may use."""
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("profile", {}), dict):
        return h.error(400, BODY_ERROR)
    profile = body.get("profile", {})
    if any(key not in documents.PROFILE_FIELDS or not isinstance(value, str) or len(value) > TEXT_LIMIT
           for key, value in profile.items()):
        return h.error(400, f"Practical details must be text of up to {TEXT_LIMIT} characters.")
    cv_id = body.get("master_cv_id")
    if cv_id is not None and (not isinstance(cv_id, int) or isinstance(cv_id, bool) or not db.get_cv(cv_id, h.user["id"])):
        return h.error(400, "Choose one of your own CVs.")
    preferences = user_preferences(h.user)
    preferences["profile"] = {key: " ".join(value.split()) for key, value in profile.items() if value.strip()}
    if cv_id is not None:
        preferences["master_cv_id"] = cv_id
    db.update_user_preferences(h.user["id"], preferences)
    return {"ok": True}


def _documents_plan(user, job, cv, recipient, language):
    settings = llm_settings()
    preferences = user_preferences(user)
    use_ai = settings.live and preferences.get("llm_opt_in") is True
    method = "llm" if use_ai else ("mock" if not settings.live else "copy")
    profile = preferences.get("profile") or {}
    level = preferences.get("finnish_level") or "none"
    key = fit.content_hash(json.dumps([finnish_text(job), job.get("company"), job.get("location"), cv["content"], profile,
                                       recipient, language, level, method, documents.PROMPT_VERSION], sort_keys=True))
    return {"settings": settings, "use_ai": use_ai, "method": method, "profile": profile, "level": level, "key": key}


def _run_documents_task(user_id, payload):
    user = db.get_user(user_id)
    job = db.get_job(payload["job_id"], user_id)
    cv = db.get_cv(payload["cv_id"], user_id)
    if not user or not job or not cv:
        raise tasks.TaskError("The job or the CV no longer exists.")
    for language in payload["languages"]:
        plan = _documents_plan(user, job, cv, payload["recipient"], language)
        existing = db.get_documents(user_id, job["id"], language)
        if existing and existing["cache_key"] == plan["key"] and not existing["edited"]:
            continue
        if existing and existing["edited"] and not payload.get("replace_edited"):
            continue
        try:
            not_held = _user_master_facts(user).get("not_held") or []
            result = documents.prepare(job, cv["content"], plan["profile"], payload["recipient"], language,
                                       plan["level"], plan["settings"], use_ai=plan["use_ai"], not_held=not_held)
        except ValueError as error:
            raise tasks.TaskError(str(error)) from error
        except llm.LLMError as error:
            raise tasks.TaskError("The AI service couldn't write the documents. Try again later.") from error
        tailored_id = existing["tailored_cv_id"] if existing else None
        if language == cv["language"]:     # the tailored CV is made in the CV's own language
            title = f"{job['title']}" + (f" ({job['company']})" if job.get("company") else "")
            title = title[:120]
            if tailored_id and db.get_cv(tailored_id, user_id):
                db.save_cv(user_id, title, language, result["cv_content"], tailored_id)
            else:
                tailored_id = db.save_cv(user_id, title, language, result["cv_content"])
        db.save_documents(user_id, job["id"], language, cv["id"], tailored_id, plan["key"], result["letter"],
                          result["email"], {**result["checks"], "notice": result["notice"], "model": result["model"]},
                          result["method"])


tasks.register(DOCS_TASK, _run_documents_task)


# ---------------------------------------------------------------- admin CV repo sync & intelligent CV studio

CV_MATCH_TASK = "cv_match"


def _effective_github_token(user_id):
    """Return (token, source) where source is 'env', 'saved', or 'none'. Never logged or exposed to clients."""
    if config.CV_GITHUB_TOKEN:
        return config.CV_GITHUB_TOKEN, "env"
    repo = db.get_cv_repo(user_id, include_token=True)
    if repo and repo.get("token"):
        return repo["token"], "saved"
    return "", "none"


def _maybe_queue_cv_match(user, job_id):
    """Automatically queue CV matching when an admin saves a job and has a connected CV repository."""
    if not user or not user.get("is_admin"):
        return False
    repo = db.get_cv_repo(user["id"])
    if not repo:
        return False
    source_cvs = db.list_synced_cvs(user["id"])
    if not source_cvs:
        return False
    db.upsert_job_cv_recommendation(user["id"], job_id, status="pending", error="")
    tasks.submit(user["id"], CV_MATCH_TASK, f"cv-match:{user['id']}:{job_id}", {"job_id": job_id})
    return True


def _run_cv_match_task(user_id, payload):
    job_id = int(payload["job_id"])
    job = db.get_job(job_id, user_id)
    if not job:
        db.upsert_job_cv_recommendation(user_id, job_id, status="failed", error="No such job.")
        return
    db.upsert_job_cv_recommendation(user_id, job_id, status="analyzing", error="")
    if not (job.get("ad_text") or "").strip() and job.get("url") and scraper.is_public_http_url(job["url"]):
        fetched = scraper.fetch_ad_text(job["url"])
        if fetched:
            db.update_job_ad_text(job_id, fetched)
            job = db.get_job(job_id, user_id) or job
    source_cvs = db.list_synced_cvs(user_id) or db.list_cvs(user_id)
    if not source_cvs:
        db.upsert_job_cv_recommendation(user_id, job_id, status="failed", error="Sync your CV repository first.")
        return
    repo = db.get_cv_repo(user_id) or {}
    try:
        result = cv_intelligence.analyze_job_and_match(job, source_cvs, supporting=repo.get("supporting"))
    except Exception as err:
        db.upsert_job_cv_recommendation(user_id, job_id, status="failed", error=str(err)[:200])
        raise tasks.TaskError(str(err)[:200]) from err

    existing_rec = db.get_job_cv_recommendation(user_id, job_id)
    draft_cv_id = existing_rec["draft_cv_id"] if existing_rec else None
    if result.get("draft_cv"):
        draft = result["draft_cv"]
        # Keep generated drafts strictly separate from original synced source CVs
        source_ids = {c["id"] for c in db.list_synced_cvs(user_id)}
        update_id = draft_cv_id if (draft_cv_id and draft_cv_id not in source_ids and db.get_cv(draft_cv_id, user_id)) else None
        draft_cv_id = db.save_cv(user_id, draft["title"], draft["language"], draft["content"], update_id)
        db.add_cv_revision(
            user_id, draft_cv_id, "tailored_draft", draft["content"],
            note=f"{result['action']} for {job.get('title', 'job')} ({job.get('company', '')})".strip(),
        )
    db.upsert_job_cv_recommendation(
        user_id, job_id,
        status="ready",
        action=result["action"],
        recommended_cv_id=result["recommended_cv_id"],
        draft_cv_id=draft_cv_id,
        score=result["score"],
        reasoning=result["reasoning"],
        method=result["method"],
        error="",
    )


tasks.register(CV_MATCH_TASK, _run_cv_match_task)


@route("GET", "/api/admin/cv-studio")
def api_admin_cv_studio(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    uid = h.user["id"]
    repo = db.get_cv_repo(uid)
    _, token_source = _effective_github_token(uid)
    if repo:
        repo["token_source"] = token_source
        repo["has_token"] = token_source != "none"
    source_cvs = db.list_synced_cvs(uid)
    all_cvs = {c["id"]: c for c in db.list_cvs(uid)}
    recs = {r["job_id"]: r for r in db.list_job_cv_recommendations(uid)}
    apps = db.list_applications(uid)
    jobs_out = []
    for a in apps:
        jid = a["job_id"]
        rec = recs.get(jid)
        draft_cv = all_cvs.get(rec["draft_cv_id"]) if (rec and rec.get("draft_cv_id")) else None
        rec_cv = all_cvs.get(rec["recommended_cv_id"]) if (rec and rec.get("recommended_cv_id")) else None
        app_cv = all_cvs.get(rec["approved_cv_id"]) if (rec and rec.get("approved_cv_id")) else None
        jobs_out.append({
            "job_id": jid,
            "application_id": a["id"],
            "title": a["title"],
            "company": a["company"],
            "location": a["location"],
            "deadline": a["deadline"],
            "status": a["status"],
            "cv_role": a["cv_role"],
            "recommendation": rec,
            "recommended_cv": {"id": rec_cv["id"], "title": rec_cv["title"], "language": rec_cv["language"]} if rec_cv else None,
            "draft_cv": draft_cv,
            "approved_cv": {"id": app_cv["id"], "title": app_cv["title"], "language": app_cv["language"]} if app_cv else None,
        })
    counts = {
        "indexed_cvs": len(source_cvs),
        "awaiting_analysis": sum(1 for j in jobs_out if not j["recommendation"] or j["recommendation"]["status"] in ("pending", "analyzing")),
        "awaiting_approval": sum(1 for j in jobs_out if j["recommendation"] and j["recommendation"]["status"] == "ready"),
        "approved": sum(1 for j in jobs_out if j["recommendation"] and j["recommendation"]["status"] == "approved"),
    }
    return {
        "repo": repo,
        "token_source": token_source,
        "counts": counts,
        "source_cvs": source_cvs,
        "jobs": jobs_out,
    }


@route("POST", "/api/admin/cv-repo")
def api_admin_save_cv_repo(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Send the repository details.")
    try:
        repo, branch = cv_repo.validate_repo(body.get("repo"), body.get("branch") or "main")
    except cv_repo.RepoSyncError as err:
        return h.error(400, str(err))
    token = body.get("token") if "token" in body else None
    if token is not None and not isinstance(token, str):
        return h.error(400, "GitHub token must be text.")
    saved = db.save_cv_repo(h.user["id"], repo, branch, token=token)
    _, token_source = _effective_github_token(h.user["id"])
    saved["token_source"] = token_source
    saved["has_token"] = token_source != "none"
    return {"repo": saved}


@route("POST", "/api/admin/cv-repo/sync")
def api_admin_sync_cv_repo(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    repo = db.get_cv_repo(h.user["id"])
    if not repo:
        return h.error(400, "Connect a GitHub CV repository first.")
    token, _ = _effective_github_token(h.user["id"])
    try:
        summary = cv_repo.sync_repository(h.user["id"], repo["repo"], repo["branch"], token=token, store=db)
    except cv_repo.RepoSyncError as err:
        return h.error(502, str(err))
    return {"ok": True, **summary}


@route("POST", "/api/admin/cv-repo/disconnect")
def api_admin_disconnect_cv_repo(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    db.delete_cv_repo(h.user["id"])
    return {"ok": True}


@route("POST", r"/api/admin/cv-match/(\d+)")
def api_admin_cv_match(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    job_id = int(m.group(1))
    job = db.get_job(job_id, h.user["id"])
    if not job:
        return h.error(404, "No such job.")
    if not (db.list_synced_cvs(h.user["id"]) or db.list_cvs(h.user["id"])):
        return h.error(400, "Sync your CV repository first.")
    db.upsert_job_cv_recommendation(h.user["id"], job_id, status="pending", error="")
    body = h.json()
    if isinstance(body, dict) and body.get("sync") is True:
        _run_cv_match_task(h.user["id"], {"job_id": job_id})
        return {"recommendation": db.get_job_cv_recommendation(h.user["id"], job_id)}
    task_id, queued = tasks.submit(h.user["id"], CV_MATCH_TASK, f"cv-match:{h.user['id']}:{job_id}", {"job_id": job_id})
    return {"queued": queued, "task_id": task_id, "recommendation": db.get_job_cv_recommendation(h.user["id"], job_id)}


@route("POST", r"/api/admin/cv-recommendations/(\d+)/approve")
def api_admin_approve_cv_recommendation(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    uid = h.user["id"]
    job_id = int(m.group(1))
    rec = db.get_job_cv_recommendation(uid, job_id)
    if not rec:
        return h.error(404, "No CV recommendation for this job yet.")
    body = h.json()
    body = body if isinstance(body, dict) else {}
    target_cv_id = body.get("cv_id") or rec.get("draft_cv_id") or rec.get("recommended_cv_id")
    if target_cv_id is not None and (isinstance(target_cv_id, bool) or not isinstance(target_cv_id, int)):
        return h.error(400, "CV not found.")
    cv = db.get_cv(target_cv_id, uid) if target_cv_id else None
    if not cv:
        return h.error(404, "CV not found.")
    # Apply optional inline edits onto a separate copy if the target is a synced source CV
    content = dict(cv["content"])
    title = cv["title"]
    language = cv["language"]
    edited = False
    if isinstance(body.get("content"), dict):
        for field in CV_CONTENT_FIELDS:
            if field in body["content"] and isinstance(body["content"][field], str):
                content[field] = body["content"][field].strip()[:20_000]
                edited = True
    if isinstance(body.get("title"), str) and body["title"].strip():
        title = body["title"].strip()[:100]
        edited = True
    source_ids = {c["id"] for c in db.list_synced_cvs(uid)}
    if edited:
        if cv["id"] in source_ids:
            # Never overwrite an original synced repo CV; fork an approved copy instead
            approved_cv_id = db.save_cv(uid, title, language, content)
        else:
            approved_cv_id = db.save_cv(uid, title, language, content, cv["id"])
    else:
        approved_cv_id = cv["id"]
    rev_id, version = db.add_cv_revision(
        uid, approved_cv_id, "approved", content,
        note=f"Approved for job #{job_id}",
    )
    updated = db.upsert_job_cv_recommendation(
        uid, job_id,
        status="approved",
        approved_cv_id=approved_cv_id,
        approved_revision_id=rev_id,
    )
    app_row = db.get_application_for_job(job_id, uid) if hasattr(db, "get_application_for_job") else None
    if app_row:
        db.update_application(app_row["id"], {"cv_role": f"cv-{approved_cv_id}"}, uid)
    else:
        for a in db.list_applications(uid):
            if a["job_id"] == job_id:
                db.update_application(a["id"], {"cv_role": f"cv-{approved_cv_id}"}, uid)
                break
    return {"ok": True, "approved_cv_id": approved_cv_id, "revision_id": rev_id, "version": version, "recommendation": updated}


def _document_view(user, doc):
    tailored = db.get_cv(doc["tailored_cv_id"], user["id"]) if doc.get("tailored_cv_id") else None
    return {"id": doc["id"], "language": doc["language"], "letter": doc["letter"], "email": doc["email"],
            "checks": doc["checks"], "method": doc["method"], "edited": doc["edited"], "updated_at": doc["updated_at"],
            "tailored_cv": {"id": tailored["id"], "title": tailored["title"]} if tailored else None,
            "letter_file": cv_latex.download_name(doc["letter"].get("name"), "Cover Letter", doc["letter"].get("job_title"),
                                                  doc["language"].upper())}


def _clean_recipient(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or any(k not in {"name", "title", "address", "email"} for k in value) or \
            not all(isinstance(v, str) for v in value.values()):
        raise ValueError("The recipient details must be text.")
    out = {k: v.strip() for k, v in value.items() if v.strip()}
    if any(len(v) > (LETTER_TEXT_LIMIT if k == "address" else TEXT_LIMIT) for k, v in out.items()):
        raise ValueError("A recipient detail is too long.")
    for address in [a.strip() for a in out.get("email", "").split(",") if a.strip()]:
        if not EMAIL_RE.fullmatch(address):
            raise ValueError("Write the recipient's email address as name@example.fi (several: separate with commas).")
    return out


@route("GET", r"/api/prepare/(\d+)")
def api_prepare_job(h, m):
    job = db.get_job(int(m.group(1)), h.user["id"])
    if not job or not can_see(job, h.user):
        return h.error(404, "No such job.")
    task = db.latest_task(h.user["id"], DOCS_TASK, f"{job['id']}:")
    docs = [_document_view(h.user, d) for d in db.get_documents(h.user["id"], job["id"])]
    status = next((j.get("status") for j in db.list_jobs(h.user["id"]) if j["id"] == job["id"]), "") or ""
    return {"job": {"id": job["id"], "title": job["title"], "company": job.get("company") or "",
                    "location": job.get("location") or "", "url": job.get("url") or "", "status": status,
                    "has_text": len(finnish_text(job)) >= 40},
            "documents": docs, "task": task if task and task["status"] != "done" else None}


@route("POST", r"/api/prepare/(\d+)")
def api_prepare_documents(h, m):
    """Write the tailored CV, cover letter and email for a job, in the background (one task for all languages).
    Documents the member edited are kept unless replace_edited is true."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, BODY_ERROR)
    job = db.get_job(int(m.group(1)), h.user["id"])
    if not job or not can_see(job, h.user):
        return h.error(404, "No such job.")
    languages = body.get("languages", ["en"])
    if not isinstance(languages, list) or not languages or any(l not in documents.LANGUAGES for l in languages):
        return h.error(400, "Choose English, Finnish or both.")
    languages = list(dict.fromkeys(languages))
    cv_id = body.get("cv_id")
    if cv_id is not None and (not isinstance(cv_id, int) or isinstance(cv_id, bool)):
        return h.error(400, "Choose one of your CVs.")
    preferences = user_preferences(h.user)
    cv = db.get_cv(cv_id, h.user["id"]) if cv_id is not None else _master_cv(h.user, preferences)
    if not cv:
        return h.error(400, "Add a CV under My CVs first.")
    if not isinstance(preferences.get("master_cv_id"), int):      # remember it, so later tailored CVs never replace it
        db.update_user_preferences(h.user["id"], {**preferences, "master_cv_id": cv["id"]})
    try:
        recipient = _clean_recipient(body.get("recipient"))
    except ValueError as error:
        return h.error(400, str(error))
    if len(finnish_text(job)) < 40:
        return h.error(400, "This job has too little text to write for. Add the ad's description on the Jobs page.")
    replace = body.get("replace_edited") is True
    todo = []
    for language in languages:
        plan = _documents_plan(h.user, job, cv, recipient, language)
        existing = db.get_documents(h.user["id"], job["id"], language)
        if existing and existing["edited"] and not replace:
            return h.error(409, "You've edited these documents. Writing them again replaces your edits: confirm to go on.")
        if not (existing and existing["cache_key"] == plan["key"]):
            todo.append(language)
    if not todo:
        return {"documents": [_document_view(h.user, d) for d in db.get_documents(h.user["id"], job["id"])]}
    if _documents_plan(h.user, job, cv, recipient, todo[0])["use_ai"] and not _take_ai_quota(h.user["id"], len(todo)):
        return h.error(429, f"You've used today's {SHORTLIST_DAILY_LIMIT} AI checks. Try again tomorrow.")
    key = fit.content_hash(json.dumps([cv["id"], todo, recipient, replace], sort_keys=True))
    task_id, _ = tasks.submit(h.user["id"], DOCS_TASK, f"{job['id']}:{key}",
                              {"job_id": job["id"], "cv_id": cv["id"], "languages": todo, "recipient": recipient,
                               "replace_edited": replace})
    return {"task": db.get_task(task_id, h.user["id"])}


def _clean_text(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"Each part must be text of up to {limit} characters.")
    return value.strip()


@route("POST", r"/api/documents/(\d+)")
def api_update_document(h, m):
    """Save the member's edits to a letter and email."""
    doc = db.get_document(int(m.group(1)), h.user["id"])
    if not doc:
        return h.error(404, "Document not found.")
    body = h.json()
    if not isinstance(body, dict) or not isinstance(body.get("letter"), dict) or not isinstance(body.get("email"), dict):
        return h.error(400, BODY_ERROR)
    try:
        letter = dict(doc["letter"])
        for key in ("job_title", "date", "subject", "greeting", "closing"):
            if key in body["letter"]:
                letter[key] = _clean_text(body["letter"][key], TEXT_LIMIT)
        if "recipient" in body["letter"]:
            letter["recipient"] = _clean_text(body["letter"]["recipient"], LETTER_TEXT_LIMIT)
        if "paragraphs" in body["letter"]:
            paragraphs = body["letter"]["paragraphs"]
            if not isinstance(paragraphs, list) or len(paragraphs) > 10:
                raise ValueError("Give the letter as up to 10 paragraphs.")
            letter["paragraphs"] = [p for p in (_clean_text(x, LETTER_TEXT_LIMIT) for x in paragraphs) if p]
        email = {"to": _clean_text(body["email"].get("to", ""), TEXT_LIMIT),
                 "subject": _clean_text(body["email"].get("subject", ""), TEXT_LIMIT),
                 "body": _clean_text(body["email"].get("body", ""), LETTER_TEXT_LIMIT)}
        _clean_recipient({"email": email["to"]})
    except ValueError as error:
        return h.error(400, str(error))
    db.update_document(doc["id"], h.user["id"], letter, email)
    return _document_view(h.user, db.get_document(doc["id"], h.user["id"]))


def letter_text(letter):
    head = [letter.get("name", ""), letter.get("job_title", ""), letter.get("location", ""), letter.get("phone", ""),
            letter.get("email", "")]
    parts = ["\n".join(x for x in head if x), letter.get("date", ""), letter.get("recipient", ""),
             letter.get("subject", ""), letter.get("greeting", ""), *letter.get("paragraphs", []),
             "\n".join(x for x in (letter.get("closing", ""), "", letter.get("name", ""), letter.get("phone", ""),
                                   letter.get("email", "")) if x is not None)]
    return "\n\n".join(p for p in parts if p).strip() + "\n"


@route("GET", r"/api/documents/(\d+)/letter\.(pdf|txt)")
def api_document_letter(h, m):
    doc = db.get_document(int(m.group(1)), h.user["id"])
    if not doc:
        return h.error(404, "Document not found.")
    name = _document_view(h.user, doc)["letter_file"]
    if m.group(2) == "txt":
        return (letter_text(doc["letter"]).encode("utf-8"), "text/plain; charset=utf-8",
                {"Content-Disposition": f'attachment; filename="{name[:-4]}.txt"'})
    try:
        pdf = cv_pdf.build_letter(doc["letter"])          # the same Jobpult layout as members' CVs
    except FileNotFoundError:
        return h.error(503, "PDF building isn't available on this server. Download the text version instead.")
    except (ValueError, cv_pdf.PdfBuildError) as error:
        return h.error(422, str(error))
    return pdf, "application/pdf", {"Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "private, no-store"}


# ---------------------------------------------------------------- tracker

FOLLOW_UP_DAYS = 5


def card_facts(a, fit_result=None):
    """What a Tracker card shows besides the stored fields: the Finnish town (and whether the posting also names
    other towns or places abroad), the deadline state, and the CV comparison's rating when there is a current one
    (never the keyword score, which saturates at 100 for long ads)."""
    places = core_places.load()
    codes, elsewhere = places.towns(a.get("location") or "")
    days_left = None
    if a.get("deadline"):
        try:
            days_left = (date.fromisoformat(a["deadline"][:10]) - date.today()).days
        except ValueError:
            pass
    return {
        "town": places.name(codes[0]) if codes else "",
        "other_towns": len(codes) - 1 if codes else 0,
        "abroad": elsewhere and bool(codes),
        "place_text": "" if codes else (a.get("location") or ""),
        "days_left": days_left,
        "closed": days_left is not None and days_left < 0,
        "closing_soon": days_left is not None and 0 <= days_left <= 3,
        "rating": fit_result["suitability"] if fit_result and not fit_result.get("stale") else "",
    }


def tracker_view(a, fit_result=None):
    today = date.today()
    contact = a["contact"] or ""
    overdue = bool(a["next_action_date"]) and a["next_action_date"] < today.isoformat() and a["status"] not in ("Rejected", "Offer")
    follow_up = None
    if a["status"] == "Applied":
        try:
            idle = (today - date.fromisoformat(a["status_changed_at"][:10])).days
        except ValueError:
            idle = 0
        if idle >= FOLLOW_UP_DAYS:
            follow_up = f"No news for {idle} days. Call {contact}" if contact else f"No news for {idle} days. Follow up."
    return {**a, "contact_display": contact, "overdue": overdue, "follow_up": follow_up, **card_facts(a, fit_result)}


TRACKER_DEFAULTS = {"collapsed": [], "expanded": [], "density": "comfortable", "sort": "deadline", "hide_closed": False}


def tracker_preferences(user):
    saved = user_preferences(user).get("tracker") or {}
    return {**TRACKER_DEFAULTS, **{k: v for k, v in saved.items() if k in TRACKER_DEFAULTS}}


@route("GET", "/api/applications")
def api_applications(h, m):
    present = JobPresenter(h.user)
    applications = []
    for application in visible_applications(h.user):
        fit_result = None
        f = present.fits.get(application["job_id"])
        if f:
            stale = (f["ad_hash"] != fit.content_hash(finnish_text(application))
                     or f["cv_hash"] != present.cv_hashes.get(f["cv_id"]))
            fit_result = {"suitability": f["suitability"], "stale": stale}
        applications.append(tracker_view(safe_application(application), fit_result))
    return {"applications": applications, "statuses": db.STATUSES, "preferences": tracker_preferences(h.user)}


@route("POST", "/api/account/tracker")
def api_tracker_preferences(h, m):
    """The Tracker's look, kept per member: stages folded or opened, card density, sort, hiding closed ads."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Send the settings as an object.")
    current = tracker_preferences(h.user)
    for key in ("collapsed", "expanded"):
        if key in body:
            value = body[key]
            if not isinstance(value, list) or not all(v in db.STATUSES for v in value):
                return h.error(400, f"{key} must list stages.")
            current[key] = list(dict.fromkeys(value))
    if "density" in body:
        if body["density"] not in ("comfortable", "compact"):
            return h.error(400, "density is comfortable or compact.")
        current["density"] = body["density"]
    if "sort" in body:
        if body["sort"] not in ("deadline", "added", "match"):
            return h.error(400, "sort is deadline, added or match.")
        current["sort"] = body["sort"]
    if "hide_closed" in body:
        if not isinstance(body["hide_closed"], bool):
            return h.error(400, "hide_closed must be true or false.")
        current["hide_closed"] = body["hide_closed"]
    preferences = user_preferences(h.user)
    preferences["tracker"] = current
    db.update_user_preferences(h.user["id"], preferences)
    return {"ok": True, "preferences": current}


@route("POST", r"/api/applications/(\d+)")
def api_update_application(h, m):
    application_id = int(m.group(1))
    application = next((item for item in visible_applications(h.user)
                        if item["id"] == application_id), None)
    if not application:
        return h.error(404, "No such application.")
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Application updates must be an object.")
    try:
        db.update_application(application_id, body, h.user["id"])
    except ValueError as err:
        return h.error(400, str(err))
    return {"ok": True}


def _clean_company_url(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Company links must begin with http:// or https://.")
    u = value.strip()
    if not u:
        return ""
    if not u.lower().startswith(("http://", "https://")):
        u = "https://" + u
    if not _valid_job_url(u):
        raise ValueError("Company links must begin with http:// or https://.")
    return u


def _clean_company_payload(body, *, partial=False):
    if not isinstance(body, dict):
        raise ValueError(BODY_ERROR)
    out = {}
    if not partial or "name" in body:
        name = body.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise ValueError("Enter the company name (up to 160 characters).")
        out["name"] = name.strip()
    for url_key in ("website_url", "careers_url"):
        if not partial or url_key in body:
            out[url_key] = _clean_company_url(body.get(url_key, ""))
    if not partial or "status" in body:
        st = body.get("status", "Interested")
        if st not in db.COMPANY_STATUSES:
            raise ValueError("Choose a valid company status.")
        out["status"] = st
    for text_key, limit in (("target_role", 160), ("notes", 4000), ("reminder_note", 300)):
        if not partial or text_key in body:
            val = body.get(text_key, "")
            if val is None:
                val = ""
            if not isinstance(val, str) or len(val) > limit:
                raise ValueError("Company notes or fields are too long.")
            out[text_key] = val.strip()
    if not partial or "reminder_date" in body:
        rdate = body.get("reminder_date", "")
        if rdate is None:
            rdate = ""
        if not isinstance(rdate, str):
            raise ValueError("Enter a valid reminder date (YYYY-MM-DD).")
        rdate = rdate.strip()
        if rdate:
            try:
                date.fromisoformat(rdate)
            except ValueError:
                raise ValueError("Enter a valid reminder date (YYYY-MM-DD).") from None
        out["reminder_date"] = rdate
    return out


def _enrich_companies(user, companies):
    today_iso = date.today().isoformat()
    # Count shared open vacancies in Jobpult matching each bookmarked company (case-insensitive)
    open_counts = {}
    for j in db.list_jobs(user["id"]):
        comp = (j.get("company") or "").strip().casefold()
        if comp and not j.get("private") and j.get("listing_status", "active") == "active":
            open_counts[comp] = open_counts.get(comp, 0) + 1
    out = []
    for c in companies:
        rdate = c.get("reminder_date") or ""
        out.append({
            **c,
            "reminder_due": bool(rdate and rdate <= today_iso),
            "open_jobs_count": open_counts.get((c.get("name") or "").strip().casefold(), 0),
        })
    return out


@route("GET", "/api/companies")
def api_list_companies(h, m):
    companies = _enrich_companies(h.user, db.list_saved_companies(h.user["id"]))
    return {"companies": companies, "statuses": list(db.COMPANY_STATUSES)}


@route("POST", "/api/companies")
def api_save_company(h, m):
    try:
        data = _clean_company_payload(h.json(), partial=False)
        company, created = db.save_company(h.user["id"], **data)
    except ValueError as err:
        return h.error(400, str(err))
    enriched = _enrich_companies(h.user, [company])[0]
    return {"company": enriched, "created": created}


@route("POST", r"/api/companies/(\d+)")
def api_update_company(h, m):
    cid = int(m.group(1))
    try:
        data = _clean_company_payload(h.json(), partial=True)
        updated = db.update_saved_company(cid, h.user["id"], data)
    except ValueError as err:
        return h.error(400, str(err))
    if not updated:
        return h.error(404, "Saved company not found.")
    return {"company": _enrich_companies(h.user, [updated])[0]}


@route("POST", r"/api/companies/(\d+)/delete")
def api_delete_company(h, m):
    if not db.delete_saved_company(int(m.group(1)), h.user["id"]):
        return h.error(404, "Saved company not found.")
    return {"ok": True}


@route("GET", "/api/calendar.ics")
def api_calendar(h, m):
    applications = [safe_application(item) for item in visible_applications(h.user)]
    companies = db.list_saved_companies(h.user["id"])
    return (ics.build(applications, messages.language_of(h.user), companies=companies), "text/calendar; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="jobpult.ics"'})


# ---------------------------------------------------------------- what to study

def _skills_analysis(user):
    fields = user_fields(user)
    jobs = [job for job in db.list_jobs(user["id"]) if can_see(job, user, fields=fields)]
    cvs = db.list_cvs(user["id"])
    # Skills come from the keyword profiles of the member's fields that have one (fields/*.json); with none of
    # those chosen, every profile is used so the page still lists common skills.
    profiles = [scraper.PROFILES[scraper.TAXONOMY.by_id[i]["profile"]] for i in fields
                if scraper.TAXONOMY.by_id[i].get("profile") in scraper.PROFILES]
    return skills.analyse(jobs, cvs, profiles or list(scraper.PROFILES.values())), cvs


@route("POST", "/api/cvs/parse")
def api_parse_cv(h, m):
    """Parse an uploaded PDF or DOCX CV and return pre-filled fields for review without saving."""
    body = h.json()
    if not isinstance(body, dict):
        return h.error(400, "Choose a PDF or DOCX file to upload.")
    filename = body.get("filename")
    data_b64 = body.get("data_base64")
    if not isinstance(filename, str) or not isinstance(data_b64, str) or not data_b64.strip() or len(filename) > 255:
        return h.error(400, "Choose a PDF or DOCX file to upload.")
    try:
        raw = base64.b64decode(data_b64, validate=True)
    except (ValueError, TypeError):
        return h.error(400, "Could not read this file. Upload a valid PDF or DOCX document.")
    try:
        return cv_import.parse_cv_file(filename, raw)
    except cv_import.CvImportError as err:
        return h.error(400, str(err))


@route("GET", "/api/skills")
def api_skills(h, m):
    """Skills the visible job ads ask for, compared with this member's own CVs."""
    analysis, _ = _skills_analysis(h.user)
    return analysis


@route("GET", r"/api/skills/draft/([\w-]+)(?:/(fi|en))?")
def api_skills_draft(h, m):
    """An unsaved CV draft for one role type, optionally in a chosen language (fi/en); the CV page
    opens it in the editor."""
    analysis, cvs = _skills_analysis(h.user)
    role = next((r for r in analysis["role_types"] if r["id"] == m.group(1)), None)
    if not role:
        return h.error(404, "No jobs of this type are listed now.")
    draft = skills.draft_cv(role, cvs, role["study"], m.group(2))
    return {"cv": {**draft, "role_id": role["id"]}}


# ---------------------------------------------------------------- scraper (runs in the background)

SCRAPE = {"running": False, "message": "", "done": 0, "total": 0, "result": None}
SCRAPE_LOCK = threading.Lock()


def _scrape_thread():
    def progress(msg, done, total):
        SCRAPE.update(message=msg, done=done, total=total)
    try:
        SCRAPE["result"] = scraper.run_exclusive(progress, user_id=SHARED_DATA_OWNER)
        if SCRAPE["result"].get("error") != scraper.CHECK_BUSY:
            after_job_check()
    finally:
        SCRAPE["running"] = False


def after_job_check():
    """What follows every job check: email the members whose saved searches have new jobs, and delete old
    employer submissions. Returns (alert emails sent, submissions deleted)."""
    sent = send_search_alerts()
    purged = db.purge_submissions(date.today().isoformat())
    return sent, purged


def scheduled_job_check():
    """One job check for the systemd timer (deploy/systemd/jobdesk-jobs.timer). Exit code 0 when it ran or
    another check was already running; 1 when the check failed."""
    def progress(msg, done, total):
        print(f"  [{done}/{total}] {msg}", flush=True)
    result = scraper.run_exclusive(progress, user_id=SHARED_DATA_OWNER)
    error = result.get("error")
    if error == scraper.CHECK_BUSY:
        print(f"Job check skipped: {error}")
        return 0
    print(f"Job check finished: {result['found']} jobs, {result['new']} new" + (f" (error: {error})" if error else ""))
    sent, purged = after_job_check()
    if sent:
        print(f"Sent {sent} saved-search alert emails")
    if purged:
        print(f"Deleted {purged} decided employer submissions older than {db.SUBMISSION_KEEP_DAYS} days")
    return 1 if error else 0


@route("POST", "/api/scrape")
def api_scrape_start(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required to refresh shared job listings.")
    with SCRAPE_LOCK:
        if not SCRAPE["running"]:
            SCRAPE.update(running=True, message="Starting…", done=0, total=0, result=None)
            threading.Thread(target=_scrape_thread, daemon=True).start()
    return SCRAPE.copy()


@route("GET", "/api/scrape")
def api_scrape_status(h, m):
    return SCRAPE.copy()


# ---------------------------------------------------------------- Finnish level (LLM, runs in the background)

CLASSIFY = {"running": False, "message": "", "done": 0, "total": 0, "result": None}
CLASSIFY_LOCK = threading.Lock()
CLASSIFY_BATCH = 25     # ads per run: each is one paid API call


def llm_settings():
    """LLM settings from the environment; a mistyped setting falls back to mock mode."""
    try:
        return llm.settings_from_env()
    except llm.LLMUnavailable as error:
        print("Warning:", error)
        return llm.Settings()


def classification_queue():
    """Shared jobs with a saved ad whose current text hasn't been classified with this prompt version.
    Title-only listings are left out."""
    stored = db.finnish_levels(finnish.PROMPT_VERSION)
    queue = []
    for job in db.list_jobs(SHARED_DATA_OWNER):
        if not (job.get("ad_text") or "").strip() or not scraper.relevant_fields(job):
            continue
        saved = stored.get(job["id"])
        if saved and saved["text_hash"] == _text_hash(finnish_text(job)):
            continue
        queue.append(job)
    return queue


def _classify_thread(jobs, settings):
    classified = failed = 0
    try:
        for n, job in enumerate(jobs):
            CLASSIFY.update(message=f"Reading “{(job.get('title') or '')[:60]}”", done=n, total=len(jobs))
            text = finnish_text(job)
            try:
                result = finnish.classify(text, settings)
            except (llm.LLMError, ValueError) as error:
                print(f"  ! Finnish level for job {job['id']}: {error}")
                failed += 1
                continue
            db.save_finnish_level(job["id"], _text_hash(text), result)
            classified += 1
    finally:
        CLASSIFY.update(running=False, done=len(jobs), message="",
                        result={"classified": classified, "failed": failed})


@route("POST", "/api/jobs/classify")
def api_classify_start(h, m):
    """Administrator: classify the next batch of shared job ads with the LLM. Only public ad text is
    sent (title + saved ad), never anyone's CV. Refused in mock mode."""
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    settings = llm_settings()
    if not settings.live or not settings.api_key:
        return h.error(400, "The LLM is off (JOBDESK_LLM_MODE is not live, or ANTHROPIC_API_KEY is missing). "
                            "The Jobs page shows the keyword rule meanwhile.")
    with CLASSIFY_LOCK:
        if not CLASSIFY["running"]:
            batch = classification_queue()[:CLASSIFY_BATCH]
            CLASSIFY.update(running=bool(batch), message="Starting…", done=0, total=len(batch),
                            result=None if batch else {"classified": 0, "failed": 0})
            if batch:
                threading.Thread(target=_classify_thread, args=(batch, settings), daemon=True).start()
    return CLASSIFY.copy()


@route("GET", "/api/jobs/classify")
def api_classify_status(h, m):
    if not h.user["is_admin"]:
        return h.error(403, "Administrator access is required.")
    return {**CLASSIFY.copy(), "waiting": len(classification_queue())}


# ---------------------------------------------------------------- employers: post a job (public form)
# Employers don't need an account. A submission waits for an administrator; approved ads are listed as
# source "Employer" for members in the chosen fields, until their deadline (default 60 days after approval).
SUBMIT_LIMIT_PER_IP = 5            # submissions per network address per hour
SUBMIT_LIMIT_PER_EMAIL = 5
EMPLOYER_LISTING_DAYS = 60
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _text(body, key, limit, required=False, name=None):
    value = body.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{name or key} must be text.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Enter {name or key}.")
    if len(value) > limit:
        raise ValueError(f"{(name or key).capitalize()} can be at most {limit:,} characters.")
    return value


def _choices(body, key, allowed, name, most=None):
    value = body.get(key) or []
    if not isinstance(value, list) or not all(isinstance(v, str) and v in allowed for v in value):
        raise ValueError(f"Choose {name} from the list.")
    value = list(dict.fromkeys(value))
    if most and len(value) > most:
        raise ValueError(f"Choose at most {most} {name}.")
    return value


def _one_of(body, key, allowed, name):
    value = body.get(key) or ""
    if value not in allowed and value != "":
        raise ValueError(f"Choose {name} from the list.")
    return value


def _number(body, key, name, low, high, integer=False):
    value = body.get(key)
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{name} must be a number from {low} to {high}.")
    return int(value) if integer else value


def _flag(body, key):
    value = body.get(key)
    if value in (None, ""):
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be yes or no.")
    return 1 if value else 0


def validate_submission(body, today=None):
    """The employer form, checked. Returns (employer, contact_name, contact_email, ad) or raises ValueError."""
    if not isinstance(body, dict):
        raise ValueError("Fill in the form.")
    today = today or date.today()
    employer = _text(body, "employer", 120, True, "the employer's name")
    contact_name = _text(body, "contact_name", 100, False, "your name")
    contact_email = _text(body, "contact_email", 254, True, "an email address").lower()
    if not EMAIL_RE.fullmatch(contact_email):
        raise ValueError("Enter a valid email address.")
    ad = {
        "title": _text(body, "title", 150, True, "the job title"),
        "description": _text(body, "description", 20_000, True, "the job description"),
        "apply_url": _text(body, "apply_url", 500, True, "the address where people apply"),
        "municipality_code": _one_of(body, "municipality_code", core_places.load().municipality_by_code, "the town"),
        "work_mode": _one_of(body, "work_mode", jobmeta.WORK_MODES, "the work mode"),
        "fields": _choices(body, "fields", scraper.TAXONOMY.by_id, "career fields", most=3),
        "levels": _choices(body, "levels", jobmeta.LEVELS, "levels"),
        "employment_types": _choices(body, "employment_types", jobmeta.EMPLOYMENT_TYPES, "types of employment"),
        "permits": _choices(body, "permits", jobmeta.PERMITS, "work permit notes"),
        "deadline": _text(body, "deadline", 10),
        "start_date": _text(body, "start_date", 10),
        "salary_min": _number(body, "salary_min", "The lowest pay", 1, 500_000),
        "salary_max": _number(body, "salary_max", "The highest pay", 1, 500_000),
        "salary_period": _one_of(body, "salary_period", ("hour", "month", "year"), "the pay period"),
        "tes": _text(body, "tes", 80),
        "lang_fi": _one_of(body, "lang_fi", ("required", "preferred", "not_needed"), "the Finnish requirement"),
        "lang_sv": _one_of(body, "lang_sv", ("required", "preferred", "not_needed"), "the Swedish requirement"),
        "lang_en": _one_of(body, "lang_en", ("required", "preferred", "not_needed"), "the English requirement"),
        "paid": _flag(body, "paid"),
        "internship_credits": _number(body, "internship_credits", "Study credits", 1, 60, integer=True),
        "combinable_with_studies": _flag(body, "combinable_with_studies"),
        "employer_sector": _one_of(body, "employer_sector", jobmeta.SECTORS, "the sector"),
    }
    if not ad["fields"]:
        raise ValueError("Choose at least one career field.")
    if len(ad["description"]) < 80:
        raise ValueError("Describe the job in at least 80 characters.")
    if not re.match(r"https?://", ad["apply_url"]) and not EMAIL_RE.fullmatch(ad["apply_url"]):
        raise ValueError("Give a web address (https://…) or an email address for applications.")
    if ad["deadline"]:
        if not DATE_RE.fullmatch(ad["deadline"]):
            raise ValueError("Give the deadline as a date.")
        try:
            deadline = date.fromisoformat(ad["deadline"])
        except ValueError:
            raise ValueError("Give the deadline as a date.") from None
        if not today <= deadline <= today + timedelta(days=365):
            raise ValueError("The deadline must be within the next 12 months.")
    if ad["start_date"] and ad["start_date"] != "asap":
        if not DATE_RE.fullmatch(ad["start_date"]):
            raise ValueError("Give the start date as a date, or choose 'as soon as possible'.")
        try:
            date.fromisoformat(ad["start_date"])
        except ValueError:
            raise ValueError("Give the start date as a date, or choose 'as soon as possible'.") from None
    if (ad["salary_min"] or ad["salary_max"]) and not ad["salary_period"]:
        raise ValueError("Say whether the pay is per hour, month or year.")
    if ad["salary_min"] and ad["salary_max"] and ad["salary_max"] < ad["salary_min"]:
        raise ValueError("The highest pay can't be lower than the lowest.")
    if body.get("consent") is not True:
        raise ValueError("Confirm that you may publish this ad and that it follows the law on equal treatment.")
    return employer, contact_name, contact_email, ad


@route("GET", "/api/employers/options")
def api_employer_options(h, m):
    """The choices on the public employer form."""
    places = core_places.load()
    return {
        "fields": [{"id": f["id"], "en": f["en"], "fi": f["fi"]} for f in scraper.TAXONOMY.fields],
        "regions": places.regions,
        "municipalities": [{"code": p["code"], "fi": p["fi"], "sv": p["sv"], "region": p["region"]}
                           for p in sorted(places.municipalities, key=lambda p: p["fi"])],
        "levels": list(jobmeta.LEVELS), "employment_types": list(jobmeta.EMPLOYMENT_TYPES),
        "work_modes": list(jobmeta.WORK_MODES), "permits": list(jobmeta.PERMITS), "sectors": list(jobmeta.SECTORS),
    }


@route("POST", "/api/employers/jobs")
def api_employer_submit(h, m):
    body = h.json()
    if isinstance(body, dict) and body.get("website"):      # a field people don't see; bots fill it in
        return {"ok": True, **coded("Thank you. We'll review the ad and email you when it is published.")}
    try:
        employer, contact_name, contact_email, ad = validate_submission(body)
    except ValueError as error:
        return h.error(400, str(error))
    if not _allowed("submit-ip:" + client_ip(h), SUBMIT_LIMIT_PER_IP) or \
            not _allowed("submit-email:" + contact_email, SUBMIT_LIMIT_PER_EMAIL):
        return h.error(429, "Too many ads sent in the last hour. Try again later.")
    db.add_submission(employer, contact_name, contact_email, ad)
    return {"ok": True, **coded("Thank you. We'll review the ad and email you when it is published.")}


def _admin_only(h):
    return None if h.user["is_admin"] else h.error(403, "Administrator access is required.")


@route("GET", "/api/admin/submissions")
def api_submissions(h, m):
    denied = _admin_only(h)
    if denied:
        return denied
    places = core_places.load()
    items = db.list_submissions()
    for item in items:
        item["data"]["municipality"] = places.name(item["data"].get("municipality_code") or "")
    return {"submissions": items, "keep_days": db.SUBMISSION_KEEP_DAYS}


def publish_submission(submission, today=None):
    """Create the shared job for an approved submission and return its id. The employer's own answers
    win; what they left blank is read from the description, as for any other ad."""
    today = today or date.today()
    ad = submission["data"]
    places = core_places.load()
    location = places.name(ad.get("municipality_code") or "") or ("Remote" if ad.get("work_mode") == "remote" else "")
    job = {"source": "Employer", "external_id": f"employer-{submission['id']}", "url": ad["apply_url"]
           if ad["apply_url"].startswith("http") else "", "title": ad["title"], "company": submission["employer"],
           "location": location, "posted": today.isoformat(),
           "deadline": ad.get("deadline") or (today + timedelta(days=EMPLOYER_LISTING_DAYS)).isoformat(),
           "category": scraper.category_for(ad["fields"]), "private": False,
           "ad_text": ad["description"] + ("" if ad["apply_url"].startswith("http")
                                           else f"\n\nApply by email: {ad['apply_url']}")}
    meta = scraper.job_meta({**job, "source": "Employer"})
    for key, value in ad.items():
        if key in db.META_COLUMNS or key in db.TAG_KINDS:
            if value not in (None, "", []):
                meta[key] = value
    if ad.get("municipality_code"):
        meta["region_code"] = places.region_of(ad["municipality_code"])
    return db.add_manual(job, SHARED_DATA_OWNER, field_ids=ad["fields"], meta=meta)


@route("POST", r"/api/admin/submissions/(\d+)")
def api_decide_submission(h, m):
    denied = _admin_only(h)
    if denied:
        return denied
    body = h.json()
    decision = body.get("decision") if isinstance(body, dict) else None
    note = body.get("note", "") if isinstance(body, dict) else ""
    if decision not in ("approve", "reject") or not isinstance(note, str) or len(note) > 500:
        return h.error(400, "Choose approve or reject (and a note of up to 500 characters).")
    submission = db.get_submission(int(m.group(1)))
    if submission["status"] != "pending":
        return h.error(409, "This ad has already been decided.")
    job_id = publish_submission(submission) if decision == "approve" else None
    db.decide_submission(submission["id"], decision == "approve", h.user["id"], note.strip(), job_id)
    return {"ok": True, "job_id": job_id}


# ---------------------------------------------------------------- public pages (no account; public.py)
PUBLIC_CACHE = "public, max-age=300"


def _public_html(h, status, html_text, robots):
    headers = {"X-Robots-Tag": robots, "Cache-Control": PUBLIC_CACHE if status == 200 else "no-store",
               "Vary": "User-Agent"}
    if status == 200 and public.is_social_preview_bot(h.headers.get("User-Agent", "")):
        headers["X-Robots-Tag"] = public.INDEX
        html_text = html_text.replace('<meta name="robots" content="noindex, nofollow">',
                                      f'<meta name="robots" content="{public.INDEX}">')
        html_text = html_text.replace('<meta name="robots" content="noindex, follow">',
                                      f'<meta name="robots" content="{public.INDEX}">')
    return (status, html_text.encode("utf-8"), "text/html; charset=utf-8", headers)


@route("GET", r"/jobs(?:/[a-z0-9/-]*)?")
def page_public_jobs(h, m):
    parsed = urlparse(h.path)
    return _public_html(h, *public.landing(parsed.path.rstrip("/") or "/jobs", parsed.query))


@route("GET", r"/job/(\d+)(?:-[a-z0-9-]*)?")
def page_public_job(h, m):
    return _public_html(h, *public.job_page(int(m.group(1))))


@route("GET", r"/r/([A-Za-z0-9_-]{12,64})")
def page_shared_cv(h, m):
    status, html_text, robots = public.employer_cv_page(m.group(1))
    return (status, html_text.encode("utf-8"), "text/html; charset=utf-8",
            {"X-Robots-Tag": robots, "Cache-Control": "no-store"})


@route("GET", r"/r/([A-Za-z0-9_-]{12,64})/cv\.pdf")
def page_shared_cv_pdf(h, m):
    from urllib.parse import parse_qs
    cv, twin = db.get_cv_by_share_token(m.group(1))
    if not cv:
        return (404, b"Not found", "text/plain; charset=utf-8", {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"})
    query = parse_qs(urlparse(h.path).query)
    lang = (query.get("lang") or [""])[0]
    disposition = "attachment" if (query.get("download") or [""])[0] == "1" else "inline"
    try:
        if lang in ("fi", "en"):
            target = next((c for c in (cv, twin) if c and c.get("language") == lang), None)
            if not target:
                return (404, b"Not found", "text/plain; charset=utf-8", {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"})
            pdf = cv_pdf.build(target, target["user_id"])
            filename = cv_pdf.combined_download_name(target, lang_suffix=True)
        else:
            pdf, filename = cv_pdf.build_combined(cv, twin, cv["user_id"])
    except FileNotFoundError:
        return h.error(503, "Formatted PDF building is not available on this server. Install the Jobpult LaTeX packages and try again.")
    except (ValueError, cv_pdf.PdfBuildError) as error:
        return h.error(422, str(error))
    return (
        pdf, "application/pdf",
        {"Content-Disposition": f'{disposition}; filename="{filename}"',
         "X-Robots-Tag": "noindex, nofollow",
         "Cache-Control": "no-store"},
    )


@route("GET", "/privacy")
def page_privacy(h, m):
    return _public_html(h, *public.privacy_page())


@route("GET", "/sitemap.xml")
def page_sitemap(h, m):
    return (200, public.sitemap_xml().encode("utf-8"), "application/xml; charset=utf-8",
            {"X-Robots-Tag": "noindex", "Cache-Control": PUBLIC_CACHE})


@route("GET", "/robots.txt")
def page_robots(h, m):
    return (200, public.robots_txt().encode("utf-8"), "text/plain; charset=utf-8",
            {"X-Robots-Tag": "noindex", "Cache-Control": PUBLIC_CACHE})


# ---------------------------------------------------------------- HTTP plumbing

class Handler(BaseHTTPRequestHandler):
    server_version = "Jobpult"

    def log_message(self, fmt, *args):     # quiet: only errors
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    def json(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:      # invalid JSON, or bytes that aren't UTF-8
            return {}

    def error(self, code, message):
        """An error the page shows: the English text plus a stable code (messages.py) the page translates."""
        key, values = messages.identify(message)
        return (code, {"error": message, "code": key, "vars": values})

    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        headers = dict(extra or {})
        headers.setdefault("Cache-Control", "no-store")
        # Search engines: nothing is indexed unless a public page says so (public.py)
        headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        if getattr(self, "auth_cookie", None):
            headers["Set-Cookie"] = self.auth_cookie
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self, method):
        path = urlparse(self.path).path
        origin = self.headers.get("Origin")
        if method == "POST" and origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.send(403, {"error": "Cross-site request refused."})
        max_body = 8_000_000 if path == "/api/cvs/parse" else (4_000_000 if path == "/api/account/photo" else 1_000_000)
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.send(400, {"error": "Invalid Content-Length."})
        if method == "POST" and content_length > max_body:
            return self.send(413, {"error": "Request body is too large."})
        self.user = None
        self.session_token = ""
        if path.startswith("/api/"):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except CookieError:
                return self.send(400, {"error": "Invalid session cookie."})
            morsel = cookie.get("jobdesk_session")
            self.session_token = morsel.value if morsel else ""
            self.user = auth.session_user(self.session_token)
            public_auth = {"/api/auth/me", "/api/auth/config", "/api/auth/link", "/api/auth/invite",
                           "/api/auth/verify", "/api/auth/code", "/api/auth/logout"}
            if path not in public_auth and not path.startswith("/api/employers/") and not self.user:
                return self.send(401, {"error": "Sign in to continue."})
        for meth, pattern, fn in ROUTES:
            mt = pattern.match(path)
            if meth == method and mt:
                try:
                    result = fn(self, mt)
                except KeyError:
                    return self.send(404, {"error": "Not found."})
                if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int):
                    return self.send(*result)
                if isinstance(result, tuple) and len(result) == 4:     # (status, bytes, content-type, headers)
                    return self.send(*result)
                if isinstance(result, tuple):       # (bytes, content-type, headers)
                    return self.send(200, result[0], result[1], result[2] if len(result) > 2 else None)
                return self.send(200, result)
        if method == "GET":
            return self.static(path)
        self.send(404, {"error": "Not found."})

    def static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file = (APP / rel).resolve() if rel.startswith("static/") else (STATIC / rel).resolve()
        if not str(file).startswith(str(STATIC)) or not file.is_file():
            # A page address gets the designed page; a missing asset (script, image, font) stays a short text reply
            if not rel.startswith("static/") and Path(rel).suffix in ("", ".html", ".htm", ".php"):
                return self.send(*_public_html(self, *public.not_found()))
            return self.send(404, b"Not found", "text/plain")
        types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml; charset=utf-8",
                 ".txt": "text/plain; charset=utf-8", ".woff2": "font/woff2", ".png": "image/png",
                 ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}
        # The employer form is public and should be found; the app itself (index.html) is not indexed
        social_bot = rel in ("index.html", "employers.html") and public.is_social_preview_bot(self.headers.get("User-Agent", ""))
        extra = {}
        if rel == "employers.html":
            extra["X-Robots-Tag"] = public.INDEX if social_bot else public.indexable()
        elif rel == "index.html" and social_bot:
            extra["X-Robots-Tag"] = public.INDEX
        stat = file.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if rel in ("index.html", "employers.html"):
            extra["Vary"] = "User-Agent"
            state = (etag + public._seo_origin() + config.TWITTER_CREATOR + ("social" if social_bot else "")
                     + (public.indexable() if rel == "employers.html" else ""))
            etag = f'"{hashlib.sha256(state.encode("utf-8")).hexdigest()}"'
        if file.suffix == ".woff2":          # fonts never change under the same name
            extra["Cache-Control"] = "public, max-age=31536000, immutable"
        elif file.suffix in (".png", ".ico", ".svg"):
            extra["Cache-Control"] = "public, max-age=3600"
        elif social_bot:
            extra["Cache-Control"] = PUBLIC_CACHE
        else:                                # keep a copy, but ask each time whether it changed (304 if not)
            extra["Cache-Control"] = "no-cache"
        extra["ETag"] = etag
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            return
        body = file.read_bytes()
        if rel in ("index.html", "employers.html"):
            body = public.render_static_seo_html(rel, body, social_bot=social_bot)
        self.send(200, body, types.get(file.suffix, "application/octet-stream"), extra)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")


def unrelated_jobs():
    """Stored jobs that nobody can see: in no career field."""
    return [job for job in db.jobs_with_applications() if not scraper.relevant_fields(job)]


def prune_unrelated_jobs(apply=False):
    """List jobs that belong to no career field; with apply=True back up the database and delete them."""
    jobs = unrelated_jobs()
    by_hand = [job for job in jobs if job["manual"]]
    tracked = [job for job in jobs if job["applications"]]
    print(f"{len(jobs)} unrelated jobs: {len(by_hand)} added by hand, "
          f"{len(tracked)} with tracker entries (deleted with them).")
    for job in jobs:
        if job["manual"] or job["applications"]:
            notes = ", ".join(filter(None, ["added by hand" if job["manual"] else "",
                                            job["statuses"] and f"tracker: {job['statuses']}"]))
            print(f"  #{job['id']} {job['title']} | {job['company'] or job['source']} ({notes})")
    if not jobs:
        return
    if not apply:
        print("Dry run: nothing deleted. Run again with --apply to delete these jobs.")
        return
    print(f"Backup saved to {db.backup('before-prune')}")
    print(f"Deleted {db.delete_jobs(job['id'] for job in jobs)} jobs.")


# ---------------------------------------------------------------- pilot administration (command line)

def create_invitations(count, days):
    """count single-use invitation codes valid for days days, for handing out to a pilot group."""
    if not 1 <= count <= 500 or not 1 <= days <= 120:
        raise ValueError("Create 1–500 codes, valid for 1–120 days.")
    codes = []
    for _ in range(count):
        token, expires = auth.new_invitation(days)
        db.create_invitation(SHARED_DATA_OWNER, token, expires.isoformat(timespec="seconds"))
        codes.append(token)
    return codes, expires


def delete_member_accounts(apply=False):
    """End of the pilot: every member account (not the administrators, not the system account), with
    everything personal in it. Without apply it only counts them (a dry run). Returns the number of accounts."""
    with db.connect() as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM users WHERE id != ? AND is_admin = 0",
                                                 (SHARED_DATA_OWNER,))]
    if apply:
        for user_id in ids:
            db.delete_user(user_id)
    return len(ids)


def _option(name, default):
    """The value after --name on the command line, or default."""
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv and sys.argv.index(name) + 1 < len(sys.argv) else default


def main():
    db.init()
    if "--provision-admin" in sys.argv:
        print("Administrators are created with scripts/create_admin.py (it asks for the email address and sets up "
              "the authenticator code).", file=sys.stderr)
        raise SystemExit(2)
    if "--create-invitations" in sys.argv:
        codes, expires = create_invitations(int(_option("--create-invitations", "1")), int(_option("--days", "7")))
        print(f"{len(codes)} single-use invitation codes, valid until {expires:%Y-%m-%d %H:%M} UTC:")
        print("\n".join(codes))
        return
    if "--delete-member-accounts" in sys.argv:
        apply = "--apply" in sys.argv
        if apply:
            print(f"Backup saved to {db.backup('before-deleting-members')}")
        n = delete_member_accounts(apply)
        print(f"Deleted {n} member accounts. The backup above and the daily backups still contain their data: "
              "delete them once you have checked the result (see docs/PILOT-DEPLOYMENT.md)." if apply else
              f"{n} member accounts would be deleted. Run again with --apply to delete them.")
        return
    if "--prune-unrelated-jobs" in sys.argv:
        prune_unrelated_jobs(apply="--apply" in sys.argv)
        return
    if "--check-jobs" in sys.argv:          # run by deploy/systemd/jobdesk-jobs.timer
        raise SystemExit(scheduled_job_check())
    requeued = db.requeue_interrupted_tasks()
    if requeued:
        print(f"Queued {requeued} background task(s) again that a restart interrupted.")
    db.delete_old_tasks()
    tasks.start_worker()
    server = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    url = f"http://localhost:{config.PORT}"
    print(f"Jobpult running at {url}. Press Ctrl+C to stop.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
