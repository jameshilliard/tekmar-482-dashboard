"""Shared projections for the web Viewfinder and archive MCP tools."""

import asyncio

from .frame_log import Row
from .frame_renderer import ReplayDecoder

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
    "notice",
    "gateway_ms",
)


def summary(row: Row, *, include_hex: bool = False) -> Row:
    keys = (*_SUMMARY, "hex", "wire_hex") if include_hex else _SUMMARY
    return {k: row[k] for k in keys if k in row}


def decode(renderer: ReplayDecoder, row: Row) -> Row:
    if not row.get("wire_hex"):
        return {"quality": "not_a_frame", "reason": row["name"]}
    try:
        return renderer.replay(row)
    except Exception as exc:
        return {"quality": "decoder_error", "reason": f"{type(exc).__name__}: {exc}"}


async def detail(row: Row, *, layout: bool) -> Row:
    def render() -> Row:
        decoded = decode(ReplayDecoder(), row)
        keys = [
            "name",
            "quality",
            "reason",
            "fields",
            "notice",
            "message_id",
            "endpoints",
        ]
        if layout:
            keys.extend(("layout", "escapes"))
        return {
            "found": True,
            "captured": row,
            "current": {k: decoded[k] for k in keys if k in decoded},
        }

    return await asyncio.to_thread(render)
