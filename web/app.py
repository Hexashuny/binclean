# -*- coding: utf-8 -*-
"""BinClean — Smart QR waste management backend.

FastAPI + SQLite, server-rendered Jinja2 pages, zero build step.
Run: uvicorn app:app --host 0.0.0.0 --port 5000
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json as jsonlib
import math
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

BASE = Path(__file__).resolve().parent
APP_VERSION = "2.0.0"
STARTED_AT = time.time()


# ---------------------------------------------------------------- env / config
def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_env(BASE / ".env")

DB_PATH = os.environ.get("BINCLEAN_DB", str(BASE / "data" / "binclean.db"))
UPLOAD_DIR = Path(os.environ.get("BINCLEAN_UPLOADS", str(BASE / "uploads")))
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
DEMO_USER = os.environ.get("DEMO_USER", "user")
DEMO_PASS = os.environ.get("DEMO_PASS", "")  # only seeded when explicitly set

# Never run with a known/blank signing key or admin password: if .env is missing
# or incomplete, fall back to fresh random values (printed to the log) instead
# of a publicly guessable default that would allow forged sessions.
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if SECRET_KEY in ("", "dev-secret-change-me", "changeme"):
    SECRET_KEY = secrets.token_urlsafe(48)
    print("[binclean] WARNING: SECRET_KEY missing — generated an ephemeral key; "
          "sessions reset on restart. Set SECRET_KEY in .env.", flush=True)
ADMIN_PASS = os.environ.get("ADMIN_PASS", "")
if not ADMIN_PASS:
    ADMIN_PASS = secrets.token_urlsafe(9)
    print(f"[binclean] WARNING: ADMIN_PASS missing — generated admin password: {ADMIN_PASS}", flush=True)

MAX_UPLOAD = 10 * 1024 * 1024  # 10 MB
MAX_BODY = 25 * 1024 * 1024    # hard cap for any POST body
MAX_PIXELS = 24_000_000        # ~24 MP; a 10 MB file can still be huge decoded
PAGE_SIZE = 12
ADMIN_PAGE_SIZE = 20
MAX_ROUTE_STOPS = 60
NOMINATIM_UA = "binclean-waste-report/2.0 (Sir MVIT ISE project)"
Image.MAX_IMAGE_PIXELS = 24_000_000

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)


# ----------------------------------------------------------------------- db
def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


@contextmanager
def db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------ passwords
_ITER = 260_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), _ITER)
    return f"pbkdf2_sha256${_ITER}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        parts = stored.split("$")
        if len(parts) == 4:
            algo, iters, salt, hexd = parts
        elif len(parts) == 3:
            # hashes written before the iteration count was stored
            algo, salt, hexd = parts
            iters = _ITER
        else:
            return False
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt), int(iters)
        )
        return hmac.compare_digest(dk.hex(), hexd)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password("dummy-password-for-timing")


# ---------------------------------------------------------------- rate limits
class Sliding:
    """In-memory sliding-window rate limiter.

    ponytail: per-process memory only — fine for one uvicorn worker; swap for
    Redis if the app ever runs multi-instance.
    """

    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self.log: dict[str, list[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        hits = [t for t in self.log.get(key, []) if now - t < self.window]
        if len(self.log) > 20_000:  # crude cleanup so memory cannot grow forever
            self.log = {k: v for k, v in self.log.items() if v and now - v[-1] < self.window}
        if len(hits) >= self.limit:
            self.log[key] = hits
            return False
        hits.append(now)
        self.log[key] = hits
        return True


LOGIN_LIMIT = Sliding(8, 600)       # per ip+username
REGISTER_LIMIT = Sliding(20, 3600)  # per ip, only successful sign-ups count
REPORT_LIMIT = Sliding(30, 3600)    # per user


# --------------------------------------------------------------- misc helpers
def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(ts: str) -> Optional[datetime]:
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def timeago(ts: str) -> str:
    dt = parse_ts(ts)
    if not dt:
        return "—"
    d = (datetime.now(timezone.utc) - dt).total_seconds()
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)}m ago"
    if d < 86400:
        return f"{int(d // 3600)}h ago"
    if d < 86400 * 30:
        return f"{int(d // 86400)}d ago"
    return dt.strftime("%d %b %Y")


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance in metres."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def initials(name: str) -> str:
    name = (name or "?").strip()
    parts = [p for p in re.split(r"[\s_.-]+", name) if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def nearby_open_report(conn: sqlite3.Connection, lat: float, lon: float,
                       radius_m: float = 50.0) -> Optional[sqlite3.Row]:
    """The closest open report within radius (bbox prefilter then haversine)."""
    dlat = radius_m / 111_320.0
    # Longitude degrees shrink with latitude; widen so the box always contains
    # the radius circle (cos clamps near the poles would otherwise undershoot).
    dlon = radius_m / (111_320.0 * max(1e-6, math.cos(math.radians(lat))))
    rows = conn.execute(
        """SELECT id, title, latitude, longitude FROM reports
           WHERE status='reported'
             AND latitude BETWEEN ? AND ? AND longitude BETWEEN ? AND ?
           LIMIT 25""",
        (lat - dlat, lat + dlat, lon - dlon, lon + dlon),
    ).fetchall()
    best: Optional[tuple[float, sqlite3.Row]] = None
    for r in rows:
        d = haversine(lat, lon, r["latitude"], r["longitude"])
        if d <= radius_m and (best is None or d < best[0]):
            best = (d, r)
    return best[1] if best else None


# -------------------------------------------------------- reverse geocoding
_geo_cache: dict[tuple[float, float], str] = {}
_geo_last = [0.0]
_geo_lock = threading.Lock()


def reverse_pincode(lat: float, lon: float) -> str:
    key = (round(lat, 4), round(lon, 4))
    if key in _geo_cache:
        return _geo_cache[key]
    # Serialised so concurrent submissions still honour Nominatim's 1 req/s
    # policy. Runs in a worker thread (never on the event loop).
    with _geo_lock:
        if key in _geo_cache:
            return _geo_cache[key]
        wait = 1.1 - (time.monotonic() - _geo_last[0])
        if wait > 0:
            time.sleep(wait)
        pincode = ""
        try:
            url = (
                "https://nominatim.openstreetmap.org/reverse?format=jsonv2"
                f"&lat={lat:.6f}&lon={lon:.6f}&zoom=16"
            )
            req = urllib.request.Request(
                url, headers={"User-Agent": NOMINATIM_UA, "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = jsonlib.load(resp)
            pincode = (data.get("address") or {}).get("postcode") or ""
        except Exception:
            pincode = ""
        _geo_last[0] = time.monotonic()
        if len(_geo_cache) > 5000:  # ponytail: bounded cache, drop oldest half
            for k in list(_geo_cache)[:2500]:
                _geo_cache.pop(k, None)
        _geo_cache[key] = pincode or "—"
        return _geo_cache[key]


# ------------------------------------------------------------------- images
# Decoding + resizing pegs a core and briefly holds a lot of RAM, so allow at
# most two of these at once no matter how many uploads arrive together.
_IMAGE_SLOTS = threading.BoundedSemaphore(2)


def thumb_name(name: Optional[str], kind: str = "t") -> Optional[str]:
    return Path(name).stem + kind + ".jpg" if name else None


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
        if not variant:
            continue
        try:
            (UPLOAD_DIR / Path(variant).name).unlink(missing_ok=True)
        except OSError:
            pass


def archive_image(name: Optional[str]) -> None:
    """Keep a copy under uploads/archive/ instead of destroying evidence."""
    if not name:
        return
    try:
        src = UPLOAD_DIR / Path(name).name
        if src.exists():
            archive = UPLOAD_DIR / "archive"
            archive.mkdir(exist_ok=True)
            src.replace(archive / Path(name).name)
    except OSError:
        pass


# -------------------------------------------------------------- route planner
# ponytail: nearest-neighbour + 2-opt on straight-line distance — good enough
# for a cleanup route of < 60 bins; swap for a real road-network solver later.
def plan_route(start: dict, points: list[dict]) -> list[dict]:
    if not points:
        return []
    remaining = points[:]
    route: list[dict] = []
    cur = start
    while remaining:
        nearest = min(
            remaining,
            key=lambda p: haversine(cur["latitude"], cur["longitude"], p["latitude"], p["longitude"]),
        )
        route.append(nearest)
        remaining.remove(nearest)
        cur = nearest

    def dll(a: dict, b: dict) -> float:
        return haversine(a["latitude"], a["longitude"], b["latitude"], b["longitude"])

    improved = True
    guard = 0
    while improved and guard < 200:
        improved = False
        guard += 1
        n = len(route)
        for i in range(n - 1):
            a = start if i == 0 else route[i - 1]
            b = route[i]
            for j in range(i + 1, n):
                c = route[j]
                if j + 1 < n:
                    d = route[j + 1]
                    delta = dll(a, c) + dll(b, d) - dll(a, b) - dll(c, d)
                else:
                    delta = dll(a, c) - dll(a, b)
                if delta < -0.5:
                    route[i : j + 1] = reversed(route[i : j + 1])
                    improved = True
    return route


# ------------------------------------------------------------------- app
app = FastAPI(title="BinClean", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=600)
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="binclean",
    max_age=30 * 24 * 3600,
    same_site="lax",
    https_only=False,  # served over http://ip:port; flip when behind TLS
)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.filters["timeago"] = timeago
templates.env.filters["initials"] = initials
templates.env.filters["thumb"] = thumb_name
ASSET_V = int(max(p.stat().st_mtime for p in (BASE / "static").rglob("*") if p.is_file()))
templates.env.globals["asset_v"] = ASSET_V


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH"):
        # Reject chunked bodies outright: browsers always send Content-Length for
        # form posts, and without this the length cap below is bypassable.
        if request.headers.get("transfer-encoding"):
            return JSONResponse({"ok": False, "error": "Chunked uploads are not supported."}, status_code=411)
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            return JSONResponse({"ok": False, "error": "Request body too large."}, status_code=413)
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Permissions-Policy", "geolocation=(self)")
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        resp.headers.setdefault("Strict-Transport-Security", "max-age=15552000")
    if request.url.path.startswith("/static/"):
        resp.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'none'; form-action 'self'; object-src 'none'; "
        "frame-ancestors 'none'; img-src 'self' data: blob: "
        "https://server.arcgisonline.com; style-src 'self' 'unsafe-inline' "
        "https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
        # static.cloudflareinsights.com: Cloudflare proxies this zone and injects
        # its analytics beacon into HTML responses; blocking it only logs CSP errors.
        "script-src 'self' https://static.cloudflareinsights.com; connect-src 'self'",
    )
    return resp


# ------------------------------------------------------------------ session
_USER_UNSET = object()


def _pw_tag(password_hash: str) -> str:
    """Fingerprint of the stored password hash, carried in the session.

    Comparing it on every request means a password change (or the admin
    re-seed on deploy, which re-hashes ADMIN_PASS) revokes every cookie
    issued before it — a stolen session dies with the credential.
    """
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def session_user(request: Request) -> Optional[dict]:
    """Signed-cookie identity, re-validated against the users table.

    The DB check means a copied/forged cookie for a deleted or fake uid cannot
    act, and role/name changes take effect immediately. Cached per request.
    """
    cached = getattr(request.state, "user_cache", _USER_UNSET)
    if cached is not _USER_UNSET:
        return cached
    uid = request.session.get("uid")
    user = None
    if uid:
        with db() as conn:
            row = conn.execute(
                "SELECT id, username, is_admin, name, password_hash FROM users WHERE id=?",
                (uid,),
            ).fetchone()
        if row:
            if not hmac.compare_digest(str(request.session.get("pwt", "")),
                                       _pw_tag(row["password_hash"])):
                request.session.clear()
                request.state.user_cache = None
                return None
            user = {"id": row["id"], "username": row["username"],
                    "is_admin": bool(row["is_admin"]),
                    "name": (row["name"] or "").strip() or row["username"]}
            request.session["username"] = row["username"]
            request.session["is_admin"] = row["is_admin"]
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
    if not sent or not expected or not hmac.compare_digest(str(sent), expected):
        raise HTTPException(403, "Your session expired. Reload the page and try again.")


def safe_next(nxt: Optional[str]) -> Optional[str]:
    if not nxt or not nxt.startswith("/") or nxt.startswith("//"):
        return None
    parts = urllib.parse.urlsplit(nxt)
    if parts.scheme or parts.netloc:
        return None
    return nxt


def check_rid(rid: int) -> int:
    # SQLite only takes 64-bit ids; anything bigger would blow up on bind.
    if not 0 < rid < 2**63:
        raise HTTPException(404, "Report not found.")
    return rid


def redirect_with_ok(dest: str, code: str) -> RedirectResponse:
    sep = "&" if "?" in dest else "?"
    return RedirectResponse(f"{dest}{sep}ok={code}", status_code=303)


def login_redirect(request: Request) -> RedirectResponse:
    nxt = request.url.path + (("?" + request.url.query) if request.url.query else "")
    return RedirectResponse(
        "/login?next=" + urllib.parse.quote(nxt, safe=""), status_code=303
    )


def wants_json(request: Request) -> bool:
    return "application/json" in request.headers.get("accept", "")


def render(request: Request, name: str, status_code: int = 200, **kw):
    ctx = {
        "csrf": ensure_csrf(request),
        "user": session_user(request),
        "active": kw.pop("active", None),
    }
    ctx.update(kw)
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


@app.exception_handler(StarletteHTTPException)
async def http_exc_handler(request: Request, exc: StarletteHTTPException):
    if wants_json(request) or request.url.path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)
    return render(request, "error.html", status_code=exc.status_code,
                  code=exc.status_code, message=exc.detail)


# ------------------------------------------------------------------- init db
def init_db() -> None:
    with db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                name TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id),
                username TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                pincode TEXT,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                image TEXT,
                cleaned_image TEXT,
                status TEXT NOT NULL DEFAULT 'reported'
                    CHECK (status IN ('reported', 'cleaned')),
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                cleaned_at TEXT,
                cleaned_by TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at);
            """
        )
        # Migrate databases created by older releases in place. CREATE TABLE IF
        # NOT EXISTS won't touch an existing table, so add every newer column
        # explicitly BEFORE any index touches it.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(reports)")}
        for col, ddl in (
            ("pincode", "ALTER TABLE reports ADD COLUMN pincode TEXT"),
            ("cleaned_image", "ALTER TABLE reports ADD COLUMN cleaned_image TEXT"),
            ("status", "ALTER TABLE reports ADD COLUMN status TEXT NOT NULL DEFAULT 'reported'"),
            ("cleaned_at", "ALTER TABLE reports ADD COLUMN cleaned_at TEXT"),
            ("cleaned_by", "ALTER TABLE reports ADD COLUMN cleaned_by TEXT"),
            ("captured_at", "ALTER TABLE reports ADD COLUMN captured_at TEXT"),
            ("capture_source", "ALTER TABLE reports ADD COLUMN capture_source TEXT"),
        ):
            if col not in cols:
                conn.execute(ddl)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status)")
        ucols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        if "name" not in ucols:
            conn.execute("ALTER TABLE users ADD COLUMN name TEXT")
        # Display name is separate from the login username; backfill from username.
        conn.execute("UPDATE users SET name = username WHERE name IS NULL OR trim(name) = ''")
        # Seed / refresh the admin account from env. The shared demo account
        # only exists when DEMO_PASS is explicitly set — never ship a default
        # password on a public deployment.
        accounts = [(ADMIN_USER, ADMIN_PASS, 1, "Admin")]
        if DEMO_PASS:
            accounts.append((DEMO_USER, DEMO_PASS, 0, "Demo Citizen"))
        for uname, pw, admin, disp in accounts:
            row = conn.execute("SELECT id FROM users WHERE username=?", (uname,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE users SET password_hash=?, is_admin=?, "
                    "name=COALESCE(NULLIF(trim(name),''), ?) WHERE id=?",
                    (hash_password(pw), admin, disp, row["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin, name) VALUES (?,?,?,?)",
                    (uname, hash_password(pw), admin, disp),
                )
        _migrate_legacy(conn)


def _legacy_image(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    legacy = BASE / "legacy" / "uploads" / Path(name).name
    if not legacy.exists():
        return None
    try:
        return save_image(legacy.read_bytes())
    except (ValueError, OSError):
        return None


def _migrate_legacy(conn: sqlite3.Connection) -> None:
    done = conn.execute("SELECT v FROM meta WHERE k='legacy_migrated'").fetchone()
    if done:
        return
    legacy_db = BASE / "legacy" / "reports.db"
    if legacy_db.exists():
        old = sqlite3.connect(legacy_db)
        old.row_factory = sqlite3.Row
        try:
            rows = old.execute("SELECT * FROM reports").fetchall()
        except sqlite3.Error:
            rows = []
        for r in rows:
            try:
                lat, lon = float(r["latitude"]), float(r["longitude"])
            except (TypeError, ValueError):
                continue
            username = (r["username"] or DEMO_USER).strip()
            user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
            if user:
                uid = user["id"]
            else:
                uid = conn.execute(
                    "INSERT INTO users (username, password_hash) VALUES (?,?)",
                    (username, hash_password(secrets.token_hex(16))),
                ).lastrowid
            status = r["status"] if r["status"] in ("reported", "cleaned") else "reported"
            created = utcnow()
            conn.execute(
                """INSERT INTO reports (id, user_id, username, title, description,
                       pincode, latitude, longitude, image, cleaned_image, status,
                       created_at, cleaned_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    r["id"], uid, username, r["title"] or "Report",
                    r["description"] or "", r["pincode"] or "—",
                    lat, lon, _legacy_image(r["image"]), _legacy_image(r["cleaned_image"]),
                    status, created, created if status == "cleaned" else None,
                ),
            )
        old.close()
    conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('legacy_migrated','1')")


init_db()


def get_stats(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(status='reported'), 0) AS open,
                  COALESCE(SUM(status='cleaned'), 0) AS cleaned,
                  AVG(CASE WHEN status='cleaned' AND cleaned_at IS NOT NULL
                      THEN (julianday(cleaned_at) - julianday(created_at)) * 24.0 END) AS avg_hours
           FROM reports"""
    ).fetchone()
    return dict(row)


# ================================================================== ROUTES
@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    with db() as conn:
        stats = get_stats(conn)
        recent_clean = conn.execute(
            """SELECT * FROM reports WHERE status='cleaned' AND cleaned_image IS NOT NULL
               ORDER BY id DESC LIMIT 3"""
        ).fetchall()
        pincodes = conn.execute(
            """SELECT pincode, COUNT(*) c FROM reports
               WHERE pincode IS NOT NULL AND pincode NOT IN ('', '—', 'UNKNOWN')
               GROUP BY pincode ORDER BY c DESC LIMIT 5"""
        ).fetchall()
    return render(request, "landing.html", active="home",
                  stats=stats, recent_clean=recent_clean, pincodes=pincodes)


# ------------------------------------------------------------------ auth
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = ""):
    u = session_user(request)
    if u:
        return RedirectResponse("/dashboard" if u["is_admin"] else "/home", status_code=303)
    return render(request, "login.html", next=safe_next(next) or "", error=None)


@app.get("/loginpage")
def legacy_loginpage():
    return RedirectResponse("/login", status_code=301)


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
    if not LOGIN_LIMIT.allow(f"{ip}|{username.lower()[:64]}"):
        return render(request, "login.html", status_code=429, next=safe_next(next) or "",
                      username_value=username,
                      error="Too many attempts. Please wait a few minutes and try again.")
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        if not row:
            verify_password(password, _DUMMY_HASH)  # levelled timing
        return render(request, "login.html", status_code=401, next=safe_next(next) or "",
                      username_value=username,
                      error="Invalid username or password.")
    request.session.clear()
    request.session.update(
        uid=row["id"], username=row["username"], is_admin=row["is_admin"],
        pwt=_pw_tag(row["password_hash"]),
        csrf=secrets.token_urlsafe(32),
    )
    dest = safe_next(next) or ("/dashboard" if row["is_admin"] else "/home")
    return RedirectResponse(dest, status_code=303)


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request, next: str = ""):
    if session_user(request):
        return RedirectResponse("/home", status_code=303)
    return render(request, "register.html", error=None, next_value=safe_next(next) or "")


@app.post("/register", response_class=HTMLResponse)
def register_submit(
    request: Request,
    name: str = Form(""),
    username: str = Form(""),
    password: str = Form(""),
    confirm: str = Form(""),
    csrf: str = Form(""),
    next: str = Form(""),
):
    check_csrf(request, csrf)
    ip = request.client.host if request.client else "?"
    username = username.strip()
    name = " ".join(name.split())
    next_value = safe_next(next) or ""

    def fail(msg: str, code: int = 400):
        return render(request, "register.html", status_code=code, error=msg,
                      name_value=name, username_value=username, next_value=next_value)

    if not (1 <= len(name) <= 40) or re.search(r"[\x00-\x1f\x7f]", name):
        return fail("Please enter your name (1–40 characters).")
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
            return fail("Too many accounts created from this connection. Try again later.", 429)
        pw_hash = hash_password(password)
        try:
            uid = conn.execute(
                "INSERT INTO users (username, password_hash, name) VALUES (?,?,?)",
                (username, pw_hash, name),
            ).lastrowid
        except sqlite3.IntegrityError:  # lost a race with the same username
            return fail("That username is already taken.")
    request.session.clear()
    request.session.update(uid=uid, username=username, is_admin=0,
                           pwt=_pw_tag(pw_hash), csrf=secrets.token_urlsafe(32))
    return RedirectResponse(next_value or "/home?ok=registered", status_code=303)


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


# ------------------------------------------------------------------ feed
def _feed_query(conn, user, q, status, scope, page, per_page, order="newest"):
    where, args = [], []
    if status in ("reported", "cleaned"):
        where.append("r.status=?")
        args.append(status)
    if scope == "mine":
        where.append("r.user_id=?")
        args.append(user["id"])
    if q:
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(
            "(r.title LIKE ? ESCAPE '\\' OR r.description LIKE ? ESCAPE '\\' "
            "OR r.pincode LIKE ? ESCAPE '\\')"
        )
        args += [f"%{esc}%"] * 3
    wc = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) c FROM reports r {wc}", args).fetchone()["c"]
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, page), pages)
    order_sql = "r.created_at ASC, r.id ASC" if order == "oldest" else "r.id DESC"
    rows = conn.execute(
        f"SELECT r.*, COALESCE(NULLIF(trim(u.name),''), 'Citizen') AS reporter_name "
        f"FROM reports r LEFT JOIN users u ON u.id = r.user_id {wc} "
        f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
        [*args, per_page, (page - 1) * per_page],
    ).fetchall()
    return rows, total, page, pages


