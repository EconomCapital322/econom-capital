#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
set -C
admin=$(openssl rand -hex 32)
app=$(openssl rand -hex 32)
tag=$(git rev-parse --short=12 HEAD 2>/dev/null || echo local)
printf 'POSTGRES_PASSWORD=%s\nAPP_DB_PASSWORD=%s\nRELEASE_TAG=%s\nSPECTRUM_DOCKER_PORT=8780\nMOEX_AUTOMATION=true\n' \
    "$admin" "$app" "$tag" > .env.production
