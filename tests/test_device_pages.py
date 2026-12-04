import unittest

from tekmar_tn4 import Tn4Address, Tn4Frame, Tn4Message

from tekmar_tn4_dashboard.device_pages import ScreenItem, display_pages
from tekmar_tn4_dashboard.feed import Feed


class DevicePageTests(unittest.TestCase):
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
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        self.feed.block_unanswered(peer, (5, None))
        stale = self.items("532")["Set room"]
        self.assertEqual(stale["state"], "Last report · no reply")
        self.assertEqual(stale["values"], items["Set room"]["values"])
        self.assertEqual(self.items("530")["Set heat room"]["values"], {})
        self.assertIsNone(display_pages("999", peer))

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
