import unittest
from unittest.mock import AsyncMock

from tekmar_tn4 import (
    BridgeManagement,
    DailyEvents,
    DeviceIdentity,
    NativeBlockBatch,
    NativeWriteResult,
    NativeWriteStatus,
    ScheduleConfiguration,
    ScheduleSetupChange,
    ScheduleSetupResult,
    ScheduleTarget,
    TargetSlot,
    ThermostatMode,
    ThermostatTarget,
    ThermostatTargetChange,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Message,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.device_pages import ScreenItem, display_pages, edit_page
from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.page_settings import PageChange


class DevicePageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.feed = Feed()
        self.tick = 0
        self.key = ""

    def observe(self, payload: bytes) -> None:
        msg = Tn4Message(0x2E7, Tn4Address(0x13, 3), payload)
        self.tick += 1
        self.key = self.feed.observe(Tn4Frame(1, self.tick, msg.to_bytes()))

    def identify(self, product: int, j: int) -> None:
        self.observe(
            bytes.fromhex("00003f")
            + product.to_bytes(3, "little")
            + j.to_bytes(2, "little")
            + bytes(1)
        )

    def items(self, model: str) -> dict[str, ScreenItem]:
        guide = display_pages(model, self.feed.tn4_peer(self.key))
        assert guide is not None
        return {
            item["label"]: item for menu in guide["menus"] for item in menu["items"]
        }

    def test_model_specific_pages_and_supported_slots_only(self) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("050014 2f25"))  # Occupied and Away, no Wake.
        self.observe(bytes.fromhex("0d0006 02fe"))
        items = self.items("532")
        self.assertEqual(
            items["Set room"]["values"],
            {"Occupied": "74.3 °F / 23.5 °C", "Away": "65.3 °F / 18.5 °C"},
        )
        self.assertEqual(items["Sensor 1"]["values"], {"": "Floor"})
        self.assertEqual(items["Sensor 2"]["values"], {"": "Unknown (254)"})
        self.assertNotIn("Set cool room", items)
        self.assertIsNone(items["Set room"]["control"])  # Packed, not a write baseline.
        self.assertIsNone(items["Sensor 1"]["control"])
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        self.feed.block_unanswered(peer, (5, None))
        stale = self.items("532")["Set room"]
        self.assertEqual(stale["state"], "Last report · no reply")
        self.assertEqual(stale["values"], items["Set room"]["values"])
        self.assertEqual(self.items("530")["Set heat room"]["values"], {})
        self.assertIsNone(display_pages("999", peer))

    def test_display_unit_follows_supported_route_preferences_without_changing_targets(
        self,
    ) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("05001f 2828282828"))
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        baseline = self.items("532")["Set room"]["control"]
        for report, unit, expected in (
            ("140002 fe00", "F", "68 °F"),  # Positional: ignore padding.
            ("140002 01", "C", "20.0 °C"),  # Compact, same device and target.
            ("140002 ff", None, "68 °F / 20.0 °C"),
            ("140001 01", None, "68 °F / 20.0 °C"),  # Access, not units.
        ):
            self.observe(bytes.fromhex(report))
            self.assertEqual(peer.summary()["display_unit"], unit)
            item = self.items("532")["Set room"]
            self.assertEqual(item["values"]["Wake"], expected)
            self.assertEqual(item["control"], baseline)

    def test_absent_empty_unknown_and_zero_are_distinct(self) -> None:
        self.identify(105102, 1222)
        self.observe(bytes.fromhex("09000100"))
        self.observe(bytes.fromhex("a40000"))
        self.observe(bytes.fromhex("030001fe"))
        self.observe(bytes.fromhex("0f000d 060302"))
        items = self.items("553")
        self.assertEqual(items["Fan"]["values"], {"Wake": "Auto"})
        self.assertEqual(items["Humidity minimum"]["state"], "Field not reported")
        self.assertEqual(items["Humidity maximum"]["state"], "Not reported")
        self.assertEqual(items["Mode"]["values"], {"": "Unknown (254)"})
        self.assertEqual(items["Schedule"]["values"], {"": "Member 1"})
        self.assertEqual(items["Event per day"]["values"], {"": "4"})
        self.assertEqual(items["24 hour / 7 day"]["values"], {"": "7 day"})
        self.assertIsNone(items["Mode"]["control"])
        self.assertIsNone(items["Schedule"]["control"])

    def change(self, label: str, period: str, value: float) -> PageChange:
        peer = self.feed.tn4_peer(self.key)
        assert peer and peer.model
        control = self.items(peer.model)[label]["control"]
        assert control
        return PageChange(
            peer=self.key,
            owner=peer.owner.hex,
            setting=control["setting"],
            period=period,
            baseline=control["baseline"],
            value=value,
        )

    async def test_exact_period_and_only_real_readback_updates_display(self) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("05001f 2c202a2521"))
        peer = self.feed.tn4_peer(self.key)
        assert peer
        before = peer.blocks[5, None].frame
        msg = Tn4Message(0x2E7, peer.path.address, bytes.fromhex("05001f 2c202b2521"))
        after = Tn4Frame(peer.path.port, 15, msg.to_bytes())
        change = self.change("Set room", "Occupied", 21.5)
        link = AsyncMock(spec=BridgeManagement)
        link.write_thermostat_target.return_value = NativeWriteResult(
            NativeWriteStatus.UNCONFIRMED, before, msg
        )
        with self.assertRaisesRegex(RuntimeError, "not verified"):
            await edit_page(self.feed, link, change)
        self.assertIs(before, peer.blocks[5, None].frame)
        batch = NativeBlockBatch(
            peer.path.port,
            Tn4BlockQuery(peer.path.address, 5),
            TxResult(peer.path.port, TxStatus.ACK),
            (after,),
        )
        link.write_thermostat_target.return_value = NativeWriteResult(
            NativeWriteStatus.CONFIRMED, before, msg, readback=batch
        )
        self.assertEqual(await edit_page(self.feed, link, change), "confirmed")
        link.write_thermostat_target.assert_awaited_with(
            peer.path.port,
            peer.path.address,
            ThermostatTargetChange(ThermostatTarget.HEAT, TargetSlot.OCCUPIED, 21.5),
            expected_identity=peer.identity,
            expected_report=before,
            preview=False,
        )
        self.assertIs(after, peer.blocks[5, None].frame)
        with self.assertRaisesRegex(ValueError, "review"):
            await edit_page(self.feed, link, change)
        self.assertEqual(link.write_thermostat_target.await_count, 2)

    async def test_mode_options_route_lifetime_and_misses_guard_writes(self) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("030005 010003"))
        mode = self.items("532")["Mode"]["control"]
        assert mode
        self.assertEqual(mode["choices"], (ThermostatMode.OFF, ThermostatMode.HEAT))
        change = self.change("Mode", "", 0)
        link = AsyncMock(spec=BridgeManagement)
        peer = self.feed.tn4_peer(self.key)
        assert peer
        frame = peer.blocks[3, None].frame
        link.write_thermostat_mode.return_value = NativeWriteResult(
            NativeWriteStatus.UNCHANGED, frame, frame.message
        )
        for bad in (
            {"value": 3},
            {"period": "Wake"},
            {"baseline": ""},
            {"setting": "sensor1"},
        ):
            with self.assertRaises(ValueError):
                await edit_page(self.feed, link, change.model_copy(update=bad))
        await edit_page(self.feed, link, change)
        link.write_thermostat_mode.assert_awaited_once_with(
            peer.path.port,
            peer.path.address,
            ThermostatMode.OFF,
            expected_identity=peer.identity,
            expected_report=frame,
            preview=False,
        )
        self.feed.block_unanswered(peer, (3, None))
        self.assertIsNone(self.items("532")["Mode"]["control"])
        with self.assertRaises(ValueError):
            await edit_page(self.feed, link, change)
        self.feed.reset_sources()
        self.identify(107201, 1234)
        self.observe(frame.message.payload)
        with self.assertRaisesRegex(ValueError, "route changed"):
            await edit_page(self.feed, link, change)
        self.assertEqual(link.write_thermostat_mode.await_count, 1)

    async def test_schedule_format_requires_its_owner_and_exact_setup(self) -> None:
        self.identify(105102, 1222)
        self.observe(bytes.fromhex("0f001f 010000010000"))
        peer = self.feed.tn4_peer(self.key)
        assert peer
        change = self.change("Event per day", "", DailyEvents.FOUR)
        link = AsyncMock(spec=BridgeManagement)

        def configure(
            port: int,
            target: ScheduleTarget,
            change: ScheduleSetupChange,
            *,
            expected_identity: DeviceIdentity,
            expected_config: ScheduleConfiguration,
            preview: bool,
        ) -> ScheduleSetupResult:
            self.assertEqual(
                (port, target.address), (peer.path.port, peer.path.address)
            )
            self.assertEqual(change, ScheduleSetupChange(daily_events=DailyEvents.FOUR))
            self.assertIs(expected_config.setup, peer.blocks[15, None].frame)
            self.assertIs(expected_identity, peer.identity)
            self.assertFalse(preview)
            return ScheduleSetupResult(
                NativeWriteStatus.BASELINE_CHANGED, expected_config
            )

        link.configure_schedule.side_effect = configure
        with self.assertRaisesRegex(RuntimeError, "baseline changed"):
            await edit_page(self.feed, link, change)
        self.observe(bytes.fromhex("0f001f 060000010000"))
        items = self.items("553")
        self.assertIsNotNone(items["Schedule"]["control"])
        self.assertIsNone(items["Event per day"]["control"])
        self.assertIsNone(items["24 hour / 7 day"]["control"])
        self.assertEqual(link.configure_schedule.await_count, 1)

    def test_targets_require_equipment_and_representable_reported_slots(self) -> None:
        self.identify(105102, 1222)
        self.observe(bytes.fromhex("a4001f 001419ff50"))
        self.assertIsNone(self.items("553")["Humidity minimum"]["control"])
        self.observe(bytes.fromhex("a30001 01"))
        control = self.items("553")["Humidity minimum"]["control"]
        assert control
        self.assertEqual(control["choices"], (0, *range(20, 81)))
        self.assertNotIn("Sleep", control["current"])
        self.assertEqual(control["current"]["Wake"], 0)
        self.observe(bytes.fromhex("07003f 28292a2b2c32"))
        self.assertIsNone(self.items("553")["Set floor"]["control"])
        self.observe(bytes.fromhex("0d0002 02"))
        control = self.items("553")["Set floor"]["control"]
        assert control
        self.assertEqual(max(control["choices"]), 25)

    def test_snow_and_outdoor_measurements_use_decoded_units(self) -> None:
        self.identify(105801, 1226)
        self.observe(bytes.fromhex("7200030000"))
        self.observe(bytes.fromhex("d0000102"))
        items = self.items("654")
        self.assertEqual(items["Idling"]["values"], {"": "Off"})
        self.assertEqual(items["Application mode"]["values"], {"": "Mixing"})
        self.feed.reset_sources()
        self.identify(103301, 1191)
        self.observe(bytes.fromhex("4e00035203"))
        self.assertEqual(
            self.items("402")["Outdoor low"]["values"], {"": "0 °F / -17.8 °C"}
        )
