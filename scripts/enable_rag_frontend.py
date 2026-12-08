#!/usr/bin/env python3
"""Add the RAG knowledge-base frontend without overwriting the current React app.

Run from the repository root after extracting this patch ZIP there:
    python3 scripts/enable_rag_frontend.py
"""
from pathlib import Path
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / 'frontend/src/lib/api.ts'
APP = ROOT / 'frontend/src/App.tsx'
COMPONENT = ROOT / 'frontend/src/components/RagKnowledgeBase.tsx'
CSS = ROOT / 'frontend/src/components/RagKnowledgeBase.css'
ASSETS = Path(__file__).resolve().parent / 'rag_frontend_assets'


def abort(message: str) -> None:
    raise SystemExit('Patch not applied: ' + message)


if not (API.is_file() and APP.is_file()):
    abort('frontend/src/App.tsx or frontend/src/lib/api.ts not found. Run from the correct project.')

api = API.read_text(encoding='utf-8')
app = APP.read_text(encoding='utf-8')

if 'uploadPdfAsync:' not in api or 'getDocumentJob:' not in api:
    abort('Your api.ts must already contain uploadPdfAsync and getDocumentJob. Add them first.')

if 'export type RagAnswer' not in api:
    api = 'export type RagAnswer = { answer: string; retrieved_chunk_ids: string[] }\n\n' + api
if 'askDocs:' not in api:
    anchor = 'export const api = {'
    if api.count(anchor) != 1:
        abort('Could not safely locate export const api in api.ts.')
    api = api.replace(anchor, anchor + "\n  askDocs: (token: string, question: string) =>\n    request<RagAnswer>('/ai/ask-docs', { method: 'POST', body: JSON.stringify({ question }) }, token),", 1)

if 'RagKnowledgeBase' not in app:
    import_anchor = "import { Button } from './components/ui/button'"
    if import_anchor not in app:
        abort('Current App.tsx import structure differs. No changes were made.')
    start = app.find("        {page === 'knowledge' &&")
    end = app.find("\n\n        {page === 'settings' &&", start)
    if start == -1 or end == -1:
        abort('Could not locate the existing knowledge placeholder. No changes were made.')
    old = app[start:end]
    app = app.replace(old, "        {page === 'knowledge' && <RagKnowledgeBase token={token} demo={demo} />}", 1)
    app = app.replace(import_anchor, import_anchor + "\nimport RagKnowledgeBase from './components/RagKnowledgeBase'", 1)

# Check assets and avoid overwriting custom component changes.
for asset in [ASSETS / COMPONENT.name, ASSETS / CSS.name]:
    if not asset.is_file():
        abort(f'Missing patch asset: {asset.name}')
for dest, source in [(COMPONENT, ASSETS / COMPONENT.name), (CSS, ASSETS / CSS.name)]:
    if dest.exists() and dest.read_bytes() != source.read_bytes():
        abort(f'{dest} already exists with different content. Back it up manually before installing.')

for target in [API, APP]:
    backup = target.with_name(target.name + '.before-rag.bak')
    if not backup.exists():
        shutil.copy2(target, backup)

API.write_text(api, encoding='utf-8')
APP.write_text(app, encoding='utf-8')
shutil.copy2(ASSETS / COMPONENT.name, COMPONENT)
shutil.copy2(ASSETS / CSS.name, CSS)
print('RAG frontend installed:')
print(' - frontend/src/lib/api.ts: askDocs method + response type')
print(' - frontend/src/App.tsx: existing knowledge page replaced')
print(' - frontend/src/components/RagKnowledgeBase.tsx and .css: new files')
print('Backups: App.tsx.before-rag.bak, api.ts.before-rag.bak')
print('Next: cd frontend && npm run build')
