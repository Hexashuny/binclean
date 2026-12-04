# -*- coding: utf-8 -*-
"""BinClean — smart QR waste reporting (early build).

Citizens photograph a bin, pin it on a map and submit a report. Everyone can
follow open reports on the live map. The crew side — proof-of-cleanup photos
and route planning — is planned next (see README).

Run:  SECRET_KEY=... python3 -m uvicorn app:app --port 5000
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BINCLEAN_DB", str(BASE / "data" / "binclean.db")))
UPLOAD_DIR = Path(os.environ.get("BINCLEAN_UPLOADS", str(BASE / "uploads")))
MAX_UPLOAD = 10 * 1024 * 1024  # 10 MB

SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY or SECRET_KEY in ("dev-secret-change-me", "changeme"):
    SECRET_KEY = secrets.token_urlsafe(48)
    print("[binclean] WARNING: SECRET_KEY missing — generated a temporary one.", flush=True)

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "")
if not ADMIN_PASS:
    ADMIN_PASS = secrets.token_urlsafe(9)
    print(f"[binclean] WARNING: ADMIN_PASS missing — generated admin password: {ADMIN_PASS}", flush=True)

app = FastAPI(title="BinClean", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, max_age=14 * 86400, same_site="lax")

templates = Jinja2Templates(directory=str(BASE / "templates"))
STATIC_DIR = BASE / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ------------------------------------------------------------------ helpers
def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 260_000).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        check = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 260_000).hex()
        return hmac.compare_digest(check, digest)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(8))


class Sliding:
    """Tiny in-memory sliding-window rate limiter (per process)."""

    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self.log: dict[str, list[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        hits = [t for t in self.log.get(key, []) if now - t < self.window]
        if len(hits) >= self.limit:
            self.log[key] = hits
            return False
        hits.append(now)
        self.log[key] = hits
        return True


LOGIN_LIMIT = Sliding(10, 600)   # per ip+username
REPORT_LIMIT = Sliding(30, 3600)  # per user


def parse_ts(ts: str) -> Optional[datetime]:
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def timeago(ts: str) -> str:
    dt = parse_ts(ts)
    if not dt:
        return "—"
    secs = (datetime.now(timezone.utc) - dt).total_seconds()
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)}m ago"
    if secs < 86400:
        return f"{int(secs // 3600)}h ago"
    if secs < 86400 * 30:
        return f"{int(secs // 86400)}d ago"
    return dt.strftime("%d %b %Y")


def initials(name: str) -> str:
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    return "".join(p[0].upper() for p in parts[:2]) or "?"


templates.env.filters["timeago"] = timeago
templates.env.filters["initials"] = initials


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'none'; form-action 'self'; "
        "img-src 'self' data: https://server.arcgisonline.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; script-src 'self'",
    )
    return resp


@app.exception_handler(StarletteHTTPException)
async def http_exc_handler(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)
    return templates.TemplateResponse(
        request, "error.html",
        {"code": exc.status_code, "message": exc.detail, "csrf": "", "user": None},
        status_code=exc.status_code,
    )


# --------------------------------------------------------------------- db
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id),
                username TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                image TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at);
            """
        )
        # The admin account exists for the cleanup side that's being built next;
        # for now it behaves like any other account.
        row = conn.execute("SELECT id FROM users WHERE username=?", (ADMIN_USER,)).fetchone()
        if row:
            conn.execute("UPDATE users SET password_hash=?, is_admin=1 WHERE id=?",
                         (hash_password(ADMIN_PASS), row["id"]))
        else:
            conn.execute("INSERT INTO users (username, password_hash, is_admin) VALUES (?,?,1)",
                         (ADMIN_USER, hash_password(ADMIN_PASS)))


init_db()


# ------------------------------------------------------------------ session
_UNSET = object()


