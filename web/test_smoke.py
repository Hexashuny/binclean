"""Smoke tests — run with:  python -m pytest test_smoke.py  (or plain python).

Uses a throwaway DB/uploads dir, so it never touches real data.
"""
import os
import re
import tempfile

_TMP = tempfile.mkdtemp(prefix="binclean-test-")
os.environ["BINCLEAN_DB"] = os.path.join(_TMP, "test.db")
os.environ["BINCLEAN_UPLOADS"] = os.path.join(_TMP, "uploads")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789abcdef0123456789abcdef")
os.environ.setdefault("ADMIN_PASS", "test-admin-pass")

from starlette.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

client = TestClient(app, follow_redirects=False)

CSRF_RE = re.compile(r'name="csrf" content="([^"]+)"')
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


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
res = client.get("/home")
check(res.status_code == 303 and res.headers["location"] == "/login", "home requires login")
check(client.get("/api/reports").status_code == 401, "api requires login")

# registration ---------------------------------------------------------
tok = csrf_of("/register")
res = client.post("/register", data={"csrf": tok, "username": "ab", "password": "x" * 6, "confirm": "x" * 6})
check(res.status_code == 400, "short username rejected")
res = client.post("/register", data={"csrf": tok, "username": "priya", "password": "secret1", "confirm": "secret2"})
check(res.status_code == 400 and "Passwords do not match" in res.text, "password mismatch rejected")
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
    files={"image": ("bin.jpg", JPEG, "image/jpeg")},
)
check(res.status_code == 303 and "ok=reported" in res.headers["location"], "report submitted")

data = client.get("/api/reports").json()["reports"]
check(len(data) == 1 and data[0]["mine"] is True, "api lists my report")
rid, img = data[0]["id"], data[0]["image"]
res = client.get(f"/uploads/{img}")
check(res.status_code == 200 and res.headers["content-type"] == "image/jpeg", "photo served")
check(client.get("/uploads/..%2f..%2fetc%2fpasswd").status_code == 404, "upload path traversal blocked")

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

# login ----------------------------------------------------------------
client.get("/logout")
tok = csrf_of("/login")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "wrong"})
check(res.status_code == 401, "wrong password rejected")
tok = csrf_of("/login")
res = client.post("/login", data={"csrf": tok, "username": "priya", "password": "secret1"})
check(res.status_code == 303 and res.headers["location"] == "/home", "login succeeds")

print("\nall smoke checks passed")
