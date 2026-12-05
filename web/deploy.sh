#!/bin/bash
# Deploy/refresh BinClean on a pm2-managed server (run from the app directory).
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

echo "==> installing python deps (user site)"
python3 -m pip install --user -q -r requirements.txt

echo "==> preparing data dirs"
mkdir -p data uploads legacy/uploads

# Optional one-time import of an older (Flask) deployment's data.
# Set LEGACY_APP to that directory to enable it.
if [ -n "${LEGACY_APP:-}" ] && [ -f "$LEGACY_APP/reports.db" ] && [ ! -f legacy/reports.db ]; then
  cp "$LEGACY_APP/reports.db" legacy/reports.db
  cp "$LEGACY_APP"/uploads/* legacy/uploads/ 2>/dev/null || true
  echo "    legacy data staged from $LEGACY_APP"
fi

if [ ! -f .env ]; then
  echo "ERROR: .env missing — copy .env.example to .env and fill it in." >&2
  exit 1
fi
chmod 600 .env

# Refuse default/placeholder secrets — these protect session signing + admin login.
set -a; . ./.env; set +a
case "${SECRET_KEY:-}" in
  ""|"dev-secret-change-me"|"changeme"|"test-secret")
    echo "ERROR: SECRET_KEY in .env is missing or a known placeholder" >&2; exit 1;;
esac
if [ "${#SECRET_KEY}" -lt 32 ]; then
  echo "ERROR: SECRET_KEY shorter than 32 chars" >&2; exit 1
fi
case "${ADMIN_PASS:-}" in
  ""|"admin"|"password"|"1234")
    echo "ERROR: ADMIN_PASS in .env is missing or a known placeholder" >&2; exit 1;;
esac

chmod +x run.sh

echo "==> (re)starting pm2 app 'binclean'"
command -v pm2 >/dev/null 2>&1 || export PATH="$HOME/n/bin:$PATH"
pm2 delete binclean >/dev/null 2>&1 || true
pm2 start run.sh --name binclean --cwd "$APP_DIR" --interpreter bash
pm2 save >/dev/null

echo "==> health check"
for i in $(seq 1 15); do
  if curl -fsS "http://127.0.0.1:${PORT:-5000}/healthz" >/dev/null 2>&1; then
    curl -sS "http://127.0.0.1:${PORT:-5000}/healthz"; echo
    echo "==> OK: BinClean is live on port ${PORT:-5000}"
    exit 0
  fi
  sleep 1
done
echo "ERROR: health check failed — pm2 logs binclean" >&2
pm2 logs binclean --lines 30 --nostream || true
exit 1