def session_user(request: Request) -> Optional[dict]:
    cached = getattr(request.state, "user_cache", _UNSET)
    if cached is not _UNSET:
        return cached
    uid = request.session.get("uid")
    user = None
    if uid:
        with db() as conn:
            row = conn.execute("SELECT id, username, is_admin FROM users WHERE id=?", (uid,)).fetchone()
        if row:
            user = {"id": row["id"], "username": row["username"],
                    "is_admin": bool(row["is_admin"])}
    request.state.user_cache = user
    return user


def ensure_csrf(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


def check_csrf(request: Request, token: Optional[str] = None) -> None:
    sent = token or request.headers.get("x-csrf-token")
    expected = request.session.get("csrf", "")
    if not sent or not expected or not hmac.compare_digest(str(sent), str(expected)):
        raise HTTPException(403, "Your session expired. Reload the page and try again.")


def render(request: Request, name: str, status_code: int = 200, **kw):
    ctx = {"csrf": ensure_csrf(request), "user": session_user(request)}
    ctx.update(kw)
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


# ------------------------------------------------------------------- stats
def get_stats(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"]
    # No cleanup flow yet — every report is still open.
    return {"total": total, "open": total}


# ------------------------------------------------------------------ routes
@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    with db() as conn:
        stats = get_stats(conn)
    return render(request, "landing.html", active="landing", stats=stats)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = ""):
    if session_user(request):
        return RedirectResponse("/home", status_code=303)
    return render(request, "login.html", next=next)


@app.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf: str = Form(""),
    next: str = Form(""),
):
    check_csrf(request, csrf)
    ip = request.client.host if request.client else "?"
    username = username.strip()
    if not LOGIN_LIMIT.allow(f"{ip}|{username.lower()}"):
        return render(request, "login.html", status_code=429, next=next,
                      error="Too many attempts. Please wait a few minutes and try again.")
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        if not row:
            verify_password(password, _DUMMY_HASH)
        return render(request, "login.html", status_code=401, next=next,
                      error="Invalid username or password.")
    request.session.clear()
    request.session.update(uid=row["id"], username=row["username"],
                           is_admin=row["is_admin"], csrf=secrets.token_urlsafe(32))
    return RedirectResponse("/home", status_code=303)


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    if session_user(request):
        return RedirectResponse("/home", status_code=303)
    return render(request, "register.html")


