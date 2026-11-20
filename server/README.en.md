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

## Multi-user and the web console

`server/console` is a Vite SPA independent of `server/dashboard` that reaches this server through an
nginx same-origin reverse proxy (`/api/xxx` → `/xxx`). Both frontends can be used at the same time:
the server supports returning the token in the response body (how the dashboard works today) and
storing the refresh token in an httpOnly cookie (the console).

### Cookie sessions

`/auth/register`, `/auth/login`, and `/auth/refresh` all do the following on success:

- Return the original `access_token` / `refresh_token` in the response body (the dashboard is
  unaffected).
- Additionally write the refresh token with `Set-Cookie`: `HttpOnly`, `SameSite=Lax`, `Path=/`,
  `Max-Age=2592000` (30 days), with `Secure` controlled by `CONSOLE_COOKIE_SECURE` (inferred from
  whether `DASHBOARD_URL` is `https://` when unset).

`POST /auth/refresh` reads `body.refresh_token` first and falls back to the cookie when it is
missing; if both are missing it returns 401. The refresh token is still single-use: the old jti is
marked as used and rotated (a replay returns 401). `POST /auth/logout` requires no login and always
returns 200: when there is a usable refresh token it marks its jti as used and clears the cookie
(`Max-Age=0`), so repeated calls are idempotent. `POST /auth/register` still only allows creating
the **first** admin; every other account is created by an admin through `/users`.

| Env var | Default | Description |
| --- | --- | --- |
| `CONSOLE_COOKIE_NAME` | `mem0_console_rt` | Cookie name for the refresh token |
| `CONSOLE_COOKIE_SECURE` | Inferred from `DASHBOARD_URL` | The cookie's `Secure` flag; use `true` on TLS |
| `CORS_ORIGINS` | Empty | Extra origins (comma-separated), deduplicated with `DASHBOARD_URL`; not `*` |

On the browser side, call it with `fetch(..., {credentials: "include"})`; the access token still goes
in the `Authorization: Bearer <token>` header.

### nginx same-origin reverse proxy example

```nginx
server {
    listen 443 ssl;
    server_name mem0.example.com;

    # Static assets: Vite build output
    root /usr/share/nginx/html;
    location / {
        try_files $uri /index.html;
    }

    # /api/xxx -> http://mem0:8000/xxx (the trailing / in proxy_pass strips the /api prefix)
    location /api/ {
        proxy_pass http://mem0:8000/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Because the console and the API share an origin, the cookie does not need `SameSite=None`, and the
API domain does not need to be exposed to the browser.

### Users and `memory_scope`

An admin creates regular accounts through `POST /users` with `role` set to `user` or `admin`, and can
specify `memory_scope` (any string of up to 128 characters, usually the `user_id` for that account).
The user response body contains only
`id/name/email/role/memory_scope/is_active/created_at/last_login_at` and never includes
`password_hash`.

- **admin**: unrestricted; can list, search, and modify any memory (same as the previous behavior).
- **Regular user with a `memory_scope` assigned**:
  - `GET /memories` must include `user_id` equal to the user's own scope, otherwise 403; passing only
    `agent_id`/`run_id` also returns 403.
  - `POST /search` forces `filters["user_id"] = scope` (the client value is overwritten;
    `agent_id`/`run_id` are kept).
  - `POST /memories` forces `user_id = scope` (overwriting the client value; other identifiers are
    kept).
  - `GET/PUT/DELETE /memories/{id}`, `GET /memories/{id}/history`: any memory not belonging to the
    user returns 404 (existence is not leaked).
  - `GET /entities` returns only the user's own `user` entity (an empty array when there are no
    memories).
- **Regular user without a `memory_scope` assigned**: every memory-related endpoint returns 403
  (fail closed); an admin must assign one first.
- **API key**: inherits the creator's identity and scope; keys created by a non-admin are likewise
  limited by the scope.
- The `user_id` in this terminology is the memory's owner identifier, not a database primary key; an
  admin can adjust `memory_scope` through `PATCH /users/{id}`, and later requests take effect
  immediately.

Accounts with `is_active=false` are rejected on login, on refresh, and on any request carrying an
already-issued access token (401, without distinguishing "wrong password" from "deactivated"). The
last admin in the enabled state cannot be demoted, deactivated, or deleted (the last admin also
cannot delete themselves).

### Database migration

The user table adds `memory_scope` and `is_active`, and drops the "at most one admin" partial unique
index created by 004 (allowing a second admin to be created; last-admin protection is now handled by
the API layer). The container runs `alembic upgrade head` automatically on startup, or you can run it
manually:

```bash
cd server

