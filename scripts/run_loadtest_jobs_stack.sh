#!/usr/bin/env bash
# Local stack for scripts/loadtest_jobs.py (VM only). Needs built images:
#   vertexslice:pr-f91b9f14  (PR #65 / f91b9f14)
#   vertexslice:main-97f117af (main sync baseline)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PG_NAME="${VERTEXSLICE_LOADTEST_PG:=vertexslice-pg}"
PG_URL="${VERTEXSLICE_TEST_DATABASE_URL:-postgresql://vertexslice:vertexslice@127.0.0.1:5433/vertexslice}"
PR_IMAGE="${VERTEXSLICE_LOADTEST_PR_IMAGE:-vertexslice:pr-f91b9f14}"
MAIN_IMAGE="${VERTEXSLICE_LOADTEST_MAIN_IMAGE:-vertexslice:main-97f117af}"
PR_PORT="${VERTEXSLICE_LOADTEST_PR_PORT:-8765}"
MAIN_PORT="${VERTEXSLICE_LOADTEST_MAIN_PORT:-8766}"

DOCKER="${DOCKER_CMD:-docker}"
if [[ "${EUID:-$(id -u)}" -ne 0 ]] && docker info >/dev/null 2>&1; then
  :
elif command -v sudo >/dev/null && sudo docker info >/dev/null 2>&1; then
  DOCKER="sudo docker"
fi

if ! $DOCKER image inspect "$PR_IMAGE" >/dev/null 2>&1; then
  echo "missing image $PR_IMAGE" >&2
  exit 1
fi
if ! $DOCKER image inspect "$MAIN_IMAGE" >/dev/null 2>&1; then
  echo "missing image $MAIN_IMAGE" >&2
  exit 1
fi

if ! $DOCKER ps --format '{{.Names}}' | grep -qx "$PG_NAME"; then
  $DOCKER rm -f "$PG_NAME" 2>/dev/null || true
  $DOCKER run -d --name "$PG_NAME" \
    -e POSTGRES_PASSWORD=vertexslice \
    -e POSTGRES_USER=vertexslice \
    -e POSTGRES_DB=vertexslice \
    -p 127.0.0.1:5433:5432 postgres:16-alpine
  for _ in $(seq 1 30); do
    $DOCKER exec "$PG_NAME" pg_isready -U vertexslice -q && break
    sleep 1
  done
fi

$DOCKER rm -f vertexslice-loadtest-pr vertexslice-loadtest-main 2>/dev/null || true

$DOCKER run -d --name vertexslice-loadtest-pr \
  --network host \
  -e PORT="$PR_PORT" \
  -e VERTEXSLICE_JOB_STORE=postgres \
  -e VERTEXSLICE_JOB_DATABASE_URL="$PG_URL" \
  -e VERTEXSLICE_SLICE_WORKERS=2 \
  -e VERTEXSLICE_API_KEY="${VERTEXSLICE_API_KEY:-dev-change-me}" \
  "$PR_IMAGE"

$DOCKER run -d --name vertexslice-loadtest-main \
  --network host \
  -e PORT="$MAIN_PORT" \
  -e VERTEXSLICE_API_KEY="${VERTEXSLICE_API_KEY:-dev-change-me}" \
  "$MAIN_IMAGE" \
  sh -c "uvicorn server.app:app --host 0.0.0.0 --port ${MAIN_PORT}"

echo "PR jobs:  http://127.0.0.1:${PR_PORT}"
echo "Main sync: http://127.0.0.1:${MAIN_PORT}"
PR_PID="$($DOCKER inspect -f '{{.State.Pid}}' vertexslice-loadtest-pr)"
export VERTEXSLICE_LOADTEST_DOCKER_PR=vertexslice-loadtest-pr
export VERTEXSLICE_TEST_DATABASE_URL="$PG_URL"
export VERTEXSLICE_LOADTEST_PR_URL="http://127.0.0.1:${PR_PORT}"
export VERTEXSLICE_LOADTEST_MAIN_URL="http://127.0.0.1:${MAIN_PORT}"
export VERTEXSLICE_LOADTEST_SERVE_PID="$PR_PID"
export VERTEXSLICE_LOADTEST_REPORT="${VERTEXSLICE_LOADTEST_REPORT:-$REPO/docs/loadtest/2026-12-03-pr65-loadtest.md}"

exec python3 "$REPO/scripts/loadtest_jobs.py" "$@"