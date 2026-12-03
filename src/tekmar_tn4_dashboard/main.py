from __future__ import annotations

import argparse
import os
import re
import secrets
from pathlib import Path

import uvicorn
from tekmar_tn4 import GatewayEndpoint

from .app import create_app
from .gateway import Gateway

_CUSTOM_SERIAL_BAUDRATE = 187500
_DEFAULT_BAUDRATE = 9600


def default_baudrate(*, vendor: bool, serial: bool) -> int:
    return _CUSTOM_SERIAL_BAUDRATE if serial and not vendor else _DEFAULT_BAUDRATE


def dns_hostname(value: str) -> str:
    if len(value) > 253 or not all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in value.split(".")
    ):
        raise argparse.ArgumentTypeError(
            "expected an exact DNS name without a scheme, port or wildcard"
        )
    return value.lower()


def operator_key(path: Path, label: str = "operator") -> str:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.stat().st_mode & 0o077:
            raise ValueError(
                f"The {label} key file must be private (chmod 600)"
            ) from None
        key = path.read_text().strip()
        if len(key) < 32:
            raise ValueError(
                f"The {label} key must contain at least 32 characters"
            ) from None
        return key
    key = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w") as handle:
        handle.write(key + "\n")
    return key


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local tN4 dashboard")
    link = parser.add_mutually_exclusive_group(required=True)
    link.add_argument("--serial", metavar="DEVICE")
    link.add_argument("--tcp", metavar="HOST:PORT")
    parser.add_argument("--baudrate", type=int)
    parser.add_argument("--vendor", action="store_true")
    parser.add_argument("--mode", choices=("normal", "raw"), default="normal")
    parser.add_argument(
        "--errors",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="enable error reporting (default on for custom firmware)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8482)
    parser.add_argument(
        "--compat-port",
        type=int,
        metavar="PORT",
        help="enable the trusted-LAN stock tRPC TCP listener (usually 3000)",
    )
    parser.add_argument(
        "--compat-host",
        metavar="ADDRESS",
        help="compatibility listener bind address (defaults to --host)",
    )
    parser.add_argument(
        "--key-file",
        type=Path,
        help="optionally require an operator key for commands (default unlocked)",
    )
    parser.add_argument(
        "--mcp",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="serve read-only agent diagnostics at /mcp (default on)",
    )
    parser.add_argument(
        "--mcp-key-file",
        type=Path,
        help="optionally require a separate diagnostics bearer key on /mcp",
    )
    parser.add_argument(
        "--mcp-host",
        type=dns_hostname,
        action="append",
        default=[],
        metavar="NAME",
        help="accept this exact additional DNS name on /mcp (repeatable)",
    )
    args = parser.parse_args()
    if args.compat_host and args.compat_port is None:
        parser.error("--compat-host requires --compat-port")
    if args.mcp_key_file and not args.mcp:
        parser.error("--mcp-key-file requires MCP to be enabled")
    if args.mcp_host and not args.mcp:
        parser.error("--mcp-host requires MCP to be enabled")
    if args.compat_port is not None and not 1 <= args.compat_port <= 65535:
        parser.error("--compat-port must be between 1 and 65535")
    if args.vendor and (args.errors or args.mode != "normal"):
        parser.error(
            "Stock firmware cannot provide native capture or gateway error reports"
        )
    baudrate = (
        args.baudrate
        if args.baudrate is not None
        else default_baudrate(vendor=args.vendor, serial=args.serial is not None)
    )
    if args.tcp:
        address, sep, port = args.tcp.rpartition(":")
        if not sep or not address or not port.isdecimal():
            parser.error("expected HOST:PORT")
        endpoint = GatewayEndpoint.tcp(
            address.strip("[]"), int(port), baudrate=baudrate
        )
    else:
        endpoint = GatewayEndpoint.serial(args.serial, baudrate=baudrate)
    gateway = Gateway(
        endpoint,
        vendor=args.vendor,
        mode=args.mode,
        errors=args.errors if args.errors is not None else True,
        compat_host=args.compat_host or args.host,
        compat_port=args.compat_port,
    )
    uvicorn.run(
        create_app(
            gateway,
            operator_key(args.key_file) if args.key_file else None,
            mcp_enabled=args.mcp,
            mcp_hosts=tuple(args.mcp_host),
            mcp_token=operator_key(args.mcp_key_file, "MCP")
            if args.mcp_key_file
            else None,
        ),
        host=args.host,
        port=args.port,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
