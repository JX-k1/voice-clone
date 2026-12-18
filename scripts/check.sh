#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
source .env
base=http://127.0.0.1:${WEB_PORT:-8080}/api/v1
auth="Authorization: Bearer $ADMIN_KEY"
for i in {1..90}; do
  status=$(curl -fsS -H "$auth" "$base/system/status" || true)
  if [[ $status == *'"gpu"'* ]]; then
    echo "$status"
    exit 0
  fi
  sleep 3
done
docker compose logs --tail 30 worker api
exit 1
