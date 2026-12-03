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
from tekmar_tn4_dashboard.feed import Feed


def frame(payload: str, tick: int = 1) -> NativeFrame:
    message = NativeMessage(0x2E7, NativeAddress(0x23, 5), bytes.fromhex(payload))
    return NativeFrame(1, tick, message.to_bytes())


class InspectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.feed = Feed()
        self.identity = frame("000007 56 34 12")
        self.key = self.feed.observe(self.identity, self.identity.decoded)
        self.reader = AsyncMock(spec=BridgeManagement)

    def test_selectors_and_actual_native_bytes_without_transport_envelope(self) -> None:
        for s in ("02", "04"):
            sample = frame("430007" + s + "3412")
            self.feed.observe(sample, sample.decoded)
        self.assertEqual(
            [r["selector"] for r in report_index(self.feed, self.key)], [None, 2, 4]
        )
        view = describe_report(sample)
        self.assertEqual(view["wire_format"], "tN4")
        self.assertEqual(bytes.fromhex(view["wire_hex"]), sample.body)
        self.assertEqual(view["layout"][-1]["children"][-1]["end"], len(sample.body))
        partial = describe_report(frame("6200ff 01000000 11223344"))
        self.assertEqual(partial["quality"], "partial")
        self.assertFalse(partial["escapes"])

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
