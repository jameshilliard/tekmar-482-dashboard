"""Exercise the thermostat dialog on desktop and mobile without hardware I/O."""

import argparse
import asyncio
import threading
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from check_viewfinder_ui import serve
from playwright.sync_api import expect, sync_playwright
from tekmar_tn4 import (
    GatewayEndpoint,
    NativeAddress,
    NativeBlockBatch,
    NativeBlockQuery,
    NativeFrame,
    NativeMessage,
    TekmarTn4Client,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.gateway import Gateway


async def read(
    reports: dict[int, NativeFrame],
    calls: list[int],
    release: threading.Event,
    port: int,
    query: NativeBlockQuery,
    **kwargs: object,
) -> NativeBlockBatch:
    calls.append(query.block_id)
    if query.block_id:
        await asyncio.to_thread(release.wait, 12)
    answers = () if query.block_id else (reports[0],)
    return NativeBlockBatch(port, query, TxResult(port, TxStatus.ACK), answers)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright, TemporaryDirectory() as temp:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 900), (390, 844)):
            gateway = Gateway(GatewayEndpoint.tcp("192.0.2.1", 3001))
            feed = gateway.feed
            feed.status.update(
                connection="online", mode="normal", features=["block_transfers"]
            )
            gateway.client = AsyncMock(spec=TekmarTn4Client)
            path = NativeAddress(0x13, 3)
            address = path.tha_address(1)
            assert address is not None
            # An unfamiliar product; refresh only the three observed blocks.
            reports = {
                b: NativeFrame(
                    1, 1, NativeMessage(0x2E7, path, bytes.fromhex(data)).to_bytes()
                )
                for b, data in [
                    (0, "000007 563412"),
                    (5, "050001 2f"),
                    (98, "6200ff 34120000 ff000000"),
                ]
            }
            for frame in reports.values():
                feed.observe(frame, frame.decoded)
            feed.inventory[address] = {
                "key": f"tha:{address}",
                "address": address,
                "port": 1,
                "model": "530",
                "family": "thermostat",
                "settings": {},
                "controls": [],
                "metadata": {},
                "capabilities": {},
                "software_version": "J1000A",
                "temperature_f": 68,
                "setback_events": 2,
            }
            release = threading.Event()
            calls = []

            with (
                patch.object(gateway, "start"),
                patch(
                    "tekmar_tn4_dashboard.gateway.BridgeManagement", autospec=True
                ) as manager,
                serve(Path(temp) / f"{width}.sqlite3", gateway) as url,
            ):
                manager.return_value.read_block_group.side_effect = partial(
                    read, reports, calls, release
                )
                page = browser.new_page(viewport={"width": width, "height": height})
                errors = []
                page.on(
                    "pageerror", lambda err, failures=errors: failures.append(str(err))
                )
                try:
                    page.goto(url)
                    page.locator(f'[data-device="tha:{address}"] button').first.click()
                    modal = page.locator("#detail")
                    decode = modal.locator(".block-decode")
                    modal.get_by_role("button", name="0x05", exact=False).click()
                    setpoint = decode.get_by_role("row").filter(has_text="74.3 °F")
                    expect(setpoint.get_by_role("cell").first).to_have_text("2F")
                    entry = modal.get_by_role("button", name="0x62", exact=False)
                    entry.click()
                    table = decode.get_by_role("table", name="Block 0x62 payload")
                    expect(table.locator("tbody code")).to_have_text(
                        ["62 00", "FF", "34 12 00 00", "FF", "00", "00", "00"]
                    )
                    expect(
                        table.get_by_role("row").filter(has_text="4660").locator("code")
                    ).to_have_text("34 12 00 00")
                    expect(table.locator("tr.unknown")).to_have_count(4)
                    expect(decode.locator(".payload-status")).to_have_text(
                        "11 B · Partially decoded"
                    )
                    expect(modal.locator(".frame-diagram")).to_have_count(0)
                    assert table.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    assert not calls
                    modal.get_by_role("button", name="Refresh blocks").click()
                    expect(page.locator("#confirm")).to_be_visible()
                    assert not calls
                    page.locator("#execute").click()
                    expect(modal.get_by_role("progressbar")).to_have_attribute(
                        "value", "1"
                    )
                    expect(modal.locator(".block-status")).to_contain_text("1 / 3")
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / f"device-{width}.png")
                    assert modal.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    release.set()
                    expect(modal.locator(".block-status")).to_contain_text("Finished")
                    expect(entry).to_contain_text("No reply")
                    assert calls == [0, 5, 98] and not errors, (calls, errors)
                    print(
                        f"{width}x{height}: payload bytes, field decodes, confirmation, live progress and stale result passed"
                    )
                finally:
                    release.set()
                    page.close()
        browser.close()


if __name__ == "__main__":
    main()
