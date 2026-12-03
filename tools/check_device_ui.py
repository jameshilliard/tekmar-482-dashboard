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
        for width, height in ((1440, 900), (1024, 768), (390, 844)):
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
                "settings": {
                    "mode_setting": {"name": "heat"},
                    "heat_setpoints": {"current": {"celsius": 20, "fahrenheit": 68}},
                },
                "controls": ["heat", "mode"],
                "owner": "sample-owner",
                "metadata": {"type_code": 1},
                "capabilities": {"heat_setpoint": True},
                "raw_settings": {"mode_setting": 1},
                "software_version": "J1000A",
                "temperature_f": 68,
                "setback_events": 2,
            }
            gateway_only = address + 1
            feed.inventory[gateway_only] = {
                **feed.inventory[address],
                "key": f"tha:{gateway_only}",
                "address": gateway_only,
                "controls": [],
                "owner": "second-owner",
            }
            other = NativeAddress(path.subnet, path.node + 1)
            other_address = other.tha_address(1)
            assert other_address is not None
            other_report = NativeFrame(
                1,
                1,
                NativeMessage(0x2E7, other, bytes.fromhex("000007 563412")).to_bytes(),
            )
            feed.observe(other_report, other_report.decoded)
            feed.inventory[other_address] = {
                "key": f"tha:{other_address}",
                "address": other_address,
                "port": 1,
                "model": "161",
                "family": "setpoint",
                "controls": [],
                "settings": {},
            }
            release = threading.Event()
            calls = []

            with (
                patch.object(gateway, "start"),
                patch.object(
                    gateway.inventory, "refresh", new_callable=AsyncMock
                ) as inventory,
                patch.object(gateway.inventory, "set", new_callable=AsyncMock) as write,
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
                    expect(modal.locator(".device-switch button")).to_have_text(
                        ["Configuration", "Traffic"]
                    )
                    config = modal.locator(".thermostat-config")
                    settings = config.get_by_role("region", name="Gateway settings")
                    expect(
                        settings.get_by_text("68.0 °F / 20.0 °C", exact=True)
                    ).to_be_visible()
                    expect(settings.get_by_role("heading")).to_have_text(
                        [
                            "Gateway settings",
                            "Capabilities",
                            "Metadata",
                            "Raw gateway values",
                        ]
                    )
                    rows = config.locator(".block-entry")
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
                    blocks_box = config.locator(".thermostat-blocks").bounding_box()
                    settings_box = settings.bounding_box()
                    assert blocks_box and settings_box
                    if width >= 960:
                        assert (
                            blocks_box["x"] + blocks_box["width"]
                            <= settings_box["x"] + 1
                        )
                    else:
                        assert (
                            blocks_box["y"] + blocks_box["height"]
                            <= settings_box["y"] + 1
                        )
                        heading = settings.get_by_role(
                            "heading", name="Gateway settings"
                        )
                        heading.scroll_into_view_if_needed()
                        expect(heading).to_be_in_viewport()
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
                    config.get_by_role("button", name="Increase").click()
                    expect(config.locator("output")).to_have_text("20.5 °C")
                    modal.get_by_role("button", name="Traffic", exact=True).click()
                    expect(config).to_be_hidden()
                    modal.get_by_role(
                        "button", name="Configuration", exact=True
                    ).click()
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
                    expect(config.locator("output")).to_have_text("20.5 °C")
                    assert calls == [
                        (0, None),
                        (5, None),
                        (16, None),
                        (56, 2),
                        (56, 4),
                        (82, None),
                        (98, None),
                    ]
                    config.get_by_role("button", name="Review change").click()
                    confirm = page.locator("#confirm")
                    expect(confirm).to_be_visible()
                    confirm.get_by_role(
                        "button", name="Cancel", exact=True
                    ).last.click()
                    write.assert_not_awaited()

                    page.locator(
                        f'[data-device="tha:{gateway_only}"] button'
                    ).first.click()
                    expect(modal.locator(".device-switch button")).to_have_text(
                        ["Configuration"]
                    )
                    expect(
                        modal.get_by_role("heading", name="Gateway settings")
                    ).to_be_visible()
                    expect(modal).to_contain_text("No native route observed")
                    expect(
                        modal.get_by_role("button", name="Refresh blocks")
                    ).to_have_count(0)
                    modal.get_by_role("button", name="Close details").click()

                    page.locator(
                        f'[data-device="tha:{other_address}"] button'
                    ).first.click()
                    expect(modal.locator(".device-switch button")).to_have_text(
                        ["Blocks", "Gateway settings", "Traffic"]
                    )
                    expect(
                        modal.get_by_role(
                            "region", name="Gateway settings", include_hidden=True
                        )
                    ).to_be_hidden()
                    modal.get_by_role(
                        "button", name="Gateway settings", exact=True
                    ).click()
                    expect(
                        modal.get_by_role("heading", name="Gateway settings")
                    ).to_be_visible()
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
                        f"{width}x{height}: combined thermostat configuration, block refresh, write review and device fallbacks passed"
                    )
                finally:
                    release.set()
                    page.close()
        browser.close()


if __name__ == "__main__":
    main()
