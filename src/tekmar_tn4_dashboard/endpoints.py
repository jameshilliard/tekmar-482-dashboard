"""End devices explicitly identified by a frame, not inferred bus listeners."""

from tekmar_tn4 import Tn4Frame, TrpcPacket
from tekmar_tn4.management import BridgeMethod
from tekmar_tn4.protocol.tn4 import TruncatedPayload


def tn4_key(port: int, subnet: int, node: int) -> str:
    return f"{port}:{subnet:02X}:{node & 31:02X}"


def tn4_endpoints(frame: Tn4Frame, *, received: bool) -> dict[str, list[str]]:
    paths = (
        {"from": [tn4_key(frame.port, frame.subnet, frame.node)]} if received else {}
    )
    if (
        not isinstance(frame.message.observation, TruncatedPayload)
        and (targets := frame.message.destination_nodes) is not None
    ):
        paths["to"] = [tn4_key(frame.port, a.subnet, a.node) for a in targets]
    return paths


def trpc_endpoints(message: TrpcPacket) -> dict[str, list[str]]:
    if message.method_id == BridgeMethod.NORMAL_IDENTITY and len(message.extra) == 3:
        port, subnet, node = message.extra
        if port in range(5) and 1 <= node <= 31:
            return {"device": [tn4_key(port, subnet, node)]}
    if (address := message.get("address")) is not None and address != 0xFFFF:
        return {"device": [f"tha:{address}"]}
    return {}
