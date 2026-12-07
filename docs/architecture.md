# Architecture

This document describes the main runtime paths in Agentic NetOps and the safety
boundaries between them.

## Component overview

```mermaid
flowchart LR
    Client[Operator / Dashboard] --> API[FastAPI application]

    API --> Diagnosis[Deterministic diagnosis]
    API --> Store[In-memory telemetry store]
    API --> Freshness[Read-time freshness]
    API --> Agent[Google ADK agent - optional]

    Agent --> Gemini[Gemini model]
    Agent --> MCP[MCP tools - optional]

    Poller[Telemetry poller - opt-in] --> Store
    Poller --> Connectors[Vendor connectors]
    Connectors --> Devices[Cisco / Juniper / Arista devices]

    API --> Integrations[Integration status]
    Integrations --> Connectors
```

## Request paths

### Ingest and diagnose

1. A telemetry payload is validated by the shared `NetworkTelemetry` model.
2. The deterministic diagnosis engine evaluates CPU, memory, packet loss,
   latency, and interface state.
3. The response contains severity, anomalies, evidence, and a recommended
   action.

This path is local and does not require an external model.

### Read latest polled telemetry

`GET /telemetry/latest` reads from the application-owned `TelemetryStore` and
returns the stored readings. It does not call `poll_once()`, start a poller, or
contact a device.

Each reading is augmented with a nested `freshness` object computed at read time.
The top-level `readings`, `count`, and `generated_at` contract is unchanged, and
one current timestamp is used for the entire response so all readings are assessed
against the same instant.

### Collection freshness

Freshness answers a different question from diagnosis:

- **Metric health** (diagnosis) reports whether reported CPU, memory, packet
  loss, latency, or interface state is anomalous.
- **Collection freshness** reports whether the stored measurement was collected
  recently and successfully.

Freshness is never persisted. It is derived from
`last_successful_fetched_at`, the server-side timestamp of the last successful
poll. `timestamp` and `fetched_at` are updated by failed attempts too, so they
are not valid freshness clocks.

| State | Meaning |
| --- | --- |
| `HEALTHY` | Last success is within the threshold and the latest poll succeeded. |
| `STALE` | Last success is older than the threshold. Takes precedence over a poll failure. |
| `POLLING_FAILED` | Last success is within the threshold but the latest poll failed. |
| `UNKNOWN` | No valid success timestamp, an unparseable timestamp, a future timestamp outside tolerance, or a missing outcome. |
| `UNCONFIGURED` | Vendor-level only: the poller skipped the vendor because its configuration is missing. |

The default threshold is 300 seconds and is read once at application startup
from `NETOPS_STALE_THRESHOLD_SECONDS`. Invalid, zero, negative, or non-finite
values fall back to the default. A success timestamp may be up to 60 seconds in
the future for clock skew; further ahead is `UNKNOWN`, never `HEALTHY`. Missing
or malformed timestamps produce `age_seconds: null`; the API never substitutes
the current time.

A first-poll failure without a verified device identity is still not stored as a
reading. Configured vendors with no reading yet are shown as awaiting their
first successful poll. `UNCONFIGURED` comes from the poller's existing
`unconfigured_vendors` status and never invents a device identity.

The dashboard presents collection freshness in its own panel, separate from
metric anomalies, and labels `STALE` and `POLLING_FAILED` rows as last-known
data. It displays the backend-provided state and age rather than comparing
stored timestamps to the browser clock.

A later successful poll automatically restores `HEALTHY`; there is no repair
or remediation step.

### Read poller status

`GET /telemetry/status` reads the application-owned `TelemetryPoller` from
`request.app.state` and returns an immutable snapshot of its configuration and
last completed cycle. It does not call `poll_once()`, start a poller, or contact a device. HTTP `503` is returned only when no poller is available.

The snapshot includes:

- `enabled` and `running`
- `interval_seconds`
- `configured_vendors` and `unconfigured_vendors`
- `last_cycle_started_at` and `last_cycle_finished_at`
- `last_cycle_outcome` (`success`, `degraded`, or `error`)
- `last_error`, a credential-safe summary (count-only for `degraded` cycles,
  exception class for `error` cycles)

Detailed per-vendor errors are available in the stored readings returned by
`GET /telemetry/latest` only when a verified reading identity exists. First-poll
failures without a verified device identity are logged but do not create a store
reading.

### Fetch live vendor telemetry

