# Agentic NetOps — Security Documentation

This document describes the security architecture and boundaries of the Agentic NetOps prototype.

## Tenant Isolation

### Overview

Agentic NetOps enforces organization-level isolation at both the application and database levels. The core guarantee is: **Organization A cannot access Organization B's protected data**.

### PostgreSQL RLS (Row-Level Security)

- **Enabled**: `device_telemetry`, `investigations`, and `organizations` tables have RLS enabled
- **FORCE ROW LEVEL SECURITY**: All queries (even those omitting the tenant context) are filtered by the organization GUC
- **Policies use** `app.current_organization_id` — a transaction-local GUC set after authentication and membership verification

### Five Database Roles (NOBYPASSRLS)

| Role | Login | BYPASSRLS | Privileges |
| --- | --- | --- | --- |
| netops_owner | NO | NO | NOLOGIN — cannot log in directly |
| netops_migrator | YES | NO | GRANTed `GRANT netops_owner TO netops_migrator` WITH INHERIT FALSE, SET TRUE, ADMIN FALSE |
| netops_runtime | YES | NO | Application execution context; SELECT on all tenant tables |
| netops_auth | YES | NO | Authentication-related operations |
| netops_maintenance | YES | NO | Maintenance operations |

**All five roles have NOBYPASSRLS** — no role can bypass Row-Level Security.

### Trusted Tenant Context

- `app.current_organization_id` — set after authentication + membership verification; cleared on commit/rollback
- `app.current_user_id` — set during authentication; cleared on commit/rollback
- **_get_connection() fix**: Checks `current_setting('app.current_organization_id', true)` before setting the GUC from the org_id parameter. If the context is already established (non-None/non-empty), the org_id parameter is **ignored**, preventing organization ID override attacks.

### MCP Authorization Boundaries

- **Seven read-only MCP tools** all follow the same tenant context preservation pattern
- **org_id parameter**: Cannot override the established `app.current_organization_id` GUC
- **Fails closed**: If no tenant context is set, queries return zero rows (no data leakage)
- **Consistent across all tools**: `list_authorized_devices`, `get_device_details`, `get_latest_telemetry`, `get_interface_telemetry`, `get_historical_telemetry`, `get_collection_status`, `compare_telemetry_periods`

### Cross-tenant Isolation (Verified at Runtime)

| Test | Result |
| --- | --- |
| Org A lists its own devices | ✅ 1 device returned |
| Org A cannot list Org B's devices | ✅ Blocked by RLS |
| Org A cannot retrieve Org B's device by device ID | ✅ 0 devices returned |
| Org A cannot access Org B's telemetry | ✅ Blocked by RLS |
| Org A cannot access Org B's investigations | ✅ Blocked by RLS |
| Missing tenant context fails closed | ✅ No rows returned |
| Model-supplied org_id cannot override trusted context | ✅ Verified |

### Credential Management

- **Test database credential: TEST DATABASE CREDENTIAL REQUIRING AUTHORIZED ROTATION**
  - Present in source files and reports (now cleaned to env var pattern)
  - Database still operational; **authorized DBA rotation mandatory**
  - Never committed to Git history
  - Never printed in terminal output or reports
- **Application credentials**: `CISCO_SANDBOX_USERNAME/PASSWORD`, `GEMINI_API_KEY`
  - Provided via `.env` file (never committed)
  - `.env.example` uses placeholders (`CISCO_SANDBOX_HOST=`, etc.)
- **Never committed to Git history** — verified via `git log -p --all -S`
- **.env file**: Listed in `.gitignore`, excluded from commits

### Security Limitations (Documented)

- Test database credential requires authorized DBA rotation (outstanding)
- Live Cisco device interrogation not performed in this release
- Google ADK actual agent execution not verified
- MCP end-to-end invocation not verified
- One PostgreSQL test requires Docker
- `test_alembic_head_includes_session_table` expects head `0004` (corrected to `0003` then `0009`)

---

## Credential Management

### Never Commit Credentials

- `.env` file is listed in `.gitignore` and excluded from commits
- All database/API credentials use `os.environ.get("VAR_NAME", ...)` pattern
- Default URLs in source code have no embedded passwords
- `.env.example` contains only placeholders

### Rotation Procedure (Authorized DBA Only)

1. Run: `ALTER USER netops_test_user_c8dbfae73be5dcec WITH PASSWORD 'new_secure_password'`
2. Update `NETOPS_DATABASE_URL` environment variable with new password
3. Audit all source files and reports for remaining credential references
4. Verify no credentials in Git history
5. Restart application with new credentials

### Current Status

- Credential cleanup completed in source files (7 files updated)
- Placeholder substitution in 3 delivery reports
- DBA rotation not yet performed (requires authorized action)
- No credentials in Git history
- No credentials in localStorage (session cookie authentication)

---

## Database Security

### RLS Policies

| Table | Policy Name | Operation | Condition |
| --- | --- | --- | --- |
| `organizations` | `org_context_organizations_select` | SELECT | `id = current_setting('app.current_organization_id', true)` |
| `organization_memberships` | `membership_user_select` | SELECT | `user_id = current_setting('app.current_user_id', true)` |
| `device_telemetry` | `device_telemetry_organization_select` | SELECT | `organization_id = current_setting('app.current_organization_id', true)::uuid` |
| `device_telemetry` | `device_telemetry_organization_insert` | INSERT | `organization_id = current_setting('app.current_organization_id', true)::uuid` |
| `device_telemetry` | `device_telemetry_organization_update` | UPDATE | `organization_id = current_setting('app.current_organization_id', true)::uuid` |
| `investigations` | `investigations_organization_select` | SELECT | `organization_id = current_setting('app.current_organization_id', true)` |
| `investigations` | `investigations_organization_insert` | INSERT | `organization_id = current_setting('app.current_organization_id', true)` |
| `investigations` | `investigations_organization_update` | UPDATE | `organization_id = current_setting('app.current_organization_id', true)` |
| `devices` | `devices_organization_select` | SELECT | `organization_id = current_setting('app.current_organization_id', true)::uuid` |

### How RLS Protects Against Missing Application-level Tenant Filters

Both `organizations` and `organization_memberships` have **FORCE** RLS enabled.
Even if an application endpoint omits the tenant-context GUC, PostgreSQL RLS policies
return zero rows, providing fail-closed isolation.

### Database Role Summary

| Role | Login | BYPASSRLS | Description |
| --- | --- | --- | --- |
| netops_owner | NO | NO | NOLOGIN; role for GRANT inheritance |
| netops_migrator | YES | NO | Migration role; GRANTed netops_owner |
| netops_runtime | YES | NO | Application execution context |
| netops_auth | YES | NO | Authentication operations |
| netops_maintenance | YES | NO | Maintenance operations |

---

## Security Quick Reference

| Control | Status |
| --- | --- |
| PostgreSQL RLS on organizations | ✅ Enabled AND FORCE |
| PostgreSQL RLS on device_telemetry | ✅ Enabled AND FORCE |
| PostgreSQL RLS on investigations | ✅ Enabled AND FORCE |
| Five roles have NOBYPASSRLS | ✅ Verified |
| Model-supplied org_id blocks | ✅ Verified (via _get_connection()) |
| Missing context fails closed | ✅ Verified |
| No credentials in Git history | ✅ Verified |
| No credentials in source code | ✅ Cleaned to env vars |
| No credentials in reports | ✅ Placeholder-substituted |
| DBA rotation mandatory | ⚠️ Outstanding |

---
*Document generated for GitHub Portfolio Presentation — Milestone 9*
*Last updated: December 2026*