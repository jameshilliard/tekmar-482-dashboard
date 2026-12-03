"""Project nested logical fields onto the canonical, escaped TPCK wire frame."""

from typing import Literal, NotRequired, TypedDict

from tekmar_tn4 import Packet
from tekmar_tn4.protocol.tpck import ESC, serialize

type Values = dict[str, str | int | float]
type Coverage = Literal["unknown", "invalid", "unused"]


class Bit(TypedDict):
    hi: int
    lo: int
    label: str
    meaning: NotRequired[str]
    coverage: NotRequired[Coverage]


class Span(TypedDict):
    label: str
    kind: str
    compact_label: NotRequired[str]
    size: NotRequired[int]  # Logical width, replaced by the exclusive wire end.
    end: NotRequired[int]
    children: NotRequired[list["Span"]]
    bits: NotRequired[list[Bit]]
    notes: NotRequired[Values]
    column: NotRequired[str]
    coverage: NotRequired[Coverage]
    unknown_notes: NotRequired[list[str]]


class Diagram(TypedDict):
    wire_hex: str
    wire_format: NotRequired[Literal["tpck", "485", "raw"]]
    layout: list[Span]
    escapes: list[int]


def field(size: int, label: str, kind: str = "field") -> Span:
    leaf: Span = {"size": size, "label": label, "kind": kind}
    if kind == "unknown":
        leaf["coverage"] = "unknown"
    return leaf


def span(raw: bytes, label: str, kind: str) -> Span:
    return field(len(raw), label, kind)


def group(
    label: str,
    children: list[Span],
    notes: Values | None = None,
    *,
    column: str | None = None,
) -> Span:
    node: Span = {"label": label, "kind": "group", "children": children}
    if notes:
        node["notes"] = notes
    if column:
        node["column"] = column
    return node


def diagram(
    packet: Packet,
    payload: Span,
    *,
    literal_header: bool = False,
    stock_485: bool = False,
) -> Diagram:
    literal_header = literal_header or stock_485
    wire = serialize(packet, literal_header=literal_header)
    escapes: list[int] = []
    pos = 1  # SOF is a delimiter, not a stuffed data byte.

    def project(node: Span) -> Span:
        nonlocal pos
        if "children" in node:
            return {**node, "children": [project(child) for child in node["children"]]}
        leaf = node.copy()
        for _ in range(leaf.pop("size")):
            if pos >= len(wire) - 1:
                raise ValueError("annotated field extends beyond the TPCK frame")
            if (not literal_header or pos >= 3) and wire[pos] == ESC:
                escapes.append(pos)
                pos += 1
            pos += 1
        leaf["end"] = pos
        return leaf

    items: list[Span] = [
        {"label": "SOF", "kind": "boundary", "end": 1},
        project(field(1, f"Length: {len(packet.data)} B", "length")),
        project(field(1, f"Type: {packet.type:#04x}", "type")),
        project(payload),
        project(field(1, "Checksum", "checksum")),
        {"label": "EOF", "kind": "boundary", "end": len(wire)},
    ]
    if pos != len(wire) - 1:
        raise ValueError("annotated payload width differs from the TPCK length")
    for i in (0, 1, 2, 4, 5):
        items[i]["column"] = "framing"
    return {
        "wire_hex": wire.hex(),
        "layout": items,
        "escapes": escapes,
        "wire_format": "485" if stock_485 else "raw" if literal_header else "tpck",
    }


def opaque(
    packet: Packet, label: str = "Undecoded bytes", *, literal_header: bool = False
) -> Diagram:
    leaves = [span(packet.data, label, "unknown")] if packet.data else []
    return diagram(packet, group("Payload", leaves), literal_header=literal_header)


def tcp_record(packet: Packet, payload: Span) -> Diagram:
    """Offsets into decoded TCP hex pairs; no UART stuffing, checksum or delimiters."""
    return byte_diagram(
        bytes([packet.type]) + packet.data,
        [
            field(1, f"Type: {packet.type:#04x}", "type") | {"column": "framing"},
            payload,
        ],
    )


def byte_diagram(raw: bytes, spans: list[Span]) -> Diagram:
    """Project ordinary unescaped bytes, without inventing a serial envelope."""
    offset = 0

    def project(node: Span) -> Span:
        nonlocal offset
        if "children" in node:
            return {**node, "children": [project(c) for c in node["children"]]}
        leaf = node.copy()
        offset += leaf.pop("size")
        leaf["end"] = offset
        return leaf

    layout = [project(node) for node in spans]
    if offset != len(raw):
        raise ValueError("Annotated field widths do not match the record")
    return {"wire_hex": raw.hex(), "layout": layout, "escapes": []}
