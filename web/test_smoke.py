"""Smoke tests — run with:  python -m pytest test_smoke.py  (or plain python).

Uses a throwaway DB/uploads dir, so it never touches real data.
"""
import io
import os
import re
import tempfile

_TMP = tempfile.mkdtemp(prefix="binclean-test-")
os.environ["BINCLEAN_DB"] = os.path.join(_TMP, "test.db")
os.environ["BINCLEAN_UPLOADS"] = os.path.join(_TMP, "uploads")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789abcdef0123456789abcdef")
os.environ.setdefault("ADMIN_PASS", "test-admin-pass")

from PIL import Image  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

client = TestClient(app, follow_redirects=False)

CSRF_RE = re.compile(r'name="csrf" content="([^"]+)"')


def make_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (96, 72), (210, 40, 40)).save(buf, "JPEG")
    return buf.getvalue()


JPEG = make_jpeg()


def csrf_of(path: str) -> str:
    res = client.get(path)
    assert res.status_code == 200, (path, res.status_code)
    m = CSRF_RE.search(res.text)
    assert m, "csrf meta missing on " + path
    return m.group(1)


def check(cond, label):
    assert cond, label
    print("ok  " + label)


# anonymous ------------------------------------------------------------
check("Photo it. Pin it. Report it." in client.get("/").text, "landing renders")
check(client.get("/healthz").json()["status"] == "ok", "healthz")
check("img-src 'self' data: blob:" in client.get("/").headers["content-security-policy"],
      "csp allows blob: for the local photo preview")
res = client.get("/home")
check(res.status_code == 303 and res.headers["location"] == "/login", "home requires login")
check(client.get("/api/reports").status_code == 401, "api requires login")
res = client.get("/reports/1")
check(res.status_code == 303 and res.headers["location"] == "/login?next=/reports/1",
      "detail page sends anonymous users to login with next")

# registration ---------------------------------------------------------
tok = csrf_of("/register")
res = client.post("/register", data={"csrf": tok, "username": "ab", "password": "x" * 6, "confirm": "x" * 6})
check(res.status_code == 400, "short username rejected")
res = client.post("/register", data={"csrf": tok, "username": "priya", "password": "secret1", "confirm": "secret2"})
check(res.status_code == 400 and "Passwords do not match" in res.text, "password mismatch rejected")
check('value="priya"' in res.text, "username echoed back after a failed register")
res = client.post("/register", data={"csrf": tok, "username": "priya", "password": "secret1", "confirm": "secret1"})
check(res.status_code == 303 and res.headers["location"] == "/home?ok=registered", "register succeeds")

