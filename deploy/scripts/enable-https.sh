#!/usr/bin/env bash
# Only run after explicit approval of DNS, public binding and ports 80/443.
set -euo pipefail
source "$(dirname "$0")/common.sh"
[[ $(id -u) -eq 0 ]] || { echo 'Run with sudo on the authorized server.' >&2; exit 1; }
[[ $# -eq 1 ]] || { echo 'Usage: enable-https.sh certificate-contact-email' >&2; exit 1; }
domain=$(python3 deploy/scripts/render-nginx.py)
# Production template uses these standard paths; do not silently ignore overrides.
grep -qx 'ACME_WEBROOT=/opt/next-item/shared/acme' .env.prod
grep -qx 'LETSENCRYPT_DIR=/etc/letsencrypt' .env.prod
install -d -m 0755 /opt/next-item/shared/acme
certbot certonly --webroot -w /opt/next-item/shared/acme --cert-name next-item -d "$domain" --email "$1" --agree-tos --non-interactive
python3 - <<'PY'
from pathlib import Path
p=Path('.env.prod')
text=p.read_text()
if '\nNGINX_CONFIG=http.conf\n' not in '\n'+text:
    raise SystemExit('Expected NGINX_CONFIG=http.conf; inspect .env.prod before switching.')
p.write_text(text.replace('NGINX_CONFIG=http.conf','NGINX_CONFIG=https.conf'))
PY
compose up -d --force-recreate web
compose exec -T web nginx -t
echo 'HTTPS config enabled. Install the documented certificate renewal hook and verify HTTPS from another network.'
