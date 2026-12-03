import asyncio
import unittest
from unittest.mock import AsyncMock

from tekmar_tn4 import (
    BridgeManagement,
    NativeAddress,
    NativeBlockBatch,
    NativeBlockQuery,
    NativeFrame,
    NativeMessage,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.device_blocks import (
    describe_report,
    refresh_blocks,
    report_index,
)
from tekmar_tn4_dashboard.feed import Feed, Row


def frame(payload: str, tick: int = 1) -> NativeFrame:
    message = NativeMessage(0x2E7, NativeAddress(0x23, 5), bytes.fromhex(payload))
    return NativeFrame(1, tick, message.to_bytes())


class InspectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.feed = Feed()
        self.identity = frame("000007 56 34 12")
        self.key = self.feed.observe(self.identity, self.identity.decoded)
        self.reader = AsyncMock(spec=BridgeManagement)

    def test_indexed_block_offsets_are_relative_to_the_payload(self) -> None:
        for s in ("02", "04"):
            sample = frame("430007" + s + "3412")
            self.feed.observe(sample, sample.decoded)
        reports = report_index(self.feed, self.key)
        self.assertEqual(
            [(r["block"], r["selector"], r["payload_hex"]) for r in reports],
            [
                (0, None, "000007563412"),
                (0x43, 2, "430007023412"),
                (0x43, 4, "430007043412"),
            ],
        )
        self.assertEqual(reports[-1]["title"], "Boiler runtime")
        view = describe_report(sample.message)
        self.assertEqual(view["payload_hex"], "430007043412")
        self.assertEqual(
            [(f["end"], f["label"]) for f in view["layout"][0]["children"]],
            [
                (2, "block id: 67 (LE)"),
                (3, "Supported slots: 1, 2, 3"),
                (4, "boiler number: 4"),
                (6, "boiler hours: 4660 (LE)"),
            ],
        )

    def test_mask_and_unmapped_fields_preserve_only_transmitted_bytes(self) -> None:
        for raw, slots, tail, quality in (
            ("520000", "none", [], "good"),
            ("5200091122", "1, 4", [(4, "mapped"), (5, "mapped")], "good"),
            (
                "52000911000022",
                "1, 4",
                [(4, "mapped"), (5, "unused"), (6, "unused"), (7, "mapped")],
                "good",
            ),
            ("520009110022", "1, 4", [(6, "unknown")], "partial"),
            ("62000f1122", "1, 2, 3, 4", [(5, "invalid")], "error"),
        ):
            with self.subTest(raw=raw):
                view = describe_report(frame(raw).message)
                self.assertEqual(view["payload_hex"], raw)
                self.assertEqual(view["quality"], quality)
                fields = view["layout"][0]["children"]
                self.assertEqual(fields[1]["label"], "Supported slots: " + slots)
                self.assertNotIn("bits", fields[1])
                self.assertEqual(
                    [(f["end"], f.get("coverage", "mapped")) for f in fields[2:]], tail
                )

    def test_thermostat_values_are_attached_to_their_bytes(self) -> None:
        for raw, label, notes in (
            ("0500012f", "wake: 74.3 °F", {}),
            ("03000101", "mode setting: 1 · heat", {}),
            ("1000012f", "monday: 07:50", {"event": "wake"}),
        ):
            with self.subTest(raw=raw):
                view = describe_report(frame(raw).message)
                payload = view["layout"][0]
                self.assertEqual(payload["children"][-1]["label"], label)
                self.assertEqual(payload.get("notes", {}), notes)

    def test_only_model_candidates_and_observed_instances_are_listed(self) -> None:
        self.feed.reset_sources()
        # Timer 033 has four separate weekly schedule instances.
        identity = frame("00003f " + (101103).to_bytes(3, "little").hex() + " 950400")
        self.feed.observe(identity, identity.decoded)
        report = frame("380007 022f30")
        self.feed.observe(report, report.decoded)
        rows = report_index(self.feed, self.key)
        self.assertNotIn(5, [row["block"] for row in rows])
        schedules = [row for row in rows if row["block"] == 0x38]
        self.assertEqual([row["selector"] for row in schedules], [0, 1, 2, 3])
        self.assertEqual(
            ["layout" in row for row in schedules], [False, False, True, False]
        )
        self.assertNotIn("payload_hex", schedules[0])

    def test_unanswered_candidate_is_not_an_empty_report(self) -> None:
        self.feed.reset_sources()
        identity = frame("00003f a08f01 9e0400")
        self.feed.observe(identity, identity.decoded)

        def heat_row() -> Row:
            return next(r for r in report_index(self.feed, self.key) if r["block"] == 5)

        self.assertNotIn("payload_hex", heat_row())
        self.feed.block_unanswered(self.key, "0x05")
        self.assertEqual(heat_row()["no_reply"], True)
        self.assertNotIn("layout", heat_row())
        sample = frame("050000", 2)
        self.feed.observe(sample, sample.decoded)
        self.assertEqual(heat_row()["payload_hex"], "050000")
        self.assertNotIn("no_reply", heat_row())
        self.feed.block_unanswered(self.key, "0x05")
        before = self.feed.peers[self.key]["block_version"]
        self.feed.remember_block(self.key, sample, sample.decoded)
        self.assertTrue(heat_row()["no_reply"])
        latest = frame("050000", 3)
        self.feed.observe(latest, latest.decoded)
        self.assertGreater(self.feed.peers[self.key]["block_version"], before)
        self.assertNotIn("no_reply", heat_row())

    async def test_progress_and_unanswered_read_preserve_previous_sample(self) -> None:
        for sample in (frame("03000101"), frame("a8000101")):
            self.feed.observe(sample, sample.decoded)
        peer = self.feed.peers[self.key]
        before = peer["count"]
        pending, release = asyncio.Event(), asyncio.Event()

        async def read(
            port: int, query: NativeBlockQuery, **kwargs: object
        ) -> NativeBlockBatch:
            self.assertEqual(query.target, self.identity.message.source)
            if query.block_id == 3:
                pending.set()
                await release.wait()
                reports = ()
            elif query.block_id == 0xA8:
                reports = (frame("a80000", 2),)
            else:
                reports = (self.identity,)
            return NativeBlockBatch(port, query, TxResult(port, TxStatus.ACK), reports)

        self.reader.read_block_group.side_effect = read
        task = asyncio.create_task(refresh_blocks(self.feed, self.reader, self.key))
        await asyncio.wait_for(pending.wait(), 2)
        job = self.feed.snapshot()["block_refresh"]
        self.assertEqual(
            (job["phase"], job["completed"], job["total"], job["block"]),
            ("reading", 1, 3, 3),
        )
        release.set()
        done = await task
        self.assertEqual(
            (done["phase"], done["completed"], done["missing"], done["empty"]),
            ("complete", 3, ["0x03"], 1),
        )
        self.assertEqual(peer["count"], before)
        self.assertEqual(peer["blocks"]["0x03"]["support_mask"], "0x01")
        self.assertEqual(peer["blocks"]["0xa8"]["support_mask"], "0x00")
        self.feed.block_refresh = None
        old = next(r for r in report_index(self.feed, self.key) if r["block"] == 3)
        self.assertTrue(old["no_reply"])
        self.assertEqual(old["payload_hex"], "03000101")

    async def test_delivery_failure_stops_further_reads(self) -> None:
        reading = frame("a8000101")
        self.feed.observe(reading, reading.decoded)
        self.reader.read_block_group.return_value = NativeBlockBatch(
            1, NativeBlockQuery(self.identity.message.source, 0), None, ()
        )
        with self.assertRaisesRegex(RuntimeError, "did not complete"):
            await refresh_blocks(self.feed, self.reader, self.key)
        self.reader.read_block_group.assert_awaited_once()
        self.assertEqual(self.feed.snapshot()["block_refresh"]["phase"], "stopped")

    async def test_replaced_path_does_not_receive_previous_devices_reports(
        self,
    ) -> None:
        async def replace(
            port: int, query: NativeBlockQuery, **kwargs: object
        ) -> NativeBlockBatch:
            self.feed.reset_sources()
            self.feed.observe(self.identity, self.identity.decoded)
            return NativeBlockBatch(
                port, query, TxResult(port, TxStatus.ACK), (self.identity,)
            )

        self.reader.read_block_group.side_effect = replace
        with self.assertRaisesRegex(RuntimeError, "path changed"):
            await refresh_blocks(self.feed, self.reader, self.key)
        self.assertIsNone(self.feed.block_refresh)
