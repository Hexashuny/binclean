# BinClean

Report an overflowing bin with one photo and one map pin — then follow it on a live map.

Built at Sir M. Visvesvaraya Institute of Technology to make it easy for anyone to
flag a dirty bin around campus and around the neighbourhood, with a photo as evidence
so reports aren't just hearsay.

![Landing page](docs/screenshots/landing.png)

## What works today

- **Accounts** — register with a username and password, sign in, sign out.
  Passwords are hashed with PBKDF2-SHA256, sessions are signed cookies,
  and every form POST is CSRF-protected.
- **Report a bin** — title, details, a photo (JPG/PNG/WebP, 10 MB max) and a
  location. Tap the map to drop a pin, drag to fine-tune it, or hit *Locate* to
  use your GPS position.
- **Home feed** — every report as a card with its photo, note, pin coordinates,
  reporter and a Google Maps link. You can delete your own reports.
- **Live map** — every open report pinned where it happened, refreshed every
  15 seconds while the tab is open.
- **Small things done properly** — server-side validation everywhere, rate limits
  on login and report submission, security headers (CSP, nosniff, frame-deny),
  and a photo that must actually be an image (magic-byte check, not just a
  content type).

![Report form](docs/screenshots/report.png)

## Run it locally

```bash
cd web
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env        # set SECRET_KEY and ADMIN_PASS
python3 -m uvicorn app:app --port 5000
```

Open <http://127.0.0.1:5000>. The SQLite database and uploads land in
`web/data/` and `web/uploads/` and are created on first boot.

> GPS locating needs a secure context — on plain HTTP the *Locate* button asks
> you to tap the map instead. Put it behind HTTPS (or use `localhost`) to test
> real geolocation.

### Configuration

| Variable | Default | What it does |
| --- | --- | --- |
| `SECRET_KEY` | random per boot | Signs session cookies. Set a real one in production. |
| `ADMIN_USER` / `ADMIN_PASS` | `admin` / random | Admin account seeded on boot (used by the cleanup side, coming next). |
| `BINCLEAN_DB` | `web/data/binclean.db` | SQLite database path. |
| `BINCLEAN_UPLOADS` | `web/uploads` | Uploaded photo directory. |
| `PORT` | `5000` | Port used by `run.sh`. |

## Tests

```bash
cd web
python3 test_smoke.py
```

Covers the landing page, auth flow, report submission (with a real multipart
upload), the JSON API, photo serving, path-traversal rejection, CSRF rejection
and the ownership check on delete.

## Roadmap

- **Cleanup side** — an admin flow where the crew marks a report cleaned and
  attaches an after photo, so every cleanup has before/after proof.
- **Route planner** — order the open reports into the shortest cleanup loop.
- **Android app** — a small WebView shell with an in-app camera that stamps the
  photo with the exact GPS position and capture time.

## Stack

FastAPI · Jinja2 · SQLite · Leaflet with Esri World Street Map tiles ·
vanilla JS. No build step, no frontend framework, no CDN surprises — Leaflet is
vendored, everything else is served from the app itself.

## License

MIT — see [LICENSE](LICENSE).