@app.get("/home", response_class=HTMLResponse)
def home(request: Request, q: str = "", status: str = "all", scope: str = "all", page: int = 1):
    user = session_user(request)
    if not user:
        return login_redirect(request)
    with db() as conn:
        rows, total, page, pages = _feed_query(conn, user, q.strip(), status, scope, page, PAGE_SIZE)
        stats = get_stats(conn)
        mine_open = conn.execute(
            "SELECT COUNT(*) c FROM reports WHERE user_id=? AND status='reported'",
            (user["id"],),
        ).fetchone()["c"]
    return render(request, "home.html", active="home", rows=rows, stats=stats,
                  total=total, page=page, pages=pages, mine_open=mine_open,
                  filters={"q": q.strip(), "status": status, "scope": scope})


# ------------------------------------------------------------------ report
@app.get("/reports/{rid}", response_class=HTMLResponse)
def report_detail(request: Request, rid: int):
    user = session_user(request)
    if not user:
        return login_redirect(request)
    check_rid(rid)
    with db() as conn:
        r = conn.execute(
            "SELECT r.*, COALESCE(NULLIF(trim(u.name),''), 'Citizen') AS reporter_name "
            "FROM reports r LEFT JOIN users u ON u.id = r.user_id WHERE r.id=?",
            (rid,),
        ).fetchone()
    if not r:
        raise HTTPException(404, "Report not found.")
    return render(request, "detail.html", active="home", r=r)


