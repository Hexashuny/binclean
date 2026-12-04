#!/bin/bash
cd "$(dirname "$0")"
export PYTHONUNBUFFERED=1
exec /usr/bin/python3 -m uvicorn app:app --host 0.0.0.0 --port "${PORT:-5000}" --no-server-header
