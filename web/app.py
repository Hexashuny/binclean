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
import io
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool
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
        if len(self.log) > 5000:
            # Drop stale keys so a long-running process doesn't grow forever.
            self.log = {k: v for k, v in self.log.items() if v and now - v[-1] < self.window}
        hits = [t for t in self.log.get(key, []) if now - t < self.window]
        if len(hits) >= self.limit:
            self.log[key] = hits
            return False
        hits.append(now)
        self.log[key] = hits
        return True


LOGIN_LIMIT = Sliding(10, 600)     # per ip+username
REGISTER_LIMIT = Sliding(10, 3600)  # per ip, only successful sign-ups count
REPORT_LIMIT = Sliding(30, 3600)   # per user
PER_PAGE = 12  # report cards per feed page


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
    # Cap request bodies up front: anything with a declared size above the
    # upload limit is refused before the multipart parser gets to spool it.
    if request.method == "POST":
        cl = request.headers.get("content-length") or ""
        if cl.isdigit() and int(cl) > MAX_UPLOAD + 1024 * 1024:
            return Response("Request body too large.", status_code=413)
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'none'; form-action 'self'; "
        # blob: is for the local photo preview in the report form
        "img-src 'self' data: blob: https://server.arcgisonline.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; script-src 'self'",
    )
    # Static files rarely change; let browsers hold on to them for a bit.
    if request.url.path.startswith("/static/") and resp.status_code == 200:
        resp.headers.setdefault("Cache-Control", "public, max-age=3600")
    return resp


