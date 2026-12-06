"""Smoke tests — run with:  python -m pytest test_smoke.py  (or plain python).

Uses a throwaway DB/uploads dir, so it never touches real data.
Reverse-geocoding is stubbed out so the suite needs no network.
"""
import io
import os
import re
import sqlite3
import tempfile
import urllib.parse

_TMP = tempfile.mkdtemp(prefix="binclean-test-")
os.environ["BINCLEAN_DB"] = os.path.join(_TMP, "test.db")
os.environ["BINCLEAN_UPLOADS"] = os.path.join(_TMP, "uploads")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789abcdef0123456789abcdef")
os.environ.setdefault("ADMIN_PASS", "test-admin-pass")
os.environ["DEMO_PASS"] = ""  # never seed the shared demo account in tests

from PIL import Image  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import app as app_module  # noqa: E402

app_module.reverse_pincode = lambda lat, lon: "560064"  # keep tests offline

client = TestClient(app_module.app, follow_redirects=False)

CSRF_RE = re.compile(r'name="csrf" content="([^"]+)"')


def make_jpeg(color=(210, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (96, 72), color).save(buf, "JPEG")
    return buf.getvalue()


JPEG = make_jpeg()


def csrf_of(path: str, c=None) -> str:
    res = (c or client).get(path)
    assert res.status_code == 200, (path, res.status_code)
    m = CSRF_RE.search(res.text)
    assert m, "csrf meta missing on " + path
    return m.group(1)


def check(cond, label):
    assert cond, label
    print("ok  " + label)


def submit(c, tok, title, desc, lat, lon, extra=None, image=JPEG):
    data = {"csrf": tok, "title": title, "description": desc,
            "latitude": str(lat), "longitude": str(lon)}
    data.update(extra or {})
    files = {"image": ("bin.jpg", image, "image/jpeg")} if image else None
    return c.post("/report", data=data, files=files)


# anonymous ------------------------------------------------------------
check("Photo it. Pin it. Report it." in client.get("/").text or "Dirty bin?" in client.get("/").text,
      "landing renders")
hz = client.get("/healthz").json()
check(hz["status"] == "ok", "healthz")
check(isinstance(hz.get("disk_free_mb"), int) and hz.get("db_mb") is not None,
      "healthz reports disk and database size")
res = client.get("/home")
check(res.status_code == 303 and res.headers["location"].startswith("/login?next="),
      "home requires login (with next)")
check(client.get("/api/reports").status_code == 401, "api requires login")
res = client.get("/reports/1")
check(res.status_code == 303 and res.headers["location"] == "/login?next=%2Freports%2F1",
      "detail page sends anonymous users to login with next")
check("img-src 'self' data: blob:" in client.get("/").headers["content-security-policy"],
      "csp allows blob: for the local photo preview")

# registration ---------------------------------------------------------
tok = csrf_of("/register")
res = client.post("/register", data={"csrf": tok, "name": "", "username": "priya",
                                     "password": "secret1", "confirm": "secret1"})
check(res.status_code == 400 and "your name" in res.text, "name is required")
res = client.post("/register", data={"csrf": tok, "name": "Priya Sharma", "username": "ab",
                                     "password": "x" * 6, "confirm": "x" * 6})
check(res.status_code == 400, "short username rejected")
res = client.post("/register", data={"csrf": tok, "name": "Priya Sharma", "username": "priya",
                                     "password": "secret1", "confirm": "secret2"})
check(res.status_code == 400 and "Passwords do not match" in res.text, "password mismatch rejected")
check('value="Priya Sharma"' in res.text and 'value="priya"' in res.text,
      "name and username echoed back after a failed register")
res = client.post("/register", data={"csrf": tok, "name": "Priya Sharma", "username": "priya",
                                     "password": "secret1", "confirm": "secret1"})
check(res.status_code == 303 and res.headers["location"] == "/home?ok=registered", "register succeeds")

# report flow ----------------------------------------------------------
tok = csrf_of("/report")
res = client.post("/report", data={"csrf": tok, "title": "x"})
check(res.status_code == 400, "report without pin/photo rejected")
res = submit(client, tok, "Overflowing bin near gate 2", "Spilling since yesterday.",
             12.9716, 77.5946, image=b"\xff\xd8\xff\xe0" + b"\x00" * 64)
check(res.status_code == 400 and "look like a photo" in res.text, "fake image rejected")
res = submit(client, tok, "Overflowing bin near gate 2", "Spilling since yesterday.", 12.9716, 77.5946)
check(res.status_code == 303 and "ok=reported" in res.headers["location"], "report submitted")

data = client.get("/api/reports").json()
check(data["count"] == 1 and data["latest"] == data["reports"][0]["id"], "api exposes count and latest")
r0 = data["reports"][0]
rid, img = r0["id"], r0["image"]
check(img.endswith(".jpg") and len(img) == 36, "upload stored as a single jpeg")
check(r0["pincode"] == "560064" and r0["reporter_name"] == "Priya Sharma",
      "pincode resolved and report shows the display name")
check(not any(k in r0 for k in ("username", "user_id", "description", "mine")),
      "map api carries only the fields it renders (no login usernames)")
check(client.get(f"/uploads/{img}").status_code == 200, "photo served")
check(client.get(f"/uploads/{img[:-4]}t.jpg").status_code == 200, "thumbnail served")
check(client.get("/uploads/..%2f..%2fetc%2fpasswd").status_code == 404, "upload path traversal blocked")
check(client.get("/uploads/" + "a" * 32 + ".png").status_code == 404, "non-jpeg upload names rejected")

res = client.get(f"/reports/{rid}")
check(res.status_code == 200 and "Overflowing bin near gate 2" in res.text
      and "by Priya Sharma" in res.text, "detail page renders with display name")
check(client.get("/reports/9999").status_code == 404, "missing report is a 404")

# duplicate guard ------------------------------------------------------
tok = csrf_of("/home")
res = submit(client, tok, "Same bin again", "Trying to report the same bin twice.", 12.9716, 77.5946)
check(res.status_code == 409 and "open report about 50 m" in res.text, "duplicate open report refused")
res = submit(client, tok, "Bin three streets away", "A different corner.", 12.98, 77.61)
check(res.status_code == 303, "a report beyond 50 m is accepted")
rid2 = client.get("/api/reports").json()["reports"][0]["id"]

# capture provenance ---------------------------------------------------
tok = csrf_of("/home")
res = submit(client, tok, "Stamped photo report", "Filed from the app camera.", 12.91, 77.55,
             extra={"captured_at": "2026-12-05T09:45:00+0530", "capture_source": "camera"})
check(res.status_code == 303, "report with provenance accepted")
r3 = client.get("/api/reports").json()["reports"][0]
check(r3["capture_source"] == "camera" and r3["captured_at"] == "2026-12-05T09:45:00+0530",
      "camera provenance stored")
res = submit(client, tok, "Bad stamp report", "Invalid captured_at.", 12.905, 77.556,
             extra={"captured_at": "not-a-time", "capture_source": "camera"})
r4 = client.get("/api/reports").json()["reports"][0]
check(res.status_code == 303 and r4["captured_at"] is None, "invalid captured_at ignored")

# admin: clean with proof, reopen, CSV, route --------------------------
admin = TestClient(app_module.app, follow_redirects=False)
atok = csrf_of("/login", admin)
res = admin.post("/login", data={"csrf": atok, "username": "admin", "password": "test-admin-pass"})
check(res.status_code == 303 and res.headers["location"] == "/dashboard", "admin login lands on dashboard")
check(admin.get("/dashboard").status_code == 200, "dashboard renders")

atok = CSRF_RE.search(admin.get("/dashboard").text).group(1)
res = client.post(f"/admin/reports/{rid}/clean", data={"csrf": tok},
                  files={"cleaned_image": ("after.jpg", JPEG, "image/jpeg")})
check(res.status_code == 403, "non-admin cannot clean a report")

res = admin.post(f"/admin/reports/{rid}/clean",
                 data={"csrf": atok, "next": "/dashboard"},
                 files={"cleaned_image": ("after.jpg", make_jpeg((40, 160, 80)), "image/jpeg")})
check(res.status_code == 303 and "ok=cleaned" in res.headers["location"], "admin cleans with proof photo")
cleaned = [r for r in admin.get("/api/reports").json()["reports"] if r["id"] == rid][0]
check(cleaned["status"] == "cleaned" and cleaned["cleaned_image"], "report marked cleaned with proof")
res = client.get(f"/reports/{rid}")
check("Cleaned" in res.text and "Before" in res.text and "After" in res.text,
      "detail page shows before/after proof")

res = client.post(f"/reports/{rid}/delete", data={"csrf": csrf_of("/home")})
check(res.status_code == 403 and "admin" in res.text, "owner cannot delete a cleaned report")

# while cleaned, the same spot can be reported again
tok = csrf_of("/home")
res = submit(client, tok, "Bin overflowing again", "It filled up again this week.", 12.9716, 77.5946)
check(res.status_code == 303, "cleaned spot can be reported again")
again = client.get("/api/reports").json()["reports"][0]["id"]

atok = CSRF_RE.search(admin.get("/dashboard").text).group(1)
res = admin.post(f"/admin/reports/{rid}/reopen", data={"csrf": atok})
check(res.status_code == 303 and "ok=reopened" in res.headers["location"], "admin reopens the report")
check([r for r in admin.get("/api/reports").json()["reports"] if r["id"] == rid][0]["status"] == "reported",
      "reopened report is open again")
open_ids = [r["id"] for r in admin.get("/api/reports").json()["reports"] if r["status"] == "reported"]
seen = list(dict.fromkeys(int(x) for x in re.findall(r"/reports/(\d+)", admin.get("/dashboard?status=reported").text)))
seen = [i for i in seen if i in open_ids]
check(seen == sorted(open_ids), "dashboard open view lists the oldest report first")

res = admin.get("/dashboard/export.csv")
check(res.status_code == 200 and "text/csv" in res.headers["content-type"]
      and "Overflowing bin near gate 2" in res.text, "admin CSV export works")
check(client.get("/dashboard/export.csv").status_code == 403, "CSV export is admin-only")
check(client.get("/dashboard").status_code == 303, "non-admin dashboard redirects home")

body = {"start_lat": 12.97, "start_lon": 77.59, "ids": [rid, rid2, again]}
res = admin.post("/api/route", json=body, headers={"X-CSRF-Token": atok})
route = res.json()
check(res.status_code == 200 and route["ok"] and len(route["stops"]) == 3
      and route["total_km"] > 0 and route["gmaps_url"].startswith("https://www.google.com/maps/dir/"),
      "route planner orders stops and builds a maps link")
check(client.post("/api/route", json=body, headers={"X-CSRF-Token": tok}).status_code == 403,
      "route API is admin-only")
res = admin.post("/api/route", json={"start_lat": 12.97, "start_lon": 77.59, "ids": []},
                 headers={"X-CSRF-Token": atok})
check(res.status_code == 400, "empty route rejected")

# feed search, scope and pagination ------------------------------------
tok = csrf_of("/home")
for i in range(13):
    res = submit(client, tok, f"Bench bin {i}", "Second test round — feed pagination.",
                 12.80 + i * 0.01, 77.50 + i * 0.01)
    assert res.status_code == 303, (i, res.status_code)
res = client.get("/home?q=Bench")
check(res.text.count('class="report-card"') == 12 and "Page 1 of 2" in res.text, "search fills page one of two")
res = client.get("/home?q=Bench&page=2")
check(res.text.count('class="report-card"') == 1, "page two has the last report")
res = client.get("/home", params={"q": "nothing-matches-this"})
check(res.text.count('class="report-card"') == 0 and "Nothing matches" in res.text,
      "empty search shows the filter empty state")
check("0 reports" in res.text, "result line reflects zero matches")
res = client.get("/home", params={"q": "%"})
check(res.text.count('class="report-card"') == 0, "percent in search is literal")
res = client.get("/home", params={"q": "560064"})
check(res.text.count('class="report-card"') > 0, "search also matches pincode")
res = client.get("/home?scope=mine")
check(res.text.count('class="report-card"') == 12, "scope=mine pages like the full feed")
res = client.get("/home?status=reported")
check(res.text.count('class="report-card"') >= 1 and "Open" in res.text, "status filter shows open reports")
res = client.get("/home?status=cleaned")
check(res.text.count('class="report-card"') == 0 and "Nothing matches" in res.text,
      "cleaned filter is empty after the reopen")

# caching --------------------------------------------------------------
res = client.get(f"/uploads/{img}")
etag = res.headers.get("etag", "")
check(bool(etag), "uploads carry an ETag")
check(client.get(f"/uploads/{img}", headers={"If-None-Match": etag}).status_code == 304, "matching ETag gets a 304")
check("max-age" in client.get("/static/css/app.css").headers.get("cache-control", ""), "static files are cacheable")
hsts = client.get("/", headers={"X-Forwarded-Proto": "https"}).headers
check("strict-transport-security" in hsts, "HSTS set when the request arrives over HTTPS")
check("strict-transport-security" not in client.get("/").headers, "no HSTS over plain HTTP")

# logout + login -------------------------------------------------------
tok = csrf_of("/home")
check(client.get("/logout").status_code == 405, "logout over GET is not allowed")
anon = TestClient(app_module.app, follow_redirects=False)
check(anon.post("/logout", data={}).status_code == 403, "logout without a session is refused")
res = client.post("/logout", data={"csrf": tok})
check(res.status_code == 303 and "ok=loggedout" in res.headers["location"], "logout works")
tok = csrf_of("/login")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "wrong"})
check(res.status_code == 401 and 'value="priya"' in res.text, "wrong password rejected, username kept")
res = client.post("/login", data={"csrf": tok, "username": "x" * 5000, "password": "wrong"})
check(res.status_code == 401, "a 5000-char username is rejected without a crash")
tok = csrf_of("/login?next=%2Fmap")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "secret1", "next": "/map"})
check(res.status_code == 303 and res.headers["location"] == "/map", "login honours next")
client.post("/logout", data={"csrf": csrf_of("/home")})
tok = csrf_of("/login")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "secret1",
                                  "next": "//evil.example"})