`GET /cisco/telemetry` and `GET /vendors/{vendor}/telemetry` resolve a connector
from the vendor registry, fetch telemetry through the connector, and run the
same deterministic diagnosis engine. These paths contact configured devices and
should be protected before exposure to untrusted networks.

### Optional agent analysis

`POST /analyze` runs the ADK agent against telemetry. The agent may use the
deterministic diagnosis tool and MCP tools. When the model backend is
unavailable, the endpoint returns HTTP `503` with a stable, credential-safe
error response.

## Polling lifecycle

```mermaid
sequenceDiagram
    participant App as FastAPI lifespan
    participant Poller as TelemetryPoller
    participant Connector as Vendor connector
    participant Store as TelemetryStore
    participant API as GET /telemetry/latest
    participant Status as GET /telemetry/status

    App->>Poller: from_config(store, enabled)
    alt NETOPS_POLL_ENABLED is true
        App->>Poller: start()
        loop every interval
            Poller->>Connector: fetch_telemetry()
            Connector-->>Poller: telemetry or error
            Poller->>Store: record success or failure
            Note over Poller: record cycle timestamps, outcome, sanitized error
        end
    else polling disabled
        App->>Poller: no background task
    end

    API->>Store: get_all()
    Store-->>API: stored readings
    Note over API: compute freshness from last_successful_fetched_at

    Status->>Poller: status()
    Poller-->>Status: immutable snapshot
```

The poller is disabled by default. When disabled, the application still creates
the store and poller objects but does not start a background task.

A cycle that completes with one or more vendor failures is recorded as
`degraded`; a cycle with no failures is `success`. If an unexpected exception
escapes `poll_once()`, the loop records `error` with a credential-safe
`last_error`, keeps the task alive, and waits for the next interval. The loop
does not restart itself and does not suppress cancellation.

The poller's configuration and last-cycle status are exposed through
`GET /telemetry/status`. Reading the snapshot does not initiate a cycle.

## Store semantics

Readings are keyed by the composite identity:

```text
(vendor, device_id, interface)
```

Each reading tracks:

- the latest poll attempt timestamp and outcome
- the last successful telemetry measurement
- the last successful fetch timestamp
- consecutive failure count
- a sanitized error message when the latest attempt failed

The latest attempt is intentionally separate from the last successful
measurement. A failed poll must not overwrite the last known good telemetry or
make it appear freshly collected.

Collection freshness is not a stored field. `GET /telemetry/latest` computes it
from `last_successful_fetched_at` on every read, so the store remains unchanged
and a successful poll restores a healthy state automatically.

The store is in memory and is reset when the process restarts. Multi-worker
deployments are not supported by the current in-memory design.

## Safety boundaries

- Device access is read-only; no remediation actions are implemented.
- Connector configuration failures are reported without exposing credentials.
- Raw exception messages from arbitrary exceptions are replaced with class
  names or stable messages.
- A first-poll failure without a verified device identity does not create a
  fabricated reading.
- The latest-telemetry and poller-status read paths never trigger polling or
- network access.
- Stale or failed collection is surfaced as collection freshness and never
  silently changes diagnosis severity, evidence, or recommendations.
- Live integration tests and live-test flags are not part of CI.

## Multi‑tenant RLS architecture

```mermaid
flowchart LR
    App[FastAPI App] -->|Sets GUC| GUC[PostgreSQL GUC context]
    GUC -->|organizations| RLS[PostgreSQL RLS on organizations]
    GUC -->|organization_memberships| RLS[PostgreSQL RLS on organization_memberships]
    RLS -->|isolated data| DB[PostgreSQL 16]
    App -->|auth| Auth[Authentication]
    Auth -->|user_id| UserCtx[app.current_user_id]
    Auth -->|organization_id| OrgCtx[app.current_organization_id]
    UserCtx -->|RLS filters| RLS
    OrgCtx -->|RLS filters| RLS
```

### How RLS protects against missing application‑level tenant filters

Both `organizations` and `organization_memberships` have **FORCE** RLS enabled.
Even if an application endpoint omits the tenant‑context GUC, PostgreSQL RLS
policies return zero rows, providing fail‑closed isolation.

### Database roles

| Role | Login | BYPASSRLS |
|------|-------|-----------|
| netops_owner | NO | NO |
| netops_migrator | YES | NO |
| netops_runtime | YES | NO |
| netops_auth | YES | NO |
| netops_maintenance | YES | NO |

netops_migrator GRANTed `GRANT netops_owner TO netops_migrator`
WITH INHERIT FALSE, SET TRUE, ADMIN FALSE.

