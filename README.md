# Evaluation-Driven RAG Platform

A **multimodal, structure-aware** Retrieval-Augmented Generation (RAG) chatbot
platform with **built-in evaluation** and a centralized **Model Control Plane
(MCP)** that allows or blocks every response based on configurable quality
thresholds.

Documents are indexed as typed nodes — text, **tables**, and **figures** — with
the relationships between them preserved, so a retrieved table arrives with the
caption that names its columns and a question about a chart can be answered from
the chart itself.

```
Ingestion                              Query
  Document                               User Query
    → Structure Extraction                 → (optional) Spell-correct / Rewrite
      (text · tables · figures)            → Query Understanding (modality intent)
    → Vision (figure → description)        → Multimodal Retrieval
    → Typed Nodes                            (text + table + image, fused)
    → Relationship Graph                   → Relationship Expansion
      (caption_of · references                (caption, cross-referenced figure,
       context_of · next/prev)                 framing prose)
    → Multimodal Indexing                  → (optional) Reranking
      (vector · keyword · graph)           → Multimodal Generation
                                             (table markdown + figure IMAGE)
                                           → Evaluation (Ragas-style metrics)
                                           → MCP Decision (allow / block)
                                           → Grounded Answer (or safe fallback)
```

## 📖 Documentation

**New here? Read [`docs/PROJECT_GUIDE.md`](docs/PROJECT_GUIDE.md)** — the single,
complete guide to understanding, running, and extending this project.

Companion docs:
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — design rationale & data model
- [`docs/AUTH_SECURITY.md`](docs/AUTH_SECURITY.md) — sessions, CSRF, roles, tenancy
- [`docs/PRODUCTION.md`](docs/PRODUCTION.md) — production hardening checklist
- [`docs/PRODUCTION_READINESS.md`](docs/PRODUCTION_READINESS.md) — production-readiness review: what was fixed, what is still open
- [`docs/GUARDRAILS.md`](docs/GUARDRAILS.md) — input/context/output guardrails, policy and admin, evaluation and what is not claimed
- [`deploy/README.md`](deploy/README.md) — nginx edge, TLS, Docker deployment
- [`backend/benchmarks/README.md`](backend/benchmarks/README.md) — evaluation datasets and reports
- [`backend/scripts/README.md`](backend/scripts/README.md) — operational, evaluation and diagnostic command-line tools
- Design records ([index](docs/design/README.md)): [`RETRIEVAL_UPGRADE`](docs/design/RETRIEVAL_UPGRADE.md) ·
  [`RETRIEVAL_QUALITY_UPGRADE`](docs/design/RETRIEVAL_QUALITY_UPGRADE.md) ·
  [`QUALITY_UPGRADE`](docs/design/QUALITY_UPGRADE.md) · [`TOKEN_AWARE_PIPELINE`](docs/design/TOKEN_AWARE_PIPELINE.md) ·
  [`COMPRESSION_DECISION`](docs/design/COMPRESSION_DECISION.md) · [`ARCHITECTURE_AUDIT`](docs/design/ARCHITECTURE_AUDIT.md)

## Stack

- **Backend**: FastAPI (Python 3.11)
- **Vector store**: ChromaDB · **Keyword search**: SQLite FTS5 (BM25) · **Graph**: SQLite (`node_relations`)
- **Metadata + traces**: SQLite + JSONL · **Figure assets**: filesystem
- **Telemetry + auth**: SQLAlchemy (SQLite by default, Postgres via one URL) · bcrypt · server-side sessions (HttpOnly cookies + CSRF)
- **Saved chats**: per-user conversation history stored server-side
- **Parsing**: pdfplumber + pypdfium2 (tables, layout, page rendering), python-docx, openpyxl, Pillow
- **LLM / Vision**: pluggable provider (`LLM_PROVIDER`): any OpenAI-compatible endpoint (default; the reference deployment is vLLM serving a vision-capable Gemma) or the Anthropic Messages API
- **Embeddings**: pluggable provider (`EMBEDDING_PROVIDER`): the custom BGE-M3 server (default) or any OpenAI-compatible `/embeddings` endpoint
- **Cache / rate limits**: optional Redis (`REDIS_URL`); without it caching falls back to SQLite and rate limiting to in-process
- **Frontend**: Vue 3 + Pinia + Vue Router + Vite + Chart.js
- **Tests**: pytest (2,200+, fully offline) · Vitest + Vue Test Utils (370+)

## Quick start

