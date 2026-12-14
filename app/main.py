from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.api.agent import (
    AgentAnalysisError,
    AgentTimeoutError,
    analyze_telemetry,
    analyze_telemetry_offline,
)
from app.agents.agent import mcp_toolset
from app.api.schemas import (
    AnalyzeResponse,
    HealthResponse,
    IntegrationAgent,
    IntegrationBackend,
    IntegrationMcp,
    IntegrationVendor,
    IntegrationsResponse,
)
from app.api.telemetry import ingest_telemetry
from app.cisco import CiscoTelemetryError, fetch_telemetry
from app.connectors import (
    SandboxConnectorError,
    available_vendors,
    make_connector,
)
from app.auth.dependencies import (
    get_authenticated_user,
    check_organization_membership,
    establish_tenant_context,
)
from app.db.session import dispose_db, init_db
from app.db.uow_fastapi import get_uow
from app.db.models import DeviceTelemetry
from app.diagnosis import DiagnosisResult, diagnose_network_issue
from app.freshness import assess_freshness, read_stale_threshold_seconds
from app.inventory import Vendor
from app.telemetry import NetworkTelemetry
from app.telemetry_poller import PollerStatus, TelemetryPoller
from app.telemetry_store import TelemetryStore

logger = logging.getLogger(__name__)


def _database_configured() -> bool:
    """Return whether a database URL is configured for this process."""

    return bool(os.environ.get("NETOPS_DATABASE_URL"))


@asynccontextmanager
async def app_lifespan(app: FastAPI):
    """Application lifespan for telemetry, MCP, and database resources.

    Creates one application-owned :class:`TelemetryStore` and builds a
    :class:`TelemetryPoller` from environment configuration via
    :func:`TelemetryPoller.from_config`. Polling is disabled by default and is
    only started when ``NETOPS_POLL_ENABLED`` is set to a truthy value.

    If ``NETOPS_DATABASE_URL`` is configured, the existing database engine and
    session factory are initialized without creating tables or opening a
    connection proactively. If it is unset, the application remains fully
    usable for non-database functionality.

    The store and poller are attached to ``app.state`` so the
    ``GET /telemetry/latest`` endpoint can read stored readings without
    initiating any poll or network call.

    On shutdown, the poller is stopped cleanly if it was started, the shared
    MCP toolset is closed, and initialized database resources are disposed.
    """

    store = TelemetryStore()
    poller = TelemetryPoller.from_config(store, enabled=_polling_enabled())

    app.state.telemetry_store = store
    app.state.telemetry_poller = poller
    # Read once at startup so every request in this process applies the same
    # operator-configured threshold. Invalid values fall back to the default.
    app.state.telemetry_stale_threshold_seconds = read_stale_threshold_seconds()

    database_configured = _database_configured()
    startup_complete = False

    try:
        # Initialize only when explicitly configured. This creates the engine
        # and session factory but does not connect or create tables; schema
        # management remains an Alembic responsibility.
        if database_configured:
            await init_db()

        if poller.enabled:
            await poller.start()

        startup_complete = True
        yield
    finally:
        # Shutdown cleanup operations are independent: failure of one must not
        # prevent the others. Capture the poller and database shutdown errors
        # so they can be re-raised after all cleanup is attempted.
        poller_stop_error = None
        if poller.is_running:
            try:
                await poller.stop()
            except Exception as exc:  # noqa: BLE001 - log and continue shutdown
                poller_stop_error = exc
                logger.warning("Telemetry poller shutdown failed", exc_info=True)

        # Close the shared MCP toolset so its stdio subprocess is terminated
        # when the application shuts down.
        try:
            await mcp_toolset.close()
        except Exception as exc:  # noqa: BLE001 - log and continue shutdown
            logger.warning("MCP toolset shutdown failed", exc_info=True)

        database_stop_error = None
        if database_configured:
            try:
                await dispose_db()
            except Exception as exc:  # noqa: BLE001 - log and continue shutdown
                database_stop_error = exc
                logger.warning("Database shutdown failed", exc_info=True)

        # Do not let cleanup errors replace a startup failure. On a normal
        # shutdown, preserve the existing poller-error precedence, then
        # surface a database disposal error if no poller error occurred.
        if startup_complete:
            if poller_stop_error is not None:
                raise poller_stop_error
            if database_stop_error is not None:
                raise database_stop_error