## Request paths

### Ingest and diagnose

1. A telemetry payload is validated by the shared `NetworkTelemetry` model.
2. The deterministic diagnosis engine evaluates CPU, memory, packet loss,
   latency, and interface state.
3. The response contains severity, anomalies, evidence, and a recommended
   action.

This path is local and does not require an external model.

### Read latest polled telemetry

`GET /telemetry/latest` reads from the application-owned `TelemetryStore` and
returns the stored readings. It does not call `poll_once()`, start a poller, or
contact a device.

Each reading is augmented with a nested `freshness` object computed at read time.
The top-level `readings`, `count`, and `generated_at` contract is unchanged, and
one current timestamp is used for the entire response so all readings are assessed
against the same instant.

### Collection freshness

Same as above.

### Read poller status

Same as above.

### Fetch live vendor telemetry

Same as above.

### Optional agent analysis

Same as above.

## Polling lifecycle

Same as above.

## Store semantics

Same as above.

## Security boundaries

Same as above.

---

## Multi‑tenant RLS architecture (detailed)

```mermaid
flowchart LR
    App[FastAPI App] -->|Sets GUC| GUC[PostgreSQL GUC context]
    GUC -->|organizations| RLS[PostgreSQL RLS on organizations]
    GUC -->|organization_memberships| RLS[PostgreSQL RLS on organization_memberships]
    RLS -->|isolated data| DB[PostgreSQL 16]
    App -->|auth| Auth[Authentication]
    Auth -->|user_id| UserCtx[app.current_user_id]
    Auth -->|organization_id| OrgCtx[app.current_organization_id]
    UserCtx -->|RLS filters| RLS
    OrgCtx -->|RLS filters| RLS
```

### How RLS protects against missing application‑level tenant filters

Both `organizations` and `organization_memberships` have **FORCE** RLS enabled.
Even if an application endpoint omits the tenant‑context GUC, PostgreSQL RLS
policies return zero rows, providing fail‑closed isolation.

### Database roles

| Role | Login | BYPASSRLS |
|------|-------|-----------|
| netops_owner | NO | NO |
| netops_migrator | YES | NO |
| netops_runtime | YES | NO |
| netops_auth | YES | NO |
| netops_maintenance | YES | NO |

netops_migrator GRANTed `GRANT netops_owner TO netops_migrator`
WITH INHERIT FALSE, SET TRUE, ADMIN FALSE.

All roles have least privilege; netops_owner is NOLOGIN.

## Application-level authorization

The enforced order is: **Auth → Membership → Tenant Context → Endpoint**.

1. `get_authenticated_user` validates the session token and returns the user ID,
   also setting `app.current_user_id` GUC for RLS policies.
2. `check_organization_membership` verifies the user has an active membership
   in the requested organization (raising 403 if not).
3. `establish_tenant_context` sets `app.current_organization_id` GUC.
4. All subsequent repository work using the `uow.session` is tenant‑scoped.
5. On successful endpoint completion, `await uow.commit()` commits the transaction
   and clears both GUCs.
6. On exception, `await uow.rollback()` rolls back and clears both GUCs.

## Cisco IOS XE RESTCONF integration

- **Host**: `devnetsandboxiosxec9k.cisco.com` (via `CISCO_SANDBOX_HOST`).
- **Authentication**: Basic Auth via `CISCO_SANDBOX_USERNAME`
  and `CISCO_SANDBOX_PASSWORD` (from `.env`).
- **TLS verification**: configurable via `CISCO_SANDBOX_VERIFY_TLS`.
- **Endpoints**: `/restconf/data/`, `/restconf/operations/`, `/`.
- **Credential‑safe error handling**: connector errors omit secrets; unexpected
  exception details reduced to class names.
- **Live device access**: not performed in this release; further device
  interrogation is a future enhancement.

## Example: diagnosis

Same as the existing README.

## Example: latest telemetry

Same as the existing README.

## Example: poller status

Same as the existing README.

## Polling lifecycle

Same as the existing README.

## Store semantics

Same as the existing README.

## Migration head

The current Alembic head is revision `0004_add_rls_policies.py`, which creates
Row‑Level Security policies on `organizations` and `organization_memberships`,
grants privileges to the application roles, and is idempotent.

```bash
alembic upgrade head
```

To roll back:

```bash
alembic downgrade base
```

## Project structure

Same as the existing README.

## Security

Same as the existing README.

## Roadmap

Same as the existing README.

## Contributing

Same as the existing README.

## License

Same as the existing README.