```bash
# Backend
cd backend
python -m venv venv && venv\Scripts\activate     # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env                            # macOS/Linux: cp .env.example .env
# edit .env — set LLM_API_KEY, confirm LLM_URL / EMBEDDING_URL, and set JWT_SECRET (see below)
# (optional) docker compose up -d                 # Redis on :6380, then REDIS_URL=redis://127.0.0.1:6380/0 in .env
python scripts/provision_admin.py --email you@company.com --generate   # first administrator
uvicorn app.main:app --reload --reload-dir app --port 8000   # API at http://localhost:8000 (docs at /docs)

# Frontend
cd frontend
npm install
npm run dev                                       # app at http://localhost:5174
```

The dev server (port 5174) proxies `/api` to the backend on **port 8000** (`frontend/vite.config.js`). If
the backend is not running, every `/api` call fails with a 500 from the proxy — start it first. (The Docker
image and `deploy/nginx*.conf` use port 8010 instead — see [`deploy/`](deploy/).)

Sign in at **`/login`** (everyone) — administrators use their own entrance at
**`/admin/login`**. Then: **Collections** → create (private to you by default) + upload a
`.pdf`/`.docx`/`.xlsx`/`.csv`/image/`.txt` → **Chat** → ask. Each chat is saved to your history.
The document row shows how many text passages, tables and
figures were indexed; `GET /api/documents/{id}/nodes` lists them all.

