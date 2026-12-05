# BinClean

[![tests](https://github.com/Hexashuny/binclean/actions/workflows/tests.yml/badge.svg)](https://github.com/Hexashuny/binclean/actions/workflows/tests.yml)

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
- **Detail pages** — every report has its own page with the full photo (click to
  enlarge), the note, coordinates, a "Show on map" jump and a Google Maps link.
  Linked from the feed and from the map popup.
- **Home feed** — every report as a card with its photo, note, pin coordinates,
  reporter and a Google Maps link. Search by text, switch between everyone's
  reports and just yours, 12 to a page. You can delete your own reports.
- **Live map** — every open report pinned where it happened, refreshed every
  15 seconds while the tab is open — and only redrawn when the list actually
  changed.
- **Near-duplicate guard** — a new report within 50 m of an existing one is
  refused with a pointer to the map, so one overflowing bin doesn't collect ten
  identical reports.
- **Image pipeline** — uploads are fully decoded server-side and re-encoded to
  JPEG, capped at 1920 px, with 640 px and 160 px thumbnails for the feed and
  map. Re-encoding also strips EXIF, so the photographer's GPS never ends up on
  the public map.
- **Small things done properly** — server-side validation everywhere, rate limits
  on login, registration and report submission, security headers (CSP, nosniff,
  frame-deny), CSRF on every POST (logout included), and login redirects that
  can't be pointed off-site.
- **Boring speed things** — photos are served with ETags and immutable cache
  headers, static files are cached for an hour, and the map polls a tiny
  count/latest pair so idle tabs don't redraw anything.

![Reports feed](docs/screenshots/feed.png)

![Report form](docs/screenshots/report.png)

![Report detail page](docs/screenshots/detail.png)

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
pip install -r requirements-dev.txt
python3 test_smoke.py
```

Covers the landing page, auth flow (including the login redirect and
logout-as-POST), report submission with a real multipart upload, the image
pipeline (fake images rejected, thumbnails generated and cleaned up on delete),
feed search/filters/pagination, the duplicate guard, caching headers, rate
limits, CSRF and the ownership check on delete. CI runs the same suite on every
push ([workflow](.github/workflows/tests.yml)).

## Deploying

`web/deploy.sh` is the small script this runs behind on a Linux box with pm2:
copy the app over, fill in `.env` (it refuses placeholder secrets), and it
starts `run.sh` under pm2 and waits for `/healthz`.

`web/backup.sh` takes a WAL-safe SQLite snapshot plus a tarball of the uploads
and keeps the newest seven, so it can go straight into cron:

```
40 3 * * * /path/to/web/backup.sh >> /path/to/web/backups/backup.log 2>&1
```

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
