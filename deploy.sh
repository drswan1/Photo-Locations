#!/bin/sh
# Updates a deployed Photo Locations (first setup: see README.md):
#
#  1. builds the web app (build.sh)
#  2. if APPS_DIR is set: copies web/dist to $APPS_DIR/photo-locations
#     (leave APPS_DIR empty when web/dist is mounted into the OpenCloud container, as in examples/)
#  3. builds and (re)starts the backend service
#  4. restarts OpenCloud when the app's entry file changed: OpenCloud reads the list of web apps
#     only at startup, and a build of changed code gets a new file name
#
# Settings come from the environment or from deploy.env next to this script (not in git):
#   COMPOSE_DIR  directory of your OpenCloud docker-compose.yml (default: the parent directory)
#   APPS_DIR     host directory OpenCloud serves web apps from, i.e. the host side of
#                /var/lib/opencloud/web/assets/apps (default: empty = web/dist is mounted)
#   OC_SERVICE   compose service of OpenCloud (default: opencloud)
#   API_SERVICE  compose service of the backend (default: photo-locations-api)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
if [ -f "$here/deploy.env" ]; then
  . "$here/deploy.env"
fi
COMPOSE_DIR=${COMPOSE_DIR:-$(dirname "$here")}
APPS_DIR=${APPS_DIR:-}
OC_SERVICE=${OC_SERVICE:-opencloud}
API_SERVICE=${API_SERVICE:-photo-locations-api}
stamp="$here/.deployed-entry" # the entry OpenCloud was last restarted with by this script

echo "== building the web app"
"$here/build.sh"
new=$(sed -n 's/.*"entrypoint": *"\([^"]*\)".*/\1/p' "$here/web/dist/manifest.json")
[ -n "$new" ] || { echo "no entrypoint in web/dist/manifest.json" >&2; exit 1; }

if [ -n "$APPS_DIR" ]; then
  echo "== copying it to $APPS_DIR/photo-locations"
  mkdir -p "$APPS_DIR/photo-locations"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "$here/web/dist/" "$APPS_DIR/photo-locations/"
  else
    find "$APPS_DIR/photo-locations" -mindepth 1 -delete
    cp -R "$here/web/dist/." "$APPS_DIR/photo-locations/"
  fi
fi

cd "$COMPOSE_DIR"
echo "== building and starting $API_SERVICE"
# --pull --no-cache: always the newest Alpine packages, so security fixes arrive with every deploy
docker compose build --pull --no-cache "$API_SERVICE"
docker compose up -d "$API_SERVICE"

if [ "$(cat "$stamp" 2>/dev/null || true)" != "$new" ]; then
  echo "== new app entry ($new): restarting $OC_SERVICE"
  docker compose restart "$OC_SERVICE"
  echo "$new" >"$stamp"
else
  echo "== app entry unchanged, $OC_SERVICE keeps running"
fi
echo "done (reload open Photo Locations pages)"
