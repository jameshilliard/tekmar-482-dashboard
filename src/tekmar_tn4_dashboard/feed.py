"""Bounded, single-event-loop history shared by every browser."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, TypedDict

from tekmar_tn4 import (
    BlockCacheSnapshot,
    CachedBlock,
    CaptureGap,
    DeviceIdentity,
    GatewayTraceGap,
    Tn4Frame,
    Tn4Message,
    Tn4Path,
    Tn4State,
    TrpcMethod,
    TrpcPacket,
)
from tekmar_tn4.protocol.tn4 import BlockKey
from tekmar_tn4.units import degh_to_fahrenheit

from .endpoints import tn4_key
from .frame_log import FrameLog
from .history import History
from .peers import BlockSample, Peer, Tn4Peer, TrpcPeer
from .presence import PresenceView

Row = dict[str, Any]
HISTORY = 1200
WINDOW = 60
MAX_BLOCK_SAMPLES = 256


class PortTraffic(TypedDict):
    port: int
    rx: int
    tx: int
    invalid: int
    last: float | None


class Feed:
    def __init__(self, capacity: int = HISTORY) -> None:
        self.events: deque[Row] = deque(maxlen=capacity)
        self.history = History()
        self.frame_log: FrameLog | None = None
        self.seq = 0
        self.block_version = 0
        self.block_refresh: Row | None = None
        self.changed = asyncio.Event()
        self.status: Row = {
            "connection": "connecting",
            "mode": None,
            "trace": False,
            "errors": False,
            "features": [],
            "revision": None,
        }
        self.ports: list[PortTraffic] = []
        self.bins: list[deque[tuple[int, int]]] = []
        self.set_ports(range(5))
        self.counters: dict[str, Row] = {}
        self.presence = PresenceView()
        self.reset_sources()

    def set_ports(self, ports: range) -> None:
        if len(self.ports) == len(ports):
            return
        self.ports = [
            {"port": p, "rx": 0, "tx": 0, "invalid": 0, "last": None} for p in ports
        ]
        self.bins = [deque(maxlen=WINDOW) for _ in ports]

    def reset_sources(self) -> None:
        self.retained: dict[Tn4Path, dict[BlockKey, Tn4Message]] = {}
        self.status.pop("block_cache", None)
        self.status.pop("presence", None)
        self.presence.clear()
        self.block_refresh = None
        self.inventory: dict[int, Row] = {}
        self.peers: dict[str, Peer] = {}
        self.tn4_state = Tn4State(on_invalidate=self._discard_peer)
        self.counters.clear()

    def _discard_peer(self, path: Tn4Path) -> None:
        self.retained.pop(path, None)
        key = tn4_key(path.port, path.subnet, path.node)
        self.peers.pop(key, None)
        if self.block_refresh and self.block_refresh["key"] == key:
            self.block_refresh = None

    def publish(self, layer: str, direction: str, name: str, **detail: Any) -> Row:
        self.seq += 1
        now = time.time()
        event = {
            "seq": self.seq,
            "at": now,
            "layer": layer,
            "direction": direction,
            "name": name,
            **detail,
        }
        self.events.append(event)
        record = self.history.record(event)
        if self.frame_log is not None:
            self.frame_log.offer(
                record,
                len(self.ports),
                local_alerts=self.status.get("alert_inputs") is not None,
            )
        port = detail.get("port")
        if layer == "tn4" and isinstance(port, int) and 0 <= port < len(self.ports):
            entry = self.ports[port]
            entry["last"] = now
            if direction == "rx":
                entry["rx"] += 1
            elif direction == "tx":
                entry["tx"] += 1
            elif direction == "rx_invalid":
                entry["invalid"] += 1
            buckets = self.bins[port]
            tick = int(now)
            count = buckets.pop()[1] if buckets and buckets[-1][0] == tick else 0
            buckets.append((tick, count + 1))
        self.wake()
        return event

    def wake(self) -> None:
        """Notify dashboards of a state change without inventing a trace event."""
        self.changed.set()
        self.changed = asyncio.Event()

    def state(self, message: str, **values: Any) -> None:
        self.status.update(values)
        self.publish("system", "info", message, fields=values)

    def gap(self, gap: CaptureGap, **detail: Any) -> None:
        self.peers = {
            key: peer
            for key, peer in self.peers.items()
            if not isinstance(peer, Tn4Peer) or not gap.affects(peer.path.port)
        }
        self.tn4_state.observe(gap)
        if self.block_refresh and self.block_refresh["key"] not in self.peers:
            self.block_refresh = None
        lost = gap.dropped
        fields: Row = {"dropped": str(lost)}
        if isinstance(gap, GatewayTraceGap):
            detail["ports"] = list(gap.ports)
            ports = ", ".join(map(str, gap.ports))
            reason = f"Gateway dropped {lost} trace records across ports {ports}"
        else:
            reason = f"Host capture buffer dropped {lost} records"
        self.publish(
            "system",
            "gap",
            "Capture gap",
            fields=fields,
            quality="info",
            notice=f"Capture gap: {lost} records lost",
            reason=reason,
            **detail,
        )

    def tn4_peer(self, key: str) -> Tn4Peer | None:
        peer = self.peers.get(key)
        return peer if isinstance(peer, Tn4Peer) else None

    def peer_details(self, peer: Peer) -> Row:
        return (
            peer.details(self.tn4_state)
            if isinstance(peer, Tn4Peer)
            else peer.details()
        )

    def _presence_identity(self, path: Tn4Path) -> DeviceIdentity | None:
        block = self.retained.get(path, {}).get((0, None))
        return DeviceIdentity.from_report(
            block.identity_block if block else None, self.tn4_state.identity(path)
        )

    def presence_records(self) -> list[dict[str, object]]:
        return self.presence.records(self._presence_identity)

    def observe(self, frame: Tn4Frame) -> str:
        path = Tn4Path.from_frame(frame)
        key = tn4_key(path.port, path.subnet, path.node)
        self.presence.heard(key, time.time())
        changes = self.tn4_state.observe(frame)
        peer = self.tn4_peer(key)
        if peer is None:
            self.peers[key] = peer = Tn4Peer(
                key=key, path=path, cached_blocks=self.retained.get(path, {})
            )
        peer.seen(f"0x{frame.message_id:03X}", time.time(), self.seq + 1)
        peer.reports[frame.message_id] = frame.message
        if frame.message.block_report is not None:
            self.remember_block(peer, frame)
        for changed in set((*changes, path)):
            row = self.tn4_peer(tn4_key(changed.port, changed.subnet, changed.node))
            if row is not None:
                row.update_state(self.tn4_state, self.seq + 1)
        return key

    def _blocks_changed(self, peer: Tn4Peer) -> None:
        self.block_version += 1
        peer.block_version = self.block_version
        self.wake()

    def cache_update(self, event: BlockCacheSnapshot | CachedBlock) -> None:
        """Restore values, never presence, traffic totals or historical frames."""
        if isinstance(event, BlockCacheSnapshot):
            previous, self.retained = self.retained, {}
            for r in event.rows:
                self.retained.setdefault(r.path, {})[r.slots.header.key] = r.message
            for peer in self.peers.values():
                if not isinstance(peer, Tn4Peer):
                    continue
                current = self.retained.get(peer.path, {})
                old = previous.get(peer.path, {})
                for k in old.keys() - current.keys():
                    peer.blocks.pop(k, None)
                peer.cached_blocks = current
                if old != current:
                    self._blocks_changed(peer)
            return
        path = event.path
        blocks = self.retained.setdefault(path, {})
        blocks[event.slots.header.key] = event.message
        if found := self.tn4_peer(tn4_key(path.port, path.subnet, path.node)):
            found.cached_blocks = blocks
            self._blocks_changed(found)

    def block_unanswered(self, peer: Tn4Peer, slot: BlockKey) -> None:
        """Remember completed, unanswered dashboard reads for this route only."""
        misses = peer.unanswered
        if slot not in misses:
            if len(misses) >= MAX_BLOCK_SAMPLES:
                del misses[next(iter(misses))]
            misses[slot] = True
            self._blocks_changed(peer)

    def remember_block(self, peer: Tn4Peer, frame: Tn4Frame) -> None:
        """Keep one actual report per block/instance without synthesizing trace events."""
        report = frame.message.block_report
        if report is None:
            return
        slot = report.key
        samples = peer.blocks
        previous = samples.get(slot)
        current = BlockSample(frame, time.monotonic())
        # Trace and the addressed response can carry the same observation.
        if previous and not current.supersedes(previous):
            return
        answered = peer.unanswered.pop(slot, False)
        if slot not in samples and len(samples) >= MAX_BLOCK_SAMPLES:
            oldest = next(iter(samples))
            del samples[oldest]
        samples[slot] = current
        if previous is None or previous.frame.body != frame.body or answered:
            self._blocks_changed(peer)

    def stock_report(self, packet: TrpcPacket) -> str | None:
        addr = packet.get("address")
        if addr is None or addr == 0xFFFF:
            return None
        key = f"tha:{addr}"
        peer = self.peers.get(key)
        if not isinstance(peer, TrpcPeer):
            self.peers[key] = peer = TrpcPeer(key=key, address=addr)
        peer.seen(packet.method_name, time.time(), self.seq + 1)
        peer.reports[packet.method_id] = packet
        if (
            packet.method is TrpcMethod.CURRENT_TEMPERATURE
            and (temp := packet.get("temp")) is not None
        ):
            peer.temperature_f = degh_to_fahrenheit(temp)
        return key

    def snapshot(self, since: int | None = None) -> Row:
        head = self.events[0]["seq"] if self.events else self.seq + 1
        reset = since is None or since < head - 1 or since > self.seq
        events = (
            list(self.events)[-150:]
            if reset
            else [e for e in self.events if e["seq"] > since]
        )
        now = int(time.time())
        ports = []
        for port, bins in zip(self.ports, self.bins, strict=True):
            counts = dict(bins)
            ports.append(
                {
                    **port,
                    "activity": [
                        counts.get(t, 0) for t in range(now - WINDOW + 1, now + 1)
                    ],
                }
            )
        return {
            "type": "snapshot" if reset else "delta",
            "seq": self.seq,
            "block_refresh": self.block_refresh,
            "events": events,
            "skipped": max(0, events[0]["seq"] - 1 - since)
            if reset and events and since is not None
            else 0,
            "status": {
                **self.status,
                "presence_devices": self.presence_records(),
                "frame_log": self.frame_log.status()
                if self.frame_log
                else {"enabled": False},
            },
            "ports": ports,
            "device_details": {
                r["key"]: {
                    k: r.get(k)
                    for k in (
                        "key",
                        "address",
                        "owner",
                        "controls",
                        "settings",
                        "raw_settings",
                        "fan_step",
                        "setback_events",
                    )
                }
                for r in self.inventory.values()
                if reset or r.get("updated_seq", 0) > (since or 0)
            },
            "devices": [
                {
                    k: d.get(k)
                    for k in (
                        "key",
                        "address",
                        "owner",
                        "model",
                        "family",
                        "software_version",
                        "port",
                        "temperature_f",
                        "controls",
                    )
                }
                for d in self.inventory.values()
            ],
            "peers": [peer.summary() for peer in self.peers.values()],
            "counters": list(self.counters.values()),
        }
