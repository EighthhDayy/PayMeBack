#!/usr/bin/env bash
set -euo pipefail
ROOT=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$ROOT"
if [[ ! -f .env.prod ]]; then echo 'Create .env.prod from .env.prod.example first.' >&2; exit 1; fi
compose() { docker compose --env-file "$ROOT/.env.prod" -f "$ROOT/compose.prod.yaml" "$@"; }