# report flow ----------------------------------------------------------
tok = csrf_of("/report")
res = client.post("/report", data={"csrf": tok, "title": "x"})
check(res.status_code == 400, "report without pin/photo rejected")
res = client.post(
    "/report",
    data={
        "csrf": tok,
        "title": "Overflowing bin near gate 2",
        "description": "Spilling on to the footpath since yesterday.",
        "latitude": "12.9716",
        "longitude": "77.5946",
    },
    files={"image": ("bin.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 64, "image/jpeg")},
)
check(res.status_code == 400 and "look like a photo" in res.text, "fake image rejected")
res = client.post(
    "/report",
    data={
        "csrf": tok,
        "title": "Overflowing bin near gate 2",
        "description": "Spilling on to the footpath since yesterday.",
        "latitude": "12.9716",
        "longitude": "77.5946",
    },
    files={"image": ("bin.jpg", JPEG, "image/jpeg")},
)
check(res.status_code == 303 and "ok=reported" in res.headers["location"], "report submitted")

data = client.get("/api/reports").json()["reports"]
check(len(data) == 1 and data[0]["mine"] is True, "api lists my report")
rid, img = data[0]["id"], data[0]["image"]
check(img.endswith(".jpg") and len(img) == 36, "upload stored as a single jpeg")
res = client.get(f"/uploads/{img}")
check(res.status_code == 200 and res.headers["content-type"] == "image/jpeg", "photo served")
res = client.get(f"/uploads/{img[:-4]}t.jpg")
check(res.status_code == 200, "thumbnail served")
check(client.get("/uploads/..%2f..%2fetc%2fpasswd").status_code == 404, "upload path traversal blocked")
check(client.get("/uploads/" + "a" * 32 + ".png").status_code == 404, "non-jpeg upload names rejected")

# detail page ----------------------------------------------------------
res = client.get(f"/reports/{rid}")
check(res.status_code == 200 and "Overflowing bin near gate 2" in res.text, "detail page renders")
check(f'/uploads/{img[:-4]}t.jpg' in res.text, "detail page shows the thumbnail")
check(client.get("/reports/9999").status_code == 404, "missing report is a 404")

# csrf + ownership -----------------------------------------------------
res = client.post("/report", data={"title": "no csrf"})
check(res.status_code == 403, "report without csrf rejected")

other = TestClient(app, follow_redirects=False)
res = other.get("/login")
tok2 = CSRF_RE.search(res.text).group(1)
res = other.post("/register", data={"csrf": tok2, "username": "rahul", "password": "secret1", "confirm": "secret1"})
assert res.status_code == 303
tok2 = CSRF_RE.search(other.get("/home").text).group(1)
res = other.post(f"/reports/{rid}/delete", data={"csrf": tok2})
check(res.status_code == 403, "cannot delete someone else's report")

# delete own -----------------------------------------------------------
tok = csrf_of("/home")
res = client.post(f"/reports/{rid}/delete", data={"csrf": tok})
check(res.status_code == 303 and "ok=deleted" in res.headers["location"], "delete own report")
check(len(client.get("/api/reports").json()["reports"]) == 0, "report gone")
check(client.get(f"/uploads/{img}").status_code == 404, "photo removed with the report")
check(client.get(f"/uploads/{img[:-4]}t.jpg").status_code == 404, "thumbnail removed too")

# logout + login -------------------------------------------------------
tok = csrf_of("/home")
check(client.get("/logout").status_code == 405, "logout over GET is not allowed")
res = client.post("/logout", data={"csrf": tok})
check(res.status_code == 303 and "ok=loggedout" in res.headers["location"], "logout works")
tok = csrf_of("/login")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "wrong"})
check(res.status_code == 401 and 'value="priya"' in res.text, "wrong password rejected, username kept")
tok = csrf_of("/login?next=%2Fmap")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "secret1", "next": "/map"})
check(res.status_code == 303 and res.headers["location"] == "/map", "login honours next")
client.post("/logout", data={"csrf": csrf_of("/home")})
tok = csrf_of("/login")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "secret1", "next": "//evil.example"})
check(res.status_code == 303 and res.headers["location"] == "/home", "off-site next is ignored")

# feed search, scope and pagination ------------------------------------
tok = csrf_of("/home")
for i in range(13):
    res = client.post(
        "/report",
        data={
            "csrf": tok,
            "title": f"Bench bin {i}",
            "description": "Second test round — feed pagination.",
            "latitude": str(12.80 + i * 0.01),
            "longitude": str(77.50 + i * 0.01),
        },
        files={"image": ("bin.jpg", JPEG, "image/jpeg")},
    )
    assert res.status_code == 303, res.status_code
data = client.get("/api/reports").json()
check(data["count"] == 13 and data["latest"] == data["reports"][0]["id"], "api exposes count and latest")
res = client.get("/home?q=Bench")
check(res.text.count('class="report-card"') == 12 and "Page 1 of 2" in res.text, "search fills page one of two")
res = client.get("/home?q=Bench&page=2")
check(res.text.count('class="report-card"') == 1, "page two has the last report")
res = client.get("/home?q=nothing-matches-this")
check(res.text.count('class="report-card"') == 0 and "Nothing matches" in res.text, "empty search shows the filter empty state")
check("0 reports" in res.text, "result line reflects zero matches")
res = client.get("/home?scope=mine")
check(res.text.count('class="report-card"') == 12 and "13 report" in res.text, "scope=mine shows only my reports")
res = client.get("/home", params={"q": "%"})
check(res.text.count('class="report-card"') == 0, "percent in search is literal")
res = client.get("/home", params={"q": "_"})
check(res.text.count('class="report-card"') == 0, "underscore in search is literal")
res = client.get("/home")

# duplicate guard ------------------------------------------------------
tok = csrf_of("/home")
res = client.post(
    "/report",
    data={
        "csrf": tok,
        "title": "Bench bin 0 again",
        "description": "Same spot as an existing report.",
        "latitude": "12.80",
        "longitude": "77.50",
    },
    files={"image": ("bin.jpg", JPEG, "image/jpeg")},
)
check(res.status_code == 409 and "within 50" in res.text, "report within 50 m of an existing one is refused")

