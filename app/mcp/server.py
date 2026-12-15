from typing import Optional, Any

import asyncio

from mcp.server.fastmcp import FastMCP

from app.mcp.network_tools import get_device_health
from app.telemetry import NetworkTelemetry
from app.db.queries import (
    list_authorized_devices,
    get_device_details,
    get_latest_telemetry,
    get_interface_telemetry,
    get_historical_telemetry,
    get_collection_status,
    compare_telemetry_periods,
)


mcp = FastMCP("Agentic NetOps")


@mcp.tool()
def check_device_health(
    device_id: str,
    interface: str,
    timestamp: str,
    cpu_percent: Optional[float],
    memory_percent: Optional[float],
    bandwidth_mbps: Optional[float],
    packet_loss_percent: Optional[float],
    latency_ms: Optional[float],
    interface_status: str,
) -> dict:
    """Analyze network telemetry and return device health and detected anomalies."""

    telemetry = NetworkTelemetry(
        device_id=device_id,
        interface=interface,
        timestamp=timestamp,
        cpu_percent=cpu_percent,
        memory_percent=memory_percent,
        bandwidth_mbps=bandwidth_mbps,
        packet_loss_percent=packet_loss_percent,
        latency_ms=latency_ms,
        interface_status=interface_status,
    )

    return get_device_health(telemetry)


# Helper to run async queries from sync MCP tools
def _run_async(coro):
    """Run an async coroutine in the MCP event loop context."""
    try:
        return asyncio.get_event_loop().run_until_complete(coro)
    except RuntimeError:
        # No event loop running; create one
        return asyncio.run(coro)


# ---- Phase 8D: Seven read-only MCP tools ----

@mcp.tool()
def list_authorized_devices(org_id) -> list[dict]:
    """Return all devices authorized for the given organization.

    Uses the transaction-local tenant context for RLS enforcement.
    Returns a list of device summaries.
    """
    from app.db.queries import list_authorized_devices as _query

    async def _run():
        return await _query(org_id)

    return _run_async(_run())


@mcp.tool()
def get_device_details(device_id, org_id) -> Optional[dict]:
    """Return details for a specific device within the organization.

    Returns None if the device does not exist or is not owned by the organization.
    """
    from app.db.queries import get_device_details as _query

    async def _run():
        return await _query(device_id, org_id)

    return _run_async(_run())


@mcp.tool()
def get_latest_telemetry(device_id, org_id) -> Optional[dict]:
    """Return the most recent telemetry reading for a device within the organization.

    Returns None if no telemetry exists for the device.
    """
    from app.db.queries import get_latest_telemetry as _query

    async def _run():
        return await _query(device_id, org_id)

    return _run_async(_run())


@mcp.tool()
def get_interface_telemetry(device_id, interface, org_id) -> Optional[dict]:
    """Return telemetry for a specific interface of a device within the organization.

    Returns None if no telemetry exists for the given interface.
    """
    from app.db.queries import get_interface_telemetry as _query

    async def _run():
        return await _query(device_id, interface, org_id)

    return _run_async(_run())


@mcp.tool()
def get_historical_telemetry(
    device_id, start_time, end_time, org_id, limit: int = 100
) -> list[dict]:
    """Return telemetry readings for a device within a time range and organization.

    Bounded by ``limit`` (default 100) to prevent excessive queries.
    Returns readings sorted by fetched_at descending.
    """
    from app.db.queries import get_historical_telemetry as _query

    async def _run():
        return await _query(device_id, start_time, end_time, org_id, limit=limit)

    return _run_async(_run())


@mcp.tool()
def get_collection_status(device_id, org_id) -> dict:
    """Return the collection status for a device within the organization.

    Includes the last successful fetch, last outcome, and consecutive failures.
    """
    from app.db.queries import get_collection_status as _query

    async def _run():
        return await _query(device_id, org_id)

    return _run_async(_run())


@mcp.tool()
def compare_telemetry_periods(
    device_id,
    start1,
    end1,
    start2,
    end2,
    org_id,
    limit: int = 100,
) -> dict:
    """Compare two time-period collections of telemetry for a device within an organization.

    Returns a dict with:
    - ``period1``: readings from ``start1`` to ``end1``
    - ``period2``: readings from ``start2`` to ``end2``
    - ``added``: readings in period1 but not in period2
    - ``removed``: readings in period2 but not in period1
    - ``common``: readings present in both periods (by fetched_at + interface)
    """
    from app.db.queries import compare_telemetry_periods as _query

    async def _run():
        return await _query(device_id, start1, end1, start2, end2, org_id, limit=limit)

    return _run_async(_run())


if __name__ == "__main__":
    mcp.run()