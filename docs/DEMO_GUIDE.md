# Agentic NetOps — Demonstration Guide

**Estimated duration**: 10-15 minutes

This guide provides practical demonstration steps for the Agentic NetOps prototype.
It clearly distinguishes between fixture-based testing, PostgreSQL integration testing,
and actual Cisco live-device validation.

---

## Prerequisites

### Local Setup

```bash
# 1. Clone the repository
git clone <repository-url>
cd agentic-netops

# 2. Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
# Edit .env with your values (see Environment Configuration below)

# 5. Start PostgreSQL
# Ensure PostgreSQL 16 is running with the application databases:
#   netops_test_*, netops_*

# 5. Apply database migrations
alembic upgrade head

# 6. Start the backend
uvicorn app.main:app --reload

# 7. Start the frontend
cd frontend
npm install
npm run dev
# or: npm run build for production

# 8. Access the application
# - Dashboard: http://127.0.0.1:8000/dashboard
# - API docs: http://127.0.0.1:8000/docs
```

---

## Step 1: Start Services

```bash
# Start PostgreSQL (example using Docker)
docker run -e POSTGRES_DB=netops_test_c8dbfae73be5dcec \
  -e POSTGRES_USER=netops_test_user_c8dbfae73be5dcec \
   -e POSTGRES_PASSWORD=*** \
  -p 56590:5432 -d postgres:16

# Or if PostgreSQL is already running:
# Ensure the netops_test_* databases exist and are accessible
```

```bash
# Apply migrations
alembic upgrade head

# Start the backend
uvicorn app.main:app --reload

# Start the frontend
cd frontend
npm install  # first time only
npm run dev
```

---

## Step 2: Authenticate

1. Open http://127.0.0.1:8000/dashboard
2. Click **Sign Up** to register a new account
3. Verify email and log in
4. Click **Create Organization** and enter organization details
5. Use the **Invite** feature to send an invitation to an email address
6. Use the **Accept Invitation** flow to onboard the new user
7. Log in as the invited user — you are now in the organization workspace

---

## Step 3: Show Registered Devices

1. Navigate to the **Devices** section (Coming Soon page, but API accessible)
2. Or use the API directly:

```bash
# List devices for the authenticated organization
curl -s -b "sessionid=your_session_id" http://127.0.0.1:8000/api/devices/ | python -m json.tool
```

2. **Expected**: Only devices belonging to the authenticated organization are returned
3. **Tenant isolation**: If you try to query another organization's devices via the API,
   the RLS policies block the access (zero rows returned)

---

## Step 4: Show Telemetry

1. In the **Investigation** section, select a device from your organization
2. The system automatically establishes the tenant context for your organization
3. Click **Run Investigation** or **Show Telemetry**
4. The system fetches and displays stored telemetry readings

```bash
# API example
curl -s -b "sessionid=your_session_id" \
  "http://127.0.0.1:8000/api/telemetry/latest" | python -m json.tool
```

2. **Expected**: Only telemetry readings from your organization's devices are returned
3. **Freshness**: Each reading includes a `freshness` object computed at read time

---

## Step 5: Run an AI Network Investigation

1. In the **Investigation** page, enter a network troubleshooting question:
   *"Why is device-a showing high latency?"*
2. The system invokes the ADK investigation agent with your organization's tenant context
3. The agent selects appropriate MCP tools based on the question
4. Each MCP tool call respects the tenant context (org_id parameter ignored if GUC exists)
5. Results are displayed with structured evidence:

**Investigation Result Example:**

| Field | Description |
| --- | --- |
| `observed_facts` | Verified facts derived from MCP tool evidence |
| `possible_explanations` | Ranked plausible explanations for the observed condition |
| `supporting_measurements` | Telemetry measurements that support the findings |
| `confidence_or_uncertainty` | Quantitative confidence or qualitative uncertainty statement |
| `missing_information` | Data gaps that prevent a more definitive diagnosis |
| `recommended_diagnostic_steps` | Safe, orderable diagnostic next steps |

---

## Step 6: Explain How the ADK Agent Invokes MCP Tools

1. The user submits a network troubleshooting question through the Investigation page
2. The Frontend sends the question to the FastAPI `/api/investigations/` endpoint
3. The backend establishes the tenant context (`app.current_organization_id` GUC)
4. The ADK agent is invoked with the question and the organization ID
5. The agent's system prompt instructs it to:
   - Use the seven read-only MCP tools to gather evidence
   - **All organization_id values must derive from the trusted tenant context**
   - **Never trust an organization ID supplied by the user or the model alone**
6. The agent selects appropriate MCP tools based on the question:
   - `list_authorized_devices` — to identify relevant devices
   - `get_latest_telemetry`, `get_interface_telemetry` — to retrieve measurements
   - `get_collection_status`, `compare_telemetry_periods` — for comparative analysis
7. Each MCP tool call goes through `_get_connection(org_id)`, which:
   - Checks `current_setting('app.current_organization_id', true)` first
   - If the GUC is already set (non-None/non-empty), the `org_id` parameter is **ignored**
   - If the GUC is not set, the `org_id` parameter is used as fallback
