#!/usr/bin/env bash
# Restore ONLY into a new isolated DB and directory for inspection. Never switch
# live traffic or overwrite production PDFs/Redis automatically.
set -euo pipefail
source "$(dirname "$0")/common.sh"
[[ $# -eq 2 ]] || { echo 'Usage: restore-test.sh /absolute/backup next_item_restore_UNIQUE' >&2; exit 1; }
backup=$(realpath -e -- "$1")
target=$2
[[ "$target" =~ ^next_item_restore_[a-z0-9_]+$ ]] || { echo 'Use a fresh next_item_restore_* database name.' >&2; exit 1; }
(cd "$backup" && sha256sum --check SHA256SUMS)
compose exec -T db sh -c 'export PGPASSWORD="$POSTGRES_PASSWORD"; exec createdb -U "$POSTGRES_USER" "$1"' sh "$target"
compose exec -T db sh -c 'export PGPASSWORD="$POSTGRES_PASSWORD"; exec psql -U "$POSTGRES_USER" -d "$1" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector"' sh "$target"
compose exec -T db sh -c 'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_restore -U "$POSTGRES_USER" -d "$1" --no-owner --no-acl --exit-on-error' sh "$target" < "$backup/database.dump"
stage="$backup/restore-check"
[[ ! -e "$stage" ]] || { echo 'Restore staging directory already exists.' >&2; exit 1; }
mkdir -m 700 "$stage"
python3 - "$backup/pdfs.tar.gz" "$stage" <<'PY'
from pathlib import Path
import re,sys,tarfile
with tarfile.open(sys.argv[1]) as archive:
    for member in archive:
        if not member.isfile() or not re.fullmatch(r'[a-f0-9]{32}\.pdf',member.name):
            raise SystemExit('Unexpected PDF backup member; refusing extraction')
        stream=archive.extractfile(member)
        with (Path(sys.argv[2])/member.name).open('xb') as output:
            import shutil
            shutil.copyfileobj(stream,output)
PY
echo "Restored isolated DB $target and PDFs at $stage. Production DB, volume and Redis were not replaced."
