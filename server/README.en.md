# Mem0 Self-Hosted Server

[English](./README.en.md) · [中文](./README.md)

Mem0 ships a self-hosted FastAPI server plus a local dashboard. It is secure by default, supports dashboard login and API keys, and exposes OpenAPI docs at `/docs`.

> This is the `hh127/mem0` fork: self-hosting-first, Chinese-first UI and category set, telemetry off
> by default. Product overview: [repository README](../README.md).

> **Upgrading?** The Postgres image changed from the archived `ankane/pgvector:v0.5.1`
> to the official `pgvector/pgvector:pg17`, and `POSTGRES_PASSWORD` is now a required
> env var. If you have an existing install, see
> [Migrating from ankane/pgvector to pgvector/pgvector](#migrating-from-ankanepgvector-to-pgvectorpgvector)
> before running `docker compose up`.

## Quick Start

### Prerequisites

Copy the example env file and set a Postgres password (required):

```bash
cd server
cp .env.example .env
# Edit .env — at minimum set POSTGRES_PASSWORD and OPENAI_API_KEY
```

### Agent-first

Run one command; the terminal prints the admin email, password, and first API key.

```bash
cd server
make bootstrap
```

This starts the stack, waits for the API and dashboard to be ready, creates the first admin, and generates the first API key.

> The generated credentials print once in the `=== Ready ===` block. Save the password and API key before closing the terminal — the API key cannot be recovered afterwards.

> `make bootstrap` skips the setup wizard, so the use-case → custom-instructions step doesn't run. To add custom instructions afterwards, `POST /configure` with `{"custom_instructions": "..."}`, or run the Browser-first flow on a fresh install.

You can override the generated credentials:

```bash
cd server
make bootstrap EMAIL=admin@company.com PASSWORD='strong-password' NAME='Admin'
```

For machine-readable output:

```bash
cd server
OUTPUT=json make seed
```

Teardown:

```bash
# Stop the stack
cd server && make down

# Wipe all data (including the Postgres volume)
cd server && make clean
```

### Browser-first

Start the stack and finish setup by walking through the wizard in your browser.

```bash
cd server
make up
```

Then open `http://localhost:3000` and complete the setup wizard.

## Security Defaults

- Dashboard login uses JWTs.
- Programmatic access uses `X-API-Key`.
- Auth is enabled by default.
- `AUTH_DISABLED=true` exists for local development only and should not be used in production.

## Forgotten password

Reset an admin password from the host while the stack is running:

```bash
cd server
make reset-admin-password EMAIL=admin@example.com PASSWORD='new-strong-password'
```

This is the supported recovery path. Anyone with shell access to the host already has full access to the database and secrets, so this command does not expand the attack surface.

## Request log retention

The `request_logs` table is append-only and grows with traffic (~864k rows/day at 10 req/s). Prune it periodically:

```bash
cd server
make prune-logs                               # defaults to 30 days
make prune-logs REQUEST_LOG_RETENTION_DAYS=7  # shorter window
```

Wire the command into cron or a systemd timer in production. The `created_at` column uses a BRIN index, so range deletes stay cheap even on large tables.

## Local URLs

- Dashboard: `http://localhost:3000`
- API: `http://localhost:8888`
- OpenAPI docs: `http://localhost:8888/docs`

## Dashboard

The UI is Chinese-first in this fork. Once logged in, the dashboard exposes:

- **Requests** — live audit log of API calls (method, path, status, latency).
- **Memories** — browse memories (card / list view), semantic search with an optional rerank toggle,
  edit a memory's text or categories in place, filter by user via a dropdown fed by `/entities`.
- **Categories** — browse, manage (enable/disable) and test the custom category set from
  `server/categories.json`. See [Categories](#categories) below.
- **Memory map** — category distribution and a co-occurrence graph, edges shaded by co-occurrence strength.
- **Entities** — list every `user_id`, `agent_id`, and `run_id` that owns memories, with counts. Delete an entity to cascade-delete its memories.
- **API Keys** — create, label, and revoke per-user keys.
- **Configuration** — runtime LLM / embedder / reranker override, including Base URL, temperature and
  max_tokens, plus a model connectivity test. Changes persist to the app database and reapply on
  restart, layered over the values from your `.env`.
- **Usage** — token usage per memory model (extraction / embedding / rerank).
- **Settings** — account profile and password.

## Categories

The fork ships a Chinese category taxonomy for server-side tagging as the single source of truth in
`server/categories.json`: 18 categories plus `decision_rules`. Memories are tagged on write, a text
update re-runs tagging, and search accepts `filters={"categories": {"in": [...]}}` (array membership,
backed by the fork's array-aware pgvector filtering). Category names are returned verbatim — never
translated or rewritten. Edit the JSON and restart `mem0-server` to use your own set.

## Debugging: source messages and LLM calls

When memory extraction fails, the only thing that lands in the database is the fact the LLM
distilled: the original conversation is discarded, and neither the prompt nor the model output is
kept. "Which sentence produced this memory / why was one missing" cannot be reconstructed after
the fact. Two debug switches (**both off by default**) record that trail; with them off, behavior
is identical to a build without the feature.

| Switch | Effect | Stored in |
| --- | --- | --- |
| `debug_source_messages` | New memories carry a snapshot of the request's original `messages` (automatic extraction only; `infer: false` direct writes are not recorded) | The `debug_source` field in memory metadata |
| `debug_llm_calls` | The prompt and raw response of every LLM chat call | A dedicated `debug_llm_calls` table (migration `010`), keeping the newest 2000 rows and pruning every 50 writes |

Endpoints:

- `GET /debug/source-messages` reads the switch, `POST /debug/source-messages` flips it (admin only, body `{"enabled": true}`).
- `GET /debug/llm-calls` lists recent calls with `request_id` / `operation` / `limit` (1–200, default 20); non-admins see only records in their own scope, so they cannot read other people's conversations.
- `POST /debug/llm-calls` flips the switch, `DELETE /debug/llm-calls` clears the records (both admin only).
- `GET /debug/export` exports memories + `debug_source` + the LLM calls sharing a `request_id` as one JSON file. Filter by `user_id` / `agent_id` / `run_id`; `include_llm_calls=false` exports memories only. A failed export raises an error instead of returning partial data.
- `GET /debug/trace?request_id=...` follows one write: source conversation → LLM calls
  → the memory that was finally stored. A miss always returns `found: false`, with no
  distinction between "does not exist" and "no permission", so request IDs cannot be probed;
  when there are no LLM-call records (only the snapshot switch was on) it falls back to
  finding the write through the stored snapshots, which makes an admin scan the newest 1000
  memories.

`GET /memories` and `POST /search` accept `include_source=true` to read the snapshot back; ordinary
responses strip `debug_source` by default, keeping source text out of day-to-day traffic.

Console entry: the **Debug** page in the sidebar (`/debug`) — both switches, a list of recent LLM
calls, tracing by `request_id`, and an **Export JSON** button (file name
`mem0-debug-<scope>-<time>.json`; a toast shows the record count afterwards).

```bash
# Turn both switches on
curl -X POST http://localhost:8888/debug/source-messages \
  -H "Authorization: Bearer $TOKEN" -d '{"enabled": true}'
curl -X POST http://localhost:8888/debug/llm-calls \
  -H "Authorization: Bearer $TOKEN" -d '{"enabled": true}'

# Write a memory, then replay it by request_id
# (the request_id is in that memory's metadata.debug_source.request_id)
curl "http://localhost:8888/debug/trace?request_id=$REQUEST_ID" -H "Authorization: Bearer $TOKEN"

# Export all debug data for one user
curl "http://localhost:8888/debug/export?user_id=alice" -H "Authorization: Bearer $TOKEN" -o debug.json
```

With the switches on, user text and model output are recorded and **count as sensitive data**: use
them for troubleshooting only, then turn the switches off, clear the records with
`DELETE /debug/llm-calls`, and delete the exported JSON.

## Telemetry

**Disabled by default in this fork** (upstream turns it on, matching the Mem0 OSS library). The
events below are still implemented; when enabled, at most two are sent per install to the same
anonymous PostHog project the library uses:

- `admin_registered` — fired when the first admin is created (wizard or direct API call). Properties: email domain, server version, install UUID.
- `onboarding_completed` — fired when the setup wizard reaches its final success state. Carries the same properties plus the freeform `use_case` the operator entered. API-only bootstraps never emit this event.

Set `MEM0_TELEMETRY=true` to opt back in.

## Security headers

The dashboard sets the following response headers on every path (see `server/dashboard/next.config.mjs`):

- `X-Frame-Options: DENY`
- `Content-Security-Policy: frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: strict-origin-when-cross-origin`

Together these prevent iframe embedding, sniffing of mislabelled MIME types, and cross-origin referrer leaks. Harden further behind your own reverse proxy if needed.

## Migrating from `ankane/pgvector` to `pgvector/pgvector`

The `ankane/pgvector` Docker image is archived and no longer maintained. This release
replaces it with the official `pgvector/pgvector:pg17` image (PostgreSQL 17, pgvector 0.8.0).

**What changed:**

| | Before | After |
|---|---|---|
| Docker image | `ankane/pgvector:v0.5.1` | `pgvector/pgvector:pg17` |
| PostgreSQL version | 15 | 17 |
| pgvector version | 0.5.1 | 0.8.0 |
| Credentials | Hardcoded `postgres`/`postgres` | Driven by `POSTGRES_USER` / `POSTGRES_PASSWORD` env vars |

### Fresh installs (no existing data)

No migration needed. Copy `.env.example` to `.env`, set `POSTGRES_PASSWORD`, and run:

```bash
cd server
make up
```

### Existing installs (preserving data)

PostgreSQL 17 cannot read data files written by PostgreSQL 15 directly.
You must export your data first, then import it into the new container.

**1. Export your data from the old container**

With the old stack still running:

```bash
cd server

# Dump all databases (mem0 memories + mem0_app auth/config data)
docker compose exec -T postgres pg_dumpall -U postgres > mem0_backup.sql
```

Verify the dump file is non-empty:

```bash
ls -lh mem0_backup.sql
```

**2. Stop the old stack and remove the old volume**

```bash
# Stop containers
docker compose down

# Remove the old Postgres data volume
docker compose down -v
```

> **Warning:** `docker compose down -v` deletes the `postgres_db` volume permanently.
> Only run this after you have verified your backup.

**3. Update your `.env`**

The Postgres credentials are no longer hardcoded in `docker-compose.yaml`.
Add them to your `.env` file (or verify they match your old setup):

```bash
POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_DB=postgres
POSTGRES_USER=postgres
POSTGRES_PASSWORD=<your-password>    # required — compose will refuse to start without it
POSTGRES_COLLECTION_NAME=memories
```

If you previously relied on the hardcoded defaults (`postgres`/`postgres`), set
`POSTGRES_PASSWORD=postgres` to keep the same credentials.

**4. Start only Postgres**

Start **only** the Postgres container first — do not start the mem0 API yet.
The API runs `alembic upgrade head` on startup, which creates empty tables that
would conflict with the restore.

```bash
docker compose up -d postgres
```

Wait for the Postgres healthcheck to pass:

```bash
docker compose exec -T postgres pg_isready -q && echo "ready" || echo "not ready"
```

**5. Restore your data**

```bash
docker compose exec -T postgres psql -U postgres < mem0_backup.sql
```

You may see notices like `role "postgres" already exists` — these are harmless.

> **Important:** You must restore before starting the mem0 API container. The API
> runs database migrations on startup which create empty tables — restoring after
> that would fail with duplicate-key errors and lose your API keys and settings.

**6. Start the API**

Now start the mem0 API container. Alembic will detect the existing tables and
only apply any new migrations:

```bash
docker compose up -d mem0
```

**7. Verify**

```bash
# Check the API is healthy
make health

# Confirm your memories are present
curl -s http://localhost:8888/memories?user_id=<your-user-id> -H "X-API-Key: <your-api-key>"
```

### Rollback

If you need to revert, restore the old image tag in `docker-compose.yaml`:

```yaml
postgres:
    image: ankane/pgvector:v0.5.1
```

Then `docker compose down -v`, `docker compose up -d --build`, and restore from
`mem0_backup.sql` into the old container the same way.

## Reference

Additional product and API documentation lives at [docs.mem0.ai](https://docs.mem0.ai/open-source/overview).
