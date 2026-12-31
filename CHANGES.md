# Changes on branch `audit/nemotron`

Security / reliability fixes applied to the chatbot repo, compared against the
provided 25-item audit. Branch `audit/nemotron` was created from `main`
(6b00444) and contains only these changes; `main` was not touched.

## Issues fixed

| # | Issue | Fix |
|---|-------|-----|
| 1 | Refresh cookies break on the production split | `auth/cookies.py`: `SameSite=None; Secure` for `staging`/`production`, `SameSite=lax` for `local`. Added an httpOnly `access_token` cookie (path `/`). |
| 2 | No `.gitignore` | Added root, `backend/app/.gitignore`, and `frontend/Chatbot/.gitignore` (`.env`, `.venv`, `node_modules`, logs, etc.). |
| 3 | Document indexing stuck in `processing` | `services/documents.py` + `main.py`: startup recovery marks documents abandoned in `processing` (older than 10 min) as `failed` with a generic message so users can re-upload. Note: no distributed queue/retry was added; that is a larger architectural change. |
| 4 | Jira approval can create duplicate issues | `api/routes/admin.py` + `services/jira.py`: row lock released before the Jira HTTP call; a dedup key is embedded in the issue description and looked up before creating; Jira failure reverts the ticket to `pending`; startup recovers stale `processing` tickets. |
| 5 | Client disconnect drops the whole turn | `services/graph/runner.py`: when the graph completes, `persist_turn` runs even if the client disconnected; partial (incomplete) streams are not persisted. README updated. |
| 6 | Health check only pings Redis | `api/routes/health.py`: probes Redis, Postgres (`SELECT 1`), Pinecone (`has_index`), and Gemini (configured); failures are logged, hits are `debug`. 503 when any check fails. |
| 7 | Access token in `localStorage` | Access token is now an httpOnly cookie set on login/refresh; `auth/service.py` reads it from the `Authorization` header or the `access_token` cookie. Frontend relies on the cookie (`credentials: include`) and no longer stores the token in `localStorage`. README updated. |
| 8 | `/chat`/`/admin` gated by a JS cookie | Documented `proxy.ts` as a best-effort UX redirect; real enforcement stays in `useAuth` + the API. Code comments + frontend README updated. |
| 9 | Login brute-force; register email oracle | `auth/router.py`: IP rate limit on `/auth/login`; `/auth/register` rate-limits *before* the email-existence check and releases the slot on failure. New `LOGIN_RATE_LIMIT_SECONDS` setting. |
| 10 | Upload validation accepts spoofed type/extension | `services/documents.py`: require both content type *and* extension to be valid, plus magic-byte verification (`%PDF` / UTF-8) on the file bytes. |
| 11 | Chat input unbounded; full request logged | `schemas/chat.py`: `message` capped at `max_length=4000`. `streamchat.py`: logs conversation id + message length only, not the message text. |
| 12 | Failed document errors returned raw | `services/documents.py`: stores a generic "Indexing failed..." message; real exception text is logged server-side only. |
| 13 | JWT secret no min length; CORS empty default | `core/config.py`: `JWT_SECRET_KEY` requires `min_length=32`; `CORS_ORIGINS` defaults to `["http://localhost:3000"]`. |
| 14 | Redis/Postgres writes not atomic | `services/streaming.py`: `persist_turn` writes Postgres first (source of truth), then Redis best-effort; a Redis failure no longer loses the durable record. |
| 15 | Regex classifier steals routes | `services/graph/classifier.py`: document-RAG is checked before bug keywords when documents exist; removed over-broad `error`/`issue`/`degrees`/`brain` patterns from bug/weather. |
| 16 | RAG filtering documented but disabled | `services/rag.py`: enabled the `RAG_RELEVANCE_THRESHOLD` filter; added an explicit injection delimiter in `build_grounded_prompt`. |
| 17 | Pinecone metadata limits; index on boot | `services/vector_store.py`: metadata text fields truncated to stay under Pinecone limits; index cloud/region now configurable (`PINECONE_CLOUD`, `PINECONE_REGION`). |
| 18 | No chat rate limit | `api/routes/streamchat.py`: per-user Redis rate limit on `POST /chat` (`CHAT_RATE_LIMIT_SECONDS`, default 60s); 429 when exceeded. |
| 19 | No conversation pagination or delete | `api/routes/conversations.py` + services: `limit`/`offset` on list endpoints; new `DELETE /conversations/{id}` (cascades messages/documents/vector chunks). Frontend: delete button in the conversation list. |
| 20 | Settings require full prod secret set to migrate/boot | `core/config.py`: non-DB secrets (Gemini, Cohere, Jira, Pinecone, admin email/password) now have empty defaults so `alembic upgrade head` works with just Postgres/Redis/JWT. Pinecone init is best-effort at boot. Backend README env sample now includes `ADMIN_EMAIL`/`ADMIN_PASSWORD`. |
| 21 | Docker images run as root / ship dev layout | `backend/Dockerfile`: non-root `appuser`, no build-time model download (unauthenticated, no checksum), logs dir owned by appuser. `frontend/Chatbot/Dockerfile`: Next.js standalone output, `node` user, `node server.js`. `next.config.ts`: `output: "standalone"`. |
| 22 | Runtime model download is unauthenticated supply chain | `services/embeddings.py`: rejects Git LFS pointers and undersized/truncated downloads; load fails closed on corrupt files. Added a TODO to pin SHA-256 hashes. |
| 23 | Dead seed code and stubs | Removed dead `seed_users` (async-session misuse, nonexistent `username`, shared dummy password), empty `repositories/` and `utils/` packages, and redundant `requirements.txt`. |
| 24 | Email matching case-sensitive | `services/user.py` + `auth/service.py`: emails normalized to lowercase on register/login; lookup is case-insensitive. |
| 25 | README/Compose docs don't match repo | Root + backend READMEs: `dockerfile` → `Dockerfile`. Compose comment: no longer points to missing `render.yaml`. `VECTOR_STORE_PROVIDER` now defaults to `pinecone` in code (docs already said optional). |

## Issues skipped

None. Every audit item was addressed; items 3 and 8 are partial/documented (see notes above).

## Verification

- Backend: every edited Python file passes `ast.parse` syntax check.
- Backend: imported `core.config`, `auth.{cookies,router,service}`, `services.{user,message,conversation,jira}`, `schemas.*`, `core.errors` successfully in a temporary venv; verified `Settings()` loads with defaults, rejects a short `JWT_SECRET_KEY`, and that cookies emit `SameSite=None; Secure` in production and `SameSite=lax` locally.
- Frontend: `npm install` + `npx tsc --noEmit` passes with no errors.
- Could not run the full test stack (Postgres/Redis/Pinecone/Gemini not available in this environment, and the repo's Python deps target Python 3.14 while this shell is 3.15, so `uv sync` stops at `onnxruntime`). Changes are review-verified and import-verified where dependencies allow.
