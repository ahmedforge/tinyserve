#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/build${PYTHONPATH:+:$PYTHONPATH}"
python -m uvicorn gateway.app:create_app --factory --host 127.0.0.1 --port 8000 &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
trap 'exit 0' INT TERM
url=http://127.0.0.1:8000
curl -fsS --retry 20 --retry-connrefused --retry-delay 1 "$url/health/ready" >/dev/null
kill -0 "$server"
curl -fsS -X POST -H 'X-API-Key: local-alpha' "$url/ui/demo/start"
printf '\nOpen %s/ui for the live demo.\n' "$url"
wait "$server"
