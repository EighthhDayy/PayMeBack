#!/usr/bin/env bash
# Inspect changes and place the new release first; never git pull divergent main.
set -euo pipefail
source "$(dirname "$0")/common.sh"
echo 'Back up from the CURRENT running release before running this script in the new release.'
if grep -qx 'NGINX_CONFIG=https.conf' .env.prod; then python3 deploy/scripts/render-nginx.py >/dev/null; fi
bash deploy/scripts/start.sh
