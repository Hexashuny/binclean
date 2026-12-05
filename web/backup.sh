#!/bin/bash
# Nightly BinClean backup: WAL-safe SQLite snapshot + uploads tarball, 7 kept.
# Wire to cron, e.g.:  40 3 * * * /path/to/web/backup.sh >> /path/to/web/backups/backup.log 2>&1
set -euo pipefail
APP="$(cd "$(dirname "$0")" && pwd)"
cd "$APP"
mkdir -p backups
ts=$(date +%Y%m%d-%H%M%S)

python3 - "$ts" "$APP" <<'PY'
import sqlite3, sys
ts, app = sys.argv[1], sys.argv[2]
src = sqlite3.connect(f'{app}/data/binclean.db')
dst = sqlite3.connect(f'{app}/backups/binclean-{ts}.db')
src.backup(dst)
dst.close(); src.close()
PY

tar -czf "backups/uploads-$ts.tar.gz" uploads

# keep the newest 7 of each
ls -1t backups/binclean-*.db 2>/dev/null | tail -n +8 | xargs -r rm -f
ls -1t backups/uploads-*.tar.gz 2>/dev/null | tail -n +8 | xargs -r rm -f
echo "$(date -Is) backup ok: binclean-$ts.db"
