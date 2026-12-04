"""Paced read-only identity queries for sources actually seen in Normal trace."""

import asyncio
from collections.abc import Iterable

from tekmar_tn4 import BridgeManagement, ProtocolError
from tekmar_tn4.raw import NativePortBusyError

from .feed import Feed
from .peers import Tn4Peer

RETRY_SECONDS = (0, 15, 60)
BUSY_RETRY_SECONDS = 5


async def identify_sources(
    feed: Feed, manager: BridgeManagement, ports: Iterable[int]
) -> None:
    loop = asyncio.get_running_loop()
    while True:
        for port in ports:
            # New observations outrank unanswered retries on the same bus.
            candidates = []
            for p in feed.peers.values():
                if (
                    not isinstance(p, Tn4Peer)
                    or p.path.port != port
                    or not p.path.node
                    or p.model
                ):
                    continue
                if p.identity is not None and p.identity.j_number is not None:
                    continue  # Unknown product, but its identity is already on record.
                if (
                    p.identity_attempts < len(RETRY_SECONDS)
                    and loop.time() >= p.identity_retry_at
                ):
                    candidates.append(p)
            if candidates:
                peer = min(
                    candidates, key=lambda p: (p.identity_attempts, p.identity_retry_at)
                )
                path = peer.path
                try:
                    await manager.request_identity(path)
                except NativePortBusyError:
                    peer.identity_retry_at = loop.time() + BUSY_RETRY_SECONDS
                    continue
                except (ProtocolError, TimeoutError) as err:
                    feed.publish(
                        "system",
                        "info",
                        "Identity read not confirmed",
                        port=port,
                        fields={
                            "subnet": path.subnet,
                            "node": path.node,
                            "reason": str(err),
                        },
                    )
                peer.identity_attempts += 1
                if peer.identity_attempts < len(RETRY_SECONDS):
                    peer.identity_retry_at = (
                        loop.time() + RETRY_SECONDS[peer.identity_attempts]
                    )
        await asyncio.sleep(1)