check(res.status_code == 303 and res.headers["location"] == "/home", "off-site next is ignored")

# high-latitude duplicate box (unit check) -----------------------------
with app_module.db() as conn:
    check(app_module.haversine(85.0, 10.0, 85.0, 10.0031) < 50, "haversine sanity at high latitude")

# scanning flow: login/register keep the report target ------------------
c2 = TestClient(app_module.app, follow_redirects=False)
res = c2.get("/login?next=%2Freport%3Flat%3D12.97")
check("/register?next=/report%3Flat%3D12.97" in res.text,
      "login page offers register with the scanned report target")
t2 = csrf_of("/register?next=%2Freport", c2)
res = c2.post("/register", data={"csrf": t2, "name": "New Citizen", "username": "newbie",
                                 "password": "secret1", "confirm": "secret1",
                                 "next": "/report?lat=12.97&lng=77.59&title=Bin 7"})
check(res.status_code == 303
      and urllib.parse.unquote(res.headers["location"]) == "/report?lat=12.97&lng=77.59&title=Bin 7",
      "register continues to the scanned report")
with sqlite3.connect(app_module.DB_PATH) as c3:
    c3.execute("UPDATE users SET password_hash=? WHERE username='newbie'",
               (app_module.hash_password("second-secret1"),))
check(c2.get("/home").status_code == 303, "changing the password signs old sessions out")