def _polling_enabled() -> bool:
    """Return whether background polling is enabled.

    Controlled by the ``NETOPS_POLL_ENABLED`` environment variable. Disabled
    by default so importing or constructing the application never starts
    polling or makes a live network call.
    """

    value = os.environ.get("NETOPS_POLL_ENABLED", "").strip().lower()
    return value in {"1", "true", "yes", "on"}


app = FastAPI(title="Agentic NetOps", lifespan=app_lifespan)
DASHBOARD_PATH = Path(__file__).parent / "dashboard" / "index.html"


@app.post("/api/organizations/{org_id}/members")
async def verify_organization_member(
    org_id: str,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
    established_org: uuid.UUID = Depends(establish_tenant_context),
) -> dict:
    """Verify that an authenticated user is an active member of the
    requested organization and establish transaction-local tenant context.

    Dependency injection order enforces the required security sequence:

    1. ``get_uow`` creates a request-scoped UnitOfWork.
    2. ``get_authenticated_user`` validates the Bearer token and returns
       the user ID (HTTP 401 if missing/invalid/expired/revoked).
    3. ``check_organization_membership`` verifies the user has an active
       membership in ``org_id`` (HTTP 403 if not a member).
    4. ``establish_tenant_context`` is only reached after both above pass;
       it calls ``uow.begin()`` and ``uow.set_organization_context(str(org_id))``.

    The endpoint uses ``uow.session`` for any tenant-scoped database
    operations. On successful verification, the transaction is committed
    and tenant context is cleared. On exception, the transaction is
    rolled back and tenant context is cleared.

    Args:
        org_id: Organization UUID extracted from the path parameter.

    Returns:
        ``{"status": "member_verified", "org_id": "<org_uuid>", """
    try:
        # Perform tenant-scoped database verification using the request-scoped UoW session.
        from sqlalchemy import select
        from app.db.models import Organization

        session = uow.session

        # Verify organization exists
        result = await session.execute(
            select(Organization).where(Organization.id == org)
        )
        organization = result.scalar_one_or_none()

        if organization is None:
            await uow.rollback()
            raise HTTPException(
                status_code=403,
                detail="Organization not found",
            )

        # Commit the transaction and clear tenant context
        await uow.commit()

        return {
            "status": "member_verified",
            "org_id": str(org),
            "user_id": str(authenticated_user),
        }

    except HTTPException:
        raise
    except Exception as e:
        await uow.rollback()
        raise HTTPException(
            status_code=500,
            detail="Internal server error during organization verification",
        ) from e


@app.get("/")
def read_root() -> dict[str, str]:
    return {"message": "Agentic NetOps is running"}


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    return HTMLResponse(DASHBOARD_PATH.read_text(encoding="utf-8"))


@app.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    return {
        "status": "ok",
        "service": "agentic-netops",
    }


@app.post("/telemetry", response_model=NetworkTelemetry)
def receive_telemetry(telemetry: NetworkTelemetry) -> NetworkTelemetry:
    return ingest_telemetry(telemetry)


