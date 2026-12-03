"""Passive MCP access to archived wire evidence and the currently installed decoder."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .feed import Feed, Row
from .frame_log import FrameLog, FrameRange
from .frame_renderer import ReplayDecoder
from .history import TraceLayer

type Cursor = Annotated[int, Field(ge=0, le=2**63 - 1)]
type Quality = Literal["good", "partial", "error", "info"]
type Port = Annotated[int, Field(ge=0, le=4)]
type MessageId = Annotated[int, Field(ge=0, le=1023)]
type UnixTime = Annotated[float, Field(ge=0, allow_inf_nan=False)]
_SUMMARY = (
    "id",
    "run_id",
    "seq",
    "at",
    "layer",
    "direction",
    "port",
    "ports",
    "bus_mask",
    "timestamp_ds",
    "message_id",
    "name",
    "quality",
    "reason",
    "gateway_ms",
)


def _decode(renderer: ReplayDecoder, row: Row) -> Row:
    if not row.get("wire_hex"):
        return {"quality": "not_a_frame", "reason": row["name"]}
    try:
        return renderer.replay(row)
    except Exception as exc:
        # Keep the rest of the corpus usable when the parser under test fails.
        return {"quality": "decoder_error", "reason": f"{type(exc).__name__}: {exc}"}


def archive_tools(mcp: MCPServer, feed: Feed, readonly: ToolAnnotations) -> None:
    def archive() -> FrameLog:
        if feed.frame_log is None:
            raise ValueError(
                "No frame log configured; start the dashboard with --frame-log FILE"
            )
        return feed.frame_log

    @mcp.tool(annotations=readonly)
    async def archive_search(
        after_id: Cursor = 0,
        through_id: Cursor | None = None,
        layer: TraceLayer | None = None,
        port: Port | None = None,
        message_id: MessageId | None = None,
        captured_quality: Quality | None = None,
        start_at: UnixTime | None = None,
        end_at: UnixTime | None = None,
        limit: Annotated[int, Field(ge=1, le=64)] = 20,
        include_hex: bool = False,
    ) -> Row:
        """Search the persistent log in capture order. Quality and names are as captured.

        Save the returned through_id and page forward with next_after_id. IDs survive
        service restarts; after_id is exclusive, through_id inclusive. Time ranges are
        [start_at, end_at). retention_truncated means earlier IDs have been evicted.
        Use archive_frame or archive_coverage to run the current parser on these bytes.
        """
        result = await asyncio.to_thread(
            archive().page,
            FrameRange(
                after_id,
                through_id,
                layer,
                port,
                message_id,
                captured_quality,
                start_at,
                end_at,
            ),
            limit,
        )
        keys = (*_SUMMARY, "hex", "wire_hex") if include_hex else _SUMMARY
        result["records"] = [
            {k: row[k] for k in keys if k in row} for row in result["records"]
        ]
        return result

    @mcp.tool(annotations=readonly)
    async def archive_frame(
        frame_id: Annotated[int, Field(ge=1, le=2**63 - 1)],
        include_layout: bool = False,
    ) -> Row:
        """Read one durable ID, including captured fields and wire hex, and decode it again without I/O."""
        log = archive()

        def inspect() -> Row:
            page = log.page(FrameRange(after_id=frame_id - 1), 1)
            if not page["records"] or (row := page["records"][0])["id"] != frame_id:
                return {
                    "found": False,
                    "oldest_id": page["oldest_id"],
                    "latest_id": page["latest_id"],
                }
            decoded = _decode(ReplayDecoder(), row)
            keys: tuple[str, ...] = (
                "name",
                "quality",
                "reason",
                "fields",
                "notice",
                "message_id",
                "endpoints",
            )
            if include_layout:
                keys += ("layout", "escapes")
            return {
                "found": True,
                "captured": row,
                "current": {k: decoded[k] for k in keys if k in decoded},
            }

        return await asyncio.to_thread(inspect)

    @mcp.tool(annotations=readonly)
    async def archive_coverage(
        after_id: Cursor = 0,
        through_id: Cursor | None = None,
        layer: TraceLayer | None = None,
        port: Port | None = None,
        message_id: MessageId | None = None,
        captured_quality: Quality | None = None,
        start_at: UnixTime | None = None,
        end_at: UnixTime | None = None,
        limit: Annotated[int, Field(ge=1, le=256)] = 128,
    ) -> Row:
        """Replay one page from original packet bytes with the installed parser, never on the bus.

        Freeze through_id across pages AND across parser builds. Sum per-page counts;
        transitions compare the stored verdict (left) to today's (right). Examples
        are durable IDs for archive_frame. Unfiltered replay also catches regressions
        from previously good frames. An archive/capture gap isn't an invalid frame.
        """
        log = archive()

        def coverage() -> Row:
            page = log.page(
                FrameRange(
                    after_id,
                    through_id,
                    layer,
                    port,
                    message_id,
                    captured_quality,
                    start_at,
                    end_at,
                ),
                limit,
            )
            renderer = ReplayDecoder()
            current: Counter[str] = Counter()
            transitions: Counter[str] = Counter()
            examples: dict[str, int] = {}
            unresolved: Counter[tuple[str, str, int | None]] = Counter()
            first: dict[tuple[str, str, int | None], int] = {}
            for row in page.pop("records"):
                decoded = _decode(renderer, row)
                verdict = decoded["quality"]
                current[verdict] += 1
                change = f"{row['quality']} -> {verdict}"
                transitions[change] += 1
                examples.setdefault(change, row["id"])
                if verdict in {"partial", "error", "decoder_error"}:
                    key = (
                        verdict,
                        decoded.get("name", row["name"]),
                        decoded.get("message_id", row.get("message_id")),
                    )
                    unresolved[key] += 1
                    first.setdefault(key, row["id"])
            return {
                **page,
                "analyzed": current.total(),
                "current": dict(current),
                "transitions": dict(transitions),
                "example_ids": examples,
                "top_unresolved": [
                    {
                        "quality": k[0],
                        "name": k[1],
                        "message_id": k[2],
                        "count": n,
                        "example_id": first[k],
                    }
                    for k, n in unresolved.most_common(12)
                ],
            }

        return await asyncio.to_thread(coverage)
