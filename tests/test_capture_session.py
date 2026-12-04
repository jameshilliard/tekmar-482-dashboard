import asyncio
import unittest
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from tekmar_tn4 import (
    BridgeCapabilities,
    BridgeFeature,
    BridgeMode,
    CaptureGap,
    FirmwareInfo,
    GatewayEndpoint,
    NullTransport,
    Packet,
    TekmarTn4Client,
)
from tekmar_tn4.normal_trace import NormalTraceState
from tekmar_tn4.raw import decode_raw_packet
from tekmar_tn4.wire_trace import current_observer

from tekmar_tn4_dashboard.frame_log import FrameLog, FrameRange
from tekmar_tn4_dashboard.gateway import Gateway

ENDPOINT = GatewayEndpoint.tcp("127.0.0.1", 3001)
MODULE = "tekmar_tn4_dashboard.gateway"


def application(features):
    app = Mock()
    caps = BridgeCapabilities(7, BridgeMode.NORMAL, 5, features)
    app.identify = AsyncMock(return_value=caps)
    app.firmware_info = AsyncMock(return_value=FirmwareInfo(482, 2, None))
    app.panel = AsyncMock(return_value={})
    return app


class CaptureSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_capture_is_rearmed_on_an_open_link_after_reset(self):
        gateway = Gateway(ENDPOINT, errors=False)
        app = application(BridgeFeature.NORMAL_TRACE)
        mask, starts = 0, 0
        enabled, restored = asyncio.Event(), asyncio.Event()

        class Device(NullTransport):
            async def write_packet(self, packet):
                nonlocal mask, starts
                oid = packet.data[1:5]
                service = packet.data[0]
                if oid == bytes.fromhex("01f04b54") and service == 1:
                    data = bytes.fromhex("07000504")
                elif oid == bytes.fromhex("0bf04b54") and service == 1:
                    data = bytes([mask]) + bytes(5 * 8)
                elif oid == bytes.fromhex("0bf04b54") and service == 0:
                    data = packet.data[5:]
                    (mask,) = data
                    if mask == 31:
                        starts += 1
                        (enabled if starts == 1 else restored).set()
                else:
                    raise AssertionError(packet)
                self.queue_packet(Packet(6, bytes([service + 3]) + oid + data))

        @asynccontextmanager
        async def connect(*_args):
            yield app

        @asynccontextmanager
        async def normal(**_kwargs):
            async with TekmarTn4Client(Device()) as client:
                yield client

        async def idle_inventory(*_args):
            await asyncio.Future()

        app.normal = normal
        with (
            patch(MODULE + ".managed_gateway", connect),
            patch(MODULE + "._LINK_CHECK_INTERVAL", 0.01),
            patch(MODULE + ".Inventory.watch", idle_inventory),
        ):
            gateway.start()
            try:
                async with asyncio.timeout(5):
                    await enabled.wait()
                    # Device restarted without delivering EOF to the host.
                    mask = 0
                    await restored.wait()
                    while gateway.feed.status["connection"] != "online":
                        await gateway.feed.changed.wait()
                self.assertEqual(mask, 31)
                self.assertTrue(gateway.feed.status["trace"])
                self.assertEqual(starts, 2)
            finally:
                await gateway.stop()

    async def test_quiet_normal_gateway_checks_subscriptions_not_device_traffic(self):
        for changed in ("trace", "errors"):
            gateway = Gateway(ENDPOINT)
            manager = AsyncMock()
            gateway.diagnostics = manager.error_reporting
            mask = sum(1 << p for p in gateway.trace_ports)
            normal = NormalTraceState(mask, (0,) * 5)
            manager.trace_state.side_effect = [
                normal,
                NormalTraceState(0, (0,) * 5) if changed == "trace" else normal,
            ]
            sources = frozenset(gateway.error_sources)
            manager.error_reporting.sources.side_effect = [sources, frozenset()]
            with (
                patch(MODULE + "._LINK_CHECK_INTERVAL", 0),
                self.assertRaisesRegex(
                    ConnectionError, "capture configuration changed"
                ),
            ):
                await gateway._watch_capture(manager, traced=True)
            self.assertEqual(manager.trace_state.await_count, 2)
            self.assertEqual(gateway.feed.status["connection"], "offline")
            self.assertFalse(
                gateway.feed.status["trace"] or gateway.feed.status["errors"]
            )
            manager.request_identity.assert_not_called()

    async def test_raw_wire_order_and_reconnect_after_gateway_only_reset(self):
        gateway = Gateway(ENDPOINT, mode="raw", errors=False)
        app = application(BridgeFeature.RAW)
        capture = Packet(1, bytes.fromhex("00 01 04000000 7ff00000 01"))
        result = Packet(1, bytes.fromhex("02 01 00"))
        gap = Packet(1, bytes.fromhex("05 06 0300000000000000"))
        reset, drained, restored = (asyncio.Event() for _ in range(3))
        connections = 0

        @asynccontextmanager
        async def connect(*_args):
            nonlocal connections
            connections += 1
            yield app

        @asynccontextmanager
        async def stream(**_kwargs):
            observer = current_observer()
            self.assertIsNotNone(observer)
            reader = Mock()
            reader.management = AsyncMock()

            async def capabilities():
                return BridgeCapabilities(
                    7,
                    BridgeMode.NORMAL
                    if reset.is_set() and connections == 1
                    else BridgeMode.RAW,
                    5,
                    BridgeFeature.RAW,
                )

            reader.management.capabilities.side_effect = capabilities
            records = deque()
            if connections == 1:
                for packet in (capture, result, gap):
                    observer(packet, False, True)
                records.extend(
                    (decode_raw_packet(capture), decode_raw_packet(gap), CaptureGap(1))
                )
            else:
                observer(capture, False, True)
                restored.set()

            async def read():
                if records:
                    return records.popleft()
                drained.set()
                await asyncio.Future()

            reader.read = read
            yield reader

        app.stream = stream
        with TemporaryDirectory() as directory:
            async with FrameLog(Path(directory) / "trace.db") as archive:
                gateway.feed.frame_log = archive
                with (
                    patch(MODULE + ".managed_gateway", connect),
                    patch(MODULE + "._LINK_CHECK_INTERVAL", 0.01),
                ):
                    gateway.start()
                    try:
                        async with asyncio.timeout(5):
                            await drained.wait()
                            reset.set()  # The underlying link has not closed.
                            await restored.wait()
                    finally:
                        await gateway.stop()
            rows = (await archive.page(FrameRange(), 20))["records"]
            self.assertEqual(
                [(r["direction"], r["name"]) for r in rows],
                [
                    ("rx", "MasterPresent"),
                    ("host_rx", "TX result"),
                    ("gap", "Capture gap"),
                    ("rx", "MasterPresent"),
                ],
            )
            for port, count in ((0, 0), (1, 4), (2, 1)):
                filtered = (await archive.page(FrameRange(port=port), 20))["records"]
                self.assertEqual(len(filtered), count)
            self.assertEqual(connections, 2)