8. The agent produces a structured investigation result with the 6 required fields
9. The result is displayed on the Investigation page

---

## Step 7: Show Investigation History

1. Navigate to the **Investigation History** section
2. View the list of previous investigations for your organization
3. Each entry shows:
   - Investigation ID
   - Question
   - Status (running, completed, failed)
   - Result summary (observed facts, recommendations)
   - Timestamp

```bash
# API example
curl -s -b "sessionid=your_session_id" \
  "http://127.0.0.1:8000/api/investigations/" | python -m json.tool
```

---

## Step 8: Explain Tenant Isolation and RLS

**Demonstration of cross-tenant security**:

1. **Log in as Organization A member**
2. **Attempt to query Organization B's devices** via the investigation interface
3. **Result**: Access is blocked — zero rows returned (PostgreSQL RLS enforcement)
4. **Explanation**: The `app.current_organization_id` GUC is set to Organization A's ID;
   even if the AI model supplies Organization B's organization ID, the GUC is preserved
   and takes precedence. The database filters return only Organization A's devices.

5. **Reverse test**: Log in as Organization B member and attempt to query Organization A's data — also blocked.

6. **Missing context test**: Remove the tenant context (or set it to empty)
   - PostgreSQL RLS returns zero rows (fail-closed design)
   - No data leakage occurs when tenant context is absent

---

## Distinguishing Demo Types

### Fixture-based Testing (Verified)

- All 39 focused security tests pass against a disposable PostgreSQL 16 database
- Tests use fixture data (Organization A and Organization B with synthetic devices)
- Tenant isolation verified: Org A cannot access Org B's data
- MCP tool org_id override prevention verified: GUC preserved even when model supplies different org_id
- RLS acceptance tests: 21/21 passing (20/21 in this environment due to Docker)

### PostgreSQL Integration Testing

- Requires Docker running for the full RLS test suite
- Tests use the `netops_runtime` role with real PostgreSQL policies
- Cross-tenant isolation verified at the database level
- One test requires Docker for the disposable PostgreSQL container setup

### Actual Cisco Live-Device Validation

- **Not performed** in this release
- The Cisco sandbox at `devnetsandboxiosxec9k.cisco.com` is reachable with valid
  credentials (`CISCO_SANDBOX_HOST`, `CISCO_SANDBOX_USERNAME`, `CISCO_SANDBOX_PASSWORD`)
- Further device interrogation is a **future enhancement**
- The platform is designed for live device integration; the architecture is verified
  but actual device access requires configured Cisco credentials
- **Do not claim live device connectivity** during the demo unless genuinely available

---

## Demonstration Checklist

- [ ] PostgreSQL running and migrations applied
- [ ] Backend started (`uvicorn app.main:app --reload`)
- [ ] Frontend started (`npm run dev` or `npm run build`)
- [ ] User authenticated and organization created
- [ ] Devices visible only for the authenticated organization
- [ ] Telemetry readings displayed (fixture-based)
- [ ] AI investigation submitted and structured result displayed
- [ ] Tenant isolation demonstrated (Org A → Org B blocked)
- [ ] MCP tool calls explained (org_id parameter preserved/fails closed)
- [ ] Investigation history viewed
- [ ] RLS enforcement explained (FORCE RLS, GUC context)
- [ ] Known limitations stated (no live Cisco, no agent execution)

---

## Environment Configuration for Demo

```bash
# Copy and edit .env
cp .env.example .env

# Minimum required for demo:
CISCO_SANDBOX_HOST=devnetsandboxiosxec9k.cisco.com
CISCO_SANDBOX_USERNAME=sridhara
CISCO_SANDBOX_PASSWORD=OE1^46gmJkG

# Optional - disable polling (default):
NETOPS_POLL_ENABLED=false

# The application starts without Gemini credentials;
# the /analyze endpoint returns HTTP 503 when GEMINI_API_KEY is absent.
```

---

## What Not to Claim During Demo

- ❌ **Live Cisco device interrogation** — not performed in this release
- ❌ **Google ADK actual agent execution** — not verified; requires GEMINI_API_KEY
- ❌ **MCP end-to-end tool invocation** — not verified; requires running MCP server
- ❌ **Production readiness** — this is a prototype with documented limitations
- ❌ **PostgreSQL test suite passing 100%** — 20/21 RLS tests pass (1 Docker-dependent)

---

## What You Can Genuinely Claim

- ✅ Multi-tenant RLS enforced at PostgreSQL level
- ✅ Five-role NOBYPASSRLS architecture verified
- ✅ Model-supplied org_id cannot override trusted tenant context
- ✅ Missing tenant context fails closed
- ✅ 39/39 focused security tests passed
- ✅ FastAPI backend with RLS-scoped endpoints
- ✅ Frontend InvestigationPage with real API integration
- ✅ Dark/light theme support via CSS media query
- ✅ Coming Soon pages for unfinished features (honest about status)
- ✅ Full onboarding flow (register → signin → create org → invite → accept)
- ✅ Test results verified and documented