@app.get("/report", response_class=HTMLResponse)
@app.get("/uploadpage", response_class=HTMLResponse)
def report_page(request: Request):
    user = session_user(request)
    if not user:
        return login_redirect(request)
    return render(request, "report.html", active="report")


@app.post("/report")
async def report_submit(request: Request):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Please sign in to submit a report.")

    # Validate the CSRF header before the (potentially large) body is parsed;
    # the form-field fallback is checked right after parsing for no-JS clients.
    header_token = request.headers.get("x-csrf-token")
    if header_token:
        check_csrf(request, header_token)
    # Checked before the body is parsed, so a flood can't even reach the parser.
    if not REPORT_LIMIT.allow(f"u{user['id']}"):
        raise HTTPException(429, "You've sent a lot of reports in the last hour. Please try again later.")

    def fail(msg: str, code: int = 400):
        raise HTTPException(code, msg)

    form = await request.form()
    try:
        token = str(form.get("csrf") or "")
        check_csrf(request, token or header_token)
        title = str(form.get("title") or "").strip()
        description = str(form.get("description") or "").strip()
        latitude = str(form.get("latitude") or "")
        longitude = str(form.get("longitude") or "")

        if not (3 <= len(title) <= 120):
            fail("Title must be 3-120 characters.")
        if not (3 <= len(description) <= 1000):
            fail("Description must be 3-1000 characters.")
        try:
            lat, lon = float(latitude), float(longitude)
            if not (math.isfinite(lat) and math.isfinite(lon)):
                raise ValueError
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except (TypeError, ValueError):
            fail("Location is missing or invalid. Enable GPS or drop a pin on the map.")

        image = form.get("image")
        if image is None or not getattr(image, "filename", ""):
            fail("Please attach a photo of the bin.")
        data = await image.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            fail("Photo is too large (max 10 MB).", 413)

        with db() as conn:  # cheap first pass, before we spend time on the photo
            dup = nearby_open_report(conn, lat, lon)
            if dup:
                fail(
                    f"There is already an open report about 50 m from here "
                    f"(#{dup['id']} — {dup['title']}). The crew has been notified; "
                    "you can track it on the live map.",
                    409,
                )

        try:
            img_name = await asyncio.to_thread(save_image, data)
        except ValueError:
            fail("That file doesn't look like a photo. Please attach a JPG/PNG image.")
        except OSError:
            fail("Could not store the photo right now — please try again.", 500)
        pincode = await asyncio.to_thread(reverse_pincode, lat, lon)

        # Photo provenance from the app's geotagged camera (best-effort; the
        # stamp on the photo is a trust aid, not cryptographic proof).
        captured_at = str(form.get("captured_at") or "").strip()
        capture_source = str(form.get("capture_source") or "").strip()
        if capture_source not in ("camera", "gallery"):
            capture_source = None
        if captured_at and not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4}", captured_at):
            captured_at = None
        if capture_source != "camera":
            captured_at = None  # only the in-app camera reports a capture time

        try:
            with db() as conn:
                # Re-check under a write lock: two people can pass the check
                # above at the same time while their photos are being encoded.
                conn.execute("BEGIN IMMEDIATE")
                dup = nearby_open_report(conn, lat, lon)
                if dup:
                    delete_image(img_name)
                    fail(
                        f"There is already an open report about 50 m from here "
                        f"(#{dup['id']} — {dup['title']}). The crew has been notified; "
                        "you can track it on the live map.",
                        409,
                    )
                rid = conn.execute(
                    """INSERT INTO reports (user_id, username, title, description, pincode,
                           latitude, longitude, image, status, captured_at, capture_source)
                       VALUES (?,?,?,?,?,?,?,?, 'reported', ?, ?)""",
                    (user["id"], user["username"], title, description, pincode, lat, lon,
                     img_name, captured_at, capture_source),
                ).lastrowid
        except sqlite3.Error:
            delete_image(img_name)  # don't leave orphaned files behind
            raise

        if wants_json(request):
            return JSONResponse({"ok": True, "id": rid, "message": "Report submitted"})
        return RedirectResponse("/home?ok=reported", status_code=303)
    finally:
        await form.close()


