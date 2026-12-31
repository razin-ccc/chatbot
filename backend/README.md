# Chatbot Backend

FastAPI service for the chatbot: JWT authentication with RBAC, Postgres-backed conversations, Redis hot context, **LangGraph intelligent routing** (chat / RAG / weather / bug report), conversation-scoped document RAG (**Pinecone** + embeddings + Cohere rerank), **Jira admin queue**, SMTP notifications, and Server-Sent Events (SSE) streaming.

The runnable application lives in [`app/`](./app/).

## Prerequisites

- **Python** 3.14+ (see `app/pyproject.toml`)
- **[uv](https://docs.astral.sh/uv/)** recommended for dependency management, or **pip** with a virtual environment
- **PostgreSQL**
- **Redis**
- **Google Gemini API key**
- **Cohere API key**
- **Jira Cloud** credentials (domain, email, API token, project key)
- **Embedding model** — local BGE-small ONNX model weights placed at `backend/app/models/onnx/baai-bge-small` (must contain checksum-verified `model.onnx` and `tokenizer.json`; runtime downloads are disabled by default via `ALLOW_RUNTIME_MODEL_DOWNLOAD=false`)
- **Pinecone API key** — required for vector storage indexing (`PINECONE_AUTO_CREATE_INDEX=false` by default)

## Install dependencies

Dependencies are declared in [`app/pyproject.toml`](./app/pyproject.toml) and locked in [`app/uv.lock`](./app/uv.lock). Run all commands from `backend/app/`.

### Option A — uv (recommended)

```bash
cd app
uv sync
```

Or run tools through uv without activating:

```bash
uv run alembic upgrade head
uv run fastapi dev main.py
```

### Option B — pip

```bash
cd app
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -e .
```

## Quick start

### 1. Environment

Create `app/.env` (loaded relative to `app/core/config.py`):

```env
# Auth (JWT_SECRET_KEY must be >= 32 characters to serve API traffic)
JWT_SECRET_KEY=change-me-to-a-long-random-secret-32chars

# Gemini
GEMINI_API=your-gemini-api-key

# Cohere (RAG reranking)
COHERE_API_KEY=your-cohere-api-key

# Redis
REDIS_URL=redis://localhost:6379/0

# Postgres
POSTGRESQL_USERNAME=postgres
POSTGRESQL_PASSWORD=postgres
POSTGRESQL_SERVER=localhost
POSTGRESQL_PORT=5432
POSTGRESQL_DATABASE=chatbot

# CORS (JSON array for pydantic-settings; defaults to localhost:3000 & 127.0.0.1:3000 when ENVIRONMENT=local)
CORS_ORIGINS=["http://localhost:3000"]

# Jira (optional at boot; required when approving tickets)
JIRA_DOMAIN=https://your-org.atlassian.net
JIRA_EMAIL=you@example.com
JIRA_API_TOKEN=your-jira-api-token
JIRA_PROJECT_KEY=PROJ
JIRA_ISSUE_TYPE=Bug

# Rate limits
BUG_REPORT_RATE_LIMIT_SECONDS=300
LOGIN_RATE_LIMIT_MAX_ATTEMPTS=5
LOGIN_IP_RATE_LIMIT_MAX_ATTEMPTS=20
LOGIN_RATE_LIMIT_WINDOW_SECONDS=300
CHAT_RATE_LIMIT_MAX_REQUESTS=30
CHAT_RATE_LIMIT_WINDOW_SECONDS=60

# SMTP (optional — emails skipped when credentials empty)
SMTP_SERVER=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=
SMTP_PASSWORD=

# RAG / Pinecone
VECTOR_STORE_PROVIDER=pinecone
PINECONE_API=your-pinecone-api-key
PINECONE_INDEX_NAME=documents
PINECONE_AUTO_CREATE_INDEX=false
PINECONE_CLOUD=aws
PINECONE_REGION=us-east-1
RAG_INITIAL_TOP_K=20
RAG_TOP_K=5
RAG_RELEVANCE_THRESHOLD=0.4

# Seed script optional initial admin user
ADMIN_EMAIL=
ADMIN_PASSWORD=

# Optional
DOMAIN=localhost
ENVIRONMENT=local
ALLOW_PUBLIC_REGISTRATION=true
ALLOW_RUNTIME_MODEL_DOWNLOAD=false
```

### 2. Database migrations

```bash
cd app
alembic upgrade head
```

Migration order:

| Revision | Creates / changes |
|----------|-------------------|
| `c4cd36485924` | `users`, `conversations` |
| `6090023d1049` | `session` (refresh token store) |
| `a1b2c3d4e5f6` | `messages` |
| `af7d28136461` | `roles`, `permissions`, join tables |
| `b7c8d9e0f1a2` | `documents` |
| `d8e9f0a1b2c3` | `documents.conversation_id` (FK, scoped RAG) |
| `9db8d2a36591` | `pending_jira_tickets` |
| `e2f4a6b8c0d1` | `conversation_id`, `jira_key`, `approved_by`, `approved_at` on pending tickets |
| `f1a2b3c4d5e6` | `conversations` summary columns, `document_parent_chunks` table, `ix_users_email_lower` index |

`alembic upgrade head` only requires Postgres settings (`POSTGRESQL_*` or `DATABASE_URL`) and does not require Gemini, Cohere, Pinecone, Jira, or admin credentials.

### 3. Seed roles and permissions

```bash
python seed.py
```

Creates the `admin` role (includes `ticket:manage`) and `users` role with scoped permissions, and optionally seeds an admin account when `ADMIN_EMAIL` and `ADMIN_PASSWORD` are set.

### 4. Start the server

```bash
uv run fastapi dev main.py
```

Default URL: [http://localhost:8000](http://localhost:8000)

- Interactive API docs: [http://localhost:8000/docs](http://localhost:8000/docs)

The API server validates `JWT_SECRET_KEY`, `GEMINI_API`, `COHERE_API_KEY`, `PINECONE_API`, Redis connectivity, checksum-verified ONNX model artifacts, and Pinecone index availability on startup.

### Docker

```bash
cd backend
docker build -f Dockerfile -t chatbot-api .
docker run -p 8000:8000 --env-file app/.env chatbot-api
```

The multi-stage image uses Python 3.14-slim, installs dependencies with uv, verifies ONNX weights against pinned SHA-256 digests, and runs `uvicorn main:app` as a non-root `app` user on port 8000.

## Features

- **LangGraph orchestrator** — Single `POST /chat` entry point; classifier routes to chat, RAG, weather, or bug_report nodes.
- **JWT auth** — Short-lived access tokens (15 min) and refresh tokens (7 days) with rotation on `/auth/refresh`.
- **httpOnly refresh cookies** — Refresh token stored in `HttpOnly` cookie (`SameSite=None; Secure` in staging/production for cross-site split deployments, `SameSite=Lax` locally); access token kept in browser memory only.
- **Case-insensitive emails & rate limits** — Emails normalized on register/login; `/auth/register` runs IP rate limit first with generic conflict responses; `/auth/login` rate-limits by IP and email; `/chat` rate-limits per user.
- **RBAC** — Roles and permissions tables; OAuth2 scopes enforced per endpoint (`ai:chat`, `ticket:manage`, etc.).
- **Refresh session store** — Refresh tokens hashed (SHA-256) in Postgres; old session deleted on rotation.
- **Conversation CRUD & pagination** — List (paginated), get, create, rename (`PATCH`), and delete (`DELETE`, cleaning up vectors and cache) with ownership checks.
- **Dual memory** — Postgres stores durable messages plus `context_summary` and `summarized_count`; Redis caches hot history atomically via pipelines and rehydrates deterministically on cold cache.
- **Unified context compaction** — `compact_history` enforces token budget and `MAX_REDIS_MESSAGES`; evicted turns are summarized before removal.
- **SSE streaming** — Custom LangGraph stream events mapped to `text/event-stream` chunks; background turn task ensures `persist_turn` completes even on client disconnect.
- **Conversation-scoped RAG** — Strict PDF/TXT upload validation (matching extension, MIME type, and file bytes), durable Redis indexing queue with retries and startup recovery, Postgres parent chunk storage, Cohere reranking with `RAG_RELEVANCE_THRESHOLD` filtering, and XML-delimited grounded prompts.
- **Pinecone vector store** — `VectorStoreService` implemented via `PineconeVectorStoreService` with per-user tenant isolation namespace and bounded metadata size.
- **Weather tool** — Open-Meteo geocoding + forecast, city extraction from user message.
- **Bug report pipeline** — Gemini extracts ticket fields; pending row in Postgres; admin approve/reject with idempotent Jira creation + email.
- **Rate limiting** — Redis-backed limits for registration, login, chat, and bug reports.
- **Structured errors** — Application exceptions return `{ success: false, error: { code, message } }`.

## Architecture

```mermaid
flowchart TB
  subgraph clients [Clients]
    FE[Next.js Frontend]
  end

  subgraph fastapi [FastAPI app]
    AuthR["/auth/*"]
    ConvR["/conversations/*"]
    DocsR["/conversations/{id}/documents/*"]
    ChatR["POST /chat SSE"]
    AdminR["/admin/*"]
    HealthR["/health/"]
  end

  subgraph graph [LangGraph services/graph]
    Runner[runner.py]
    Builder[graph.py]
    CLS[classifier]
    ChatN[chat node]
    ResN[researcher]
    WriN[writer]
    WthN[weather]
    BugN[bug_report]
  end

  subgraph services [Supporting services]
    UserSvc[user]
    ConvSvc[conversation]
    MsgSvc[message]
    DocSvc[documents]
    MemSvc[RedisMemoryService]
    RagSvc[rag]
    BudgetSvc[context_budget]
    StreamSvc[streaming persist_turn]
    JiraSvc[jira]
    EmailSvc[email SMTP]
    Gemini[Gemini]
    Embed[EmbeddingService]
    Vector["VectorStoreService\n(Pinecone)"]
    Rerank[RerankerService]
    WeatherSvc[weather Open-Meteo]
  end

  subgraph storage [Storage]
    PG[(PostgreSQL)]
    Redis[(Redis)]
    VectorDB["Pinecone"]
  end

  FE --> AuthR
  FE --> ConvR
  FE --> DocsR
  FE --> ChatR
  FE --> AdminR

  ChatR --> Runner
  Runner --> Builder
  Builder --> CLS
  CLS --> ChatN
  CLS --> ResN
  CLS --> WthN
  CLS --> BugN
  ResN --> WriN

  AuthR --> UserSvc
  ConvR --> ConvSvc
  DocsR --> DocSvc
  AdminR --> JiraSvc
  AdminR --> EmailSvc
  Runner --> MemSvc
  Runner --> StreamSvc
  BugN --> PG

  ChatN --> Gemini
  WriN --> Gemini
  WthN --> WeatherSvc
  WthN --> Gemini
  BugN --> Gemini
  ResN --> RagSvc
  RagSvc --> Embed
  RagSvc --> Vector
  RagSvc --> Rerank

  MemSvc --> Redis
  MsgSvc --> PG
  ConvSvc --> PG
  DocSvc --> PG
  Vector --> VectorDB
  UserSvc --> PG
  AdminR --> PG
```

## LangGraph design

### State (`services/graph/state.py`)

`AgentState` is a `TypedDict` passed between nodes:

| Field | Purpose |
|-------|---------|
| `user_id`, `conversation_id` | Ownership and scoping |
| `user_message` | Current user prompt |
| `has_documents`, `document_ids`, `document_filenames` | RAG availability for classifier and researcher |
| `history`, `context_summary` | Redis-backed conversation context |
| `route`, `route_reason` | Classifier output |
| `grounded_prompt`, `sources` | Researcher output for writer |
| `final_response` | Node completion (internal) |

### Graph topology (`services/graph/graph.py`)

```mermaid
flowchart LR
    START((START)) --> classifier
    classifier -->|chat| chat_node[chat]
    classifier -->|rag| researcher
    classifier -->|weather| weather_node[weather]
    classifier -->|bug_report| bug_node[bug_report]
    researcher --> writer
    chat_node --> END((END))
    writer --> END
    weather_node --> END
    bug_node --> END
```

Compiled at startup: `app.state.agent_graph = graph_builder()` in `main.py`.

### Classifier (`services/graph/classifier.py`)

1. **High-precision rule fast path** — Multi-word phrases in `WEATHER_PATTERNS`, `BUG_PATTERNS`, and `RAG_PATTERNS` (only when `has_documents`). Conflicting multi-category matches fall back to the LLM.
2. **LLM fallback** — `gemini.classify_json()` with `RouteDecision` schema (`route`, `reason`), guided to prefer `rag` when uploaded documents exist and questions reference document topics/issues.
3. **Guards** — `rag` downgraded to `chat` when no indexed documents exist.

### Nodes

| Node | File | Behavior |
|------|------|----------|
| **chat** | `nodes/chat.py` | `apply_token_budget` → stream `gemini.chat()` → emit `token` + `done` |
| **researcher** | `nodes/rag.py` | `retrieve_context` (embed, vector store, Cohere rerank, threshold filter, Postgres parent hydration) → `build_grounded_prompt` + `sources` |
| **writer** | `nodes/rag.py` | Stream grounded prompt via Gemini → emit `sources` then `done` |
| **weather** | `nodes/weather.py` | Extract city → `fetch_open_meteo` → stream Gemini answer grounded on API data |
| **bug_report** | `nodes/bug_report.py` | Rate-limit check → Gemini extracts title/description → insert `pending_jira_tickets` → stream confirmation |

Nodes use `get_stream_writer()` to emit custom events consumed by `runner.py`.

### Runner (`services/graph/runner.py`)

`run_graph_stream()` is the SSE generator for `POST /chat`:

1. **`prepare_context()`** — Load indexed documents for the conversation; hydrate Redis history + summary.
2. **Background turn task (`_execute_turn_and_persist`)** — Runs `agent_graph.astream(initial_state, config, stream_mode="custom")` and pushes SSE chunks to an `asyncio.Queue`.
3. **Map events to SSE:**
   - `token` → incremental `ChatStreamDelta.content`
   - `sources` → buffer for final chunk
   - `done` → capture `prepared_messages` and `context_summary` for persistence
4. **Final chunk** — `{ finishReason: "STOP", sources? }`
5. **`persist_turn()`** — Always runs inside the background turn task (even if the client disconnects mid-stream or refreshes), writing Postgres first and then updating Redis atomically.

## API flows

### Unified chat (`POST /chat`)

```mermaid
sequenceDiagram
  participant C as Client
  participant R as streamchat.py
  participant Run as runner.py
  participant G as LangGraph
  participant PG as Postgres
  participant RD as Redis

  C->>R: POST /chat { message, conversationId }
  R->>RD: consume_rate_limit_quota(chat)
  R->>PG: get_user_conversation (ownership)
  R->>Run: run_graph_stream()
  Run->>PG: list_conversation_documents (indexed)
  Run->>RD: get_conversation_state
  Run->>G: astream(custom)
  G->>G: classifier → node chain
  loop SSE
    G-->>Run: token events
    Run-->>C: data: { success, data: { content } }
    Note over Run: client disconnect stops HTTP stream only; turn task finishes & persists
  end
  Run-->>C: data: { finishReason: STOP, sources? }
  Run->>PG: save_turn (messages + summary metadata)
  Run->>RD: set_conversation_state (atomic pipeline)
```

### Bug report path (when classifier routes `bug_report`)

```mermaid
sequenceDiagram
  participant G as LangGraph
  participant Bug as bug_report node
  participant RD as Redis
  participant Gem as Gemini
  participant PG as PostgreSQL

  G->>Bug: state with history + summary
  Bug->>RD: try_acquire_rate_limit(bug_report)
  alt Rate limited
    Bug-->>G: token (wait message) + done
  else Allowed
    Bug->>Gem: classify_json(title, description)
    Bug->>PG: INSERT pending_jira_tickets
    Bug-->>G: token (confirmation) + done
  end
```

### Admin approve/reject (`/admin/*`)

```mermaid
sequenceDiagram
  participant A as Admin client
  participant API as admin.py
  participant RD as Redis
  participant PG as PostgreSQL
  participant J as Jira API
  participant E as SMTP

  A->>API: GET /admin/pending-tickets?limit=50&offset=0
  API->>PG: SELECT status=pending
  API-->>A: ticket list

  A->>API: POST /admin/approve-ticket/{id}
  API->>RD: acquire_lock(approve_ticket)
  API->>PG: SELECT FOR UPDATE → commit status=processing (lock released)
  API->>J: find_jira_issue_by_ticket_id() / create_jira_issue()
  API->>PG: SELECT FOR UPDATE → commit status=approved, jira_key set
  API->>E: send_approval_email()
  API-->>A: AdminActionResponse + jira_key
```

Approval uses a short-lived Redis lock plus a committed `processing` state (no DB row lock held during Jira HTTP calls) and JQL label lookup (`chatbot-ticket-{ticket_id}`) before creating a Jira issue, preventing duplicates even across crashes or retries. Rejection sets `status=rejected` and sends `send_rejection_email()`.

### RAG path (when classifier routes `rag`)

```mermaid
sequenceDiagram
  participant G as LangGraph
  participant Res as researcher
  participant E as EmbeddingService
  participant V as Vector store
  participant Co as Cohere Rerank
  participant PG as Postgres
  participant Wri as writer
  participant Gem as Gemini

  G->>Res: state with document_ids
  Res->>E: embed_query(message)
  Res->>V: query(user_id, embedding, document_ids)
  Res->>Co: rerank(query, chunks)
  Res->>Res: filter >= RAG_RELEVANCE_THRESHOLD & dedupe
  Res->>PG: hydrate document_parent_chunks
  Res->>Res: build_grounded_prompt (XML delimiters) + sources
  Res->>Wri: grounded_prompt, sources
  Wri->>Gem: stream chat(grounded_prompt)
  loop tokens
    Gem-->>Wri: chunk
    Wri-->>G: event token
  end
  Wri-->>G: event sources + done
```

**Document scope:** `prepare_context()` loads all `indexed` documents for the conversation. The classifier and researcher use that list; the client does not pass `documentIds` on `/chat`.

### Weather path (when classifier routes `weather`)

1. Extract city from message via regex (`_extract_city`).
2. If missing → stream clarification prompt (no external API call).
3. `fetch_open_meteo(city)` — geocode then forecast via Open-Meteo.
4. Build a prompt with raw weather JSON; stream friendly Gemini reply.

### Document upload (queued indexing)

```mermaid
sequenceDiagram
  participant C as Client
  participant R as documents.py
  participant PG as Postgres
  participant RD as Redis queue
  participant W as Document worker
  participant E as EmbeddingService
  participant V as Vector store

  C->>R: POST /conversations/{id}/documents/upload (multipart)
  R->>R: save_uploaded_file_to_staging (ext + MIME + magic bytes)
  R->>PG: create_document_record (status: processing)
  R->>RD: enqueue_document_job (doc_ingest:queue)
  R-->>C: 202 DocumentResponse
  W->>RD: pop_document_job (BLMOVE → doc_ingest:processing)
  W->>W: extract PDF/TXT → chunk → embed
  W->>V: add_chunks (bounded child metadata)
  W->>PG: save document_parent_chunks & status → indexed (or sanitized failed)
  W->>RD: ack_document_job
```

## API reference

Unless noted, endpoints require `Authorization: Bearer <access_token>`.

### Health

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health/` | Checks Redis, Postgres, Pinecone, and Gemini; returns 503 if any check fails |

### Auth (`/auth`)

| Method | Path | Request body / form | Response |
|--------|------|---------------------|----------|
| GET | `/me` | — | `UserMeResponse` (id, email, permissions) |
| POST | `/register` | `{ email, password }` (min 8; IP rate-limited first) | `UserResponse` (201) |
| POST | `/login` | OAuth2 form: `username`, `password` (IP & email rate-limited) | `Token` + refresh cookie |
| POST | `/refresh` | Refresh cookie | Rotated `Token` + new cookie |
| POST | `/logout` | Bearer + refresh cookie | `{ message }` |
| POST | `/clear-session` | Refresh cookie (optional) | Clears cookies |

### Conversations

| Method | Path | Description |
|--------|------|-------------|
| GET | `/conversations` | List conversations (`limit=50`, `offset=0`, newest first) |
| POST | `/conversations` | Create conversation `{ title? }` |
| GET | `/conversations/{conversation_id}` | Get one conversation (ownership check) |
| PATCH | `/conversations/{conversation_id}` | Rename conversation `{ title }` |
| DELETE | `/conversations/{conversation_id}` | Delete conversation, Pinecone vectors, staged files, and Redis state |
| GET | `/conversations/{conversation_id}/messages` | Message history (`limit=100`, `offset=0`, ordered by `created_at`) |

### Documents (conversation-scoped)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/conversations/{conversation_id}/documents` | List documents in this conversation |
| POST | `/conversations/{conversation_id}/documents/upload` | Upload PDF/TXT (202, async index) |
| DELETE | `/conversations/{conversation_id}/documents/{document_id}` | Delete document + vector chunks |

**Document response:**

```json
{
  "id": "...",
  "conversationId": "...",
  "filename": "report.pdf",
  "content_type": "application/pdf",
  "size_bytes": 1048576,
  "status": "indexed",
  "chunkCount": 42,
  "errorMessage": null,
  "created_at": "2026-06-11T12:00:00Z",
  "updated_at": "2026-06-11T12:00:05Z"
}
```

`status`: `processing` | `indexed` | `failed`

### Chat (SSE) — primary endpoint

| Method | Path | Content-Type | Description |
|--------|------|--------------|-------------|
| POST | `/chat` | `text/event-stream` | LangGraph-routed streaming reply (user rate-limited; max 10,000 chars) |

**Request body:**

```json
{
  "message": "Tell me a short story.",
  "conversationId": "550e8400-e29b-41d4-a716-446655440000"
}
```

Requires OAuth2 scope `ai:chat`.

### Admin (`/admin`)

Requires OAuth2 scope `ticket:manage`.

| Method | Path | Description |
|--------|------|-------------|
| GET | `/admin/pending-tickets` | List tickets with `status=pending` (`limit=50`, `offset=0`) |
| POST | `/admin/approve-ticket/{ticket_id}` | Create Jira issue, set `approved`, email user |
| POST | `/admin/reject-ticket/{ticket_id}` | Set `rejected`, email user |

**Pending ticket response:**

```json
{
  "id": "...",
  "user_id": "...",
  "user_email": "user@example.com",
  "title": "Upload button not working",
  "description": "Steps to reproduce…",
  "status": "pending",
  "created_at": "2026-06-11T12:00:00Z"
}
```

**Admin action response:**

```json
{
  "success": true,
  "message": "Ticket successfully approved and Jira issue created.",
  "jira_key": "PROJ-123"
}
```

### SSE event shape

Streaming chunk:

```json
{ "success": true, "data": { "content": "partial text", "finishReason": null } }
```

Final chunk (chat / weather / bug report):

```json
{ "success": true, "data": { "content": "", "finishReason": "STOP" } }
```

Final chunk (RAG — includes citations):

```json
{
  "success": true,
  "data": {
    "content": "",
    "finishReason": "STOP",
    "sources": [
      {
        "documentId": "...",
        "filename": "report.pdf",
        "page": 3,
        "chunkIndex": 12,
        "snippet": "...",
        "score": 0.82
      }
    ]
  }
}
```

Error chunk:

```json
{
  "success": false,
  "error": {
    "code": "STREAM_GENERATION_FAILED",
    "message": "Failed to generate a response. Please try again."
  }
}
```

## Database schema

```mermaid
erDiagram
  users ||--o{ conversations : owns
  users ||--o{ session : has
  users ||--o{ documents : uploads
  users ||--o{ pending_jira_tickets : submits
  conversations ||--o{ messages : contains
  conversations ||--o{ documents : has
  conversations ||--o{ pending_jira_tickets : references
  users ||--o{ pending_jira_tickets : approves

  users {
    uuid id PK
    string email UK
    string password
    bool is_active
    timestamptz created_at
  }

  conversations {
    uuid id PK
    uuid user_id FK
    string title
    timestamptz created_at
  }

  messages {
    uuid id PK
    uuid conversation_id FK
    string role
    text content
    timestamptz created_at
  }

  documents {
    uuid id PK
    uuid user_id FK
    uuid conversation_id FK
    string filename
    string content_type
    int size_bytes
    string status
    int chunk_count
    text error_message
    timestamptz created_at
    timestamptz updated_at
  }

  pending_jira_tickets {
    uuid id PK
    uuid user_id FK
    uuid conversation_id FK
    string title
    text description
    string status
    string jira_key
    uuid approved_by FK
    timestamptz approved_at
    timestamptz created_at
  }

  session {
    uuid id PK
    uuid user_id FK
    text refresh_token UK
    timestamptz created_at
    timestamptz expires_at
  }
```

- Passwords: bcrypt via `auth.security`.
- Refresh tokens in DB: SHA-256 hex digest, not the raw JWT.
- Deleting a conversation cascades to its messages and documents; `conversation_id` on tickets is `SET NULL`.
- Ticket `status`: `pending` | `processing` | `approved` | `rejected`

## Redis key format

| Key | Type | Purpose |
|-----|------|---------|
| `chat:user:{user_id}:conversation:{conversation_id}` | List | Compacted JSON message turns (max `MAX_REDIS_MESSAGES`) |
| `chat:user:{user_id}:conversation:{conversation_id}:summary` | String | Rolling summary from evicted turns |
| `rate_limit:bug_report:{user_id}` | String | Bug-report submission cooldown (TTL = `BUG_REPORT_RATE_LIMIT_SECONDS`) |

TTL: 86400 seconds (24 hours) on conversation keys; summary TTL refreshed on `set_conversation_state`.

**Hydration:** `get_conversation_state(db=..., gemini=...)` loads from Postgres when the history list is empty, runs `compact_history`, then writes via `set_conversation_state`.

## Project structure

```
backend/
├── Dockerfile                # Multi-stage non-root Python 3.14 image
└── app/
    ├── main.py                 # FastAPI app, lifespan, CORS, agent_graph init
    ├── alembic.ini
    ├── alembic/versions/       # Schema migrations
    ├── api/routes/
    │   ├── health.py
    │   ├── conversations.py
    │   ├── streamchat.py       # POST /chat SSE → run_graph_stream
    │   ├── documents.py        # Conversation-scoped document routes
    │   └── admin.py            # Pending ticket queue + approve/reject
    ├── auth/                   # JWT, bcrypt, refresh cookies, RBAC
    ├── core/                   # config, database, errors, logging
    ├── schemas/
    │   ├── models.py           # SQLAlchemy ORM (User, Document, PendingJiraTicket)
    │   ├── schema.py           # Conversation/message/admin Pydantic models
    │   ├── chat.py             # ChatRequest, SSE schemas
    │   └── rag.py              # DocumentResponse, sources
    └── services/
        ├── gemini.py           # Streaming chat + classify_json
        ├── memory.py           # Redis context + summary + rate limits
        ├── streaming.py        # persist_turn (compact + Redis + Postgres)
        ├── context_budget.py   # compact_history + apply_token_budget
        ├── conversation.py
        ├── message.py
        ├── user.py
        ├── documents.py        # Upload, extract, chunk, index
        ├── embeddings.py       # BGE query/document embeddings
        ├── rag.py              # retrieve_context, grounded prompt, sources
        ├── reranker.py         # Cohere AsyncClient rerank
        ├── weather.py          # Open-Meteo geocoding + forecast
        ├── jira.py             # Jira Cloud REST issue creation
        ├── email.py            # SMTP approval/rejection notifications
        ├── vector_store.py     # VectorStoreService ABC and Pinecone
        └── graph/
            ├── graph.py        # StateGraph builder + compile
            ├── state.py        # AgentState TypedDict
            ├── classifier.py   # Rule + LLM routing (4 routes)
            ├── runner.py       # prepare_context + SSE bridge
            ├── visualize.py    # Optional graph PNG export
            └── nodes/
                ├── chat.py
                ├── rag.py      # researcher + writer
                ├── weather.py
                └── bug_report.py
```

## Key modules

### `main.py` lifespan

On startup:

1. Validate required runtime settings (`JWT_SECRET_KEY`, `GEMINI_API`, `COHERE_API_KEY`, `PINECONE_API`, and `CORS_ORIGINS` outside `local`).
2. Connect `RedisMemoryService` and ping Redis.
3. Initialize `Gemini`, `EmbeddingService` (verifying ONNX SHA-256 checksums), and `RerankerService`.
4. Initialize vector store using `PineconeVectorStoreService()` and run `await initialize()` (verifies index exists, or creates if `PINECONE_AUTO_CREATE_INDEX=true`).
5. Compile LangGraph: `app.state.agent_graph = graph_builder()`.
6. Recover stale `processing` documents (`recover_stale_documents`) and start the Redis-backed `run_document_worker` task.

On shutdown: stop the document worker cleanly, wait briefly for active streaming turn tasks to finish persisting, and close Pinecone, Cohere, and Redis clients.

### `VectorStoreService` (`vector_store.py`)

Shared ABC consumed by `documents.py` and `rag.py`:

| Method | Purpose |
|--------|---------|
| `add_chunks` | Upsert embedded child chunks with bounded metadata |
| `query` | Similarity search scoped by `user_id` and optional `document_ids` |
| `delete_document` | Remove all vectors for a document |
| `health_check` | Verify Pinecone index connectivity |

**`PineconeVectorStoreService`** — Native `AsyncPinecone` client. Index creation on boot is disabled by default (`PINECONE_AUTO_CREATE_INDEX=false`); when enabled, uses `PINECONE_CLOUD` and `PINECONE_REGION`. Vectors are namespaced by `str(user_id)`; `document_id` filters scope queries to a conversation's documents. Child chunk metadata is size-capped well under Pinecone's 40KB limit while full parent chunks live in Postgres `document_parent_chunks`. Requires `await close()` on shutdown to release the aiohttp pool.

### `create_jira_issue` (`jira.py`)

Creates a Jira Cloud issue via REST API v3 with Atlassian Document Format body. Includes `user_id` and `conversation_id` in the description for traceability. Returns the issue key (e.g. `PROJ-123`).

### `send_approval_email` / `send_rejection_email` (`email.py`)

Async wrappers around synchronous SMTP (`smtplib`). Skips sending when `SMTP_USERNAME` or `SMTP_PASSWORD` is empty. Approval emails include a browse link built by `build_jira_browse_url()`.

### `bug_report` node (`nodes/bug_report.py`)

1. Acquire Redis rate-limit slot (`try_acquire_rate_limit`).
2. Build context from summary + recent turns + latest message.
3. Gemini `classify_json` → `BugReportInfo` (title, description).
4. Insert `PendingJiraTicket` with `status=pending`.
5. Stream confirmation tokens; release rate limit on extraction failure.

### `retrieve_context` (`rag.py`)

1. Short-circuit on empty `document_ids`.
2. Embed the user query; query the active vector store with `RAG_INITIAL_TOP_K`.
3. Rerank chunk texts with Cohere `rerank-english-v3.0`.
4. Filter results below `RAG_RELEVANCE_THRESHOLD`.
5. Deduplicate by parent chunk up to `RAG_TOP_K` and hydrate full parent text from Postgres `document_parent_chunks`.

### `persist_turn` (`streaming.py`)

After a stream generates content (runs in the background turn task even if the client disconnects):

1. Build `prepared_messages + [user, model]`.
2. `compact_history` — same engine as read-path budgeting.
3. `save_turn` to Postgres (messages + `context_summary` + `summarized_count`).
4. `set_conversation_state` to Redis via an atomic pipeline (invalidates cache if Redis write fails).

Stores the **raw** user message, not grounded prompts.

### `compact_history` / `apply_token_budget` (`context_budget.py`)

Single eviction path used at read time and write time. Triggers when estimated tokens exceed `SUMMARIZE_THRESHOLD` of the input limit, or message count exceeds `MAX_REDIS_MESSAGES`. Evicted pairs are summarized via Gemini. Token estimates use `tiktoken` (`cl100k_base`).

### RBAC and permissions

Seed data defines two roles:

| Role | Key permissions |
|------|-----------------|
| `admin` | All user/conversation/document/AI scopes + `ticket:manage` |
| `users` | Standard chat, document, and conversation scopes |

Permissions are embedded in JWT scopes at login and enforced via `Security(get_current_active_user, scopes=[...])`.

### Error handling

`UserBaseException` subclasses map to consistent JSON:

```json
{
  "success": false,
  "error": {
    "code": "NOT_FOUND",
    "message": "Conversation not found"
  }
}
```

## Environment variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `JWT_SECRET_KEY` | API runtime | `""` | HS256 signing secret (min 32 characters) |
| `GEMINI_API` | API runtime | `""` | Google Gemini API key |
| `COHERE_API_KEY` | API runtime | `""` | Cohere API key for reranking |
| `PINECONE_API` | API runtime | `""` | Pinecone API key |
| `REDIS_URL` | No | `redis://localhost:6379/0` | Redis connection URL |
| `DATABASE_URL` | No | `""` | Optional full Postgres URL (overrides `POSTGRESQL_*`) |
| `POSTGRESQL_USERNAME` | No | `postgres` | Postgres user |
| `POSTGRESQL_PASSWORD` | No | `""` | Postgres password |
| `POSTGRESQL_SERVER` | No | `localhost` | Postgres host |
| `POSTGRESQL_PORT` | No | `5432` | Postgres port |
| `POSTGRESQL_DATABASE` | No | `chatbot` | Postgres database name |
| `CORS_ORIGINS` | Staging/Prod | `["http://localhost:3000","http://127.0.0.1:3000"]` in `local` | Allowed browser origins (JSON list; `*` disallowed) |
| `COOKIE_SAMESITE` | No | `lax` (`local`) / `none` (staging/prod) | Refresh cookie `SameSite` policy |
| `TRUST_PROXY_HEADERS` | No | `false` | Trust `X-Real-IP` / `X-Forwarded-For` behind reverse proxy |
| `JIRA_DOMAIN` | Ticket approval | `""` | Jira Cloud base URL |
| `JIRA_EMAIL` | Ticket approval | `""` | Jira API user email |
| `JIRA_API_TOKEN` | Ticket approval | `""` | Jira API token |
| `JIRA_PROJECT_KEY` | Ticket approval | `""` | Target project key |
| `JIRA_ISSUE_TYPE` | No | `Bug` | Issue type name |
| `ADMIN_EMAIL` | Seed admin | `""` | Optional admin user email for `seed.py` |
| `ADMIN_PASSWORD` | Seed admin | `""` | Optional admin user password for `seed.py` |
| `BUG_REPORT_RATE_LIMIT_SECONDS` | No | `300` | Cooldown between bug reports per user |
| `LOGIN_RATE_LIMIT_MAX_ATTEMPTS` | No | `5` | Failed login attempts per email window |
| `LOGIN_IP_RATE_LIMIT_MAX_ATTEMPTS` | No | `20` | Failed login attempts per IP window |
| `LOGIN_RATE_LIMIT_WINDOW_SECONDS` | No | `300` | Login rate-limit window (seconds) |
| `CHAT_RATE_LIMIT_MAX_REQUESTS` | No | `30` | Max `POST /chat` requests per user window |
| `CHAT_RATE_LIMIT_WINDOW_SECONDS` | No | `60` | Chat rate-limit window (seconds) |
| `MAX_CHAT_MESSAGE_CHARS` | No | `10000` | Max characters allowed in `ChatRequest.message` |
| `SMTP_SERVER` | No | `smtp.gmail.com` | SMTP host |
| `SMTP_PORT` | No | `587` | SMTP port |
| `SMTP_USERNAME` | No | `""` | SMTP auth user (empty = skip email) |
| `SMTP_PASSWORD` | No | `""` | SMTP auth password |
| `ALLOW_PUBLIC_REGISTRATION` | No | `true` | Gate `/auth/register` |
| `VECTOR_STORE_PROVIDER` | No | `pinecone` | Vector store provider (`pinecone`) |
| `PINECONE_INDEX_NAME` | No | `documents` | Pinecone index name |
| `PINECONE_AUTO_CREATE_INDEX` | No | `false` | Create missing Pinecone index at startup |
| `PINECONE_CLOUD` | No | `aws` | Cloud provider when auto-creating index |
| `PINECONE_REGION` | No | `us-east-1` | Region when auto-creating index |
| `ALLOW_RUNTIME_MODEL_DOWNLOAD` | No | `false` | Allow checksum-verified HF download at boot |
| `DOCUMENT_STAGING_DIR` | No | `app/uploads_staging` | Staging directory for queued uploads |
| `DOCUMENT_MAX_RETRIES` | No | `3` | Max indexing retries on transient error |
| `DOCUMENT_STALE_TIMEOUT_SECONDS` | No | `300` | Age threshold for startup recovery |
| `RAG_INITIAL_TOP_K` | No | `20` | Vector candidates before rerank |
| `RAG_TOP_K` | No | `5` | Final chunks after rerank + dedupe |
| `RAG_RELEVANCE_THRESHOLD` | No | `0.4` | Minimum reranker score kept in context |
| `MAX_UPLOAD_BYTES` | No | `10485760` | Max upload size (10 MB) |
| `MAX_REDIS_MESSAGES` | No | `100` | Max messages in Redis working set |
| `MIN_RECENT_TURNS` | No | `4` | Minimum pairs kept during compaction |
| `MODEL_INPUT_TOKEN_LIMIT` | No | `1048576` | Gemini input window |
| `SUMMARIZE_THRESHOLD` | No | `0.8` | Fraction of input limit before eviction |
| `PARENT_CHUNK_SIZE_TOKENS` | No | `2000` | Parent chunk size for RAG |
| `PARENT_CHUNK_OVERLAP_TOKENS` | No | `100` | Parent chunk overlap |

## Tech stack

| Layer | Choice |
|-------|--------|
| Framework | FastAPI |
| Orchestration | LangGraph, LangChain Core |
| ORM | SQLAlchemy 2.x (async) + asyncpg |
| Migrations | Alembic |
| Cache | Redis (`redis.asyncio`) |
| Vector store | Pinecone (serverless), cosine, 384-dim |
| Embeddings | `onnxruntime` + `tokenizers` CPU-only inference (BGE-small ONNX) |
| Reranking | Cohere `rerank-english-v3.0` |
| AI | Google GenAI SDK (`gemini-3.1-flash-lite`) |
| Documents | PyMuPDF for PDF extraction |
| Weather | httpx + Open-Meteo APIs |
| Issue tracking | Jira Cloud REST API v3 |
| Email | smtplib (async via `run_in_threadpool`) |
| Token estimate | tiktoken (`cl100k_base`) |
| Auth | PyJWT + bcrypt + OAuth2 password flow + httpOnly cookies |
| Settings | pydantic-settings |

## Development notes

- **Working directory** — Run `fastapi dev` and `alembic` from `app/`.
- **Logs** — Application logger writes to `app/logs/fastapi.log`.
- **Conversation ownership** — Every conversation, message, and document endpoint validates `user_id`.
- **Scoped RAG** — Vector queries use conversation `document_ids` from `prepare_context()`, not client-supplied IDs on `/chat`.
- **Pinecone namespaces** — One namespace per `user_id`; document scoping uses metadata `document_id` filters.
- **Disconnect-resilient persistence** — `run_graph_stream` runs each turn in a background task so client disconnects or page refreshes do not drop `persist_turn`.
- **RAG sources** — Returned on the final SSE chunk only; not stored on `messages` rows.
- **Jira idempotency** — `approve_ticket` commits `processing` (releasing row locks), acquires a short-lived Redis lock, checks Jira by deterministic label (`chatbot-ticket-{id}`), and records `jira_key`.
- **Email graceful degradation** — Approval/rejection succeeds even when SMTP is unconfigured; response message notes email failure.

## Related documentation

- System overview and cross-stack flows: [`../README.md`](../README.md)
- Frontend client: [`../frontend/README.md`](../frontend/README.md)
