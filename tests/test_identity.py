import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tekmar_tn4 import DeviceIdentity, Tn4Path

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.identity import identify_sources
from tekmar_tn4_dashboard.peers import Tn4Peer, TrpcPeer


class IdentityTests(unittest.IsolatedAsyncioTestCase):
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