# ------------------------------------------------------------------ map
@app.get("/map", response_class=HTMLResponse)
@app.get("/findbin", response_class=HTMLResponse)
def map_page(request: Request):
    if not session_user(request):
        return login_redirect(request)
    return render(request, "map.html", active="map")


@app.get("/api/reports")
def api_reports(request: Request):
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Sign in first.")
    # Only the fields the map and dashboard actually render. Notably NOT the
    # reporter's login username, the full description or the user id.
    with db() as conn:
        rows = conn.execute(
            "SELECT r.id, r.title, r.status, r.latitude, r.longitude, r.pincode, "
            "r.image, r.cleaned_image, r.created_at, r.captured_at, r.capture_source, "
            "r.cleaned_by, "
            "COALESCE(NULLIF(trim(u.name),''), 'Citizen') AS reporter_name "
            "FROM reports r LEFT JOIN users u ON u.id = r.user_id ORDER BY r.id DESC"
        ).fetchall()
    out = [dict(r) for r in rows]
    # count/latest/cleaned let the map skip a redraw when nothing changed
    return JSONResponse({
        "ok": True,
        "count": len(out),
        "latest": out[0]["id"] if out else 0,
        "cleaned": sum(1 for r in out if r["status"] == "cleaned"),
        "reports": out,
    })


