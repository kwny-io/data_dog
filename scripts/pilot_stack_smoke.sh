#!/usr/bin/env bash
# Disposable single-site deployment on a clean, local Docker runner. No external devices.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
scratch=$(mktemp -d)
project="ddcheck$(openssl rand -hex 8)"
export PILOT_VERSION="$project" PILOT_HOST=localhost PILOT_TENANT=smoke
export PILOT_DB_ADMIN_PASSWORD PILOT_DB_APP_PASSWORD PILOT_DB_MIGRATOR_PASSWORD
export PILOT_WEB_PASSWORD PILOT_WEB_HASH PILOT_TENANT_KEY
PILOT_DB_ADMIN_PASSWORD=$(openssl rand -hex 24)
PILOT_DB_MIGRATOR_PASSWORD=$(openssl rand -hex 24)
PILOT_DB_APP_PASSWORD=$(openssl rand -hex 24)
PILOT_TENANT_KEY=$(openssl rand -hex 24)
PILOT_WEB_PASSWORD=$(openssl rand -hex 18)
unset COMPOSE_PROFILES COMPOSE_FILE
export NO_PROXY=localhost,127.0.0.1
dc() {
  docker compose -p "$project" --env-file /dev/null -f compose.pilot.yaml -f "$scratch/isolated.yaml" "$@"
}
cleanup() {
  status=$?
  trap - EXIT
  if [[ -s "$scratch/isolated.yaml" ]]; then
    dc ps -a --format '{{.Service}} {{.State}} {{.Health}}' || true
    dc down --volumes --timeout 20 || status=1
    docker image rm "data-dog-pilot-api:$project" "data-dog-pilot-web:$project" >/dev/null 2>&1 || true
  fi
  rm -f -- "$scratch"/{isolated.yaml,ca.crt,auth,reply.json}
  rmdir "$scratch" || true
  exit "$status"
}
trap cleanup EXIT
PILOT_WEB_HASH=$(printf '%s\n' "$PILOT_WEB_PASSWORD" |
  docker run --rm -i --entrypoint sh caddy:2.10-alpine -ec 'read -r pass; caddy hash-password --plaintext "$pass"')
printf 'user = "operator:%s"\n' "$PILOT_WEB_PASSWORD" >"$scratch/auth"
cat >"$scratch/isolated.yaml" <<'EOF'
services:
  caddy:
    ports: !override ["127.0.0.1::443"]
EOF

dc config --quiet
dc build api web
start_site() {
  dc up -d --wait --wait-timeout 240 --no-build
  local binding
  binding=$(dc port caddy 443)
  [[ "$binding" =~ ^127\.0\.0\.1:[0-9]+$ ]]
  url="https://localhost:${binding##*:}/api/dd/v1/fleet/overview"
}

probe() {
  local count=$1
  local -a opts=(--noproxy '*' -4 --cacert "$scratch/ca.crt" -sS --max-time 15)
  [[ $(curl "${opts[@]}" -o /dev/null -w '%{http_code}' "$url") == 401 ]]
  curl "${opts[@]}" --fail --config "$scratch/auth" "$url" -o "$scratch/reply.json"
  python3 - "$scratch/reply.json" "$count" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
if data.get("ok") is not True or data.get("simulation") != int(sys.argv[2]) or data.get("live") != 0:
    sys.exit("Unexpected proxied fleet overview")
print("TLS verified, anonymous 401, authenticated simulation devices", sys.argv[2])
PY
}

start_site
dc cp caddy:/data/caddy/pki/authorities/local/root.crt "$scratch/ca.crt"
probe 0
dc exec -T api python - <<'PY'
from sqlalchemy import text
from data_dog.fleet.operations import register, Profile
from data_dog.storage.db import session_scope
with session_scope(tenant_id="smoke") as s:
    if s.scalar(text("select current_user")) != "pilot_app":
        raise RuntimeError("Wrong application role")
    if s.scalar(text("select has_table_privilege('alembic_version', 'UPDATE')")):
        raise RuntimeError("Runtime must not modify migration metadata")
    register(s, "smoke", Profile(serial="smoke01", channel="http", source="simulation"))
PY
probe 1
dc stop db
dc exec -T api python - <<'PY'
import urllib.error
import urllib.request
try:
    urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=30)
except urllib.error.HTTPError as exc:
    if exc.code != 503:
        raise
    print("Database unavailable, readiness returned 503")
else:
    raise RuntimeError("Readiness remained green during database outage")
PY
# Recreate all containers, reuse this run's database and CA volumes, rerun migrations.
dc down --timeout 20
start_site
probe 1
echo "Cold restart preserved both data and CA trust."