@app.get("/telemetry/latest")
def read_latest_telemetry(request: Request) -> dict:
    """Return the latest stored telemetry readings from the poller.

    This is read-only: it only returns data already persisted in the
    application-owned :class:`TelemetryStore`. It never initiates a poll or
    performs any external network request.

    The response includes, for each stored reading, the vendor/device/interface
    identity, the latest poll attempt and its outcome, the last successful
    measurement and its timestamps, consecutive failure count, and any
    sanitized error. This lets consumers distinguish fresh (recently and
    successfully collected) from stale or unavailable data.

    Each reading also carries a nested ``freshness`` object derived at read
    time from ``last_successful_fetched_at``. Freshness is never persisted, so
    a successful poll automatically recovers a reading without a repair step.
    The top-level ``readings``, ``count``, and ``generated_at`` contract is
    unchanged.

    When no readings have been stored, returns an empty ``readings`` list with
    HTTP ``200``.
    """

    store: TelemetryStore = request.app.state.telemetry_store
    threshold_seconds = getattr(
        request.app.state,
        "telemetry_stale_threshold_seconds",
        None,
    )
    if threshold_seconds is None:
        threshold_seconds = read_stale_threshold_seconds()

    # One clock read for the whole response so every reading is assessed
    # against the same instant and ``generated_at`` describes that instant.
    now = datetime.now(timezone.utc)

    readings = []
    for reading in store.get_all():
        payload = reading.model_dump()
        payload["freshness"] = assess_freshness(
            reading,
            now=now,
            threshold_seconds=threshold_seconds,
        ).model_dump(mode="json")
        readings.append(payload)

    return {
        "readings": readings,
        "count": len(readings),
        "generated_at": now.isoformat(timespec="seconds"),
    }


@app.get("/telemetry/status", response_model=PollerStatus)
def read_telemetry_status(request: Request) -> PollerStatus:
    """Return the telemetry poller's configuration and last-cycle status.

    This is read-only: it reads the application-owned poller from
    ``request.app.state`` and never starts a poll or contacts a device. The
    endpoint returns HTTP ``503`` only when no poller is available, which can
    happen if the application lifespan has not run.
    """

    poller = getattr(request.app.state, "telemetry_poller", None)
    if poller is None:
        raise HTTPException(
            status_code=503,
            detail="Telemetry poller is unavailable.",
        )
    return poller.status()


@app.post("/diagnose", response_model=DiagnosisResult)
def diagnose_network(telemetry: NetworkTelemetry) -> DiagnosisResult:
    return diagnose_network_issue(telemetry)


@app.get("/cisco/telemetry")
def cisco_telemetry(interface: str | None = None) -> dict:
    """Fetch live Cisco IOS XE RESTCONF telemetry and run the standard diagnosis.

    This is additive: existing endpoints and their response contracts are
    unchanged. Missing (probe/calculation) metrics arrive as ``null`` so the
    diagnosis reflects only what the device actually reported.
    """
    try:
        telemetry = fetch_telemetry(interface=interface)
    except CiscoTelemetryError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Cisco telemetry retrieval failed.",
        ) from exc

    diagnosis = diagnose_network_issue(telemetry)

    return {
        "source": "cisco",
        "telemetry": telemetry.model_dump(),
        **diagnosis,
    }


# ---------------------------------------------------------------------------
# NEW: Telemetry API endpoints (organization-scoped, RLS-enforced)
# These read from the PostgreSQL ``device_telemetry`` table, which is
# protected by RLS using ``app.current_organization_id``.
# ---------------------------------------------------------------------------