# ------------------------------------------------------------------ admin
def require_admin(request: Request) -> dict:
    user = session_user(request)
    if not user:
        raise HTTPException(401, "Sign in first.")
    if not user["is_admin"]:
        raise HTTPException(403, "Admins only.")
    return user


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, q: str = "", status: str = "all", page: int = 1):
    user = session_user(request)
    if not user:
        return login_redirect(request)
    if not user["is_admin"]:
        return RedirectResponse("/home", status_code=303)
    with db() as conn:
        # The open view is a work queue: oldest waiting first.
        rows, total, page, pages = _feed_query(
            conn, user, q.strip(), status, "all", page, ADMIN_PAGE_SIZE,
            "oldest" if status == "reported" else "newest",
        )
        stats = get_stats(conn)
    return render(request, "dashboard.html", active="dashboard", rows=rows, stats=stats,
                  total=total, page=page, pages=pages,
                  filters={"q": q.strip(), "status": status, "scope": "all"})


@app.post("/admin/reports/{rid}/clean")
async def admin_clean(request: Request, rid: int):
    user = require_admin(request)
    check_rid(rid)
    header_token = request.headers.get("x-csrf-token")
    if header_token:
        check_csrf(request, header_token)
    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or "") or header_token)
        next_url = safe_next(str(form.get("next") or ""))
        cleaned_file = form.get("cleaned_image")
        if cleaned_file is None or not getattr(cleaned_file, "filename", ""):
            raise HTTPException(400, "Attach an after photo as proof of cleaning.")
        data = await cleaned_file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "Photo is too large (max 10 MB).")
        try:
            img_name = await asyncio.to_thread(save_image, data)
        except ValueError:
            raise HTTPException(400, "The proof photo is not a readable image.")
        except OSError:
            raise HTTPException(500, "Could not store the proof photo right now — please try again.")
        with db() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            if not row:
                delete_image(img_name)
                raise HTTPException(404, "Report not found.")
            old_proof = row["cleaned_image"]
            try:
                conn.execute(
                    "UPDATE reports SET status='cleaned', cleaned_image=?, cleaned_at=?, "
                    "cleaned_by=? WHERE id=?",
                    (img_name, utcnow(), user["username"], rid),
                )
            except sqlite3.Error:
                delete_image(img_name)  # don't leave the new proof orphaned
                raise
        # Only once the row points at the new proof may the old one go.
        delete_image(old_proof)
        return redirect_with_ok(next_url or "/dashboard", "cleaned")
    finally:
        await form.close()


