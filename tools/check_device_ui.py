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
    identity: NativeFrame,
    calls: list[tuple[int, int | None]],
    release: threading.Event,
    port: int,
    query: NativeBlockQuery,
    **kwargs: object,
) -> NativeBlockBatch:
    calls.append((query.block_id, query.selector))
    if query.block_id:
        await asyncio.to_thread(release.wait, 12)
    answers = () if query.block_id else (identity,)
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
            # An unfamiliar product; refresh only the observed blocks and selectors.
            reports = [
                NativeFrame(
                    1, 1, NativeMessage(0x2E7, path, bytes.fromhex(data)).to_bytes()
                )
                for data in (
                    "000007 563412",
                    "050003 2f25",
                    "100001 2f",
                    "380007 022f30",
                    "380007 043031",
                    "520000",
                    "6200ff 34120000 ff000000",
                )
            ]
            for frame in reports:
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
                patch.object(
                    gateway.inventory, "refresh", new_callable=AsyncMock
                ) as inventory,
                patch(
                    "tekmar_tn4_dashboard.gateway.BridgeManagement", autospec=True
                ) as manager,
                serve(Path(temp) / f"{width}.sqlite3", gateway) as url,
            ):
                manager.return_value.read_block_group.side_effect = partial(
                    read, reports[0], calls, release
                )
                page = browser.new_page(viewport={"width": width, "height": height})
                errors = []
                page.on(
                    "pageerror", lambda err, failures=errors: failures.append(str(err))
                )
                loads = []
                page.on(
                    "request",
                    lambda req, seen=loads: (
                        seen.append(req.url) if "/blocks" in req.url else None
                    ),
                )
                try:
                    page.goto(url)
                    page.locator(f'[data-device="tha:{address}"] button').first.click()
                    modal = page.locator("#detail")
                    rows = modal.locator(".block-entry")
                    expect(rows.locator("h4")).to_have_text(
                        ["0x00", "0x05", "0x10", "0x38 / 2", "0x38 / 4", "0x52", "0x62"]
                    )
                    for row, report in zip(rows.all(), reports, strict=True):
                        expect(row.locator(".wire-byte code")).to_have_text(
                            report.message.payload.hex(" ").upper().split()
                        )
                    expect(
                        rows.nth(1)
                        .locator(".wire-field")
                        .filter(has_text="74.3 °F")
                        .locator("code")
                    ).to_have_text("2F")
                    expect(rows.nth(2).locator(".derived-fields")).to_contain_text(
                        "event: wake"
                    )
                    expect(rows.nth(5)).to_contain_text("Supported slots: none")
                    entry = rows.last
                    expect(
                        entry.locator('.wire-field[data-coverage="unknown"]')
                    ).to_have_count(4)
                    expect(entry).to_contain_text("Partial decode")
                    expect(
                        rows.locator(
                            ".boundary,.length,.checksum,[data-part=header],details,button"
                        )
                    ).to_have_count(0)
                    entry.scroll_into_view_if_needed()
                    expect(entry).to_be_in_viewport()
                    assert rows.evaluate_all(
                        "els => els.every(e => e.scrollWidth <= e.clientWidth + 1)"
                    )
                    assert len(loads) == 1 and not calls
                    refresh = modal.get_by_role("button", name="Refresh blocks")
                    refresh.click()
                    expect(page.locator("#confirm")).to_be_hidden()
                    expect(refresh).to_be_disabled()
                    expect(modal.get_by_role("progressbar")).to_have_attribute(
                        "value", "1"
                    )
                    expect(modal.locator(".block-status")).to_contain_text("1 / 7")
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / f"device-{width}.png")
                    assert modal.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    release.set()
                    expect(modal.locator(".block-status")).to_contain_text("Finished")
                    expect(entry).to_contain_text("No reply")
                    expect(refresh).to_be_enabled()
                    assert calls == [
                        (0, None),
                        (5, None),
                        (16, None),
                        (56, 2),
                        (56, 4),
                        (82, None),
                        (98, None),
                    ]
                    modal.get_by_role("button", name="Close details").click()
                    page.get_by_role(
                        "button", name="Read inventory and configuration"
                    ).click()
                    expect(page.locator("#confirm")).to_be_hidden()
                    expect(page.locator("#result")).to_contain_text(
                        "count", ignore_case=True
                    )
                    inventory.assert_awaited_once()
                    assert not errors, errors
                    print(
                        f"{width}x{height}: all payload diagrams, one-click reads, live progress and stale results passed"
                    )
                finally:
                    release.set()
                    page.close()
        browser.close()


if __name__ == "__main__":
    main()