@app.exception_handler(StarletteHTTPException)
async def http_exc_handler(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)
    return templates.TemplateResponse(
        request, "error.html",
        {"code": exc.status_code, "message": exc.detail, "csrf": "",
         "user": session_user(request)},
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


def safe_next(target: str) -> str:
    """Only same-site relative redirects — blocks //evil.com and friends."""
    return target if target.startswith("/") and not target.startswith("//") else ""


def check_rid(rid: int) -> int:
    # SQLite only takes 64-bit ids; anything bigger would blow up on bind.
    if not 0 < rid < 2**63:
        raise HTTPException(404, "Report not found.")
    return rid


# ------------------------------------------------------------------- stats
def get_stats(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"]
    # No cleanup flow yet — every report is still open.
    return {"total": total, "open": total}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def nearby_report(conn: sqlite3.Connection, lat: float, lon: float, radius_m: float = 50.0) -> bool:
    # Bounding box first (index-friendly), exact distance only for the few hits.
    dlat = radius_m / 111_320.0
    dlon = radius_m / (111_320.0 * max(1e-6, math.cos(math.radians(lat))))
    rows = conn.execute(
        "SELECT latitude, longitude FROM reports WHERE latitude BETWEEN ? AND ?"
        " AND longitude BETWEEN ? AND ?",
        (lat - dlat, lat + dlat, lon - dlon, lon + dlon),
    ).fetchall()
    return any(haversine_m(lat, lon, r["latitude"], r["longitude"]) <= radius_m for r in rows)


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

    def fail(msg: str, code: int):
        return render(request, "login.html", status_code=code, next=next,
                      username_value=username, error=msg)

    if not LOGIN_LIMIT.allow(f"{ip}|{username.lower()}"):
        return fail("Too many attempts. Please wait a few minutes and try again.", 429)
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        if not row:
            verify_password(password, _DUMMY_HASH)
        return fail("Invalid username or password.", 401)
    request.session.clear()
    request.session.update(uid=row["id"], username=row["username"],
                           is_admin=row["is_admin"], csrf=secrets.token_urlsafe(32))
    return RedirectResponse(safe_next(next) or "/home", status_code=303)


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
        return render(request, "register.html", status_code=code,
                      username_value=username, error=msg)

    ip = request.client.host if request.client else "?"
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{3,24}", username):
        return fail("Username must be 3–24 characters (letters, numbers, dot, dash, underscore).")
    if len(password) < 6:
        return fail("Password must be at least 6 characters.")
    if password != confirm:
        return fail("Passwords do not match.")
    with db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            return fail("That username is already taken.")
        # Counted only once the form is valid, so typos don't burn the budget.
        if not REGISTER_LIMIT.allow(ip):
            return fail("Too many accounts from this address — try again later.", 429)
        try:
            uid = conn.execute("INSERT INTO users (username, password_hash) VALUES (?,?)",
                               (username, hash_password(password))).lastrowid
        except sqlite3.IntegrityError:  # lost a race with the same username
            return fail("That username is already taken.")
    request.session.clear()
    request.session.update(uid=uid, username=username, is_admin=0,
                           csrf=secrets.token_urlsafe(32))
    return RedirectResponse("/home?ok=registered", status_code=303)


@app.post("/logout")
async def logout(request: Request):
    # POST + CSRF: a GET logout can be triggered by any <img src> on the web.
    # Refuse bodies from sessions we didn't issue before parsing the form.
    if not request.session.get("csrf"):
        raise HTTPException(403, "Your session expired. Reload the page and try again.")
    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
    finally:
        await form.close()
    request.session.clear()
    return RedirectResponse("/?ok=loggedout", status_code=303)


@app.get("/home", response_class=HTMLResponse)
def home(request: Request, q: str = "", scope: str = "all", page: int = 1):
    user = session_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    q = q.strip()[:80]
    if scope not in ("all", "mine"):
        scope = "all"
    where, params = [], []
    if q:
        # Treat % and _ as plain characters — otherwise searching "50%" would
        # match everything.
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')")
        params += [f"%{esc}%", f"%{esc}%"]
    if scope == "mine":
        where.append("user_id = ?")
        params.append(user["id"])
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM reports {clause}", params).fetchone()["c"]
        pages = max(1, math.ceil(total / PER_PAGE))
        page = min(max(1, page), pages)
        rows = conn.execute(
            f"SELECT * FROM reports {clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, PER_PAGE, (page - 1) * PER_PAGE),
        ).fetchall()
        stats = get_stats(conn)
    return render(request, "home.html", active="home", rows=rows, stats=stats,
                  filters={"q": q, "scope": scope}, page=page, pages=pages, total=total)


# ------------------------------------------------------------------ report
@app.get("/report", response_class=HTMLResponse)
def report_page(request: Request):
    if not session_user(request):
        return RedirectResponse("/login", status_code=303)
    return render(request, "report.html", active="report")


# ------------------------------------------------------------------- images
MAX_PIXELS = 24_000_000  # ~24 MP; a 10 MB file can still be huge once decoded
# Decoding + resizing pegs a core and briefly holds a lot of RAM, so allow at
# most two of these at once no matter how many uploads arrive together.
_IMAGE_SLOTS = threading.BoundedSemaphore(2)


def thumb_name(name: Optional[str], kind: str = "t") -> Optional[str]:
    return Path(name).stem + kind + ".jpg" if name else None


templates.env.filters["thumb"] = thumb_name


def _write_jpeg(img: Image.Image, name: str, max_side: int, quality: int) -> None:
    copy = img.copy()
    copy.thumbnail((max_side, max_side), Image.LANCZOS)
    copy.save(UPLOAD_DIR / name, "JPEG", quality=quality, optimize=True)


def save_image(data: bytes) -> str:
    """Decode, re-encode and store as JPEG + thumbnails.

    Re-encoding is deliberate: it caps the stored size AND strips EXIF,
    which otherwise carries the photographer's GPS position.
    """
    with _IMAGE_SLOTS:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                im = Image.open(io.BytesIO(data))
                if im.size[0] * im.size[1] > MAX_PIXELS:
                    raise ValueError("image too large")
                im.load()
        except Exception as exc:  # UnidentifiedImageError, bombs, truncated files…
            raise ValueError("not a readable image") from exc
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        name = f"{uuid.uuid4().hex}.jpg"
        try:
            _write_jpeg(im, name, 1920, 82)
            _write_jpeg(im, thumb_name(name), 640, 78)
            _write_jpeg(im, thumb_name(name, "s"), 160, 75)
        except OSError:
            delete_image(name)  # don't leave half-written files behind
            raise
        return name


def delete_image(name: Optional[str]) -> None:
    for variant in (name, thumb_name(name), thumb_name(name, "s")):
        if variant:
            (UPLOAD_DIR / Path(variant).name).unlink(missing_ok=True)


@app.post("/report", response_class=HTMLResponse)
async def report_submit(request: Request):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Please sign in to submit a report.")
    # Checked before the body is parsed, so a flood can't even reach the parser.
    if not REPORT_LIMIT.allow(f"u{user['id']}"):
        raise HTTPException(429, "You've sent a lot of reports in the last hour. Please try again later.")

    def fail(msg: str, code: int = 400):
        raise HTTPException(code, msg)

    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
        title = str(form.get("title") or "").strip()
        description = str(form.get("description") or "").strip()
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

        with db() as conn:  # cheap first pass, before we spend time on the photo
            if nearby_report(conn, lat, lon):
                fail("Someone already reported a bin within 50 m of this spot — "
                     "check the map before sending.", 409)

        image = form.get("image")
        if image is None or not getattr(image, "filename", ""):
            fail("Please attach a photo of the bin.")
        data = await image.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            fail("Photo is too large (max 10 MB).", 413)
        try:
            img_name = await run_in_threadpool(save_image, data)
        except ValueError:
            fail("That file doesn't look like a photo. Please attach a JPG/PNG/WebP image.")
        except OSError:
            fail("Could not store the photo right now — please try again.", 500)

        try:
            with db() as conn:
                # Re-check under a write lock: two people can pass the check
                # above at the same time while their photos are being encoded.
                conn.execute("BEGIN IMMEDIATE")
                if nearby_report(conn, lat, lon):
                    delete_image(img_name)
                    fail("Someone already reported a bin within 50 m of this spot — "
                         "check the map before sending.", 409)
                conn.execute(
                    """INSERT INTO reports (user_id, username, title, description,
                           latitude, longitude, image) VALUES (?,?,?,?,?,?,?)""",
                    (user["id"], user["username"], title, description, lat, lon, img_name),
                )
        except sqlite3.Error:
            delete_image(img_name)  # don't leave orphaned files behind
            raise
        return RedirectResponse("/home?ok=reported", status_code=303)
    finally:
        await form.close()


@app.post("/reports/{rid}/delete")
async def delete_report(request: Request, rid: int):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Sign in first.")
    check_rid(rid)
    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
        with db() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            if not row:
                raise HTTPException(404, "Report not found.")
            if row["user_id"] != user["id"]:
                raise HTTPException(403, "You can only delete your own reports.")
            conn.execute("DELETE FROM reports WHERE id=?", (rid,))
    finally:
        await form.close()
    # Only touch the files once the row is gone — if the DELETE above fails,
    # the report must not be left with a missing photo.
    delete_image(row["image"])
    return RedirectResponse("/home?ok=deleted", status_code=303)


# --------------------------------------------------------------------- map
@app.get("/map", response_class=HTMLResponse)
def map_page(request: Request):
    if not session_user(request):
        return RedirectResponse("/login", status_code=303)
    return render(request, "map.html", active="map")


@app.get("/reports/{rid}", response_class=HTMLResponse)
def report_detail(request: Request, rid: int):
    if not session_user(request):
        return RedirectResponse(f"/login?next=/reports/{rid}", status_code=303)
    check_rid(rid)
    with db() as conn:
        row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "Report not found.")
    return render(request, "detail.html", r=row)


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
    # count+latest let the map skip a redraw when nothing changed
    return JSONResponse({"ok": True, "count": len(out),
                         "latest": out[0]["id"] if out else 0, "reports": out})


# ----------------------------------------------------------------- uploads
# Reports filed before the thumbnail pipeline keep their original
# .jpg/.png/.webp file and have no thumbs on disk; we derive those on first hit.
_UPLOAD_RE = re.compile(r"^([a-f0-9]{32})([ts])?\.(jpg|png|webp)$")
_MEDIA = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


@app.get("/uploads/{name}")
def uploaded_file(request: Request, name: str):
    m = _UPLOAD_RE.fullmatch(name)
    if not m:
        raise HTTPException(404, "Not found.")
    path = UPLOAD_DIR / name
    if not path.exists():
        base = next(
            (UPLOAD_DIR / (m.group(1) + ext) for ext in (".jpg", ".png", ".webp")
             if (UPLOAD_DIR / (m.group(1) + ext)).exists()),
            None,
        )
        if not (m.group(2) and base):
            raise HTTPException(404, "Not found.")
        try:
            with Image.open(base) as im:
                if im.size[0] * im.size[1] > MAX_PIXELS:
                    raise ValueError("image too large")
                kind = m.group(2)
                _write_jpeg(im.convert("RGB"), name, 640 if kind == "t" else 160,
                            78 if kind == "t" else 75)
        except Exception:
            raise HTTPException(404, "Not found.")
    st = path.stat()
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    headers = {"Cache-Control": "public, max-age=31536000, immutable", "ETag": etag}
    if etag in [t.strip() for t in (request.headers.get("if-none-match") or "").split(",")]:
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type=_MEDIA[name.rsplit(".", 1)[1]], headers=headers)


@app.get("/healthz")
def healthz():
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM reports").fetchone()["c"]
    return {"status": "ok", "service": "binclean", "reports": n}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
