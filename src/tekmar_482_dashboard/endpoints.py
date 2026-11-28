"""End devices explicitly identified by a frame, not inferred bus listeners."""

from tekmar_482 import NativeFrame, TrpcPacket
from tekmar_482.management import BridgeMethod

from .wire_layout import Values


def native_key(port: int, subnet: int, node: int) -> str:
    return f"{port}:{subnet:02X}:{node & 31:02X}"


def native_endpoints(
    frame: NativeFrame, fields: Values, *, received: bool
) -> dict[str, list[str]]:
    paths = (
        {"from": [native_key(frame.port, frame.subnet, frame.node)]} if received else {}
    )
    if (
        "truncated" not in fields
        and (targets := frame.message.destination_nodes) is not None
    ):
        paths["to"] = [native_key(frame.port, a.subnet, a.node) for a in targets]
    return paths


def trpc_endpoints(message: TrpcPacket) -> dict[str, list[str]]:
    if message.method_id == BridgeMethod.NORMAL_IDENTITY and len(message.extra) == 3:
        port, subnet, node = message.extra
        if port in range(5) and 1 <= node <= 31:
            return {"device": [native_key(port, subnet, node)]}
    if (address := message.get("address")) is not None and address != 0xFFFF:
        return {"device": [f"tha:{address}"]}
    return {}