# register rate limit (patched small so the test stays quick) ----------
app_module.REGISTER_LIMIT = app_module.Sliding(2, 3600)
for name in ("kim", "lee"):
    c = TestClient(app_module.app, follow_redirects=False)
    t = csrf_of("/register", c)
    res = c.post("/register", data={"csrf": t, "name": name.title(), "username": name,
                                    "password": "secret1", "confirm": "secret1"})
    assert res.status_code == 303, (name, res.status_code)
c = TestClient(app_module.app, follow_redirects=False)
t = csrf_of("/register", c)
res = c.post("/register", data={"csrf": t, "name": "Max", "username": "max",
                                "password": "secret1", "confirm": "secret1"})
check(res.status_code == 429, "registration limit applies after successful sign-ups")

# odd ids --------------------------------------------------------------
check(client.get(f"/reports/{2**63}").status_code == 404, "out-of-range id is a 404")
tok = csrf_of("/home")
res = client.post(f"/reports/{2**63}/delete", data={"csrf": tok})
check(res.status_code == 404, "out-of-range delete is a 404 too")

# legacy photos (pre-thumbnail uploads) --------------------------------
legacy = "b" * 32
buf = io.BytesIO()
Image.new("RGB", (320, 240), (60, 120, 200)).save(buf, "PNG")
with app_module.db() as conn:
    (app_module.UPLOAD_DIR / f"{legacy}.png").write_bytes(buf.getvalue())
    conn.execute(
        "INSERT INTO reports (user_id, username, title, description, pincode,"
        " latitude, longitude, image) VALUES (1, 'legacy', 'Old png report',"
        " 'Filed before thumbnails existed.', '560064', 12.9, 77.6, ?)",
        (f"{legacy}.png",),
    )
