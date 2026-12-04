import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tekmar_tn4 import (
    BlockCache,
    BlockCacheSnapshot,
    BridgeManagement,
    CachedBlock,
    NativeBlockBatch,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Message,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.device_blocks import (
    describe_report,
    refresh_blocks,
    report_index,
)
from tekmar_tn4_dashboard.feed import Feed, Row


def frame(payload: str, tick: int = 1) -> Tn4Frame:
    message = Tn4Message(0x2E7, Tn4Address(0x23, 5), bytes.fromhex(payload))
    return Tn4Frame(1, tick, message.to_bytes())


class InspectorTests(unittest.IsolatedAsyncioTestCase):
    def test_mcu_snapshot_restores_units_without_fabricating_peers_or_frames(
        self,
    ) -> None:
        feed = Feed()
        row = BlockCache.decode_delta(
            bytes.fromhex("01 2a00 0300000000000000 01 23 05 14000201")
        )
        assert isinstance(row, CachedBlock)
        feed.cache_update(BlockCacheSnapshot(3, (row,)))
        self.assertFalse(feed.peers)
        self.assertFalse(feed.events)
        key = feed.observe(self.identity)
        peer = feed.tn4_peer(key)
        assert peer
        self.assertEqual((peer.count, peer.display_unit), (1, "C"))
        self.assertNotIn((0x14, None), peer.blocks)
        self.assertTrue(
            any(r.get("payload_hex") == "14000201" for r in report_index(feed, key))
        )
        feed.observe(frame("14000200"))
        feed.cache_update(BlockCacheSnapshot(4, ()))
        self.assertIsNone(peer.display_unit)
        self.assertEqual(peer.count, 2)
        self.assertFalse(feed.events)

    def test_sparse_block_updates_unwrap_against_elapsed_host_time(self) -> None:
        period = 1 << 32
        start = period - 10
        with patch("tekmar_tn4_dashboard.feed.time.monotonic") as clock:
            for elapsed, tick, raw, expected in (
                (0, start, 1, 1),
                (20, 10, 2, 2),  # Actual wrap.
                (21, start, 1, 2),  # Late copy across the wrap.
                (period // 2 + 40, period // 2 + 30, 3, 3),
                (3 * period + 20, 10, 4, 4),
                (3 * period + 21, 9, 3, 4),  # Delayed trace after an addressed reply.
            ):
                clock.return_value = elapsed / 1000
                self.feed.observe(frame(f"050001 {raw:02x}", tick))
                rows = report_index(self.feed, self.key)
                block = next(row for row in rows if row["block"] == 5)
                self.assertEqual(block["payload_hex"], f"050001{expected:02x}")

    def setUp(self) -> None:
        self.feed = Feed()
        self.identity = frame("000007 56 34 12")
        self.key = self.feed.observe(self.identity)
        self.reader = AsyncMock(spec=BridgeManagement)

    def test_indexed_block_offsets_are_relative_to_the_payload(self) -> None:
        for s in ("02", "04"):
            sample = frame("430007" + s + "3412")
            self.feed.observe(sample)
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
        self.feed.observe(identity)
        report = frame("380007 022f30")
        self.feed.observe(report)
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
        self.feed.observe(identity)

        def heat_row() -> Row:
            return next(r for r in report_index(self.feed, self.key) if r["block"] == 5)

        self.assertNotIn("payload_hex", heat_row())
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        self.feed.block_unanswered(peer, (5, None))
        self.assertEqual(heat_row()["no_reply"], True)
        self.assertNotIn("layout", heat_row())
        sample = frame("050000", 2)
        self.feed.observe(sample)
        self.assertEqual(heat_row()["payload_hex"], "050000")
        self.assertNotIn("no_reply", heat_row())

        self.feed.block_unanswered(peer, (5, None))
        before = peer.block_version
        self.feed.remember_block(peer, sample)
        self.assertTrue(heat_row()["no_reply"])
        latest = frame("050000", 3)
        self.feed.observe(latest)
        self.assertGreater(peer.block_version, before)
        self.assertNotIn("no_reply", heat_row())

    def test_reported_availability_limits_boiler_instances(self) -> None:
        self.feed.reset_sources()
        # The 274 advertises a bit mask of the boilers whose runtime can be read.
        self.feed.observe(
            frame("00003f " + (102002).to_bytes(3, "little").hex() + " a40400")
        )
        for tick, mask, selectors in ((2, 0b1010, [1, 3]), (3, 0, [])):
            self.feed.observe(frame(f"350001{mask:02x}", tick))
            rows = report_index(self.feed, self.key)
            self.assertEqual(
                [r["selector"] for r in rows if r["block"] == 0x43], selectors
            )

    async def test_progress_and_unanswered_read_preserve_previous_sample(self) -> None:
        for sample in (frame("03000101"), frame("a8000101")):
            self.feed.observe(sample)
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        before = peer.count
        pending, release = asyncio.Event(), asyncio.Event()

        async def read(
            port: int, query: Tn4BlockQuery, **kwargs: object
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
        self.assertEqual(peer.count, before)
        self.assertEqual(
            peer.details(self.feed.tn4_state)["blocks"]["0x03"]["support_mask"], "0x01"
        )
        self.assertEqual(
            peer.details(self.feed.tn4_state)["blocks"]["0xa8"]["support_mask"], "0x00"
        )
        self.feed.block_refresh = None
        old = next(r for r in report_index(self.feed, self.key) if r["block"] == 3)
        self.assertTrue(old["no_reply"])
        self.assertEqual(old["payload_hex"], "03000101")

    async def test_delivery_failure_stops_further_reads(self) -> None:
        reading = frame("a8000101")
        self.feed.observe(reading)
        self.reader.read_block_group.return_value = NativeBlockBatch(
            1, Tn4BlockQuery(self.identity.message.source, 0), None, ()
        )
        with self.assertRaisesRegex(RuntimeError, "did not complete"):
            await refresh_blocks(self.feed, self.reader, self.key)
        self.reader.read_block_group.assert_awaited_once()
        self.assertEqual(self.feed.snapshot()["block_refresh"]["phase"], "stopped")

    async def test_replaced_path_does_not_receive_previous_devices_reports(
        self,
    ) -> None:
        async def replace(
            port: int, query: Tn4BlockQuery, **kwargs: object
        ) -> NativeBlockBatch:
            self.feed.reset_sources()
            self.feed.observe(self.identity)
            return NativeBlockBatch(
                port, query, TxResult(port, TxStatus.ACK), (self.identity,)
            )

        self.reader.read_block_group.side_effect = replace
        with self.assertRaisesRegex(RuntimeError, "path changed"):
            await refresh_blocks(self.feed, self.reader, self.key)
        self.assertIsNone(self.feed.block_refresh)
