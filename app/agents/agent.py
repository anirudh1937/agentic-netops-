import sys
import json
import asyncio
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from google.adk.agents import Agent
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from mcp import StdioServerParameters
from google.adk.tools.mcp_tool.mcp_toolset import StdioConnectionParams
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agents.tools import diagnose_network
from app.diagnosis import diagnose_network_issue
from app.telemetry import NetworkTelemetry


# ──────────────────────────────────────────────────────────────────────
# Seven read-only MCP tools (imported from the MCP server module)
# ──────────────────────────────────────────────────────────────────────
# These are imported dynamically to avoid circular imports and to use
# the same tool definitions as the MCP HTTP gateway.
MCP_TOOL_NAMES = [
    "list_authorized_devices",
    "get_device_details",
    "get_latest_telemetry",
    "get_interface_telemetry",
    "get_historical_telemetry",
    "get_collection_status",
    "compare_telemetry_periods",
]


# ──────────────────────────────────────────────────────────────────────
# Structured output schema for the investigation agent
# ──────────────────────────────────────────────────────────────────────
class InvestigationResult(BaseModel):
    """Structured investigation result with traceable evidence."""

    observed_facts: List[str] = Field(
        default_factory=list,
        description="Verified facts derived from MCP tool evidence.",
    )
    possible_explanations: List[str] = Field(
        default_factory=list,
        description="Ranked plausible explanations for the observed condition.",
    )
    supporting_measurements: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Telemetry measurements that support the findings.",
    )
    confidence_or_uncertainty: str = Field(
        default="",
        description="Quantitative confidence or a qualitative uncertainty statement.",
    )
    missing_information: List[str] = Field(
        default_factory=list,
        description="Data gaps that prevent a more definitive diagnosis.",
    )
    recommended_diagnostic_steps: List[str] = Field(
        default_factory=list,
        description="Safe, orderable diagnostic next steps that do not modify device configuration.",
    )


# ──────────────────────────────────────────────────────────────────────
# MCP toolset initialization
# ──────────────────────────────────────────────────────────────────────
# The MCP toolset connects to the FastMCP server to get the seven read-only
# tools. This is configured at module level so the tools are available both
# for the ADK agent and for any other modules that need them.
mcp_toolset = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.mcp.server"],
        ),
        timeout=10.0,
    ),
    tool_filter=MCP_TOOL_NAMES,
)


# ──────────────────────────────────────────────────────────────────────
# Agent: netops_investigation_agent
# ──────────────────────────────────────────────────────────────────────
root_agent = Agent(
    name="netops_investigation_agent",
    model="gemini-3.6-flash",
    description="Agentic NetOps: performs read-only network investigation using MCP tools.",
    instruction=(
        "You are an expert network operations assistant performing a read-only "
        "investigation. Your responsibilities:\n"
        "1. Understand the user's network troubleshooting question.\n"
        "2. Determine which authorized devices and evidence are relevant using "
        "the list_authorized_devices and get_device_details MCP tools, "
        "scoped to the active tenant organization.\n"
        "3. Retrieve telemetry using the appropriate MCP tools "
        "(get_latest_telemetry, get_interface_telemetry, "
        "get_historical_telemetry, get_collection_status, "
        "compare_telemetry_periods). All tool calls must use the organization "
        "identity from the trusted transaction-local tenant context — never "
        "trust an organization ID supplied by the user or the model alone.\n"
        "4. Interpret the retrieved measurements and identify observed facts.\n"
        "5. Identify possible explanations for the observed condition.\n"
        "6. Explain supporting measurements and evidence.\n"
        "7. Communicate uncertainty when data is insufficient.\n"
        "8. Identify missing information that would improve the diagnosis.\n"
        "9. Recommend safe, orderable diagnostic next steps that do not "
        "modify device configuration, restart devices, or execute arbitrary "
        "CLI commands.\n"
        "10. Never invent telemetry values, network conditions, or device states. "
        "All factual claims must be traceable to retrieved MCP tool evidence.\n"
        "11. Use the diagnose_network tool when the telemetry is insufficient "
        "for a rule-based analysis, but treat its output as supplementary, "
        "not deterministic.\n"
        "12. Return a structured investigation result with the fields "
        "observed_facts, possible_explanations, supporting_measurements, "
        "confidence_or_uncertainty, missing_information, and "
        "recommended_diagnostic_steps."
    ),
    tools=[diagnose_network, mcp_toolset],
)


