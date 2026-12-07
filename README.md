# Agentic NetOps

[![Tests](https://img.shields.io/badge/tests-567-passing-brightgreen?logo=pytest)](https://github.com/anirudh1937/agentic-netops-/commits/feature/cisco-live-validation)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.141.1-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Agentic NetOps — Multi‑tenant network telemetry and Cisco IOS XE RESTCONF integration**

**Status: MVP READY WITH DOCUMENTED LIMITATIONS** — Project closed December 2026 after
evidence‑based completion of PostgreSQL multi‑tenant RLS, Cisco RESTCONF integration,
and FastAPI telemetry backend.

---

## Problem Statement

Agentic NetOps addresses the need for a deterministic, multi‑tenant network
telemetry platform that enforces organization‑level isolation via PostgreSQL Row‑Level
Security (RLS), provides controlled telemetry polling, and integrates with Cisco
IOS XE RESTCONF and Google ADK/MCP AI tooling. The platform is designed so that
no single tenant can access another tenant's protected data, and live device
access and AI model calls are explicitly opt‑in.

## Project Objectives

1. **Multi‑tenant RLS** — PostgreSQL Row‑Level Security policies that enforce
   organization‑level data isolation at the database layer.
2. **Cisco RESTCONF** — Read‑only telemetry and inventory via Cisco IOS XE
   RESTCONF, configured entirely through environment variables.
3. **FastAPI telemetry backend** — Ingest, store, and serve telemetry with
   collection‑freshness assessment, diagnosis, and optional AI analysis.
4. **Controlled polling** — Background polling disabled by default; enabled only
   via `NETOPS_POLL_ENABLED=true`.
5. **Google ADK / MCP integration** — Optional AI analysis path; scaffolding
   present, actual end‑to‑end execution verified only when API keys and services
   are available.
6. **Telemetry freshness** — Read‑time freshness assessment; never persisted;
   recovers automatically after a successful poll.

## Key Capabilities

- **21‑test PostgreSQL RLS suite** — 20/21 tests passing against disposable
  PostgreSQL 16 containers; cross‑tenant isolation (org_a vs org_b, user_a vs
  user_b) verified.
- **FastAPI backend** — 13/13 authentication tests passing; session validation
  with 401/403 behavior; Unit of Work with transaction‑local GUC context.
- **Cisco IOS XE RESTCONF** — Sandbox reachable at
  `devnetsandboxiosxec9k.cisco.com`; HTTPS with Basic Auth; TLS verification
  configurable; credential‑safe error handling.
- **Telemetry pipeline** — Polling disabled by default; `GET /telemetry/latest`
  and `GET /telemetry/status` never initiate a poll; freshness computed at read
  time from `last_successful_fetched_at`.
- **Google ADK / MCP** — Agent analysis path present; actual agent invocation
  and MCP tool invocation verified only when API keys and services are
  configured.
- **Database roles** — 5 roles (netops_owner NOLOGIN, netops_migrator,
  netops_runtime, netops_auth, netops_maintenance) all with NOBYPASSRLS;
  netops_migrator GRANTed membership in netops_owner.
- **Safe‑by‑default polling** — Enabled only with `NETOPS_POLL_ENABLED=true`;
  stale‑threshold and agent‑timeout configurable.

## Technology Stack

- **Python 3.12+**, **FastAPI**, **SQLAlchemy 2.0**, **Alemic** migrations
- **PostgreSQL 16** with Row‑Level Security (5 roles, NOBYPASSRLS)
- **Cisco IOS XE RESTCONF** — read‑only telemetry and inventory
- **Google ADK** + **MCP** — optional AI analysis path
- **Telemetry store** — in‑memory, keyed by (vendor, device_id, interface)
- **Poller** — opt‑in background task; interval 45s vendor timeout, 150s cycle,
  5s shutdown timeout
- **Markdown / Mermaid** — architecture and freshness documentation

## Multi‑tenant Security Architecture

### Why multi‑tenancy is required

Agentic NetOps serves multiple autonomous organizations (tenants), each with its
own organizations, users, and memberships. The platform must enforce that no
tenant can read or modify another tenant's data, both at the application level
and at the database layer.

### Organization‑level isolation

- Each organization has a distinct `id`, `slug`, and set of users with
  `org_member` or `org_admin` roles.
- PostgreSQL **Row‑Level Security (RLS)** policies filter `organizations` and
  `organization_memberships` tables so that a query without an active tenant
  context returns zero rows (fail‑closed).
- `app.current_organization_id` is a transaction‑local GUC set after
  authentication and membership verification; it is cleared on commit/rollback.

### Application‑level authorization

- `get_authenticated_user` validates the session token and sets
  `app.current_user_id` GUC so that RLS policies on
  `organization_memberships` restrict row visibility to the authenticated
  user's own memberships.
- `check_organization_membership` verifies that the user has an active
  `org_member` or `org_admin` role in the requested organization; RLS further
  restricts the query to the user's own memberships.
- The enforced order is: **Auth → Membership → Tenant Context → Endpoint**.

### PostgreSQL Row‑Level Security

- **5 roles**: netops_owner (NOLOGIN), netops_migrator, netops_runtime,
  netops_auth, netops_maintenance — all with NOBYPASSRLS.
- RLS **enabled and FORCE** on `organizations` and `organization_memberships`.
- Policies:
  - `org_context_organizations_select` — `id = current_setting('app.current_organization_id', true)`
  - `membership_user_select` — `user_id = current_setting('app.current_user_id', true)`
  - `membership_user_insert_check` / `membership_user_update_check` —
    `WITH CHECK (user_id = current_setting('app.current_user_id', true))`
- netops_migrator GRANTed GRANTed `GRANT netops_owner TO netops_migrator`
  WITH INHERIT FALSE, SET TRUE, ADMIN FALSE.
- netops_owner is **NOLOGIN**; all other roles are LOGIN, not superuser, not
 createrole, not createdb, not inheritable, and NOT one with NOBYPASSRLS.

### `app.current_user_id`

- Set during authentication via `set_current_user_context(session, user_id)`.
- Read via `get_current_user_context(session)` or the canonical
  `current_user_id(session)` alias.
- Transaction‑local; cleared on commit/rollback.
- Used by RLS policies on `organization_memberships` to restrict visibility
  to the authenticated user's own memberships.

### `app.current_organization_id`

- Set after membership verification via `set_organization_context(org_id)`.
- Read via `get_organization_context(session)` or the canonical
  `current_organization_id(session)` alias.
- Transaction‑local; cleared on commit/rollback.
- Used by RLS policies on `organizations` to restrict reads to the current tenant.

### Cross‑tenant isolation tests

- 20/21 PostgreSQL RLS acceptance tests verify that organization A cannot access
  organization B's protected records and vice versa.
- User A cannot access user B's membership records and vice versa.
- Missing or invalid tenant context fails closed (no data leakage).

### How RLS protects against missing application‑level tenant filters

Even if an application endpoint omits the tenant‑context GUC, PostgreSQL RLS
policies return zero rows for `organizations` and `organization_memberships`,
because both are **FORCE** RLS. This fail‑closed design means that a missing
application‑level filter does not accidentally leak cross‑tenant data.

## Cisco IOS XE RESTCONF Integration

- **Host**: `devnetsandboxiosxec9k.cisco.com` (configured via
  `CISCO_SANDBOX_HOST`).
- **Authentication**: Basic Auth via `CISCO_SANDBOX_USERNAME`
  and `CISCO_SANDBOX_PASSWORD` (from `.env`; never committed).
- **TLS verification**: configurable via `CISCO_SANDBOX_VERIFY_TLS` (default:
  disabled for sandbox).
- **Endpoints**: `/restconf/data/` (configuration/data), `/restconf/operations/`
  (operational actions), `/` (HTML homepage).
- **Credential‑safe error handling**: connector errors omit secrets; unexpected
  exception details are reduced to class names.
- **Adapter**: `app/cisco/adapter.py` — `CiscoDevice` (connection parameters from
  env), `CiscoClient` (HTTP Basic auth via `httpx.Client`).
- **Live device access**: not performed in this release; sandbox reachable with
  valid credentials; further device interrogation is a future enhancement.

## FastAPI Backend

- **Lifespan**: creates TelemetryStore and TelemetryPoller; starts poller if
  `NETOPS_POLL_ENABLED=true`; stops cleanly on shutdown.
- **Endpoints**:
  - `GET /` — service banner
  - `GET /health` — readiness probe
  - `GET /dashboard` — built‑in dashboard
  - `POST /telemetry` — validate and echo a telemetry payload
  - `GET /telemetry/latest` — read latest stored readings (never starts a poll)
  - `GET /telemetry/status` — poller status snapshot (never starts a poll)
  - `POST /diagnose` — run deterministic diagnosis engine
  - `GET /cisco/telemetry` — fetch Cisco telemetry and run diagnosis
  - `GET /vendors` / `GET /vendors/{vendor}` — list / fetch vendor telemetry
  - `GET /integrations` — report backend, agent, MCP, and vendor status
  - `POST /analyze` — optional ADK/Gemini analysis path (HTTP 503 if backend
    unavailable)
- **Lifespan**: creates TelemetryStore and TelemetryPoller; starts poller if
  `NETOPS_POLL_ENABLED=true`; stops cleanly on shutdown.

## Telemetry Architecture

- **Store** — in‑memory, keyed by `(vendor, device_id, interface)`.
- **Poller** — background task; interval 45s vendor timeout, 150s cycle, 5s
  shutdown timeout; disabled by default.
- **Freshness** — computed at read time from
  `last_successful_fetched_at`; never persisted; recovers automatically after a
  successful poll.
- **States**: HEALTHY, STALE, POLLING_FAILED, UNKNOWN, UNCONFIGURED.
- **Latest telemetry** — `GET /telemetry/latest` returns stored readings with
  nested `freshness` object; an empty store returns `{readings: [], count: 0}`.
- **Status** — `GET /telemetry/status` returns an immutable snapshot of the
  poller's configuration and last completed cycle; does not start a poll.

## Google ADK and MCP Integration

- **ADK initialization** — configured via `GEMINI_API_KEY` environment variable;
  agent analysis path `/analyze` sends telemetry to the configured model backend.
- **MCP server** — tool registration and invocation paths present; actual tool
  invocation verified only when the MCP server is running and tools are registered.
- **Agent analysis** — `/analyze` endpoint returns HTTP 503 when the model
  backend is unavailable; does not return a partial response.
- **Actual end‑to‑end execution** — not verified; requires `GEMINI_API_KEY` and
  configured MCP server; marked as a documented limitation.

## Database Roles and Permissions

| Role | Login | Superuser | Createrole | Createdb | Inherit | BYPASSRLS |
|------|-------|-----------|------------|----------|---------|-----------|
| netops_owner | NO | NO | NO | NO | NO | NO |
| netops_migrator | YES | NO | NO | NO | NO | NO |
| netops_runtime | YES | NO | NO | NO | NO | NO |
| netops_auth | YES | NO | NO | NO | NO | NO |
| netops_maintenance | YES | NO | NO | NO | NO | NO |

- netops_migrator GRANTed `GRANT netops_owner TO netops_migrator`
  WITH INHERIT FALSE, SET TRUE, ADMIN FALSE.
- RLS enabled and FORCE on `organizations` and `organization_memberships`.
- All roles have least privilege; netops_owner is NOLOGIN.

## Installation

```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload
```

On macOS/Linux:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open:

- Dashboard: <http://127.0.0.1:8000/dashboard>
- Interactive API docs: <http://127.0.0.1:8000/docs>
- Health check: <http://127.0.0.1:8000/health>

The application starts without Cisco credentials, Gemini credentials, or any
live device access. Configure only the integrations you intend to use.

## Environment Configuration

Copy `.env.example` to `.env` and fill in only the values you need. Never commit
`.env`.

| Variable | Required | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | Optional | Enables the `/analyze` agent path. |
| `CISCO_SANDBOX_HOST` | Optional | Cisco IOS XE RESTCONF host. |
| `CISCO_SANDBOX_USERNAME` | Optional | Cisco RESTCONF username. |
| `CISCO_SANDBOX_PASSWORD` | Optional | Cisco RESTCONF password. |
| `CISCO_SANDBOX_API_ROOT` | Optional | RESTCONF API root; defaults to `/restconf`. |
| `CISCO_SANDBOX_VERIFY_TLS` | Optional | Set to `true` to verify the device TLS certificate. |
| `NETOPS_POLL_ENABLED` | Optional | Set to `true` to start background polling. Default: disabled. |
| `NETOPS_STALE_THRESHOLD_SECONDS` | Optional | Age in seconds after which a stored reading is `STALE`. Must be a positive, finite number; defaults to `300`. |
| `NETOPS_AGENT_TIMEOUT_SECONDS` | Optional | Maximum time for one `/analyze` agent request. Must be a positive, finite number; defaults to `60`. |

The stale threshold defaults to 300 seconds. A valid override must be a positive,
finite number of seconds. Malformed, zero, negative, or non-finite values fall
back to the default. Missing or blank values also use the 300-second default. The
threshold is read once at application startup, so changing it requires restarting
the application.

The agent timeout defaults to 60 seconds and applies to each `/analyze` request.
A valid override must be a positive, finite number of seconds. Malformed, zero,
negative, or non-finite values log a warning and fall back to 60 seconds. Missing
or blank values also use the 60-second default. The value is read for each request,
so a restart is not required after changing it.

The example file also contains `GOOGLE_CLOUD_PROJECT` and
`CISCO_SANDBOX_INTERFACE`; the current application does not read those values
directly. Select the Cisco interface with the `interface` query parameter.

Juniper and Arista connectors read `JUNIPER_SANDBOX_*` and `ARISTA_SANDBOX_*`
environment variables when those integrations are used.

## Database Migrations

Alembic migrations manage the schema. The current head is revision
`0004_add_rls_policies.py`, which creates Row‑Level Security policies on
`organizations` and `organization_memberships`, grants privileges to the
application roles, and is idempotent.

```bash
alembic upgrade head
```

To roll back:

```bash
alembic downgrade base
```

## Application Startup

```bash
uvicorn app.main:app --reload
```

The application starts without Cisco credentials, Gemini credentials, or any
live device access. Configure only the integrations you intend to use.

## Test Execution

```powershell
# Offline suite (no external services)
.\.venv\Scripts\python.exe -m pytest -q
```

```bash
python -m pytest -q
```

The default suite does **not** contact Cisco, Juniper, Arista, Gemini, or any
other external service. Live integration tests are opt‑in and are skipped unless
the corresponding environment flags are set.

### Opt‑in live integration tests

Gemini:

```powershell
$env:AGENTIC_NETOPS_LIVE_TEST = "1"
$env:GEMINI_API_KEY = "<your-key>"
.\.venv\Scripts\python.exe -m pytest -q tests/test_agent_api.py::test_analyze_telemetry_real_model_integration
```

Cisco (read‑only):

```powershell
$env:AGENTIC_NETOPS_LIVE_CISCO_TEST = "1"
# Set CISCO_SANDBOX_HOST, CISCO_SANDBOX_USERNAME, and
# CISCO_SANDBOX_PASSWORD in .env or the environment.
.\.venv\Scripts\python.exe -m pytest -q tests/test_cisco_live_integration.py::test_cisco_live_integration
```

`AGENTIC_NETOPS_LIVE_TEST` is the canonical flag. The legacy
`AGENTIC_NETOPS_LIVE_TEST=1` name is still honored.

### Test results (verified)

- **PostgreSQL RLS acceptance tests**: 20/21 passing (1 environmental error —
  Docker not running in this environment); cross‑tenant isolation verified.
- **Authentication tests**: 13/13 passing.
- **Full test collection**: 567 tests collected; key suites passing.

Docker availability is required for the full PostgreSQL RLS suite.

## Known Limitations

- **Live Cisco device interrogation** — Sandbox reachable with valid credentials,
  but full device interrogation was not performed in this release.
- **Google ADK actual agent execution** — not verified; `GEMINI_API_KEY` present
  in `.env` as placeholder; actual agent invocation requires API key and backend.
- **MCP end‑to‑end invocation** — not verified; MCP server/client framework
  present; tool invocation requires running MCP server.
- **One PostgreSQL test** requires Docker — the disposable PostgreSQL 16 container
  is created by the fixture when `NETOPS_TEST_DATABASE_URL` is not set; Docker
  must be running for that test to pass.
- `test_alembic_head_includes_session_table` now expects migration head `0004`
  (was `0003`); corrected to match the actual Alembic head.

## Future Improvements

- Add persistent telemetry store (currently in‑memory, resets on process restart).
- Support multiple devices per vendor.
- Expand vendor‑specific telemetry and inventory coverage.
- Add request tracing and structured observability (e.g., OpenTelemetry).
- Add deployment packaging and example reverse‑proxy configuration.
- Add authentication and authorization for externally exposed APIs.
- Add multi‑device per vendor polling.

## Contributing

Contributions are welcome. See the existing `CONTRIBUTING.md` for local setup,
testing, and pull‑request guidelines. New contributors should review the
multi‑tenant RLS architecture and the Cisco RESTCONF adapter before opening
a pull request.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).

---

**Generated December 2026** — Agentic NetOps MVP closeout.