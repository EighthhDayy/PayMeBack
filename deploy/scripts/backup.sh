#!/usr/bin/env bash
# Offline backup of app state. Never removes a Docker volume.
set -euo pipefail
source "$(dirname "$0")/common.sh"
running=$(compose ps --status running --services)
for service in db redis api worker maintenance web; do
  grep -Fxq "$service" <<< "$running" || { echo "Backup expects a running deployment; $service is stopped. Inspect it before backing up." >&2; exit 1; }
done
umask 077
out=${1:-/opt/next-item/backups/$(date -u +%Y%m%dT%H%M%SZ)}
[[ "$out" = /* && ! -e "$out" ]] || { echo 'Use a new absolute backup directory.' >&2; exit 1; }
mkdir -m 700 -p "$out"
resume() { compose start api worker maintenance web >/dev/null; }
trap resume EXIT
compose stop web api worker maintenance
compose exec -T db sh -c 'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl' > "$out/database.dump"
compose run --rm --no-deps -T --user 0:0 --cap-add DAC_OVERRIDE -v "$out:/backup" api python -c 'import tarfile; from pathlib import Path; t=tarfile.open("/backup/pdfs.tar.gz","w:gz"); [t.add(p,arcname=p.name) for p in Path("/app/uploads").glob("*.pdf")]; t.close()'
# A stopped Redis plus an archive of its entire AOF layout gives a matching
# queue snapshot. Do not delete AOF files or copy live, partially written files.
compose stop redis
trap 'compose start redis >/dev/null; resume' EXIT
compose run --rm --no-deps -T -v "$out:/backup" --entrypoint sh redis -c 'tar -czf /backup/redis.tar.gz -C /data .'
compose start redis >/dev/null
docker inspect --format '{{.Image}}' "$(compose ps -a -q api)" > "$out/backend-image.txt"
git rev-parse HEAD > "$out/git-head.txt" 2>/dev/null || true
if [[ -f RELEASE_MANIFEST.json ]]; then cp RELEASE_MANIFEST.json "$out/RELEASE_MANIFEST.json"; fi
(cd "$out" && sha256sum database.dump pdfs.tar.gz redis.tar.gz > SHA256SUMS)
echo "Backup written to $out. Encrypt and copy it off the server; it contains private data."
