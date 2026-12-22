#!/usr/bin/env bash
# Starts Garden Manager. Used by the container and works on a desktop too.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# exec hands signals straight to uvicorn, so stopping the add-on closes open valves first.
# Proxy headers are ignored on purpose: access is checked against the real peer address.
exec python3 -m uvicorn app.main:app \
  --host "${HOST:-0.0.0.0}" \
  --port 8099 \
  --no-access-log \
  --no-proxy-headers \
  --no-server-header \
  --timeout-graceful-shutdown 5
