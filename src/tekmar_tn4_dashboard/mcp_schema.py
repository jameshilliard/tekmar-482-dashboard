"""MCP argument semantics shared by live diagnostics, archive replay and pins."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from .history import TraceLayer

Port = Annotated[
    int,
    Field(
        ge=0,
        le=4,
        description="Physical bus index; omit for all buses and unscoped gateway records.",
    ),
]
MessageId = Annotated[
    int,
    Field(
        ge=0,
        le=1023,
        description="Numeric 10-bit native tN4 message ID, not a tRPC method or frame ID.",
    ),
]
Layer = Annotated[
    TraceLayer,
    Field(
        description="Use tn4 for per-port bus observations, trpc for host requests/replies, or omit to correlate layers. Older 485 archives can also contain host copies."
    ),
]
Quality = Annotated[
    Literal["good", "partial", "error", "info"],
    Field(
        description="Verdict at capture: decoded, valid but partly mapped, invalid, or informational. A device fault need not be an invalid frame."
    ),
]
StartTime = Annotated[
    float,
    Field(
        ge=0,
        allow_inf_nan=False,
        description="Inclusive Unix timestamp in seconds (not gateway uptime).",
    ),
]
EndTime = Annotated[
    float,
    Field(
        ge=0,
        allow_inf_nan=False,
        description="Exclusive Unix timestamp in seconds (not gateway uptime).",
    ),
]
AfterId = Annotated[
    int,
    Field(
        ge=0,
        le=2**63 - 1,
        description="Exclusive durable archive cursor; use next_after_id to continue.",
    ),
]
ThroughId = Annotated[
    int,
    Field(
        ge=0,
        le=2**63 - 1,
        description="Inclusive high watermark from the first archive page; reuse with identical filters.",
    ),
]
ArchiveId = Annotated[
    str,
    Field(
        pattern=r"^[0-9a-f]{32}$",
        description="Identity returned by archive_search on this dashboard, not the recorder run_id.",
    ),
]
FrameId = Annotated[
    int,
    Field(
        ge=1,
        le=2**63 - 1,
        description="Durable record id from archive_search in this archive. Do not use a live trace seq.",
    ),
]
PageSize = Annotated[
    int,
    Field(
        ge=1,
        le=64,
        description="Maximum records per page; start small and continue with the returned cursor when given.",
    ),
]
IncludeHex = Annotated[
    bool,
    Field(
        description="Include captured byte strings; leave false for compact searches and inspect individual matches instead."
    ),
]
IncludeLayout = Annotated[
    bool,
    Field(
        description="Return the larger byte/bit diagram for inspection; omit for a compact decoded result."
    ),
]


@contextmanager
def tool_input() -> Iterator[None]:
    try:
        yield
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
