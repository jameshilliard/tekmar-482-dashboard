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
    DeviceTraffic,
    FrameCounts,
    GatewayEndpoint,
    NativeAddress,
    NativeBlockBatch,
    NativeBlockQuery,
    NativeFrame,
    NativeMessage,
    NativePath,
    TekmarTn4Client,
    TrafficCounters,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.gateway import Gateway


async def read(
    feed: Feed,
    address: int,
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
    answers = ()
    if query.block_id == 0:
        answers = (identity,)
    elif query.block_id == 4:
        msg = NativeMessage(0x2E7, query.target, bytes.fromhex("040000"))
        answers = (NativeFrame(port, 2, msg.to_bytes()),)
        row = feed.inventory[address]
        row["settings"] = {
            **row["settings"],
            "heat_setpoints": {"current": {"celsius": 21, "fahrenheit": 69.8}},
        }
        row["updated_seq"] = feed.seq + 1
        feed.publish("system", "info", "Fixture reading")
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
            native_path = NativePath(1, path.subnet, path.node)
            counts = DeviceTraffic(native_path, FrameCounts(2**64 - 1, 0, 0, 0))
            counters = AsyncMock(spec=TrafficCounters)
            counters.device.side_effect = [counts, None, TimeoutError(), counts]
            gateway.traffic = counters
            address = path.tha_address(1)
            assert address is not None
            # Known 530 with catalog candidates, extra observations and indexed reports.
            reports = [
                NativeFrame(
                    1, 1, NativeMessage(0x2E7, path, bytes.fromhex(data)).to_bytes()
                )
                for data in (
                    "00003f a08f01 9e0400",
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
                    "active_demand": {"name": "idle", "raw": 0},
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
            for subnet in (0x13, 0x23):
                alias = NativeAddress(subnet, 6)
                sample = NativeFrame(
                    1,
                    1,
                    NativeMessage(0x2E7, alias, reports[0].message.payload).to_bytes(),
                )
                feed.observe(sample, sample.decoded)
            ambiguous = alias.tha_address(1)
            assert ambiguous is not None
            feed.inventory[ambiguous] = {
                **feed.inventory[address],
                "key": f"tha:{ambiguous}",
                "address": ambiguous,
                "owner": "ambiguous-owner",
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
                    read, feed, address, reports[0], calls, release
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
                    settings = config.locator(".thermostat-gateway")
                    rows = config.locator(".block-entry")
                    reported = config.locator('.block-entry[data-state="reported"]')
                    expect(reported.locator("h4")).to_have_text(
                        ["0x00", "0x05", "0x10", "0x38 / 2", "0x38 / 4", "0x52", "0x62"]
                    )
                    for row, report in zip(reported.all(), reports, strict=True):
                        expect(row.locator(".wire-byte code")).to_have_text(
                            report.message.payload.hex(" ").upper().split()
                        )
                    expect(
                        reported.nth(1)
                        .locator(".wire-field")
                        .filter(has_text="74.3 °F")
                        .locator("code")
                    ).to_have_text("2F")
                    expect(reported.nth(2).locator(".derived-fields")).to_contain_text(
                        "event: wake"
                    )
                    expect(reported.nth(5)).to_contain_text("Supported slots: none")
                    heat = config.get_by_role("region", name="Block 0x05", exact=True)
                    mode = config.get_by_role("region", name="Block 0x03", exact=True)
                    cooling = config.get_by_role(
                        "region", name="Block 0x04", exact=True
                    )
                    expect(heat.locator(".block-setting")).to_contain_text(
                        "68.0 °F / 20.0 °C"
                    )
                    expect(heat.locator(".block-setting")).not_to_contain_text("74.3")
                    expect(mode.locator(".block-setting")).to_contain_text("Heat")
                    expect(mode.locator(".block-payload")).to_have_text(
                        "Not yet queried"
                    )
                    expect(mode.locator(".wire-byte")).to_have_count(0)
                    expect(config.locator(".block-setting")).to_have_count(2)
                    expect(settings.locator(".block-setting")).to_have_count(0)
                    expect(settings).to_contain_text("Active demand")
                    expect(settings).not_to_contain_text("Mode setting")
                    expect(config.locator(".block-heading")).to_contain_text(
                        "7 reported"
                    )
                    entry = rows.last
                    expect(
                        entry.locator('.wire-field[data-coverage="unknown"]')
                    ).to_have_count(4)
                    expect(entry).to_contain_text("Partial decode")
                    expect(
                        rows.locator(
                            ".boundary,.length,.checksum,[data-part=header],details"
                        )
                    ).to_have_count(0)
                    entry.scroll_into_view_if_needed()
                    expect(entry).to_be_in_viewport()
                    assert rows.evaluate_all(
                        "els => els.every(e => e.scrollWidth <= e.clientWidth + 1)"
                    )
                    assert len(loads) == 1 and not calls
                    heat.get_by_role("button", name="Adjust heat setpoints").click()
                    heat.get_by_role("button", name="Increase").click()
                    expect(heat.locator("output")).to_have_text("20.5 °C")
                    counters.device.assert_not_awaited()
                    show_traffic = modal.get_by_role(
                        "button", name="Traffic", exact=True
                    )
                    show_config = modal.get_by_role(
                        "button", name="Configuration", exact=True
                    )
                    for outcome in (
                        "18,446,744,073,709,551,615",
                        "Path not tracked",
                        "Could not read gateway counters",
                        "18,446,744,073,709,551,615",
                    ):
                        show_traffic.click()
                        expect(config).to_be_hidden()
                        expect(modal.locator(".traffic-panel")).to_contain_text(outcome)
                        show_config.click()
                    assert counters.device.await_count == 4
                    counters.device.assert_awaited_with(native_path)
                    refresh = modal.get_by_role("button", name="Refresh blocks")
                    refresh.click()
                    expect(page.locator("#confirm")).to_be_hidden()
                    expect(refresh).to_be_disabled()
                    expect(modal.get_by_role("progressbar")).to_have_attribute(
                        "value", "1"
                    )
                    expect(modal.locator(".block-status")).to_contain_text("1 / 19")
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / f"device-{width}.png")
                    assert modal.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    release.set()
                    expect(modal.locator(".block-status")).to_contain_text("Finished")
                    expect(entry).to_contain_text("No reply")
                    expect(mode.locator(".block-payload")).to_have_text("No reply")
                    expect(cooling).to_have_attribute("data-state", "reported")
                    assert (
                        cooling.locator(".block-payload").get_attribute("title") is None
                    )
                    expect(cooling).to_contain_text("Supported slots: none")
                    expect(heat.locator(".block-setting")).to_contain_text(
                        "69.8 °F / 21.0 °C"
                    )
                    expect(refresh).to_be_enabled()
                    expect(config.locator("output")).to_have_text("20.5 °C")
                    assert calls == [
                        (0, None),
                        (1, None),
                        (3, None),
                        (4, None),
                        (5, None),
                        (6, None),
                        (8, None),
                        (9, None),
                        (14, None),
                        (15, None),
                        (16, None),
                        (20, None),
                        (21, None),
                        (27, None),
                        (55, None),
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
                        modal.get_by_role(
                            "heading", name="Native blocks · model candidates"
                        )
                    ).to_be_visible()
                    expect(modal.locator(".block-entry .wire-byte")).to_have_count(0)
                    expect(
                        modal.get_by_role("region", name="Block 0x05", exact=True)
                    ).to_contain_text("68.0 °F")
                    expect(modal).to_contain_text("No native route observed")
                    expect(
                        modal.get_by_role("button", name="Refresh blocks")
                    ).to_have_count(0)
                    modal.get_by_role("button", name="Close details").click()

                    page.locator(
                        f'[data-device="tha:{ambiguous}"] button'
                    ).first.click()
                    expect(modal.locator(".block-inspector")).to_have_count(2)
                    expect(
                        modal.locator(".block-list .block-entry").first
                    ).to_be_visible()
                    expect(modal.locator(".block-entry .block-setting")).to_have_count(
                        0
                    )
                    expect(
                        modal.locator(".unassigned-settings .block-setting")
                    ).to_have_count(2)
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
                        f"{width}x{height}: inline settings, candidate rows, live updates, write review and route fallbacks passed"
                    )
                finally:
                    release.set()
                    page.close()
        browser.close()


if __name__ == "__main__":
    main()