@app.get("/api/telemetry/latest")
def api_telemetry_latest(
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
) -> dict:
    """Return the latest stored telemetry readings for the authenticated organization."""
    from sqlalchemy import select

    session = uow.session

    result = session.execute(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.organization_id == org)
        .order_by(DeviceTelemetry.timestamp.desc())
        .limit(50)
    )
    readings = result.scalars().all()

    output = []
    for r in readings:
        output.append(
            {
                "vendor": r.source,
                "device_id": str(r.device_id),
                "interface": r.interface,
                "telemetry": r.telemetry_json or {},
                "diagnosis": r.diagnosis_json or {},
                "error": r.error,
                "timestamp": (
                    r.timestamp.isoformat()
                    if r.timestamp.tzinfo
                    else r.timestamp.isoformat() + "Z"
                ),
                "fetched_at": (
                    r.fetched_at.isoformat()
                    if r.fetched_at.tzinfo
                    else r.fetched_at.isoformat() + "Z"
                ),
                "last_successful_timestamp": (
                    r.last_successful_timestamp.isoformat()
                    if r.last_successful_timestamp
                    and r.last_successful_timestamp.tzinfo
                    else None
                ),
                "last_successful_fetched_at": (
                    r.last_successful_fetched_at.isoformat()
                    if r.last_successful_fetched_at
                    and r.last_successful_fetched_at.tzinfo
                    else None
                ),
                "last_poll_outcome": r.last_poll_outcome,
                "consecutive_failures": r.consecutive_failures,
            }
        )

    return {
        "readings": output,
        "count": len(output),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@app.get("/api/telemetry/devices/{device_id}")
def api_telemetry_device(
    device_id: uuid.UUID,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
) -> dict:
    """Return telemetry for a specific device within the authenticated organization."""
    from sqlalchemy import select
    from app.db.models import Device

    # Verify the device belongs to the organization.
    dev_result = session.execute(
        select(Device).where(Device.id == device_id, Device.organization_id == org)
    )
    device = dev_result.scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found or access denied.")

    result = session.execute(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == device_id)
        .order_by(DeviceTelemetry.timestamp.desc())
        .limit(50)
    )
    readings = result.scalars().all()

    output = []
    for r in readings:
        output.append(
            {
                "vendor": r.source,
                "device_id": str(r.device_id),
                "interface": r.interface,
                "telemetry": r.telemetry_json or {},
                "diagnosis": r.diagnosis_json or {},
                "error": r.error,
                "timestamp": (
                    r.timestamp.isoformat()
                    if r.timestamp.tzinfo
                    else r.timestamp.isoformat() + "Z"
                ),
                "fetched_at": (
                    r.fetched_at.isoformat()
                    if r.fetched_at.tzinfo
                    else r.fetched_at.isoformat() + "Z"
                ),
                "last_successful_timestamp": (
                    r.last_successful_timestamp.isoformat()
                    if r.last_successful_timestamp
                    and r.last_successful_timestamp.tzinfo
                    else None
                ),
                "last_successful_fetched_at": (
                    r.last_successful_fetched_at.isoformat()
                    if r.last_successful_fetched_at
                    and r.last_successful_fetched_at.tzinfo
                    else None
                ),
                "last_poll_outcome": r.last_poll_outcome,
                "consecutive_failures": r.consecutive_failures,
            }
        )

    return {
        "device_id": str(device_id),
        "organization_id": str(org),
        "readings": output,
        "count": len(output),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@app.get("/api/telemetry/devices/{device_id}/interfaces")
def api_telemetry_device_interfaces(
    device_id: uuid.UUID,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
) -> dict:
    """Return the distinct interfaces that have telemetry for a device."""
    from sqlalchemy import select
    from app.db.models import Device

    # Verify the device belongs to the organization.
    dev_result = session.execute(
        select(Device).where(Device.id == device_id, Device.organization_id == org)
    )
    device = dev_result.scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found or access denied.")

    result = session.execute(
        select(DeviceTelemetry.interface).where(DeviceTelemetry.device_id == device_id).distinct()
    )
    interfaces = [row[0] for row in result.all()]

    return {"device_id": str(device_id), "interfaces": interfaces}


@app.get("/api/telemetry/devices/{device_id}/history")
def api_telemetry_device_history(
    device_id: uuid.UUID,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
) -> dict:
    """Return the historical telemetry for a device."""
    from sqlalchemy import select
    from app.db.models import Device

    # Verify the device belongs to the organization.
    dev_result = session.execute(
        select(Device).where(Device.id == device_id, Device.organization_id == org)
    )
    device = dev_result.scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found or access denied.")

    result = session.execute(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == device_id)
        .order_by(DeviceTelemetry.timestamp.desc())
    )
    readings = result.scalars().all()

    output = []
    for r in readings:
        output.append(
            {
                "interface": r.interface,
                "timestamp": (
                    r.timestamp.isoformat()
                    if r.timestamp.tzinfo
                    else r.timestamp.isoformat() + "Z"
                ),
                "fetched_at": (
                    r.fetched_at.isoformat()
                    if r.fetched_at.tzinfo
                    else r.fetched_at.isoformat() + "Z"
                ),
                "source": r.source,
                "telemetry": r.telemetry_json or {},
                "diagnosis": r.diagnosis_json or {},
                "error": r.error,
                "last_poll_outcome": r.last_poll_outcome,
                "consecutive_failures": r.consecutive_failures,
            }
        )

    return {
        "device_id": str(device_id),
        "readings": output,
        "count": len(output),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@app.post("/api/telemetry/devices/{device_id}/collect")
async def api_telemetry_collect(
    device_id: uuid.UUID,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
) -> dict:
    """Trigger a one-time telemetry collection for a device.

    Performs a Cisco IOS XE RESTCONF fetch and stores the result in the
    ``device_telemetry`` table. The device must belong to the authenticated
    organization.
    """
    from os import environ
    from app.cisco import CiscoDevice, CiscoClient, CiscoTelemetryError
    from app.db.models import Device, NetworkTelemetry
    from app.diagnosis import diagnose_network_issue

    # Verify the device belongs to the organization.
    from sqlalchemy import select as _sa_select

    dev_result = session.execute(
        _sa_select(Device).where(Device.id == device_id, Device.organization_id == org)
    )
    device = dev_result.scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found or access denied.")

    # Build CiscoDevice from environment variables.
    host = environ.get("CISCO_SANDBOX_HOST")
    username = environ.get("CISCO_SANDBOX_USERNAME", "")
    password = environ.get("CISCO_SANDBOX_PASSWORD", "")
    verify_tls = (
        environ.get("CISCO_SANDBOX_VERIFY_TLS", "false").strip().lower() == "true"
    )

    if not host:
        raise CiscoTelemetryError(
            "Cisco device host is not configured (set CISCO_SANDBOX_HOST)."
        )

    cisco_device = CiscoDevice(
        host=host,
        username=username,
        password=password,
        api_root="/restconf",
        timeout=10.0,
        verify_tls=verify_tls,
    )
    cisco_client = CiscoClient(cisco_device)

    try:
        telemetry = cisco_client.get_json("")
        now = datetime.now(timezone.utc)

        # Store the result.
        telemetry_reading = DeviceTelemetry(
            organization_id=org,
            device_id=device_id,
            interface=telemetry.get("interface", "unknown"),
            timestamp=datetime.fromisoformat(telemetry.get("timestamp", now.isoformat()))
            if isinstance(telemetry.get("timestamp"), str)
            else now,
            fetched_at=now,
            source="cisco",
            telemetry_json=telemetry,
            diagnosis_json=(
                diagnose_network_issue(NetworkTelemetry(**telemetry)).model_dump()
                if telemetry
                else None
            ),
            last_successful_timestamp=now,
            last_successful_fetched_at=now,
            last_poll_outcome="success",
            consecutive_failures=0,
        )
        session.add(telemetry_reading)
        await uow.commit()

        return {
            "device_id": str(device_id),
            "interface": telemetry.get("interface", "unknown"),
            "source": "cisco",
            "status": "collected",
            "message": "Telemetry collection succeeded.",
        }
    except CiscoTelemetryError as exc:
        # Store the failure.
        failure_reading = DeviceTelemetry(
            organization_id=org,
            device_id=device_id,
            interface="unknown",
            timestamp=datetime.now(timezone.utc),
            fetched_at=datetime.now(timezone.utc),
            source="cisco",
            error=str(exc),
            last_poll_outcome="failure",
            consecutive_failures=1,
        )
        session.add(failure_reading)
        await uow.commit()

        return {
            "device_id": str(device_id),
            "interface": "unknown",
            "source": "cisco",
            "status": "failed",
            "message": str(exc),
        }
    except Exception as exc:
        # Store the unexpected error.
        failure_reading = DeviceTelemetry(
            organization_id=org,
            device_id=device_id,
            interface="unknown",
            timestamp=datetime.now(timezone.utc),
            fetched_at=datetime.now(timezone.utc),
            source="cisco",
            error=f"Collection failed: {type(exc).__name__}",
            last_poll_outcome="failure",
            consecutive_failures=1,
        )
        session.add(failure_reading)
        await uow.commit()

        return {
            "device_id": str(device_id),
            "interface": "unknown",
            "source": "cisco",
            "status": "failed",
            "message": f"Collection failed: {type(exc).__name__}",
        }


@app.get("/api/telemetry/status")
async def api_telemetry_status(
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: uuid.UUID = Depends(get_authenticated_user),
    org: uuid.UUID = Depends(check_organization_membership),
) -> dict:
    """Return the telemetry store status for the authenticated organization."""
    from sqlalchemy import select, func

    result = session.execute(
        select(
            DeviceTelemetry.device_id,
            DeviceTelemetry.interface,
            DeviceTelemetry.last_poll_outcome,
            func.count().label("reading_count"),
        )
        .where(DeviceTelemetry.organization_id == org)
        .group_by(DeviceTelemetry.device_id, DeviceTelemetry.interface, DeviceTelemetry.last_poll_outcome)
    )
    rows = result.all()

    by_device: dict[str, dict] = {}
    for device_id, interface, outcome, count in rows:
        did = str(device_id)
        if did not in by_device:
            by_device[did] = {"interfaces": [], "total": 0, "success": 0, "failure": 0}
        by_device[did]["total"] += count
        if outcome == "success":
            by_device[did]["success"] += count
        else:
            by_device[did]["failure"] += count
        if interface:
            by_device[did]["interfaces"].append(interface)

    return {
        "organization_id": str(org),
        "devices": by_device,
        "total_readings": sum(r["total"] for r in by_device.values()),
        "total_success": sum(r["success"] for r in by_device.values()),
        "total_failure": sum(r["failure"] for r in by_device.values()),
    }

def list_vendors() -> dict[str, list[str]]:
    """Return the list of vendor connectors currently registered."""

    return {"vendors": available_vendors()}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _llm_configured() -> tuple[bool, str]:
    """Best-effort check that the agent's model credentials exist.

    ``reachable`` still depends on ``/analyze`` succeeding; presence of keys
    only means the model *might* run.
    """

    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(key):
            return True, (
                "Model credentials configured; "
                "run the agent to confirm reachability."
            )
    return False, "No model credentials configured. Set GEMINI_API_KEY."


def _mcp_available() -> bool:
    try:
        import app.mcp.server  # noqa: F401
    except Exception:
        return False
    return True


@app.get("/integrations", response_model=IntegrationsResponse)
def integrations_status() -> IntegrationsResponse:
    """Aggregate connectivity + inventory status for every vendor.

    Read-only: only performs reachability probes and inventory reads against
    configured devices. Missing configuration is reported honestly rather than
    as a healthy device, and credential-safe error messages are surfaced.
    """

    # Read agent status from the process environment *before* the vendor loop,
    # because make_connector() runs load_dotenv() internally and would
    # repopulate keys such as GEMINI_API_KEY from .env.
    configured, detail = _llm_configured()

    vendors: list[IntegrationVendor] = []
    for vendor in available_vendors():
        checked = _now_iso()
        entry = IntegrationVendor(
            vendor=vendor,
            label=Vendor(vendor).value.title(),
            last_checked=checked,
        )
        try:
            # Reflect the *current process environment* rather than re-reading
            # .env: from_env(environ) skips load_dotenv() when ``environ`` is
            # supplied, so a value cleared (or monkey-patched) in the process
            # env is respected instead of being re-injected from .env.
            connector = make_connector(
                Vendor(vendor), environ=dict(os.environ)
            )
        except RuntimeError as exc:
            # Both SandboxConnectorError and CiscoTelemetryError derive from
            # RuntimeError and carry a credential-safe "not configured" message.
            entry.error = str(exc)
            vendors.append(entry)
            continue
        except Exception as exc:  # noqa: BLE001 - surface, do not crash endpoint
            entry.error = "Unable to initialize device connector."
            vendors.append(entry)
            continue

        entry.configured = True
        entry.host = getattr(connector, "host", None)

        try:
            reachable = connector.connectivity_check()
        except RuntimeError as exc:
            entry.error = str(exc)
            reachable = False
        except Exception as exc:  # noqa: BLE001
            entry.error = f"Device connectivity check failed: {type(exc).__name__}"
            reachable = False
        entry.reachable = reachable

        if reachable:
            try:
                inventory = connector.fetch_inventory()
            except Exception as exc:  # noqa: BLE001
                entry.error = "Device inventory could not be read."
            else:
                entry.hostname = inventory.hostname
                entry.interfaces = [intf.name for intf in inventory.interfaces]
                entry.interface_count = len(entry.interfaces)

        vendors.append(entry)

    return IntegrationsResponse(
        backend=IntegrationBackend(),
        agent=IntegrationAgent(configured=configured, detail=detail),
        mcp=IntegrationMcp(available=_mcp_available(), detail="Module importable."),
        vendors=vendors,
        generated_at=_now_iso(),
    )


def _resolve_connector(vendor: str):
    """Build the connector for ``vendor`` or raise a 404/503 HTTPException."""

    try:
        vendor_value = Vendor(vendor)
    except ValueError:
        raise HTTPException(
            status_code=404,
            detail=f"Unsupported vendor '{vendor}'.",
        )

    try:
        return make_connector(vendor_value)
    except SandboxConnectorError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc


@app.get("/vendors/{vendor}/telemetry")
def vendored_telemetry(vendor: str, interface: str | None = None) -> dict:
    """Fetch telemetry for ``vendor`` and run the standard diagnosis.

    This generalizes the ``/cisco/telemetry`` route to every supported vendor.
    Missing (probe/calculation) metrics arrive as ``null`` so the diagnosis
    reflects only what the device actually reported.
    """

    connector = _resolve_connector(vendor)

    try:
        telemetry = connector.fetch_telemetry(interface=interface)
    except SandboxConnectorError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Telemetry retrieval failed.",
        ) from exc

    diagnosis = diagnose_network_issue(telemetry)

    return {
        "source": vendor,
        "telemetry": telemetry.model_dump(),
        **diagnosis,
    }


