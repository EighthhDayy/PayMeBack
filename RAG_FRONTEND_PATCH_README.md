# AI Task Manager — RAG Knowledge Base UI patch

This incremental patch uses the existing React app and real FastAPI endpoints:
- POST /ai/documents/upload-async (FormData `source_id`, `file`)
- GET /ai/document-jobs/{job_id} (real RQ status + result)
- POST /ai/ask-docs (`question` -> `answer`, `retrieved_chunk_ids`)

## Install (Ubuntu WSL)
1. Put the ZIP into Windows Downloads.
2. In your WSL terminal, from the project root:
   ```bash
   cd /mnt/c/Users/niu19/projects/ai-task-manager
   unzip -o /mnt/c/Users/niu19/Downloads/ai-task-manager-rag-frontend-patch.zip -d .
   python3 scripts/enable_rag_frontend.py
   cd frontend && npm run build
   ```
3. If Vite is already running, stop it (Ctrl+C) and run `npm run dev -- --force`, then hard-refresh the browser with Ctrl+Shift+R.
4. Log in (not Demo), open Knowledge Base, upload a PDF under 5MB, check `finished`, then ask a document question.

## Important
- The patch **does not rewrite** backend, agent, Qwen3, or any existing tasks.
- `api.ts` must already implement `uploadPdfAsync` and `getDocumentJob` as shown in the conversation.
- A successful HTTP 202 means queued, not indexed. Real RQ status is polled every 3s. Polling stops on terminal states, error, or ~10 minutes.
- The backend only provides retrieved chunk IDs, not file names/pages. The UI labels them honestly.
- The backend currently has no document listing API, so the UI shows only the most recent upload for the current page session.
- Do not commit credentials or uploaded PDFs.
