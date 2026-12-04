"""Exercise History and MCP pins with synthetic data and no gateway I/O."""

import argparse
import asyncio
import os
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
from playwright.sync_api import Page, expect, sync_playwright
from tekmar_tn4 import GatewayEndpoint, Packet

from tekmar_tn4_dashboard.app import create_app
from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.frame_log import FrameLog
from tekmar_tn4_dashboard.frame_renderer import FrameRenderer
from tekmar_tn4_dashboard.gateway import Gateway


async def seed(path: Path, *, bus: bool) -> str:
    async with FrameLog(path) as log:
        feed = Feed()
        feed.frame_log = log
        renderer = FrameRenderer(feed)
        if bus:
            for _ in range(40):
                renderer._wire(
                    Packet(0xD0, bytes.fromhex("00 00 2a000000 7d7041c2 8020 01")),
                    False,
                )
        renderer._wire(Packet(6, bytes.fromhex("02 07010000 8000")), False)
    return log.archive_id


def check(page: Page, base: str, identity: str, screenshot_dir: Path | None) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base + "/#viewfinder/history")
    expect(page.get_by_role("heading", name="Viewfinder")).to_be_visible()
    expect(page.locator("#vf-rows tr")).to_have_count(32)
    layer = page.get_by_label("Archive layer")
    expect(layer).to_have_value("tn4")
    bus = page.locator("#vf-filters select[name=port]")
    expect(bus.locator("option")).to_have_count(5)
    expect(bus).to_have_value("")
    expect(page.locator("#raw select[name=port] option")).to_have_count(4)
    bus.select_option("2")
    expect(page.locator("#vf-status")).to_have_text("No matching historical records")
    bus.select_option("")
    expect(page.locator("#vf-rows tr")).to_have_count(32)
    layer.select_option("trpc")
    expect(page.locator("#vf-rows tr")).to_have_count(1)
    layer.select_option("")
    expect(page.get_by_role("link", name="Inspect frame 41")).to_be_visible()
    expect(layer).to_have_value("")
    layer.select_option("tn4")
    expect(page.get_by_role("link", name="Inspect frame 41")).to_have_count(0)
    page.get_by_role("button", name="Older records").click()
    expect(page.locator("#vf-rows tr")).to_have_count(8)
    page.get_by_role("link", name="Inspect frame 2", exact=True).click()
    expect(page.locator("#vf-detail .vf-permalink")).to_have_text("#2")
    expect(page.locator("#vf-detail .wire-byte").first).to_be_visible()
    page.get_by_role("button", name="Newer records").click()
    expect(page.locator("#vf-rows tr")).to_have_count(32)
    page.get_by_label("Captured decode status").select_option("error")
    expect(page.locator("#vf-status")).to_have_text("No matching historical records")
    page.get_by_label("Captured decode status").select_option("")
    expect(page.locator("#vf-rows tr")).to_have_count(32)
    if screenshot_dir:
        page.screenshot(
            path=screenshot_dir / f"history-{page.viewport_size['width']}.png"
        )
    page.get_by_role("link", name="Pinned frames", exact=True).click()
    expect(page.locator("#vf-status")).to_have_text("No pinned frames")
    ref = {"archive_id": identity, "frame_id": 2}

    def tool(name: str, **args):
        r = page.request.post(
            base + "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
            data={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": {**ref, **args}},
            },
        )
        result = r.json()["result"]
        assert not result.get("isError"), result
        return result["structuredContent"]

    note = (
        "This decoded report carries a device fault; the frame itself is valid. <test>"
    )
    pin = tool("viewfinder_pin", note=note, wire_offset=3)
    expect(page.locator(".vf-note p")).to_have_text(note)
    page.goto(base + pin["url"])
    expect(page.locator(".vf-note p")).to_have_text(note)
    expect(page.locator('.wire-byte[data-annotated="true"]')).to_have_attribute(
        "data-offset", "03"
    )
    expect(
        page.locator(
            "#vf-detail .wire-field[aria-pressed=true] .wire-byte[data-annotated]"
        )
    ).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if screenshot_dir:
        page.screenshot(
            path=screenshot_dir / f"pinned-{page.viewport_size['width']}.png"
        )
    tool("viewfinder_pin", note="Updated note")
    expect(page.locator(".vf-note p")).to_have_text("Updated note")
    expect(page.locator(".wire-byte[data-annotated]")).to_have_count(0)
    tool("viewfinder_unpin")
    expect(page.locator("#vf-status")).to_have_text("No pinned frames")
    expect(page.locator("#vf-detail")).to_be_hidden()
    assert not errors, errors


@contextmanager
def serve(path: Path, gateway: Gateway | None = None) -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app = create_app(gateway, frame_log=FrameLog(path, read_only=gateway is None))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with (
        TemporaryDirectory() as temp,
        patch.dict(os.environ, XDG_STATE_HOME=temp),
    ):
        path = Path(temp) / "example.sqlite3"
        stock = Path(temp) / "stock.sqlite3"
        identity = asyncio.run(seed(path, bus=True))
        asyncio.run(seed(stock, bus=False))
        gateway = Gateway(GatewayEndpoint.tcp("192.0.2.1", 3001))
        gateway.configure_ports(range(4))
        with (
            patch.object(gateway, "start"),
            serve(path, gateway) as base,
            serve(stock) as stock_base,
            sync_playwright() as playwright,
        ):
            browser = playwright.chromium.launch()
            for width, height in ((1440, 900), (390, 844)):
                page = browser.new_page(viewport={"width": width, "height": height})
                check(page, base, identity, args.screenshots)
                page.close()
                print(
                    f"{width}x{height}: native history, filters, pagination, pins and highlights passed"
                )
            page = browser.new_page()
            page.goto(stock_base)
            expect(page.locator("#vf-rows tr")).to_have_count(1)
            nav = page.get_by_role("navigation", name="Workspace")
            expect(nav.get_by_role("button")).to_have_text(
                ["Viewfinder", "Diagnostics"]
            )
            expect(page.locator("#connection")).to_have_text("Archive only")
            expect(page.locator("#operator")).to_be_hidden()
            layer = page.get_by_label("Archive layer")
            expect(layer).to_have_value("")
            layer.select_option("tn4")
            expect(page.locator("#vf-status")).to_have_text(
                "No matching historical records"
            )
            expect(layer).to_have_value("tn4")
            print(
                "Stock-only history: all layers by default and explicit empty bus filter passed"
            )
            browser.close()


if __name__ == "__main__":
    main()
