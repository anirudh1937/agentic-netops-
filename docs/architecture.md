# Architecture Overview

This document provides an overview of the Agentic NetOps system architecture, complementing the detailed `architecture.md` file.

## System Overview

Agentic NetOps is a multi-tenant network telemetry SaaS prototype with the following components:

- **React Frontend** — Investigation interface with dark/light theme support
- **FastAPI Backend** — REST API with RLS-enforced organization isolation
- **PostgreSQL 16** — Multi-tenant relational database with Row-Level Security
- **Google ADK Investigation Agent** — AI-powered network analysis (optional)
- **MCP Server** — Seven read-only database tools for tenant-isolated queries
- **Cisco IOS XE Devices** — RESTCONF telemetry source (sandbox reachable)

## Core Data Flow

```mermaid
flowchart TD
    subgraph Frontend[React Frontend]
        UI[Investigation Page]
        UI -->|fetch() with credentials| API[FastAPI Backend]
    end

    API -->|Auth & Tenant Context| Auth[Auth & Tenant Middleware]
    Auth -->|GUC: app.current_user_id| RLS[PostgreSQL RLS]
    Auth -->|GUC: app.current_organization_id| RLS

    RLS -->|Isolated Queries| DB[PostgreSQL 16]
    DB -->|Read/Write| Tables[organizations, users, devices,
            device_telemetry, investigations]

    API -->|MCP Calls| MCP[MCP Server - 7 read-only tools]
    MCP -->|Tenant-isolated Queries| DB

    API -->|Agent Calls| ADK[Google ADK Agent]
    ADK -->|Model Calls| LLM[Gemini Model]
    ADK -->|Tool Calls| MCP

    API -->|Telemetry Requests| Store[In-memory Telemetry Store]
    Store -->|Read/Write| Poller[TelemetryPoller - opt-in]
    Poller -->|Vendor Connectors| Devices[Cisco IOS XE Devices]

    API -->|Integration Status| Integr[Integration Status]
```

## Key Components

### FastAPI Backend

- **Entry point**: `app/main.py` — 1200+ lines, includes telemetry APIs, investigation endpoints, lifespan
- **Middleware**: Auth → Membership → Tenant Context → Endpoint execution order
- **RLS Enforcement**: PostgreSQL RLS on organizations, device_telemetry, investigations tables
- **Dependency Chain**: `get_authenticated_user` → `check_organization_membership` → `establish_tenant_context`

### PostgreSQL Multi-tenant Architecture

- **5 roles**: netops_owner (NOLOGIN), netops_migrator, netops_runtime, netops_auth, netops_maintenance — all NOBYPASSRLS
- **RLS enabled and FORCE** on `organizations`, `organization_memberships`, `device_telemetry`, `investigations`
- **Policies use** `app.current_organization_id` GUC for organization-scoped filtering
- **Fail-closed design**: omitting the GUC returns zero rows

### Seven MCP Tools (tenant-isolated)

| Tool | Purpose | org_id Behavior |
| --- | --- | --- |
| `list_authorized_devices(org_id)` | List authorized devices | GUC preserved, param ignored if context exists |
| `get_device_details(device_id, org_id)` | Get device details | GUC preserved, param ignored if context exists |
| `get_latest_telemetry(device_id, org_id)` | Get latest telemetry | GUC preserved, param ignored if context exists |
| `get_interface_telemetry(device_id, interface, org_id)` | Get interface telemetry | GUC preserved, param ignored if context exists |
| `get_historical_telemetry(device_id, start, end, org_id, limit)` | Get historical telemetry | GUC preserved, param ignored if context exists |
| `get_collection_status(device_id, org_id)` | Get collection status | GUC preserved, param ignored if context exists |
| `compare_telemetry_periods(...)` | Compare telemetry periods | GUC preserved, param ignored if context exists |

### Google ADK Investigation Agent

- **Agent**: `netops_investigation_agent` with `gemini-3.6-flash`
- **Output**: `InvestigationResult` pydantic model with 6 required fields
- **Tools**: Seven MCP tools + `diagnose_network`
- **System prompt**: Instructs agent to use tenant context, never trust model-supplied org_id
- **Output**: JSON with `observed_facts`, `possible_explanations`, `supporting_measurements`, `confidence_or_uncertainty`, `missing_information`, `recommended_diagnostic_steps`

### Cisco IOS XE RESTCONF

- **Host**: `devnetsandboxiosxec9k.cisco.com` (via `CISCO_SANDBOX_HOST`)
- **Auth**: Basic Auth via `CISCO_SANDBOX_USERNAME` / `CISCO_SANDBOX_PASSWORD`
- **TLS**: configurable via `CISCO_SANDBOX_VERIFY_TLS`
- **Paths**: `/restconf/data/`, `/restconf/operations/`, `/`
- **Live access**: not performed in this release

### In-memory Telemetry Store

- **Keyed by**: `(vendor, device_id, interface)`
- **Poller**: opt-in background task; 45s vendor timeout, 150s cycle, 5s shutdown
- **Freshness**: computed at read time from `last_successful_fetched_at`
- **States**: HEALTHY, STALE, POLLING_FAILED, UNKNOWN, UNCONFIGURED

---

## Data Flow Example: Investigation Workflow

```mermaid
sequenceDiagram
    participant User[Operator]
    participant FE[React Frontend]
    API[FastAPI Backend] -->|Auth & Tenant Context| Auth[Auth/Middleware]
    Auth -->|Sets GUC| RLS[PostgreSQL RLS]
    RLS -->|Tenant-isolated Queries| DB[PostgreSQL 16]
    API -->|Agent Request| ADK[Google ADK Agent]
    ADK -->|Tool Calls| MCP[MCP Server]
    MCP -->|Tenant-isolated Queries| DB
    API -->|Telemetry Requests| Store[In-memory Store]
    Store -->|Freshness Computation| Freshness[Read-time Freshness]
    API -->|Response| FE[React Frontend]
    FE -->|Display| User
```

## Security Boundaries

- **Cross-tenant isolation**: Organization A cannot access Organization B's data (verified at runtime)
- **Credential isolation**: No hardcoded credentials; `NETOPS_DATABASE_URL` env var pattern
- **Read-only MCP tools**: org_id parameter ignored if tenant context GUC exists
- **Fail-closed RLS**: omitting GUC returns zero rows
- **Device access**: read-only; no remediation actions implemented

---

## Technology Stack

| Layer | Technology |
| --- | --- |
| **Frontend** | React, Mermaid, Markdown, Vite |
| **Backend** | FastAPI, SQLAlchemy 2.0, Alembic |
| **Database** | PostgreSQL 16, Row-Level Security |
| **AI/ML** | Google ADK, Gemini LLM (optional) |
| **Integration** | Cisco IOS XE RESTCONF (optional) |
| **Deployment** | uvicorn, requirements.txt, .env |

---

## Key Interfaces

| Interface | Path | Description |
| --- | --- | --- |
| **Investigation** | `POST /api/investigations/` | Start investigation |
| **Investigation History** | `GET /api/investigations/` | List investigations |
| **Telemetry Latest** | `GET /api/telemetry/latest` | Read latest readings |
| **Telemetry Status** | `GET /api/telemetry/status` | Poller status snapshot |
| **MCP Tools** | Via MCP Server | 7 read-only tools |
| **Agent Analysis** | `POST /analyze` | ADK agent invocation |

---
*Architecture diagram consistent with actual source code implementation. For detailed component descriptions, see `docs/architecture.md`.*

---
*Generated for GitHub Portfolio Presentation — Milestone 9*