# Docker stack
docker compose exec mem0 alembic upgrade head
docker compose exec mem0 alembic downgrade 008   # roll back (requires admin count ≤ 1)

# Or use a local Python environment (with server/ as the working directory)
alembic upgrade head
```

> Before rolling back to 008 you must ensure only one admin remains: the partial unique index from 004
> fails to be recreated when multiple admins exist, and the migration errors out early while leaving
> 009 unchanged.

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

## Manual memory entry

By default `POST /memories` runs LLM extraction: facts are distilled from `messages` before they are
stored. Passing `infer: false` switches to a direct write instead — message content is stored as-is,
with no LLM extraction, no rewriting, and no automatic categorization. Useful for backfilling,
corrections, or cases that need precise control over wording.

For direct writes, the optional field `categories: string[]` lets you specify categories manually.
There are three constraints:

- Must be used together with `infer: false`. In automatic extraction mode (`infer` omitted or `true`),
  passing `categories` returns 400.
- Mutually exclusive with `custom_categories`; passing both returns 400.
- The server trims, drops empty entries, and deduplicates; at most 20 items, and more than that
  returns 400.

Omitting `categories` is a pure direct write with no categorization.

Manually written memories are likewise "pending review" by default (no `review_status` in the
payload), and review fields can still only be written by `POST /memories/{id}/review`; see
[Memory review](#memory-review).

```bash
curl -X POST http://localhost:8888/memories \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{
    "messages": [{"role": "user", "content": "用户偏好深色主题，不喜欢动画效果。"}],
    "user_id": "alice",
    "infer": false,
    "categories": ["技术偏好"]
  }'
```

Console entry: on the Memories page → **New memory** → toggle **Manual entry** at the top; category
tags are optional and the submit button reads **Write memory**.

## Memory review

Newly written memories are "pending review" by default: a payload without a `review_status` field
means pending review, so historical memories also enter the queue. On the console's **Memory review**
page, an admin approves or rejects each item by **temporary memory (with an expiry date) / permanent
memory (without an expiry date)** and by **category**; the review verdict is written directly into the
memory's metadata, with no new table:

| Field | Meaning |
| --- | --- |
| `review_status` | `approved` approved / `rejected` rejected; omitted = pending review |
| `reviewed_by` | Reviewer email |
| `reviewed_at` | Review time (ISO 8601) |
| `review_note` | Review note (rejection reason); cleared when approved again |

Endpoints:

- `POST /memories/{memory_id}/review` with body `{"action": "approve" | "reject", "note": "optional"}`,
  admin only. An invalid action returns 400, a missing memory returns 404, and a `note` longer than
  500 characters returns 422.
- Approved memories no longer appear in the review list and can be viewed in the memory library by
  filtering on **Approved**; rejected memories are hidden from the memory library's default list and
  from `POST /search`, but the data is retained and can be restored or permanently deleted in the
  console (`DELETE /memories/{id}`).
- The review page supports editing the text, categories, and expiry date in place (after saving, the
  item stays in the queue and you can click **Save and approve**); you can also click **Delete** to
  skip rejection and remove the memory entirely.
- When clients write (`POST /memories`, `PUT /memories/{id}`) with extra `review_status` /
  `reviewed_by` / `reviewed_at` / `review_note`, the server strips them; the review verdict can
  only be written by the review endpoint.

Review is a **back-office administrative action**: pending memories are still recalled by semantic
search; only "rejected" memories take no part in recall.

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
- `GET /debug/writes` groups writes by `request_id` into an input messages → output memories
  list. Supports `user_id` (admin only) and `limit` (1–200, default 50); snapshots alone or
  LLM-call records alone are enough to list a write, and when both exist they are merged with
  `source` set to `both`.
- `POST /debug/writes/export` takes `{"request_ids": [...], "include_llm_calls": true}` and
  exports the selected writes as one JSON file (including each write's full LLM-call records),
  200 at most.

`GET /memories` and `POST /search` accept `include_source=true` to read the snapshot back; ordinary
responses strip `debug_source` by default, keeping source text out of day-to-day traffic.

Console entry: the **Debug** page in the sidebar (`/debug`) — both switches, a list of recent LLM
calls, tracing by `request_id`, and an **Export JSON** button (file name
`mem0-debug-<scope>-<time>.json`; a toast shows the record count afterwards). The page's
**Writes** section uses `/debug/writes` and `/debug/writes/export`, so several writes can be
selected and exported in one batch.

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