@app.get("/vendors/{vendor}/inventory")
def vendored_inventory(vendor: str) -> dict:
    """Return a device/interface inventory snapshot for ``vendor``."""

    connector = _resolve_connector(vendor)

    try:
        inventory = connector.fetch_inventory()
    except SandboxConnectorError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Inventory retrieval failed.",
        ) from exc

    return {"source": vendor, "inventory": inventory.model_dump()}


@app.post("/analyze", response_model=AnalyzeResponse)
async def analyze_network(telemetry: NetworkTelemetry) -> AnalyzeResponse:
    try:
        result = await analyze_telemetry(telemetry)
    except AgentTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail="Agent analysis timed out.",
        ) from exc
    except AgentAnalysisError as exc:
        raise HTTPException(
            status_code=503,
            detail="Agent analysis is currently unavailable.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Agent analysis failed.",
        ) from exc

    return {
        "device_id": telemetry.device_id,
        "interface": telemetry.interface,
        "status": "completed",
        "analysis": result,
    }


@app.post("/analyze/demo")
async def analyze_telemetry_demo(telemetry: NetworkTelemetry) -> dict:
    """Run the ADK agent with a deterministic fake model and real MCP tool.

    Demonstrates the full ADK->MCP execution path without live Gemini or
    external services. Returns a structured result including the tool call,
    tool result, and final agent response.
    """

    try:
        return await analyze_telemetry_offline(telemetry)
    except AgentTimeoutError as exc:
        return JSONResponse(
            status_code=504,
            content={
                "detail": "Agent analysis timed out.",
                "execution_status": "timeout",
            },
        )
    except asyncio.TimeoutError as exc:
        # The wrapped analyze_telemetry_offline raised asyncio.TimeoutError
        # directly (e.g., when patched in tests). Return a 504 with a
        # structured timeout detail rather than letting it propagate.
        return JSONResponse(
            status_code=504,
            content={
                "detail": "Agent analysis timed out.",
                "execution_status": "timeout",
            },
        )
    except AgentAnalysisError as exc:
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Agent analysis failed.",
                "execution_status": "failed",
            },
        )