# caching --------------------------------------------------------------
img = client.get("/api/reports").json()["reports"][0]["image"]
res = client.get(f"/uploads/{img}")
etag = res.headers.get("etag", "")
check(res.status_code == 200 and etag, "uploads carry an ETag")
res = client.get(f"/uploads/{img}", headers={"If-None-Match": etag})
check(res.status_code == 304, "matching ETag gets a 304")
res = client.get("/static/css/app.css")
check("max-age" in res.headers.get("cache-control", ""), "static files are cacheable")

# duplicate distance box at high latitude (unit check) ------------------
import app as app_module  # noqa: E402

with app_module.db() as conn:
    conn.execute(
        "INSERT INTO reports (user_id, username, title, description, latitude, longitude, image)"
        " VALUES (1, 'unit', 'Polar bin', 'High latitude check.', 85, 10, '')"
    )
    check(app_module.nearby_report(conn, 85.0, 10.0031), "duplicate box works at high latitude")
    conn.execute("DELETE FROM reports WHERE username = 'unit'")

# register rate limit (patched small so the test stays quick) ----------
app_module.REGISTER_LIMIT = app_module.Sliding(2, 3600)
for name in ("kim", "lee"):
    c = TestClient(app, follow_redirects=False)
    t = CSRF_RE.search(c.get("/register").text).group(1)
    res = c.post("/register", data={"csrf": t, "username": name, "password": "secret1", "confirm": "secret1"})
    assert res.status_code == 303, (name, res.status_code)
c = TestClient(app, follow_redirects=False)
t = CSRF_RE.search(c.get("/register").text).group(1)
res = c.post("/register", data={"csrf": t, "username": "max", "password": "secret1", "confirm": "secret1"})
check(res.status_code == 429, "registration limit applies after successful sign-ups")

# odd ids --------------------------------------------------------------
check(client.get(f"/reports/{2**63}").status_code == 404, "out-of-range id is a 404")
tok = csrf_of("/home")
res = client.post(f"/reports/{2**63}/delete", data={"csrf": tok})
check(res.status_code == 404, "out-of-range delete is a 404 too")
anon = TestClient(app, follow_redirects=False)
check(anon.post("/logout", data={}).status_code == 403, "logout without a session is refused")

# legacy photos (pre-thumbnail uploads) --------------------------------
legacy = "b" * 32
buf = io.BytesIO()
Image.new("RGB", (320, 240), (60, 120, 200)).save(buf, "PNG")
with app_module.db() as conn:
    (app_module.UPLOAD_DIR / f"{legacy}.png").write_bytes(buf.getvalue())
    conn.execute(
        "INSERT INTO reports (user_id, username, title, description, latitude, longitude, image)"
        " VALUES (1, 'legacy', 'Old png report', 'Filed before thumbnails existed.', 12.9, 77.6, ?)",
        (f"{legacy}.png",),
    )
res = client.get(f"/uploads/{legacy}.png")
check(res.status_code == 200 and res.headers["content-type"] == "image/png", "legacy png still served")
res = client.get(f"/uploads/{legacy}t.jpg")
check(res.status_code == 200 and res.headers["content-type"] == "image/jpeg", "legacy thumbnail derived on demand")

webp = "c" * 32
buf = io.BytesIO()
Image.new("RGB", (320, 240), (200, 120, 60)).save(buf, "WEBP")
with app_module.db() as conn:
    (app_module.UPLOAD_DIR / f"{webp}.webp").write_bytes(buf.getvalue())
    conn.execute(
        "INSERT INTO reports (user_id, username, title, description, latitude, longitude, image)"
        " VALUES (1, 'legacy', 'Old webp report', 'Filed before thumbnails existed.', 12.95, 77.65, ?)",
        (f"{webp}.webp",),
    )
res = client.get(f"/uploads/{webp}t.jpg")
check(res.status_code == 200, "legacy webp thumbnail derived on demand")
res = client.get("/home", params={"q": "Old webp"})
check(f"/uploads/{webp}t.jpg" in res.text and f"/uploads/{webp}.t.jpg" not in res.text,
      "feed builds the right thumb URL for .webp")

print("\nall smoke checks passed")
