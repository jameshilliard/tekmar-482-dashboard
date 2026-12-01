import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tekmar_482 import (
    DeviceAttributeBit,
    DeviceAttributes,
    DeviceSnapshot,
    DiscoveredDevice,
    DiscoveryResult,
    GatewayInfo,
    InventoryDrainTimeoutError,
    TrpcMethod,
    TrpcPacket,
    TrpcService,
)

from tekmar_482_dashboard.devices import Inventory
from tekmar_482_dashboard.feed import Feed


class InventoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.inv = Inventory(Feed())
        self.client = AsyncMock()
        self.discard = self.client.session.discard_device_updates = Mock()
        self.devices = tuple(
            DiscoveredDevice(
                a, attributes=DeviceAttributes(DeviceAttributeBit.HEAT_SETPOINT)
            )
            for a in (101, 102, 103)
        )
        self.discovery = DiscoveryResult(GatewayInfo(protocol_version=3), self.devices)
        self.records = tuple(
            DeviceSnapshot.from_raw_values(d, {}) for d in self.devices
        )
        self.client.discover.return_value = self.discovery
        self.client.poll_devices.return_value = self.records

    def move(self) -> None:
        self.inv.observe(
            self.discard,
            TrpcPacket.create(
                method=TrpcMethod.TAKING_ADDRESS,
                service=TrpcService.REPORT,
                fields={"old_address": 101, "new_address": 102},
            ),
            None,
        )

    async def test_inventory_exposes_j_software_version(self) -> None:
        device = DiscoveredDevice(101, type_code=107201, version=123402)
        self.client.discover.return_value = DiscoveryResult(
            self.discovery.gateway, (device,)
        )
        self.client.poll_devices.return_value = (
            DeviceSnapshot.from_raw_values(device, {}),
        )
        await self.inv.refresh(self.client)
        self.assertEqual(self.inv.feed.inventory[101]["software_version"], "J1234C")
        self.assertEqual(
            self.inv.feed.snapshot()["devices"][0]["software_version"], "J1234C"
        )

    async def test_move_retires_both_owners_and_stale_confirmations(self) -> None:
        await self.inv.refresh(self.client)
        rows = self.inv.feed.inventory
        snapshot = self.inv.feed.snapshot()
        old = {d["address"]: d["owner"] for d in snapshot["devices"]}
        self.assertEqual(old[101], snapshot["device_details"]["tha:101"]["owner"])
        self.move()
        self.assertTrue(self.inv.dirty.is_set())
        self.assertEqual(set(rows), {103})
        self.discard.assert_called_once_with({101, 102})
        edit = {"address": 101, "owner": old[101], "setting": "heat", "value": 20}
        with self.assertRaises(ValueError):
            await self.inv.set(self.client, edit)
        await self.inv.refresh(self.client)  # Identical model can take either address.
        owners = {a: r["owner"] for a, r in self.inv.feed.inventory.items()}
        self.assertNotEqual(owners[101], old[101])
        self.assertNotEqual(owners[102], old[102])
        self.assertEqual(owners[103], old[103])
        with self.assertRaisesRegex(ValueError, "ownership"):
            await self.inv.set(self.client, edit)
        setter = self.client.set_latest_heat_setpoint_celsius
        setter.assert_not_awaited()
        setter.return_value = TrpcPacket.create(
            method=TrpcMethod.HEAT_SETPOINT,
            service=TrpcService.RESPONSE_UPDATE,
            fields={"address": 101, "setback": 7, "setpoint": 40},
        )
        await self.inv.set(self.client, {**edit, "owner": owners[101]})
        setter.assert_awaited_once()

    async def test_move_during_either_scan_phase_cannot_restore_occupant(self) -> None:
        async def exercise(phase: str) -> None:
            with self.subTest(phase=phase):
                started, release = asyncio.Event(), asyncio.Event()

                async def held(*args: object, **kwargs: object) -> object:
                    started.set()
                    await release.wait()
                    return self.discovery if phase == "discover" else self.records

                fn = getattr(self.client, phase)
                fn.side_effect = held
                async with asyncio.timeout(2):
                    scan = asyncio.create_task(self.inv.refresh(self.client))
                    await started.wait()
                    self.move()
                    release.set()
                    await scan
                self.assertEqual(set(self.inv.devices), {103})
                self.assertEqual(set(self.inv.feed.inventory), {103})
                self.assertEqual(
                    self.inv.feed.status["inventory"], "awaiting rediscovery"
                )
                fn.side_effect = None
                await self.inv.refresh(self.client)
                self.assertEqual(set(self.inv.devices), {101, 102, 103})

        await exercise("discover")
        await exercise("poll_devices")

    async def test_failures_retry_on_a_quiet_connection_then_stop(self) -> None:
        ready = asyncio.Event()
        self.client.discover.side_effect = [
            TimeoutError(),
            TimeoutError(),
            self.discovery,
        ]

        def poll(*args: object, **kwargs: object) -> object:
            ready.set()
            return self.records

        self.client.poll_devices.side_effect = poll
        with (
            patch("tekmar_482_dashboard.devices._RETRY_INITIAL", 0.002),
            patch("tekmar_482_dashboard.devices._RETRY_MAX", 0.004),
        ):
            watcher = asyncio.create_task(self.inv.watch(self.client))
            try:
                async with asyncio.timeout(2):
                    await ready.wait()
                self.assertEqual(self.inv.feed.status["inventory"], "ready")
                await asyncio.sleep(0.02)
                self.assertEqual(self.client.discover.await_count, 3)
                self.assertFalse(watcher.done())
            finally:
                watcher.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await watcher

    async def test_lost_inventory_terminator_requires_a_new_session(self) -> None:
        await self.inv.refresh(self.client)
        self.client.discover.side_effect = InventoryDrainTimeoutError()
        with self.assertRaises(InventoryDrainTimeoutError):
            await self.inv.refresh(self.client)  # A manual read can encounter it first.
        self.assertFalse(self.inv.devices)
        self.assertTrue(self.inv.dirty.is_set())
        with self.assertRaises(InventoryDrainTimeoutError):
            await self.inv.watch(self.client)
        self.assertEqual(self.client.discover.await_count, 2)
