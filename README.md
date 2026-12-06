# BinClean

[![tests](https://github.com/Hexashuny/binclean/actions/workflows/tests.yml/badge.svg)](https://github.com/Hexashuny/binclean/actions/workflows/tests.yml)

Report an overflowing bin with one photo and one map pin — the cleanup crew gets a
shortest-route worklist, and every cleanup is closed with an after photo as proof.

Built at Sir M. Visvesvaraya Institute of Technology to make it easy for anyone to
flag a dirty bin around campus and around the neighbourhood, with a photo as evidence
so reports aren't just hearsay.

![Landing page](docs/screenshots/landing.png)

## How it fits together

1. **Citizens** scan the QR on a bin (or open the app), snap a photo, drop a pin
   and submit — under 30 seconds, no app install needed.
2. The report appears on the **public feed** and **live map** instantly, with a
   reverse-geocoded pincode.
3. The **cleanup crew** opens the admin dashboard, selects the open reports for
   today, and gets them ordered into a short loop with a printable stop sheet
   and a one-tap Google Maps route.
4. Each bin is closed with an **after photo**, shown as a before/after slider on
   the landing page and the report page. Full transparency, no black holes.

## What works today

### For citizens

- **Accounts** — register with a display name and a username, sign in, sign out.
  Passwords are hashed with PBKDF2-SHA256, sessions are signed cookies, and every
  form POST is CSRF-protected (logout included).
- **Report a bin** — title, details, a photo (JPG/PNG/WebP, 10 MB max) and a
  location. Tap the map to drop a pin, drag to fine-tune it, or hit *Locate* to
  use your GPS position. The pincode fills itself in from the coordinates.
  A bin's QR poster can carry its own spot (`/report?lat=…&lng=…&title=…`), so
  scanning it opens the form already pinned — and the target survives signing
  in or creating an account first.
- **Detail pages** — every report has its own page: full photo (click to
  enlarge), the note, coordinates, pincode, reporter, "Show on map" jump and a
  Google Maps link. Cleaned reports show the before/after proof right there.
- **Home feed** — every report as a card with photo, note, status, pincode,
  reporter and time. Search by text or pincode, filter open/cleaned, switch
  between everyone's reports and just yours, 12 to a page.
- **Live map** — every report pinned where it happened, clustered, with
  open/cleaned filter chips. Refreshes every 15 seconds while the tab is open,
  and only redraws when the server says something actually changed.

### For the cleanup crew

- **Dashboard** — every open report in one table with pincode, reporter and
  age, plus the headline numbers (open, cleaned, average turnaround).
- **Proof-of-cleaning** — "Mark cleaned" asks for an after photo; the report
  flips to *cleaned* and the pair shows up as a before/after slider everywhere.
  Wrong click? *Reopen* puts it back in the queue and archives the old proof.
- **Route planner** — tick the reports for today's run, click the map to set the
  start point, and they're ordered into a nearest-neighbour + 2-opt loop
  (up to 60 stops, ~18 km/h estimate). Shows per-leg km, total distance and
  time, with links to Google Maps directions and a **printable stop sheet** for
  the driver.
- **CSV export** — the whole report list as a spreadsheet-ready download
  (formula-injection safe, so opening it in Excel can't execute anything).

### Under the hood

- **Image pipeline** — uploads are fully decoded server-side and re-encoded to
  JPEG, capped at 1920 px, with 640 px and 160 px thumbnails for the feed and
  map. Re-encoding also strips EXIF, so the photographer's GPS never ends up on
  the public map.
- **Near-duplicate guard** — a new report within 50 m of an *open* one is
  refused with a pointer to the map, so one overflowing bin doesn't collect ten
  identical reports. Once the bin is cleaned, it can be reported again.
- **Small things done properly** — server-side validation everywhere, rate
  limits on login, registration and report submission, security headers (CSP,
  nosniff, frame-deny), CSRF on every POST, login redirects that can't be
  pointed off-site, and a 24 MP cap on decoded images so a "10 MB photo" can't
  be a decompression bomb.
- **Boring speed things** — photos are served with ETags and immutable cache
  headers, static files are cached, and the map polls a tiny count/latest pair
  so idle tabs don't re-render anything.

| | |
| --- | --- |
| ![Reports feed](docs/screenshots/feed.png) | ![Report form](docs/screenshots/report.png) |
| Feed with search and filters | Reporting takes one photo and one pin |
| ![Report detail](docs/screenshots/detail.png) | ![Live map](docs/screenshots/live-map.png) |
| Cleaned reports carry before/after proof | Public live map, clustered |

![Admin dashboard with route planner](docs/screenshots/dashboard.png)

![Printable stop sheet](docs/screenshots/print-sheet.png)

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

Want something to click around in? `python3 seed_demo.py` fills the app with
nine demo reports (illustrated placeholder photos, a few already cleaned) so
the map, feed and dashboard aren't empty. `--reset` removes and re-seeds the
demo rows without touching anything filed through the app.

> GPS locating and the in-page camera need a secure context — on plain HTTP the
> *Locate* button asks you to tap the map instead. Put it behind HTTPS (or use
> `localhost`) to test real geolocation.

### Configuration

Everything is environment variables (or a `.env` file in `web/`):

| Variable | Default | What it does |
| --- | --- | --- |
| `SECRET_KEY` | random per boot | Signs session cookies. Set a real one in production. |
| `ADMIN_USER` / `ADMIN_PASS` | `admin` / random | Admin account seeded on boot. `ADMIN_PASS` is required in practice — deploy refuses to start without it. |
| `DEMO_USER` / `DEMO_PASS` | `user` / *(unset)* | Optional demo account. Only seeded when `DEMO_PASS` is explicitly set, so a public deployment can't ship with a known password. |
| `BINCLEAN_DB` | `web/data/binclean.db` | SQLite database path. |
| `BINCLEAN_UPLOADS` | `web/uploads` | Uploaded photo directory. |
| `PORT` | `5000` | Port used by `run.sh`. |

## Tests

```bash
cd web
pip install -r requirements-dev.txt
python3 test_smoke.py
```

83 checks against the real app: the landing page, auth flow (including the
login redirect and logout-as-POST), report submission with a real multipart
upload, the image pipeline (fake images rejected, thumbnails generated and
cleaned up on delete), feed search/filters/pagination, the duplicate guard,
cleaned-then-reported-again, capture provenance, admin clean/reopen with proof
photos, CSV export, the route planner, caching headers, rate limits, CSRF, the
ownership checks on delete, session revocation on password change, the
scan-to-report redirect through login and registration, the oldest-first
cleanup queue, and the upgrade path (an old pre-release database gains the
new columns on boot). CI runs the same suite on every push
([workflow](.github/workflows/tests.yml)).

## Android app

`android/` is a tiny WebView shell around the same site, with one real addition:
an in-app camera that **stamps every photo with the exact GPS position and
capture time** before it ever reaches the browser. That means a photo carries
its own proof of where and when it was taken — the web page just receives it.

It also keeps the plumbing honest: geolocation and the camera bridge are only
granted to the site it's built for (never to whatever page happens to be
loaded), and the file chooser only opens on the report page.

```bash
cd android
echo "sdk.dir=/path/to/Android/Sdk" > local.properties   # or ANDROID_HOME
gradle assembleDebug          # needs JDK 17 + Android SDK 34
# -> app/build/outputs/apk/debug/app-debug.apk
```

Set `START_URL` in `MainActivity.java` to your deployment before building.

## Deploying

`web/deploy.sh` is the small script this runs behind on a Linux box with pm2:
copy the app over, fill in `.env` (it refuses placeholder secrets), and it
starts `run.sh` under pm2 and waits for `/healthz`.

`web/backup.sh` takes a WAL-safe SQLite snapshot plus a tarball of the uploads
and keeps the newest seven, so it can go straight into cron:

```
40 3 * * * /path/to/web/backup.sh >> /path/to/web/backups/backup.log 2>&1
```

## Ideas / next up

- Email or in-app notification when your report gets cleaned.
- Sinhala and Tamil translations for the reporting flow.
- Bin registry: generate a printable QR poster per bin and keep a per-bin history.
- Photo retake request from the crew when a report is too blurry to act on.
- Dockerfile + docker-compose for one-command self-hosting.

## Stack

FastAPI · Jinja2 · SQLite (WAL) · Leaflet with Esri World Street Map tiles and
marker clustering · vanilla JS. No build step, no frontend framework, no CDN
surprises — Leaflet is vendored, everything else is served from the app itself.

## License

MIT — see [LICENSE](LICENSE).