> ⚠️ If this deployment had data indexed before embedding-versioning was added,
> run `python scripts/reindex_embeddings.py` once (from `backend/`) or retrieval
> will return no results. See the
> [project guide](docs/PROJECT_GUIDE.md#10-operational-tasks) for why.

> ⚠️ Documents ingested **before multimodal support** hold text chunks only —
> their tables were flattened and their figures dropped. They keep working, but
> will never return a table or a figure. Bring them into the multimodal index
> without re-uploading (the original files are still in `UPLOAD_DIR`):
> ```bash
> cd backend
> python scripts/reingest_multimodal.py --stats   # what needs it, no work
> python scripts/reingest_multimodal.py           # re-ingest those documents
> ```
> Each figure costs one vision call, so size it with `--collection` first.

> 🔌 **Choosing a model provider.** The defaults match the reference deployment (OpenAI-compatible LLM,
> BGE-M3 embeddings). To switch, set these in `backend/.env`; a value outside the allowed set fails at startup:
>
> | Setting | Values | Also read |
> |---|---|---|
> | `LLM_PROVIDER` | `openai_compatible` (default) · `anthropic` | `LLM_URL`, `LLM_API_KEY`, `LLM_MODEL` · or `ANTHROPIC_API_KEY`, `ANTHROPIC_URL`, `ANTHROPIC_MODEL` |
> | `EMBEDDING_PROVIDER` | `bge_custom` (default) · `openai_compatible` | `EMBEDDING_URL`, `EMBEDDING_MODEL`, `EMBEDDING_DIM` · and `EMBEDDING_API_KEY` for `openai_compatible` |
>
> There is no Anthropic embedding provider. Changing the embedding model or its dimension invalidates the
> existing vector index — re-run `python scripts/reindex_embeddings.py`. TLS certificates are verified by
> default (`LLM_VERIFY_SSL`).

> 🔐 **Administrators and secrets.** There is no default admin account: create the first
> one on the server with `python scripts/provision_admin.py` (the password comes from
> `PROVISION_ADMIN_PASSWORD`, a hidden prompt, or `--generate`). `AUTH_ADMIN_EMAILS` is **no
> longer honoured**. `JWT_SECRET` is required — without it login answers 503:
> ```bash
> python -c "import secrets; print(secrets.token_urlsafe(48))"   # JWT_SECRET
> ```
> Roles: `super_admin` (platform), `admin` (one tenant), `manager`, `user`, `viewer`. Details and the
> permission matrix are in [`docs/AUTH_SECURITY.md`](docs/AUTH_SECURITY.md).

## Key features

**Multimodal & structure-aware**: table extraction (with captions and column
headers preserved), figure extraction cropped from page renders (so
vector-drawn charts are captured, not just embedded images), vision-written
figure descriptions, a typed relationship graph, modality-aware query
understanding and reranking, and generation that sends real images to a vision
LLM.

**Retrieval & quality**: hybrid retrieval (configurable dense/sparse/RRF/
weighted) · relationship expansion · optional query rewriting & reranking ·
section-aware chunking · embedding versioning · grounded cited responses ·
online + offline evaluation · MCP quality gate · full per-stage observability ·
metrics dashboard · retry/caching/rate-limiting.

**Grounded answers** (`backend/app/services/{planning,evidence,claims}`): retrieval-aware answer planning and
query-type routing, a canonical evidence model, per-claim verification against the retrieved evidence
(including a deterministic calculation engine for figures drawn from tables), per-claim citations, and a
click-through from a citation to its evidence and calculation in the chat UI.

**Guardrails** (`backend/app/guardrails`, [`docs/GUARDRAILS.md`](docs/GUARDRAILS.md)): typed allow / redact / reject /
abstain / error decisions at three trust boundaries: the question (limits, normalisation, injection scoring), the
retrieved passages (a second authorization check, deleted-document and duplicate filtering, quarantine of passages that
instruct the model, applied before the reranker) and the answer (secrets, context-aware personal data, prompt leakage,
unsafe markup). Versioned policy that tenants can only tighten; a Guardrails page with decisions and false-positive
review. Prompt-injection detection is heuristic and its measured limits are in the document.

**Admin console** (`/admin`, separate sign-in): overview and service health, user management, document
inventory with retry/re-index, RAG quality and latency, benchmark reports, audit log and configuration —
scoped to the administrator's tenant, or platform-wide for a `super_admin`.

**Product & operational analytics** (Admin console → Product analytics): automatic per-request
telemetry, users (DAU/WAU/MAU, new/returning, per-user drill-down), sessions,
a central event system, request/endpoint performance with P50/P95/P99, error
telemetry by category, feature adoption, and user feedback — all filterable by
date range and gated to admins.

This layer sits **alongside Langfuse, not instead of it**: Langfuse keeps
prompts, completions, retrieval spans and token detail; analytics keeps who used
what, how often, how fast and what broke. They join on `trace_id`, so the
dashboard links straight from a bad rating or a slow request to the detailed
Langfuse trace. Writes are queued and batched on a background thread, so
telemetry never slows down — or fails — a user request.

See [`docs/PROJECT_GUIDE.md`](docs/PROJECT_GUIDE.md) for how each works, and
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#21-multimodal-structure-aware-pipeline)
for the multimodal pipeline and the design trade-offs behind it.

## Tests

```bash
# Backend (offline — no LLM or network needed)
cd backend
pip install -r requirements/dev.txt     # runtime + test tooling
python -m pytest

# Frontend
cd frontend
npm test
```

`python scripts/guardrail_eval.py --check` (from `backend/`) measures the guardrails on the labelled dataset in
`benchmarks/guardrails/` and fails if a known case regresses.

`python scripts/check_auth_flow.py` (from `backend/`) additionally drives the real app on a throwaway
database through sign-in, sign-out, refresh and lockout.

### UI theme and visual checks

The UI is light by default (the OS theme is ignored; the toggle in the sidebar switches to dark and is
remembered). Colours, radii and shadows are CSS variables in `frontend/src/assets/tokens.css`; the accent
picker in the user menu overrides them at runtime.

`frontend/scripts/visual_check.py` and `visual_pages.py` render the workspace and the other pages against a
mocked API and write screenshots to `frontend/scripts/shots/` (needs `pip install playwright`, Chrome, and the
dev server: `npx vite --port 5199 --strictPort`). Pass `dark` to check the dark theme.

## Project structure

```
backend/
  app/
    api/            # HTTP routers (chat, upload, collections, conversations, admin dashboard, ...)
    auth/           # users, sessions, cookies/CSRF, roles + tenant authorization, login throttle
    audit/          # tamper-evident audit log
    core/           # settings, LLM client/providers, prompts, hardening, token budgets
    db/             # metadata (SQLite), vectors (Chroma), assets, conversations
    models/         # Pydantic API/service contracts
    services/       # ingestion · retrieval · reranking · generation · evaluation · claims · mcp · ...
    telemetry/      # request/event/error analytics
  benchmarks/       # evaluation datasets and run reports (committed)
  data/             # runtime data: databases, uploads, vector index (git-ignored)
  scripts/          # operational and evaluation tools, indexed in scripts/README.md
  tests/            # pytest suite
  requirements.txt  # runtime pins (the Docker image installs only this)
  requirements/     # dev.txt (+ test tooling) and the optional extras: eval, workflow, compression
frontend/
  src/              # Vue 3 (<script setup>) + Pinia + Vue Router; "@" aliases src/
    features/       # one folder per product area, each with views/ components/ composables/ __tests__/
      auth/ chat/ collections/ admin/ observability/ mcp/ evaluation/
    stores/         # Pinia stores: auth, adminCaps, chat, chatSession, pipeline, upload
    router/         # routes.js (lazy-loaded views), guards.js, index.js
    api/            # backend client, session/CSRF helpers, admin API
    components/     # shared UI: Icon, BrandMark, layout/ (app shell)
    composables/    # shared composables (useTheme, useSignOut, useAsyncData, ...)
    utils/ assets/ views/
    __tests__/      # cross-cutting tests, shared helpers and the Vitest setup file
deploy/             # nginx edge, TLS, web Dockerfile
docs/               # guides and architecture; docs/design/ holds the design records
docker-compose.yml  .github/workflows/ci.yml
```