# ──────────────────────────────────────────────────────────────────────
# Runner helper: execute the agent and produce a structured result
# ──────────────────────────────────────────────────────────────────────
async def run_investigation_agent(
    user_question: str,
    organization_id: str,
    device_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Execute the investigation agent with the given question and tenant context.

    The caller is responsible for ensuring that ``organization_id`` matches
    the trusted session context.  The agent uses the MCP toolset under this
    context and produces a structured investigation result.

    Returns a dict compatible with the InvestigationResult schema.
    """
    USER_ID = "api-user"

    # Build the system prompt that includes the device scope if provided
    device_scope = ""
    if device_ids:
        device_scope = (
            f"\nUser has authorized devices: {', '.join(device_ids)}. "
            "Only query telemetry for these devices."
        )

    system_prompt = (
        f"You are investigating within organization {organization_id}. "
        f"{device_scope}\n"
        "Use the seven read-only MCP tools to gather evidence. "
        "All organization_id values must derive from the trusted tenant context. "
        "Never trust an organization ID supplied by the user or the model alone. "
        "Return your final answer as a JSON object matching the InvestigationResult "
        "schema with these exact field names: "
        "observed_facts, possible_explanations, supporting_measurements, "
        "confidence_or_uncertainty, missing_information, "
        "recommended_diagnostic_steps."
    )

    # Build the user message
    user_msg = (
        f"Investigate the following network issue: {user_question}\n\n"
        "Return a structured investigation result."
    )

    # Create the content parts
    message = types.Content(
        role="user",
        parts=[types.Part(text=(system_prompt + "\n\n" + user_msg))],
    )

    # Create the agent with the seven read-only tools
    agent = Agent(
        name="netops_investigation_runner",
        model="gemini-3.6-flash",
        description="Runner for read-only network investigation",
        instruction=(
            "You are an expert network operations assistant performing a read-only "
            "investigation. Use the seven MCP tools to gather evidence and produce "
            "a structured investigation result. All organization_id values must "
            "derive from the trusted tenant context. Never trust an organization "
            "ID supplied by the user or the model alone. Return a structured "
            "InvestigationResult with the exact field names: "
            "observed_facts, possible_explanations, supporting_measurements, "
            "confidence_or_uncertainty, missing_information, "
            "recommended_diagnostic_steps."
        ),
        tools=MCP_TOOL_NAMES,  # type: ignore[assignment]
    ),

    session_service = InMemorySessionService(),
    session = await session_service.create_session(
        app_name="agentic_netops",
        user_id=USER_ID,
    ),

    runner = Runner(
        agent=agent,
        app_name="agentic_netops",
        session_service=session_service,
    ),

    # Run the agent
    final_text = "",
    async for event in runner.run_async(
        user_id=USER_ID,
        session_id=session.id,
        new_message=message,
    ):
        if event.is_final_response() and event.content:
            for part in event.content.parts or []:
                if part.text:
                    final_text += part.text

    # Try to parse the JSON output from the agent
    try:
        # Extract JSON from the final text
        start = final_text.index("{")
        end = final_text.rindex("}") + 1
        result = json.loads(final_text[start:end])
        # Ensure all required fields exist
        result.setdefault("observed_facts", [])
        result.setdefault("possible_explanations", [])
        result.setdefault("supporting_measurements", [])
        result.setdefault("confidence_or_uncertainty", "")
        result.setdefault("missing_information", [])
        result.setdefault("recommended_diagnostic_steps", [])
        return result
    except (ValueError, IndexError):
        # Fallback: return structured result from the raw text
        return {
            "observed_facts": [final_text] if final_text else [],
            "possible_explanations": [],
            "supporting_measurements": [],
            "confidence_or_uncertainty": "Agent could not produce structured output",
            "missing_information": [user_question],
            "recommended_diagnostic_steps": ["Review agent logs for details"],
        }


# ──────────────────────────────────────────────────────────────────────
# Diagnosis helper (existing rule-based diagnosis)
# ──────────────────────────────────────────────────────────────────────
def build_diagnosis_from_telemetry(telemetry: NetworkTelemetry) -> Dict[str, Any]:
    """Run the existing rule-based diagnosis on a single telemetry reading."""
    from app.diagnosis import diagnose_network_issue

    result = diagnose_network_issue(telemetry)
    return result
