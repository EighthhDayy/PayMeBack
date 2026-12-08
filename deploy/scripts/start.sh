#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
compose config --quiet
compose build
compose up -d db redis
# Runs on every deployment, rather than reusing a previously exited migration.
compose run --rm --no-deps uploads-init
compose run --rm --no-deps migrate
compose up -d --force-recreate api
compose up -d --force-recreate worker maintenance web
compose ps
echo 'Startup requested. Check health and logs; HTTP bootstrap intentionally returns 503 until HTTPS is configured.'
