#!/usr/bin/env python3
"""Read only a non-secret DOMAIN value; do not source a dotenv file as shell."""
from pathlib import Path
import re
root=Path(__file__).resolve().parents[2]
lines=(root/'.env.prod').read_text().splitlines()
values=[line.split('=',1)[1].strip().strip('"\'') for line in lines if line.startswith('DOMAIN=')]
if len(values)!=1 or not re.fullmatch(r'(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}',values[0]) or values[0]=='example.com':
    raise SystemExit('Set DOMAIN to your own ASCII domain name in .env.prod')
template=root/'deploy/nginx/https.conf.template'
(template.parent/'https.conf').write_text(template.read_text().replace('__DOMAIN__',values[0]))
print(values[0])