@app.post("/api/investigations/", response_model=dict, summary="Start a new network investigation")
async def start_investigation(
    request: Request,
    user_question: str,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: str = Depends(get_authenticated_user),
    org: str = Depends(check_organization_membership),
    org_id: str = Depends(establish_tenant_context),
):
    # ... (implementation from investigations.py)
    import uuid
    from app.db.queries import list_authorized_devices
    from app.db.session import get_async_session
    from sqlalchemy import select as sa_select

    try:
        authorized_devices = await list_authorized_devices(org_id)
        device_ids = [d["id"] for d in authorized_devices]
    except Exception:
        device_ids = []

    # For now, return a basic response without running the full agent
    # (agent integration will be added in Phase 8E)
    investigation_id = str(uuid.uuid4())

    # Create a basic investigation record
    async with get_async_session() as session:
        from app.db.models import Investigation
        investigation = Investigation(
            id=uuid.uuid4(),
            organization_id=uuid.UUID(org_id),
            user_id=uuid.UUID(authenticated_user),
            device_id=(uuid.UUID(device_ids[0]) if device_ids else None),
            question=user_question,
            status="running",
            result_json={},
            created_at=func.now(),
            updated_at=func.now(),
            completed_at=None,
        )
        session.add(investigation)
        await session.commit()
        await session.refresh(investigation)

    return {
        "investigation_id": investigation_id,
        "organization_id": org_id,
        "user_id": authenticated_user,
        "device_id": device_ids[0] if device_ids else None,
        "question": user_question,
        "status": "running",
        "result_json": {},
        "created_at": str(investigation.created_at) if investigation.created_at else None,
        "updated_at": str(investigation.updated_at) if investigation.updated_at else None,
        "completed_at": None,
    }


