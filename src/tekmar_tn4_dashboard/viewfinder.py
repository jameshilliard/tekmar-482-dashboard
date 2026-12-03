"""Read-only browser routes and agent annotations for the shared Viewfinder."""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .archive_view import detail, summary
from .frame_log import FrameRange, Row
from .frame_pins import MAX_NOTE, FramePins
from .history import TraceLayer
from .mcp_schema import ArchiveId, FrameId, IncludeLayout, tool_input

type Timestamp = Annotated[float, Query(ge=0, allow_inf_nan=False)]


def viewfinder_routes(store: FramePins | None) -> APIRouter:
    router = APIRouter(prefix="/api/viewfinder")

    def pins() -> FramePins:
        if store is None:
            raise HTTPException(409, "No frame log configured")
        return store

    @router.get("/history")
    async def history(
        archive_id: ArchiveId | None = None,
        through_id: Annotated[int, Query(ge=0, le=2**63 - 1)] | None = None,
        before_id: FrameId | None = None,
        layer: TraceLayer | None = None,
        quality: Literal["good", "partial", "error", "info"] | None = None,
        port: Annotated[int, Query(ge=0, le=4)] | None = None,
        start_at: Timestamp | None = None,
        end_at: Timestamp | None = None,
        limit: Annotated[int, Query(ge=1, le=64)] = 32,
    ) -> Row:
        log = pins().log
        if archive_id is not None and archive_id != log.archive_id:
            raise HTTPException(409, "The selected archive has changed")
        try:
            page = await log.page(
                FrameRange(
                    through_id=through_id,
                    layer=layer,
                    quality=quality,
                    port=port,
                    start_at=start_at,
                    end_at=end_at,
                ),
                limit,
                newest_first=True,
                before_id=before_id,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if page["archive_id"] != log.archive_id:
            raise HTTPException(409, "The selected archive has changed")
        page["records"] = [summary(row) for row in page["records"]]
        return page

    @router.get("/pins")
    async def pinned() -> Row:
        return await pins().list()

    @router.get("/{archive_id}/{collection}/{frame_id}")
    async def frame(
        archive_id: ArchiveId,
        collection: Literal["history", "pinned"],
        frame_id: FrameId,
    ) -> Row:
        source = pins()
        if archive_id != source.log.archive_id:
            raise HTTPException(404, "This is a different archive")
        if collection == "pinned":
            pin = await source.inspect(frame_id, layout=True)
            if pin is None:
                raise HTTPException(404, "Frame is no longer pinned")
            return pin
        row = await source.log.record(frame_id)
        if row is None:
            raise HTTPException(404, "Frame not retained in this archive")
        return await detail(row, layout=True)

    return router


def viewfinder_tools(
    mcp: MCPServer, store: FramePins | None, readonly: ToolAnnotations
) -> None:
    def pins() -> FramePins:
        if store is None:
            raise ValueError("No frame log configured; use --frame-log FILE")
        return store

    edit = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )

    @mcp.tool(title="Pin a decoded frame and note for the user", annotations=edit)
    async def viewfinder_pin(
        archive_id: ArchiveId,
        frame_id: FrameId,
        note: Annotated[
            str,
            Field(
                min_length=1,
                max_length=MAX_NOTE,
                description="Shared plain text: describe the observed field/value and distinguish interpretation from evidence. Replaces the previous note.",
            ),
        ],
        wire_offset: Annotated[
            int,
            Field(
                ge=0,
                description="Optional zero-based byte in captured.wire_hex, counting TPCK framing and escapes. Omit to show the whole frame without a mark.",
            ),
        ]
        | None = None,
    ) -> Row:
        """Pin an archived wire frame and a plain-text note for the dashboard user.

        Use archive_id and record id from archive_search (not live seq). Optionally
        highlight a zero-based byte in captured.wire_hex, including framing and
        escapes. Repeat to replace the note/highlight. Share the returned URL
        relative to this dashboard. Changes pins only; never writes to the gateway
        or source capture. Pins survive archive retention and service restarts.
        changed=false means the same note and offset are already pinned.
        At the 64-pin limit, inspect viewfinder_pins before removing any shared finding.
        """
        with tool_input():
            return await pins().put(archive_id, frame_id, note, wire_offset)

    @mcp.tool(title="List annotated frames in the Viewfinder", annotations=readonly)
    async def viewfinder_pins() -> Row:
        """List existing notes and browser links before pinning or editing a finding.

        Newest edits appear first. Each URL is relative to this dashboard and opens
        its saved presentation copy even if the recording has evicted the original.
        """
        with tool_input():
            return await pins().list()

    @mcp.tool(title="Inspect the saved copy of a pinned frame", annotations=readonly)
    async def viewfinder_frame(
        archive_id: ArchiveId, frame_id: FrameId, include_layout: IncludeLayout = False
    ) -> Row:
        """Read a pinned finding, its note/highlight and the current decode of its saved bytes.

        Use IDs from viewfinder_pins. Unlike archive_frame this still works after
        capture eviction. Set include_layout to review the marked physical byte
        before sharing or revising a note; found=false means no such pin.
        """
        with tool_input():
            source = pins()
            source.check_archive(archive_id)
            return await source.inspect(frame_id, layout=include_layout) or {
                "found": False
            }

    @mcp.tool(title="Remove one shared Viewfinder pin", annotations=edit)
    async def viewfinder_unpin(archive_id: ArchiveId, frame_id: FrameId) -> Row:
        """Remove a shared note and its saved copy, only when no longer needed.

        Take archive_id and record id from viewfinder_pins. removed=false means
        already absent. This invalidates the pin link, not the original archive record.
        """
        with tool_input():
            return await pins().remove(archive_id, frame_id)
