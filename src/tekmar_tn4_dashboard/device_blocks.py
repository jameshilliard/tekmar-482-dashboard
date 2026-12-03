"""Inspect the last native reports and refresh one observed path in Normal mode."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from functools import lru_cache

from tekmar_tn4 import (
    DeviceValue,
    FloorLimit,
    NativeAddress,
    NativeBlockQuery,
    NativeIdentity,
    NativeMessage,
    NativePath,
    NativeReader,
    OperatingPolicyBlock,
    RoomLimit,
    SnowmeltBlock,
    WritableBlock,
)
from tekmar_tn4.constants import DEFAULT_BLOCK_TIMEOUT
from tekmar_tn4.native import BlockKey
from tekmar_tn4.native_identity import check_identity
from tekmar_tn4.native_payloads import sensors
from tekmar_tn4.native_payloads.layouts import (
    BLOCK_SELECTORS,
    FILTER_DATA,
    LOCAL_SCHEDULE_OVERRIDE,
    ONBOARD_HUMIDITY_SETUP,
    RELAY_STATUS,
    LinkCounterBlock,
)
from tekmar_tn4.native_payloads.products import (
    AVAILABILITY_FIELDS,
    NativeProduct,
    block_selectors,
    identify_product,
)

from .feed import MAX_BLOCK_SAMPLES, Feed, Row, block_label
from .native_layout import native_spans
from .trace_view import native_quality
from .wire_layout import byte_diagram

BLOCK_TITLES = {
    0: "Identification",
    0x01: "Heating terminals and pumps",
    0x04: "Cooling setup",
    0x08: "Fan setup",
    FILTER_DATA: "Filter service",
    sensors.SETUP: "Sensor setup",
    0x14: "Device preferences",
    sensors.ROOM_STATS: "Room temperature statistics",
    **{
        slot.block: slot.name.replace("_", " ").capitalize() + " sensor"
        for slot in sensors.SensorSlot
    },
    RELAY_STATUS: "Relay outputs",
    LOCAL_SCHEDULE_OVERRIDE: "Local schedule override",
    0x58: "Floor cooling",
    0x97: "Heat pump availability",
    0xA3: "Humidity setup",
    ONBOARD_HUMIDITY_SETUP: "Onboard humidity setup",
    **{
        block.value: block.name.replace("_", " ").capitalize()
        for block in (
            *WritableBlock,
            *LinkCounterBlock,
            *FloorLimit,
            *RoomLimit,
            *OperatingPolicyBlock,
            *SnowmeltBlock,
        )
    },
}

# Gateway readings are related to these blocks, not additional payload bytes.
THERMOSTAT_SETTINGS = {
    key.value: {"block": block.value, "control": control}
    for key, block, control in (
        (DeviceValue.MODE_SETTING, WritableBlock.HEATING_SETUP, "mode"),
        (DeviceValue.HEAT_SETPOINTS, WritableBlock.HEATING_SETPOINTS, "heat"),
        (DeviceValue.COOL_SETPOINTS, WritableBlock.COOLING_SETPOINTS, "cool"),
        (DeviceValue.SLAB_SETPOINTS, WritableBlock.FLOOR_SETPOINTS, "floor"),
        (DeviceValue.FAN_PERCENT, WritableBlock.VENTILATION, "fan"),
        (
            DeviceValue.HUMIDITY_SETPOINT_MIN,
            WritableBlock.HUMIDITY_SETPOINTS,
            "humidity_min",
        ),
        (
            DeviceValue.HUMIDITY_SETPOINT_MAX,
            WritableBlock.DEHUMIDITY_SETPOINTS,
            "humidity_max",
        ),
    )
}


def ordered(keys: Iterable[BlockKey]) -> list[BlockKey]:
    return sorted(keys, key=lambda k: (k[0], -1 if k[1] is None else k[1]))


@lru_cache(maxsize=MAX_BLOCK_SAMPLES)
def describe_report(message: NativeMessage) -> Row:
    """Reuse unchanged payload diagrams when one field in the device list changes."""
    fields = message.decoded
    _, payload = native_spans(message, fields, expand_slot_mask=False)
    quality, reason = native_quality(message, fields, payload)
    diagram = byte_diagram(message.payload, [payload])
    return {
        "payload_hex": diagram["wire_hex"],
        "layout": diagram["layout"],
        "quality": quality,
        "reason": reason,
    }


def _entry(block: int, selector: int | None) -> Row:
    return {"block": block, "selector": selector, "title": BLOCK_TITLES.get(block)}


def thermostat_model_blocks(model: str) -> list[Row]:
    """Route-less preview: no read destination or assumed instance selector."""
    return [
        _entry(b, None)
        for b in sorted(NativeProduct(model, "thermostat").candidate_blocks)
        if b not in BLOCK_SELECTORS
    ]


def report_index(feed: Feed, key: str) -> list[Row]:
    peer = feed.peers[key]
    samples = feed.block_frames.get(key, {})
    keys = set(samples)
    if peer["node"]:
        path = NativePath(peer["port"], peer["subnet"], peer["node"])
        keys.update(_plan(feed, key, path, feed.native.identity(path)))
    unanswered = peer.get("unanswered_blocks", {})
    rows = []
    for k in ordered(keys):
        row = _entry(*k)
        if sample := samples.get(k):
            row.update(describe_report(sample.message))
        if block_label(k) in unanswered:
            row["no_reply"] = True
        rows.append(row)
    return rows


def _plan(
    feed: Feed, key: str, path: NativePath, identity: NativeIdentity | None
) -> list[BlockKey]:
    samples = feed.block_frames.get(key, {})
    keys: set[BlockKey] = {(0, None)}
    for k in samples:
        fields = feed.peers[key]["blocks"][block_label(k)]
        if (
            (k[0] not in BLOCK_SELECTORS or k[1] is not None)
            and "truncated" not in fields
            and fields.get("block_layout") != "ambiguous"
        ):
            keys.add(k)
    product = identity.product if identity else None
    if identity and not product:
        # A newer J may be absent from the native catalog. Use read hints only
        # when an unambiguous product number agrees with the tHA inventory.
        hint = identify_product(identity.product_number)
        address = feed.peers[key].get("address")
        inventory = feed.inventory.get(address) if isinstance(address, int) else None
        if (
            hint
            and inventory
            and inventory["port"] == path.port
            and inventory["model"] == hint.model
        ):
            product = hint
    if product:
        available: dict[int, int] = {}
        for block, field in AVAILABILITY_FIELDS.items():
            if sample := samples.get((block, None)):
                value = sample.decoded.get(field)
                if isinstance(value, int):
                    available[block] = value
        for b in product.candidate_blocks:
            keys.update(
                (b, s) for s in block_selectors(b, product, path.subnet, available)
            )
    return sorted(
        ordered(keys),
        key=lambda k: 0 if k[0] == 0 else 1 if k[0] in AVAILABILITY_FIELDS else 2,
    )


async def refresh_blocks(feed: Feed, reader: NativeReader, key: str) -> Row:
    peer = feed.peers.get(key)
    if not peer or not peer.get("node"):
        raise ValueError("Select an observed, addressable native device")
    path = NativePath(peer["port"], peer["subnet"], peer["node"])
    expected = feed.native.identity(path)
    plan = _plan(feed, key, path, expected)
    progress: Row = {
        "key": key,
        "phase": "reading",
        "completed": 0,
        "total": len(plan),
        "empty": 0,
        "missing": [],
    }
    feed.block_refresh = progress
    done: set[BlockKey] = set()
    try:
        while plan:
            b, s = plan.pop(0)
            progress.update(block=b, selector=s)
            feed.wake()
            if feed.peers.get(key) is not peer:
                raise RuntimeError("Device path changed during refresh")
            batch = await reader.read_block_group(
                path.port,
                NativeBlockQuery(path.address, b, s),
                source=NativeAddress(0, 0),
                timeout=DEFAULT_BLOCK_TIMEOUT,
            )
            if feed.peers.get(key) is not peer:
                raise RuntimeError("Device path changed during refresh")
            if batch.capture_lost:
                raise RuntimeError("Gateway lost capture during the block read")
            if not batch.tx_result or not batch.tx_result.completed_frame:
                raise RuntimeError("Gateway did not complete the block request")
            if batch.reports:
                frame = batch.require_report()
                fields = frame.decoded
                if b == 0:
                    check_identity(expected, fields)
                    expected = NativeIdentity.from_report(fields)
                    if expected is None:
                        raise RuntimeError("Device identity not confirmed")
                feed.remember_block(key, frame, fields)
                if not frame.message.payload[2]:
                    progress["empty"] += 1
            else:
                label = block_label((b, s))
                progress["missing"].append(label)
                feed.block_unanswered(key, label)
            done.add((b, s))
            progress["completed"] = len(done)
            if b == 0 and not batch.reports:
                raise RuntimeError("Device did not answer its identity read")
            if b == 0 or b in AVAILABILITY_FIELDS:
                plan = [k for k in _plan(feed, key, path, expected) if k not in done]
                progress["total"] = len(done) + len(plan)
        progress["phase"] = "complete"
        return progress
    except (Exception, asyncio.CancelledError) as err:
        progress.update(phase="stopped", error=str(err) or type(err).__name__)
        raise
    finally:
        # A reconnect or address move retires the old peer and its progress.
        if feed.peers.get(key) is not peer and feed.block_refresh is progress:
            feed.block_refresh = None
        feed.wake()