@app.post("/register", response_class=HTMLResponse)
def register_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    confirm: str = Form(""),
    csrf: str = Form(""),
):
    check_csrf(request, csrf)
    username = username.strip()

    def fail(msg: str, code: int = 400):
        return render(request, "register.html", status_code=code, error=msg)

    if not re.fullmatch(r"[A-Za-z0-9_.\-]{3,24}", username):
        return fail("Username must be 3–24 characters (letters, numbers, dot, dash, underscore).")
    if len(password) < 6:
        return fail("Password must be at least 6 characters.")
    if password != confirm:
        return fail("Passwords do not match.")
    with db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            return fail("That username is already taken.")
        uid = conn.execute("INSERT INTO users (username, password_hash) VALUES (?,?)",
                           (username, hash_password(password))).lastrowid
    request.session.clear()
    request.session.update(uid=uid, username=username, is_admin=0,
                           csrf=secrets.token_urlsafe(32))
    return RedirectResponse("/home?ok=registered", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/?ok=loggedout", status_code=303)


@app.get("/home", response_class=HTMLResponse)
def home(request: Request):
    user = session_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    with db() as conn:
        rows = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 60").fetchall()
        stats = get_stats(conn)
    return render(request, "home.html", active="home", rows=rows, stats=stats)


# ------------------------------------------------------------------ report
@app.get("/report", response_class=HTMLResponse)
def report_page(request: Request):
    if not session_user(request):
        return RedirectResponse("/login", status_code=303)
    return render(request, "report.html", active="report")


_EXT_BY_TYPE = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _image_ext(content_type: Optional[str], data: bytes) -> Optional[str]:
    ext = _EXT_BY_TYPE.get((content_type or "").split(";")[0].strip().lower())
    if ext == "jpg" and data[:3] == b"\xff\xd8\xff":
        return ext
    if ext == "png" and data[:8] == b"\x89PNG\r\n\x1a\n":
        return ext
    if ext == "webp" and data[8:12] == b"WEBP":
        return ext
    return None


@app.post("/report", response_class=HTMLResponse)
async def report_submit(request: Request):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Please sign in to submit a report.")

    def fail(msg: str, code: int = 400):
        raise HTTPException(code, msg)

    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
        title = str(form.get("title") or "").strip()
        description = str(form.get("description") or "").strip()
        if not REPORT_LIMIT.allow(f"u{user['id']}"):
            fail("You've sent a lot of reports in the last hour. Please try again later.", 429)
        if not (3 <= len(title) <= 120):
            fail("Title must be 3–120 characters.")
        if not (3 <= len(description) <= 1000):
            fail("Description must be 3–1000 characters.")
        try:
            lat, lon = float(form.get("latitude") or ""), float(form.get("longitude") or "")
            if not (math.isfinite(lat) and math.isfinite(lon)):
                raise ValueError
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except (TypeError, ValueError):
            fail("Drop a pin on the map first — the location is missing or invalid.")

        image = form.get("image")
        if image is None or not getattr(image, "filename", ""):
            fail("Please attach a photo of the bin.")
        data = await image.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            fail("Photo is too large (max 10 MB).", 413)
        ext = _image_ext(getattr(image, "content_type", None), data)
        if not ext:
            fail("That file doesn't look like a photo. Please attach a JPG/PNG/WebP image.")
        img_name = uuid.uuid4().hex + "." + ext
        (UPLOAD_DIR / img_name).write_bytes(data)

        with db() as conn:
            conn.execute(
                """INSERT INTO reports (user_id, username, title, description,
                       latitude, longitude, image) VALUES (?,?,?,?,?,?,?)""",
                (user["id"], user["username"], title, description, lat, lon, img_name),
            )
        return RedirectResponse("/home?ok=reported", status_code=303)
    finally:
        await form.close()


@app.post("/reports/{rid}/delete")
async def delete_report(request: Request, rid: int):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Sign in first.")
    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
        with db() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            if not row:
                raise HTTPException(404, "Report not found.")
            if row["user_id"] != user["id"]:
                raise HTTPException(403, "You can only delete your own reports.")
            (UPLOAD_DIR / Path(row["image"]).name).unlink(missing_ok=True) if row["image"] else None
            conn.execute("DELETE FROM reports WHERE id=?", (rid,))
    finally:
        await form.close()
    return RedirectResponse("/home?ok=deleted", status_code=303)


# --------------------------------------------------------------------- map
@app.get("/map", response_class=HTMLResponse)
def map_page(request: Request):
    if not session_user(request):
        return RedirectResponse("/login", status_code=303)
    return render(request, "map.html", active="map")


@app.get("/api/reports")
def api_reports(request: Request):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Sign in first.")
    with db() as conn:
        rows = conn.execute("SELECT * FROM reports ORDER BY id DESC").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["mine"] = r["user_id"] == user["id"]
        out.append(d)
    return JSONResponse({"ok": True, "reports": out})


# ----------------------------------------------------------------- uploads
_UPLOAD_RE = re.compile(r"^([a-f0-9]{32})\.(jpg|png|webp)$")
_MEDIA = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


@app.get("/uploads/{name}")
def uploaded_file(name: str):
    m = _UPLOAD_RE.fullmatch(name)
    if not m:
        raise HTTPException(404, "Not found.")
    path = UPLOAD_DIR / m.group(0)
    if not path.exists():
        raise HTTPException(404, "Not found.")
    return FileResponse(path, media_type=_MEDIA[m.group(2)],
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/healthz")
def healthz():
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM reports").fetchone()["c"]
    return {"status": "ok", "service": "binclean", "reports": n}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
