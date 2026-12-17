#!/bin/sh
# Builds the web app into web/dist, using Node 22 in Docker (no Node.js needed on the host).
# Runs pnpm install, the TypeScript check and vite build. Package downloads are cached in
# ${XDG_CACHE_HOME:-~/.cache}/photo-locations-build.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cache="${XDG_CACHE_HOME:-$HOME/.cache}/photo-locations-build"
mkdir -p "$cache/pnpm-store" "$cache/home"

docker run --rm -u "$(id -u):$(id -g)" -e HOME=/build-home -e COREPACK_ENABLE_DOWNLOAD_PROMPT=0 -e CI=true \
  -v "$here/web":/app -v "$cache/pnpm-store":/pnpm-store -v "$cache/home":/build-home -w /app \
  node:22-alpine sh -c '
    corepack pnpm install --frozen-lockfile --config.confirm-modules-purge=false --store-dir /pnpm-store &&
    corepack pnpm check:types &&
    corepack pnpm build'

entry=$(sed -n 's/.*"entrypoint": *"\([^"]*\)".*/\1/p' "$here/web/dist/manifest.json")
echo "built $here/web/dist (entry: $entry)"
