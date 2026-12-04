import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tekmar_tn4 import DeviceIdentity, GatewayTraceGap, Tn4Path
from tekmar_tn4.raw import NativePortBusyError

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.identity import identify_sources
from tekmar_tn4_dashboard.peers import Tn4Peer, TrpcPeer


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_budget_belongs_to_the_peer_not_the_address(self) -> None:
        feed = Feed()
        path = Tn4Path(1, 0x42, 7)
        original = Tn4Peer(key="test", path=path)
        feed.peers["test"] = original
        replacement = Tn4Peer(key="test", path=path)
        manager = AsyncMock()
        manager.request_identity.side_effect = [
            NativePortBusyError(),
            None,
            None,
            None,
            None,
        ]
        ticks = 0

        async def tick(_seconds: float) -> None:
            nonlocal ticks
            ticks += 1
            if ticks == 1:
                self.assertEqual(original.identity_attempts, 0)
            if ticks == 5:
                self.assertEqual(manager.request_identity.await_count, 4)
                self.assertEqual(original.identity_attempts, 3)
                feed.gap(GatewayTraceGap(1, 1 << path.port))
                self.assertNotIn("test", feed.peers)
                feed.peers["test"] = replacement
            if ticks == 6:
                raise asyncio.CancelledError

        with (
            patch("tekmar_tn4_dashboard.identity.asyncio.sleep", tick),
            patch("tekmar_tn4_dashboard.identity.RETRY_SECONDS", (0, 0, 0)),
            patch("tekmar_tn4_dashboard.identity.BUSY_RETRY_SECONDS", 0),
            self.assertRaises(asyncio.CancelledError),
        ):
            await identify_sources(feed, manager, (1,))
        self.assertEqual(replacement.identity_attempts, 1)
        self.assertEqual(manager.request_identity.await_count, 5)

    async def test_only_observed_addressable_unknown_sources_on_selected_ports(
        self,
    ) -> None:
        feed = Feed()
        for key, port, node, model in [
            ("master", 1, 31, None),
            ("another port", 2, 13, None),
            ("known", 1, 6, "example"),
            ("unaddressable", 1, 0, None),
        ]:
            feed.peers[key] = Tn4Peer(
                key=key,
                path=Tn4Path(port, 0x42, node),
                identity=DeviceIdentity(105102, 1222, 1, None) if model else None,
            )
        feed.peers["tha:3"] = TrpcPeer(key="tha:3", address=3)
        manager = AsyncMock()
        with patch(
            "tekmar_tn4_dashboard.identity.asyncio.sleep",
            side_effect=asyncio.CancelledError,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await identify_sources(feed, manager, (1,))
        manager.request_identity.assert_awaited_once_with(Tn4Path(1, 0x42, 31))
        self.assertIsNone(feed.peer_details(feed.peers["master"])["model"])