check(client.get(f"/uploads/{legacy}.png").headers["content-type"] == "image/png", "legacy png still served")
check(client.get(f"/uploads/{legacy}t.jpg").status_code == 200, "legacy thumbnail derived on demand")

webp = "c" * 32
buf = io.BytesIO()
Image.new("RGB", (320, 240), (200, 120, 60)).save(buf, "WEBP")
with app_module.db() as conn:
    (app_module.UPLOAD_DIR / f"{webp}.webp").write_bytes(buf.getvalue())
    conn.execute(
        "INSERT INTO reports (user_id, username, title, description, pincode,"
        " latitude, longitude, image) VALUES (1, 'legacy', 'Old webp report',"
        " 'Filed before thumbnails existed.', '560064', 12.95, 77.65, ?)",
        (f"{webp}.webp",),
    )
check(client.get(f"/uploads/{webp}t.jpg").status_code == 200, "legacy webp thumbnail derived on demand")
res = client.get("/home", params={"q": "Old webp"})
check(f"/uploads/{webp}t.jpg" in res.text and f"/uploads/{webp}.t.jpg" not in res.text,
      "feed builds the right thumb URL for .webp")

# upgrade path: a database from the previous release must migrate ---------
import hashlib  # noqa: E402
import secrets  # noqa: E402
import sqlite3  # noqa: E402
import pathlib  # noqa: E402