@app.post("/admin/reports/{rid}/reopen")
async def admin_reopen(request: Request, rid: int):
    require_admin(request)
    check_rid(rid)
    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
        next_url = safe_next(str(form.get("next") or ""))
        with db() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            if not row:
                raise HTTPException(404, "Report not found.")
            old_proof = row["cleaned_image"]
            conn.execute(
                "UPDATE reports SET status='reported', cleaned_image=NULL, "
                "cleaned_at=NULL, cleaned_by=NULL WHERE id=?",
                (rid,),
            )
        # Archive the proof only after the UPDATE commits.
        archive_image(old_proof)
        return redirect_with_ok(next_url or "/dashboard", "reopened")
    finally:
        await form.close()


@app.post("/reports/{rid}/delete")
async def delete_report(request: Request, rid: int):
    user = session_user(request)
    if not user:
        return login_redirect(request)
    check_rid(rid)
    form = await request.form()
    try:
        check_csrf(request, str(form.get("csrf") or ""))
        next_url = safe_next(str(form.get("next") or ""))
        back = str(form.get("back") or "home")
        with db() as conn:
            row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            if not row:
                raise HTTPException(404, "Report not found.")
            if not user["is_admin"]:
                if row["user_id"] != user["id"]:
                    raise HTTPException(403, "You can only delete your own reports.")
                if row["status"] == "cleaned":
                    raise HTTPException(
                        403, "Cleaned reports can only be removed by an admin — they carry cleanup proof."
                    )
            conn.execute("DELETE FROM reports WHERE id=?", (rid,))
    finally:
        await form.close()
    # Only touch the files once the row is gone — if the DELETE above fails,
    # the report must not be left with a missing photo.
    delete_image(row["image"])
    delete_image(row["cleaned_image"])
    dest = next_url or ("/dashboard" if (back == "dashboard" and user["is_admin"]) else "/home")
    return redirect_with_ok(dest, "deleted")