@app.get("/api/investigations/", response_model=list, summary="List investigation history")
async def list_investigations(
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: str = Depends(get_authenticated_user),
    org: str = Depends(check_organization_membership),
    org_id: str = Depends(establish_tenant_context),
):
    from sqlalchemy import select as sa_select
    from app.db.models import Investigation

    async with get_async_session() as session:
        await uow.begin()
        await uow.set_organization_context(org_id)

        stmt = select(Investigation).where(
            Investigation.organization_id == org_id
        ).order_by(Investigation.created_at.desc())
        result = await session.execute(stmt)
        investigations = result.scalars().all()

        await uow.commit()

        return [
            {
                "id": str(inv.id),
                "organization_id": str(inv.organization_id),
                "user_id": str(inv.user_id),
                "device_id": str(inv.device_id) if inv.device_id else None,
                "question": inv.question,
                "status": inv.status,
                "result_json": inv.result_json,
                "created_at": str(inv.created_at) if inv.created_at else None,
                "updated_at": str(inv.updated_at) if inv.updated_at else None,
                "completed_at": str(inv.completed_at) if inv.completed_at else None,
            }
            for inv in investigations
        ]


@app.get("/api/investigations/{investigation_id}", response_model=dict, summary="Retrieve investigation by ID")
async def get_investigation(
    investigation_id: str,
    uow: UnitOfWork = Depends(get_uow),
    authenticated_user: str = Depends(get_authenticated_user),
    org: str = Depends(check_organization_membership),
    org_id: str = Depends(establish_tenant_context),
):
    from sqlalchemy import select as sa_select
    from app.db.models import Investigation

    async with get_async_session() as session:
        await uow.begin()
        await uow.set_organization_context(org_id)

        stmt = select(Investigation).where(
            Investigation.id == investigation_id,
            Investigation.organization_id == org_id
        )
        result = await session.execute(stmt)
        investigation = result.scalar_one_or_none()

        await uow.commit()

        if investigation is None:
            raise HTTPException(
                status_code=404,
                detail="Investigation not found or access denied.",
            )

        return {
            "id": str(investigation.id),
            "organization_id": str(investigation.organization_id),
            "user_id": str(investigation.user_id),
            "device_id": str(investigation.device_id) if investigation.device_id else None,
            "question": investigation.question,
            "status": investigation.status,
            "result_json": investigation.result_json,
            "created_at": str(investigation.created_at) if investigation.created_at else None,
            "updated_at": str(investigation.updated_at) if investigation.updated_at else None,
            "completed_at": str(investigation.completed_at) if investigation.completed_at else None,
        }

