#!/bin/sh
# Runs the tests in Docker: the backend's in its own image, the web app's in Node 22 (after
# ./build.sh has installed the web app's packages).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
docker build -q -t photo-locations-api:test "$here/api" >/dev/null
docker run --rm --network none -v "$here/api":/src:ro -w /src --entrypoint python3 photo-locations-api:test \
  -B -W ignore -m unittest discover -s tests
docker run --rm --network none -u "$(id -u):$(id -g)" -v "$here/web":/app:ro -w /app node:22-alpine \
  sh -c 'node --experimental-strip-types --no-warnings --test tests/*.test.mjs'
