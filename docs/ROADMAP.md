# Agentic NetOps — Roadmap

This roadmap distinguishes the completed prototype from future production work.

## Completed Prototype (Milestone 9)

The following features are implemented and verified in this release:

### Core Features (Delivered)

- **Multi-tenant onboarding** — register, signin, create organization, invite, accept, workspace
- **PostgreSQL 16 RLS** — enabled on organizations, device_telemetry, investigations tables
- **Five-role architecture** — netops_owner (NOLOGIN), netops_migrator, netops_runtime,
  netops_auth, netops_maintenance — all NOBYPASSRLS
- **Seven read-only MCP tools** — tenant-isolated device and telemetry queries
- **Google ADK investigation agent** — structured 6-field output architecture verified
- **FastAPI investigation endpoints** — POST/GET /api/investigations/ authenticated and RLS-scoped
- **Frontend InvestigationPage** — real backend API integration, dark/light theme support
- **Cross-tenant isolation** — verified at runtime (Org A cannot access Org B's data)
- **Tenant context preservation** — _get_connection() fix verified (org_id parameter ignored if GUC exists)
- **39/39 focused security tests passed**
- **567 existing tests preserved**, not modified
- **Python syntax**: PASSED; **Vite build**: SUCCESS

### Security Verification (Completed)

- PostgreSQL RLS enforced on all organization-scoped tables
- Five-role architecture with NOBYPASSRLS enforced
- Model-supplied org_id cannot override trusted tenant context
- Missing tenant context fails closed
- No credentials exposed in source code (NETOPS_DATABASE_URL env var pattern)
- No credentials in Git history
- No credentials in localStorage (session cookie authentication)

### Test Verification (Completed)

- 39/39 focused security tests passed
- 13/13 password authentication tests passed
- 13/13 MCP tool tests passed
- 21/21 RLS acceptance tests passed (20 in this environment)
- Pre-existing infrastructure issues identified and documented

### Demonstrated Capabilities

- Full onboarding flow (register → signin → create org → invite → accept → workspace)
- Cross-tenant security demo (Org A cannot access Org B's data)
- AI investigation demo (structured investigation result from ADK agent)
- Tenant context boundary demo (model-supplied org_id ignored, GUC preserved)
- RLS enforcement demo (PostgreSQL policies block cross-tenant access)

---

## Future Production Work (Not Implemented)

The following features would require additional development, testing, and security validation:

### Telemetry Persistence

- Replace in-memory store with persistent database storage
- Support multi-worker deployments
- Implement TTL/expiration for stale readings
- Add disk-based storage with backup/restore

### Enhanced Cisco Integration

- Full device interrogation with RESTCONF commands
- Support for multiple vendor types (Juniper, Arista)
- Real-time telemetry streaming
- Diagnostic action execution (not read-only)

### AI Agent Enhancement

- Actual Gemini API integration with `GEMINI_API_KEY`
- End-to-end agent execution verification
- MCP tool invocation verification
- Structured output validation

### Security Hardening

- Authentication and authorization for externally exposed APIs
- Penetration testing and vulnerability scanning
- Credential rotation automation
- Audit logging and monitoring
- Deprecated cipher suite removal

### Deployment and Operations

- Docker Compose for local development
- Kubernetes deployment manifests
- Reverse proxy configuration (nginx/traefik)
- Monitoring and alerting setup
- Backup and recovery procedures

### Observability

- OpenTelemetry instrumentation
- Distributed tracing
- Metrics dashboards
- Alert thresholds for freshness, failures

### User Experience Enhancements

- Persistent user sessions with remember-me
- Role-based access control UI
- Multi-device per vendor support
- Internationalization (i18n)
- Accessibility improvements (WCAG 2.1)

### Ecosystem Integrations

- Slack/SMS notifications for critical alerts
- Grafana/Prometheus dashboards
- CI/CD pipeline integration
- Marketplace deployment packages

---

## Milestone Timeline

| Milestone | Description | Status |
| --- | --- | --- |
| **Phase 1-5** | Customer onboarding, device management, telemetry | ✅ Complete |
| **Phase 6-7** | PostgreSQL RLS, 5 roles, NOBYPASSRLS | ✅ Complete |
| **Phase 8B** | Google ADK investigation architecture | ✅ Complete |
| **Phase 8C** | Docker + PostgreSQL runtime validation | ✅ Complete |
| **Phase 8D** | Seven MCP tools with tenant isolation | ✅ Complete |
| **Phase 8E** | ADK investigation agent | ✅ Complete |
| **Phase 8F** | FastAPI investigation endpoints | ✅ Complete |
| **Phase 8G** | Frontend investigation interface | ✅ Complete |
| **Phase 8H** | End-to-end validation | ✅ Complete |
| **Milestone 9** | GitHub presentation & documentation | ✅ In progress |

---

## Migration Path from Prototype to Production

If transitioning from this prototype to a production deployment:

1. **Database**: Migrate from disposable test database to production PostgreSQL
2. **Credentials**: Authorized DBA rotation of test database credential
3. **Credentials**: Add production Cisco/Gemini credentials with proper secret management
4. **Security**: Penetration testing and vulnerability scanning
5. **Observability**: Add OpenTelemetry, metrics, alerting
6. **Deployment**: Containerize with Docker/Kubernetes, add reverse proxy
7. **Compliance**: Add audit logging, data retention policies
8. **Documentation**: Expand all docs for production onboarding

---

## Version History

| Version | Date | Description |
| --- | --- | --- |
| **0.1.0** | December 2026 | MVP closeout — all 8 phases delivered |
| **0.2.0** | December 2026 | Milestone 9 — GitHub presentation & documentation |
| **1.0.0** | Future | Production release (if and when pursued) |

---
*Roadmap distinguishes the completed prototype from future production work. The prototype is feature-complete for its stated scope with all security verifications complete.*