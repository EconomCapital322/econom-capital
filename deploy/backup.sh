#!/bin/sh
# Use only while idle. Keep a partial backup out of the list of complete snapshots.
set -eu
umask 077
cd "$(dirname "$0")/.."
dest=${1:?Supply an absolute path outside this checkout}
case "$dest/" in
  "$PWD/"*|*"/../"*) exit 2 ;;
  /*) ;;
  *) exit 2 ;;
esac
mkdir "$dest"
dc() {
    if [ -n "${SPECTRUM_MOEX_CA:-}" ]; then
        set -- -f factor-analysis/compose.moex-ca.yaml "$@"
    fi
    docker compose --env-file .env.production -f compose.production.yaml "$@"
}
dc config --quiet
dc stop spectrum worker api
trap 'dc up -d --wait --wait-timeout 240' EXIT
dc exec -T postgres pg_dump -U postgres -d spectrum -Fc --no-acl > "$dest/db.dump"
dc exec -T postgres pg_restore --list < "$dest/db.dump" > /dev/null
dc run -T --no-deps --rm --entrypoint tar spectrum -C /data -czf - runs curves > "$dest/data.tgz"
tar -tzf "$dest/data.tgz" > /dev/null
(cd "$dest" && sha256sum db.dump data.tgz > SHA256SUMS.tmp && mv SHA256SUMS.tmp SHA256SUMS)
