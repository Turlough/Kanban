#!/usr/bin/env bash
#
# Deploy / redeploy the kanban Flask app.
#
# Builds the image, then recreates the container sharing the nginx-certs
# network namespace (so nginx can reach it on localhost:4000) with the
# SQLite data volume attached.
#
# Usage:
#   ./deploy.sh                 # build + redeploy with default/exported creds
#   KANBAN_PASS='newpass' ./deploy.sh   # override password for this run
#
set -euo pipefail

# --- config ---------------------------------------------------------------
IMAGE="kanban-app"
CONTAINER="kanban-app"
NGINX_CONTAINER="nginx-certs"
DATA_VOLUME="kanban-data"
KANBAN_USER="${KANBAN_USER:-turlough}"
# Password must be supplied at deploy time (exported or inline):
#   KANBAN_PASS='yourpassword' ./deploy.sh
# Leave empty to run with authentication DISABLED (open board).
KANBAN_PASS="${KANBAN_PASS:-}"
# -------------------------------------------------------------------------

cd "$(dirname "$0")"

echo ">> Checking nginx container ($NGINX_CONTAINER) is running..."
if ! docker ps --format '{{.Names}}' | grep -qx "$NGINX_CONTAINER"; then
  echo "ERROR: '$NGINX_CONTAINER' is not running. Start it first — the kanban" >&2
  echo "       container shares its network namespace and cannot start without it." >&2
  exit 1
fi

echo ">> Building image ($IMAGE)..."
docker build -t "$IMAGE" .

echo ">> Removing old container (if any)..."
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true

echo ">> Starting new container..."
docker run -d \
  --name "$CONTAINER" \
  --restart unless-stopped \
  --network "container:$NGINX_CONTAINER" \
  -v "$DATA_VOLUME":/data \
  -e KANBAN_USER="$KANBAN_USER" \
  -e KANBAN_PASS="$KANBAN_PASS" \
  "$IMAGE"

echo ">> Waiting for app to come up..."
for i in $(seq 1 10); do
  if docker exec "$NGINX_CONTAINER" curl -sf -o /dev/null http://localhost:4000/healthz 2>/dev/null; then
    echo ">> Healthy. Deployed successfully."
    docker ps --filter "name=$CONTAINER" --format '   {{.Names}}: {{.Status}}'
    exit 0
  fi
  sleep 1
done

echo "ERROR: app did not become healthy in time. Check: docker logs $CONTAINER" >&2
exit 1
