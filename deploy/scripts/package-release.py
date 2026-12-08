#!/usr/bin/env python3
"""Package the reviewed working tree, including uncommitted core features.

Uses an allowlist: no .env, uploads, backups, dependencies or experiment scripts.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

root=Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser()
parser.add_argument('--version',required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
if not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,63}',args.version) or args.version in ('.','..'):
    raise SystemExit('Use a simple lowercase release version')
backend='__init__ auth database models schemas llm tool_schemas rag ingestion document_jobs pdf_utils chunking queue_config qa_service agent_memory agent_context production ai_budget file_storage maintenance bootstrap'.split()
names=['Dockerfile.prod','compose.prod.yaml','.dockerignore','.gitignore','.gitattributes','.env.prod.example','pyproject.toml','uv.lock','README.md','main.py']
names += [f'src/ai_task_manager/{name}.py' for name in backend]
names += [f'src/ai_task_manager/routers/{name}.py' for name in ('__init__','users','tasks','ai','qa')]
names += ['src/ai_task_manager/alembic.ini']
names += [p.relative_to(root).as_posix() for p in (root/'src/ai_task_manager/alembic').rglob('*') if p.is_file() and p.suffix in ('.py','.mako')]
names += [f'frontend/{name}' for name in ('package.json','package-lock.json','tsconfig.json','vite.config.ts','index.html','Dockerfile.prod','README.md')]
for directory,extensions in [('frontend/src',{'.ts','.tsx','.css','.svg'}),('frontend/public',{'.svg','.png','.ico','.woff2'}),('deploy/scripts',{'.sh','.py'}),('deploy/nginx',{'.inc','.template'})]:
    names += [p.relative_to(root).as_posix() for p in (root/directory).rglob('*') if p.is_file() and p.suffix in extensions]
names += ['deploy/nginx/http.conf','docs/oracle-deployment.md','docs/agent-memory.md']
names=sorted(set(names))
payload={}
for name in names:
    path=root/name
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f'Required release file missing or symlinked: {name}')
    payload[name]=path.read_bytes()
manifest={'version':args.version,'source':'reviewed local working tree; may include uncommitted changes','sha256':{name:hashlib.sha256(data).hexdigest() for name,data in payload.items()}}
try:
    manifest['git_head']=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True,stderr=subprocess.DEVNULL).strip()
except (OSError,subprocess.CalledProcessError):
    manifest['git_head']=None
payload['RELEASE_MANIFEST.json']=json.dumps(manifest,ensure_ascii=False,indent=2).encode()
args.output.mkdir(parents=True,exist_ok=True)
target=args.output/f'next-item-{args.version}.tar.gz'
with target.open('xb') as output,tarfile.open(fileobj=output,mode='w:gz') as archive:
    for name,data in payload.items():
        info=tarfile.TarInfo(name)
        info.size=len(data)
        info.mode=0o755 if name.endswith('.sh') else 0o644
        archive.addfile(info,io.BytesIO(data))
digest=hashlib.sha256(target.read_bytes()).hexdigest()
target.with_suffix(target.suffix+'.sha256').write_text(f'{digest}  {target.name}\n')
print(f'Packaged {len(payload)} files: {target}')
print('No secrets, uploaded documents, dependency folders or database data were included.')
