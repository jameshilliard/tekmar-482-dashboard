"""Read-only inventory and capability-checked, explicitly requested settings."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from tekmar_tn4 import (
    AddressRevisions,
    AvailableInfo,
    ConnectionClosedError,
    DeviceAttributeBit,
    DeviceMode,
    DiscoveredDevice,
    GatewaySnapshot,
    InventoryDrainTimeoutError,
    TekmarTn4Client,
    TekmarTn4State,
    ThaSetback,
    TrpcCommand,
    TrpcPacket,
)
from tekmar_tn4.state import MessageApplyResult
from tekmar_tn4.units import degh_to_fahrenheit

from .feed import Feed, Row
from .presentation import data

_RETRY_INITIAL = 2
_RETRY_MAX = 60


def controls(device: DiscoveredDevice) -> list[str]:
    choices = {
        "heat": device.supports_heat_setpoint,
        "cool": device.supports_cool_setpoint,
        "floor": device.supports_slab_setpoint,
        "target": device.supports_setpoint_device,
        "fan": device.supports_fan_percent,
        "mode": device.supports_mode_setting,
        "humidity_min": device.attributes.humidity_setpoint_min,
        "humidity_max": device.attributes.humidity_setpoint_max,
    }
    return [name for name, active in choices.items() if active]


class Inventory:
    def __init__(self, feed: Feed) -> None:
        self.feed = feed
        self.devices: dict[int, DiscoveredDevice] = {}
        self.state: TekmarTn4State | None = None
        self._topology = AddressRevisions()
        self._link_error: ConnectionClosedError | InventoryDrainTimeoutError | None = (
            None
        )
        self.dirty = asyncio.Event()
        self._seen: set[str] = set()
        self.read_lock = asyncio.Lock()

    def observed_device(self, key: str) -> None:
        if key not in self._seen:
            self._seen.add(key)
            self.dirty.set()

    async def watch(self, client: TekmarTn4Client) -> None:
        # A cold gateway may have no tHA inventory until its first native reports.
        delay = _RETRY_INITIAL
        while True:
            self.dirty.clear()
            if await self.refresh(client):
                delay = _RETRY_INITIAL
                await self.dirty.wait()
                await asyncio.sleep(2)
            else:
                await asyncio.sleep(delay)
                delay = min(_RETRY_MAX, delay * 2)

    def _retire(self, addresses: set[int], discard: Callable[[set[int]], None]) -> None:
        discard(addresses)
        if self.state is not None:
            self.state.invalidate_devices(addresses)
        for address in addresses:
            self.devices.pop(address, None)
            self.feed.inventory.pop(address, None)

    def observe(
        self,
        discard: Callable[[set[int]], None],
        packet: TrpcPacket,
        command: TrpcCommand | None,
    ) -> None:
        if moved := self._topology.observe(packet):
            self._retire(moved, discard)
            self.dirty.set()
            self.feed.state(
                "Device addresses changed", inventory="awaiting rediscovery"
            )
            return
        address = packet.get("address")
        if address is not None and address not in self.devices:
            return
        if (
            self.state is not None
            and self.state.apply_message_result(packet, command)
            is MessageApplyResult.CHANGED
            and address is not None
        ):
            self._runtime(address)

    def _runtime(self, address: int) -> None:
        if self.state is None or (runtime := self.state.runtime(address)) is None:
            return
        row = self.feed.inventory.get(address)
        if row is not None:
            row["updated_seq"] = self.feed.seq + 1
            row["settings"] = data(runtime.decoded_values)
            row["raw_settings"] = data(runtime.raw_values)
            row["temperature_f"] = (
                degh_to_fahrenheit(runtime.current_temperature)
                if runtime.current_temperature is not None
                else None
            )

    async def refresh(self, client: TekmarTn4Client) -> bool:
        async with self.read_lock:
            if self._link_error is not None:
                raise self._link_error
            return await self._refresh(client)

    async def _refresh(self, client: TekmarTn4Client) -> bool:
        try:
            revision = self._topology.revision
            self.feed.status["inventory"] = "reading metadata"
            discovery = await client.discover(
                timeout=60, manage_reporting=False, setback_enable=None
            )
            found = {d.address: d for d in discovery.devices}
            if retired := {a for a, d in self.devices.items() if found.get(a) != d}:
                self._retire(retired, client.session.discard_device_updates)
            self.feed.state("Inventory received", inventory="reading configuration")
            records = await client.poll_devices(
                discovery.devices,
                protocol_version=discovery.gateway.protocol_version,
                timeout=2,
                include_setbacks=True,
            )
            # A move during either await needs a later scan, even for the same model.
            moved = self._topology.changed_since(revision)
            self.state = TekmarTn4State(
                discovery, AvailableInfo(GatewaySnapshot(discovery.gateway), records)
            )
            self.state.invalidate_devices(moved)
            self.devices = {a: d for a, d in found.items() if a not in moved}
            self.feed.inventory = {
                d.address: {
                    "key": f"tha:{d.address}",
                    "owner": self.feed.inventory[d.address]["owner"]
                    if d.address in self.feed.inventory
                    else uuid4().hex,
                    "updated_seq": self.feed.seq + 1,
                    "address": d.address,
                    "port": d.address_parts[0],
                    "model": d.model,
                    "family": d.kind.value if d.kind else None,
                    "software_version": d.software_version,
                    "settings": {},
                    "metadata": data(d),
                    "capabilities": {
                        b.name.lower(): d.attributes.supports(b)
                        for b in DeviceAttributeBit
                        if b.name
                    }
                    if d.attributes.raw is not None
                    else {},
                    "controls": controls(d),
                    "fan_step": d.fan_percent_step,
                    "setback_events": d.setback_events,
                }
                for d in self.devices.values()
            }
            for address in self.devices:
                self._runtime(address)
            self.feed.status["inventory"] = "awaiting rediscovery" if moved else "ready"
            self.feed.publish(
                "system",
                "info",
                "Configuration received",
                fields={"devices": len(records)},
            )
            return True
        except (ConnectionClosedError, InventoryDrainTimeoutError) as err:
            # The connection owner must restart the session. A new inventory
            # on this stream could consume the previous walk's late replies.
            self._link_error = err
            self._retire(set(self.devices), client.session.discard_device_updates)
            self.dirty.set()
            self.feed.state("Inventory needs a new connection", inventory="incomplete")
            raise
        except Exception as err:
            self.dirty.set()
            self.feed.status["inventory"] = "incomplete"
            self.feed.publish(
                "system",
                "info",
                "Inventory incomplete",
                fields={"reason": str(err) or type(err).__name__},
            )
            return False

    async def set(self, client: TekmarTn4Client, values: Row) -> Any:
        address = int(values["address"])
        device = self.devices.get(address)
        param = values["setting"]
        if device is None or param not in controls(device):
            raise ValueError("Setting is not supported by the discovered device")
        if values.get("owner") != self.feed.inventory[address]["owner"]:
            raise ValueError("Device ownership changed; review the setting again")
        value = values["value"]
        if param in {"fan", "humidity_min", "humidity_max"} and type(value) is not int:
            raise ValueError("Percentage must be a whole number")
        slot = ThaSetback(int(values.get("setback", ThaSetback.CURRENT)))
        if param == "mode":
            result = await client.set_mode(address, DeviceMode[value], confirm=True)
        elif param in {"heat", "cool", "floor", "target"}:
            temp = float(value)
            if not math.isfinite(temp):
                raise ValueError("Temperature must be finite")
            setter = {
                "heat": client.set_latest_heat_setpoint_celsius,
                "cool": client.set_latest_cool_setpoint_celsius,
                "floor": client.set_latest_slab_setpoint_celsius,
                "target": client.set_latest_setpoint_device_celsius,
            }[param]
            result = await setter(address, temp, setback=slot, confirm=True)
        elif param == "fan":
            percent = device.encode_fan_percent(int(value))
            result = await client.set_latest_fan_percent(
                address, percent, setback=slot, confirm=True
            )
        else:
            humidity = (
                client.set_humidity_min
                if param == "humidity_min"
                else client.set_humidity_max
            )
            result = await humidity(address, int(value))
        if result is None:
            raise TimeoutError("Device setting was not confirmed; not retried")
        return {
            "address": address,
            "method": result.method_name,
            "service": result.service_name,
            "fields": dict(result.body),
        }