old_db = pathlib.Path(tempfile.mkdtemp(prefix="binclean-old-")) / "old.db"
salt = secrets.token_hex(16)
old_hash = "pbkdf2_sha256${}${}".format(
    salt, hashlib.pbkdf2_hmac("sha256", b"oldpassword1", bytes.fromhex(salt), 260_000).hex())
conn = sqlite3.connect(old_db)
conn.executescript(
    """
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL,
        is_admin INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER, username TEXT NOT NULL, title TEXT NOT NULL,
        description TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL,
        image TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')));
    """
)
conn.execute("INSERT INTO users (username, password_hash) VALUES ('olduser', ?)", (old_hash,))
conn.commit()
conn.close()

saved_db = app_module.DB_PATH
app_module.DB_PATH = str(old_db)
try:
    app_module.init_db()
finally:
    app_module.DB_PATH = saved_db
with sqlite3.connect(old_db) as c:
    rcols = {r[1] for r in c.execute("PRAGMA table_info(reports)")}
check({"pincode", "status", "cleaned_image", "cleaned_at"} <= rcols,
      "old database gains the new columns on boot")
check(app_module.verify_password("oldpassword1", old_hash), "pre-release password hashes still verify")

# route API rejects out-of-range ids -------------------------------------
atok = CSRF_RE.search(admin.get("/dashboard").text).group(1)
res = admin.post("/api/route", json={"start_lat": 12.9, "start_lon": 77.5, "ids": [2**63]},
                 headers={"X-CSRF-Token": atok})
check(res.status_code == 400, "route API rejects ids SQLite cannot store")
check("cleaned" in admin.get("/api/reports").json(), "api exposes the cleaned count for map redraws")

print("\nall smoke checks passed")