@app.get("/dashboard/export.csv")
def export_csv(request: Request):
    require_admin(request)
    with db() as conn:
        rows = conn.execute(
            """SELECT id, title, description, pincode, latitude, longitude, status,
                      username, created_at, cleaned_at, cleaned_by
               FROM reports ORDER BY id"""
        ).fetchall()

    def cell(v):  # neutralise spreadsheet formula injection
        s = "" if v is None else str(v)
        return "'" + s if s[:1] in ("=", "+", "-", "@") else s

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "title", "description", "pincode", "latitude", "longitude",
                "status", "reporter", "created_at", "cleaned_at", "cleaned_by"])
    for r in rows:
        w.writerow([cell(r[k]) for k in r.keys()])
    return Response(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="binclean-reports.csv"'},
    )


# ------------------------------------------------------------------ route API
@app.post("/api/route")
async def api_route(request: Request):
    require_admin(request)
    check_csrf(request)
    try:
        body = await request.json()
        slat, slon = float(body["start_lat"]), float(body["start_lon"])
        if not (math.isfinite(slat) and math.isfinite(slon)):
            raise ValueError
        ids = [int(i) for i in body.get("ids", [])]
        if any(not 0 < i < 2**63 for i in ids):  # SQLite can't bind bigger ids
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "Invalid route request.")
    if not ids:
        raise HTTPException(400, "Select at least one report for the route.")
    if len(ids) > MAX_ROUTE_STOPS:
        raise HTTPException(
            400,
            f"Too many stops selected ({len(ids)}). Plan at most {MAX_ROUTE_STOPS} per route.",
        )

    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM reports WHERE id IN ({','.join('?' * len(ids))})", ids
        ).fetchall()
    points = [dict(r) for r in rows]
    if not points:
        raise HTTPException(400, "No matching reports found.")

    start = {"latitude": slat, "longitude": slon}
    ordered = plan_route(start, points)

    legs, prev, total = [], start, 0.0
    for p in ordered:
        d = haversine(prev["latitude"], prev["longitude"], p["latitude"], p["longitude"])
        legs.append(round(d / 1000, 2))
        total += d
        prev = p
    total_km = round(total / 1000, 2)
    minutes = max(1, round(total_km / 18 * 60))  # ~18 km/h city collection pace

    coord = f"{slat:.6f},{slon:.6f}"
    for p in ordered:
        coord += f"/{p['latitude']:.6f},{p['longitude']:.6f}"
    gmaps = f"https://www.google.com/maps/dir/{coord}"

    stops = [
        {
            "id": p["id"],
            "title": p["title"],
            "pincode": p["pincode"],
            "status": p["status"],
            "latitude": p["latitude"],
            "longitude": p["longitude"],
            "leg_km": legs[i],
        }
        for i, p in enumerate(ordered)
    ]
    line = [[slat, slon]] + [[p["latitude"], p["longitude"]] for p in ordered]
    return JSONResponse({
        "ok": True,
        "stops": stops,
        "line": line,
        "total_km": total_km,
        "minutes": minutes,
        "gmaps_url": gmaps,
    })


# ------------------------------------------------------------------ uploads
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


@app.head("/healthz")
def healthz_head():
    return Response(headers={"Cache-Control": "no-store"})


@app.head("/")
def landing_head():
    return Response()


@app.get("/healthz")
def healthz():
    with db() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM reports").fetchone()["c"]
    try:
        free_mb = shutil.disk_usage(UPLOAD_DIR).free // (1024 * 1024)
    except OSError:
        free_mb = None
    try:
        db_mb = round(os.path.getsize(DB_PATH) / (1024 * 1024), 1)
    except OSError:
        db_mb = None
    return {
        "status": "ok",
        "service": "binclean",
        "version": APP_VERSION,
        "reports": total,
        "uptime_s": int(time.time() - STARTED_AT),
        # The two things that actually take a small box down quietly: the disk
        # filling (uploads + backups live on it) and the database growing.
        "disk_free_mb": free_mb,
        "db_mb": db_mb,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
