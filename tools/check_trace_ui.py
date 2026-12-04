"""Run against a running dashboard. This browser check never sends commands."""

# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.48"]
# ///
import argparse
import json
from pathlib import Path

from playwright.sync_api import Page, WebSocketRoute, expect, sync_playwright


def check_trace_layout(page: Page) -> None:
    native = page.locator("#trace-tn4")
    expect(
        native.get_by_role("columnheader", name="End device / header")
    ).to_be_visible()
    expect(native.locator("th[data-col=header]")).to_have_count(0)
    widths = native.locator("th").evaluate_all(
        "cells => Object.fromEntries(cells.map(c => [c.dataset.col, c.getBoundingClientRect().width]))"
    )
    payload = widths.pop("payload")
    assert payload > 2 * max(widths.values()), widths
    assert payload / native.locator("table").evaluate("t => t.clientWidth") >= 0.4, (
        widths
    )
    if page.viewport_size["width"] <= 608:
        visible = native.locator('th[data-col="payload"]').evaluate(
            "c => Math.min(c.getBoundingClientRect().right, c.closest('.trace-scroll').clientWidth) - c.getBoundingClientRect().left"
        )
        assert visible >= 100, visible
    for name in ("tRPC", "Gateway", "tN4"):
        tab = page.get_by_role("tab", name=name, exact=True)
        tab.click()
        expect(tab).to_have_attribute("aria-selected", "true")
        join, fill, panel_fill, edge, side = tab.evaluate("""t => {
            const panel = document.getElementById(t.getAttribute('aria-controls'));
            const s = getComputedStyle(t), p = panel.querySelector('.trace-toolbar');
            return [t.getBoundingClientRect().bottom - p.getBoundingClientRect().top, s.backgroundColor,
                getComputedStyle(p).backgroundColor, s.borderBottomColor, s.borderLeftColor];
        }""")
        assert abs(join) < 2, (name, join)
        assert fill == panel_fill == edge != side, (name, fill, panel_fill, edge, side)


def check_boards(page: Page, url: str, screenshots: Path | None) -> None:
    sockets: list[WebSocketRoute] = []
    failures: list[str] = []
    page.on("pageerror", lambda err: failures.append(str(err)))
    page.route_web_socket("**/ws", lambda ws: sockets.append(ws))
    page.goto(url)
    page.locator("#ports").wait_for(state="attached")
    for model, count in ((482, 5), (485, 4), (482, 5)):
        ports = list(range(count))
        sockets[0].send(
            json.dumps(
                {
                    "type": "snapshot",
                    "events": [],
                    "devices": [],
                    "device_details": {},
                    "peers": [],
                    "counters": [],
                    "seq": 1,
                    "ports": [
                        {"port": p, "rx": 0, "tx": 0, "activity": [0]} for p in ports
                    ],
                    "status": {
                        "model": model,
                        "mode": "normal",
                        "connection": "online",
                        "trace_ports": ports,
                        "ack_ports": [],
                        "error_sources": [*ports, 5],
                    },
                }
            )
        )
        expect(page.locator("#ports [data-port]")).to_have_count(count)
        label = "Boiler (0)" if model == 485 else "Bus 0"
        expect(page.locator("#ports [data-port='0'] .port-head")).to_contain_text(label)
        assert page.locator('#raw [name="port"] option').all_text_contents() == [
            label,
            *(f"Bus {p}" for p in ports[1:]),
        ]
        page.locator('[data-page="diagnostics"]').click()
        expect(page.locator(".counter-group")).to_have_count(count + 1)
        assert page.locator('#masks [name="error_sources"]').evaluate_all(
            "checks => checks.map(c => Number(c.value))"
        ) == [*ports, 5]
        page.locator('[data-page="monitor"]').click()
    events = [
        {
            "seq": i,
            "at": 1,
            "layer": "tn4",
            "port": 1,
            "direction": "rx",
            "name": "Sample",
            "quality": quality,
        }
        for i, quality in enumerate(("good", "partial", "error"), 2)
    ]
    delta = {
        "type": "delta",
        "events": events,
        "seq": 4,
        "ports": [{"port": 1, "rx": 3, "tx": 0, "activity": [3]}],
        "status": {"connection": "online"},
        "peers": [],
        "devices": [],
        "counters": [],
        "device_details": {},
    }
    sockets[0].send(json.dumps(delta))
    rows = page.locator("#trace-tn4 tbody tr[data-seq]")
    expect(rows).to_have_count(3)
    check_trace_layout(page)
    expect(rows.first.locator("td[data-col=io]")).to_contain_text("Bus 1")
    for quality in ("partial", "error", "good"):
        page.locator("#quality-filter").select_option(quality)
        expect(rows).to_have_count(1)
        expect(rows.first).to_have_class("trace-row " + quality)
    with page.expect_download() as selected:
        page.locator("#export").click()
    assert [
        json.loads(line)["quality"]
        for line in selected.value.path().read_text().splitlines()
    ] == ["good"]
    if screenshots:
        page.locator("#quality-filter").scroll_into_view_if_needed()
        page.screenshot(
            path=screenshots / f"trace-filter-{page.viewport_size['width']}.png"
        )
    page.locator("#ports [data-port='1']").click()
    page.locator('button[data-view="trace"]').click()
    expect(page.get_by_label("Filter trace by bus")).to_have_value("1")
    expect(page.locator("#filter-summary")).to_have_text("2 active filters")
    page.get_by_role("button", name="Clear filters").click()
    expect(rows).to_have_count(3)
    expect(page.locator("#search")).to_be_focused()
    page.get_by_label("Filter trace by bus").select_option("1")
    page.get_by_role("tab", name="tRPC").click()
    expect(page.get_by_label("Filter trace by bus")).to_be_hidden()
    page.get_by_role("tab", name="tN4", exact=True).click()
    expect(page.get_by_label("Filter trace by bus")).to_have_value("1")
    page.get_by_label("Filter trace by bus").select_option("")
    nav = page.get_by_role("navigation", name="Workspace")
    assert nav.locator("button:visible").evaluate_all(
        "bs => bs.every(b => parseFloat(getComputedStyle(b).fontSize) > 10 && b.scrollWidth <= b.clientWidth + 1)"
    )
    page.locator("#pause").click()
    sockets[0].send(
        json.dumps(
            {
                **delta,
                "seq": 5,
                "events": [{**events[0], "seq": 5}],
                "status": {"connection": "offline"},
            }
        )
    )
    expect(page.locator("#connection")).to_have_text("Gateway offline")
    expect(page.locator("#trace-title")).to_have_text("Paused trace")
    expect(rows).to_have_count(3)
    nav.get_by_role("button", name="Clients", exact=True).click()
    sockets[0].send(
        json.dumps({**delta, "seq": 6, "events": [], "clients": {"total": 3}})
    )
    expect(page.locator("#client-total")).to_have_text("3")
    expect(page.locator("#ws-status")).to_have_text("WebSocket connected")
    nav.get_by_role("button", name="Monitor", exact=True).click()
    expect(rows).to_have_count(3)
    page.get_by_role("button", name="Resume monitor display").click()
    expect(rows).to_have_count(4)
    page.locator('button[data-view="devices"]').click()
    expect(
        page.get_by_role("searchbox", name="Filter devices", exact=True)
    ).to_be_visible()
    expect(page.locator("#export")).to_be_hidden()
    assert not failures, failures


def check_inventory_paths(page: Page) -> None:
    results = page.evaluate("""async () => {
        const {additionalDeviceKeys, groupControlPaths, inventoryPaths, Endpoints} = await import('/static/endpoints.js');
        const local = {key:'0:08:02', port:0, subnet:8, node:2, address:23,
                       family:'thermostat', model:'530', temperature_f:67};
        const device = {...local, key:'tha:23'};
        const copy = {...local, key:'3:08:02', port:3, address:3023, temperature_f:null};
        const controller = {...copy, family:'reset_control', node:31, model:'400', key:'3:08:1F'};
        const remote = {...controller, key:'4:08:1F', port:4};
        const different = {...controller, key:'4:10:1F', port:4, subnet:16, model:'401'};
        const [unit, group, second] = groupControlPaths([local, controller, remote, different]);
        const cases = [
            [[], [copy], [copy.key]],
            [[device], [local, copy, controller], [controller.key]],
            [[device], [local, {...copy, subnet:16, key:'3:10:02'}], ['3:10:02']],
            [[device], [local, {...copy, model:'531'}], [copy.key]],
            [[device], [local, {...copy, temperature_f:0}], [copy.key]],
            [[device], [local, {...copy, calling:false}], [copy.key]],
            [[device, {...copy, key:'tha:3023'}], [local, copy], []],
            [[device], [local, {...local, subnet:16, key:'0:10:02'}, copy],
                [local.key, '0:10:02', copy.key]],
        ];
        const chooser = new Endpoints(document.createElement('select'), () => {});
        chooser.update([device], [local, copy]);
        return [unit === local, group.routes.length === 2 && group.routes[0] === controller
                && group.routes[1] === remote && !('address' in group) && !('port' in group),
            second.routes.length === 1 && second.routes[0] === different,
            chooser.canonical(local.key) === device.key, chooser.canonical(copy.key) === copy.key,
            ...cases.map(([devices,peers,expected]) => {
                const keys = additionalDeviceKeys(inventoryPaths(devices,peers),peers);
                return keys.size === expected.length && expected.every(k => keys.has(k));
            })];
    }""")
    assert all(results), results


def check_version_labels(page: Page) -> None:
    result = page.evaluate("""async () => {
        const {deviceCard} = await import('/static/instruments.js');
        const {Endpoints, groupControlPaths} = await import('/static/endpoints.js');
        const device = {key:'tha:102', address:102, family:'thermostat',
                        model:'545', software_version:'J1128D'};
        const card = deviceCard(device, () => {});
        const gatewayLCD = model => deviceCard({family:'gateway', model}, () => {})
                .querySelector('.lcd').textContent;
        const chooser = new Endpoints(document.createElement('select'), () => {});
        chooser.update([device], []);
        const paths = groupControlPaths([
            {key:'0:08:02', model:'402', family:'reset_control', node:2,
             software_version:'J1206C'},
            {key:'1:08:02', model:'402', family:'reset_control', node:2,
             software_version:'J1206C'},
        ]);
        return [card.querySelector('.device-version')?.textContent,
                card.getAttribute('aria-label').includes('J1128D'),
                chooser.name(device.key).includes('J1128D'),
                paths[0].software_version, gatewayLCD(485), gatewayLCD(null)];
    }""")
    assert result == ["J1128D", True, True, "J1206C", "485", "tN4"], result


def check(page: Page, url: str, screenshots: Path | None) -> None:
    failures = []
    page.on("pageerror", lambda err: failures.append(str(err)))
    page.route("**/api/operations", lambda route: route.abort())
    page.goto(url)
    native = page.locator("#trace-tn4")
    native.locator("tr[data-seq]").first.wait_for(timeout=45_000)
    for view in ("mixed", "trace"):
        page.locator(f'button[data-view="{view}"]').click()
        width = page.evaluate("""() => {
            const pane=document.querySelector('.trace-pane').getBoundingClientRect();
            return [pane.left,pane.right,document.documentElement.clientWidth,document.documentElement.scrollWidth];
        }""")
        assert (
            abs(width[0]) <= 1
            and abs(width[1] - width[2]) <= 1
            and width[2] == width[3]
        ), width
    expect(page.get_by_role("tab", name="tN4", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    check_trace_layout(page)
    row = native.locator("tr:has(td[data-col=endpoint] [data-part=header])").first
    row.wait_for()
    for col in ("endpoint", "payload", "record", "framing"):
        positions = native.locator(
            f'tbody tr[data-seq] > td[data-col="{col}"]'
        ).evaluate_all(
            "els=>new Set(els.map(el=>Math.round(el.getBoundingClientRect().left))).size"
        )
        assert positions == 1, (col, positions)
    expect(row.locator(".endpoint-links")).not_to_contain_text("Bus ")
    expect(row.locator("td[data-col=record]")).not_to_contain_text("Bus ")
    expect(row.locator(".trace-bus .field-label")).to_contain_text("Bus ")
    expect(row.locator("[data-part=header] .bit-group")).to_have_count(0)
    source = row.evaluate("""r => {
        const octets=[...r.querySelectorAll('.wire-byte')].sort((a,b)=>parseInt(a.dataset.offset,16)-parseInt(b.dataset.offset,16));
        r.click();
        return octets.map(n=>n.querySelector('code').textContent).join('');
    }""")
    modal = page.locator("#detail")
    expect(modal.locator(".frame-diagram")).to_have_count(1)
    assert modal.locator(".frame-diagram > .boundary").count() == 2
    assert not modal.locator("details").count()
    offsets, wire = modal.locator(".wire-byte").evaluate_all("""bytes => [
        bytes.map(b=>parseInt(b.dataset.offset,16)),bytes.map(b=>b.querySelector('code').textContent).join('')
    ]""")
    assert offsets == list(range(len(offsets))) and wire == source
    nested = modal.locator('.wire-group[data-part="header"]:has(.bit-group)').first
    selected = nested.locator(".bit-group").first
    selected.click()
    assert (
        selected.evaluate("b=>b.closest('.wire-field').getAttribute('aria-pressed')")
        == "true"
    )
    assert "tN4" in modal.locator(".wire-selection").inner_text()
    expect(modal.locator(".wire-field[aria-pressed=true]")).to_have_count(1)
    modal.locator(".wire-field[aria-pressed=true]").press("End")
    expect(modal.locator(".wire-selection")).to_contain_text("EOF")
    if screenshots:
        page.screenshot(path=screenshots / f"frame-{page.viewport_size['width']}.png")
    assert modal.evaluate("m=>m.scrollWidth <= m.clientWidth+1")
    view = page.evaluate("""async () => {
        const {wireDiagram}=await import(location.origin+'/static/wire.js');
        const w=wireDiagram({ wire_hex:'ca03062fca2f2f2f353735',escapes:[3,5,7],layout:[
           {kind:'boundary',end:1,label:'SOF'},{kind:'length',end:2,label:'Length: 3 B'},
           {kind:'type',end:3,label:'Type: 6'}, {kind:'group',label:'Payload',children:[
             {kind:'field',end:9,label:'Reserved values'}]},
           {kind:'checksum',end:10,label:'Checksum'},{kind:'boundary',end:11,label:'EOF'}]},true);
        w.querySelector('.escape code').click();
        return [[...w.querySelectorAll('.wire-byte code')].map(n=>n.textContent).join('').toLowerCase(),
            w.querySelectorAll('.escape').length,w.querySelector('[aria-pressed=true]').dataset.label,
            w.querySelector('.wire-selection').textContent];
    }""")
    assert view == [
        "ca03062fca2f2f2f353735",
        3,
        "Reserved values",
        "W+03–08 › TPCK › Payload › Reserved values · Decoded",
    ]
    modal.get_by_role("button", name="Close details").click()
    scroll = native.locator(".trace-scroll")
    scroll.locator("tbody tr").nth(30).wait_for()
    scroll.evaluate("(s)=>s.scrollTop=180")
    native.locator(".follow:enabled").wait_for()
    anchor = """s=>[s.scrollTop, s.querySelector('tbody tr').dataset.seq,
        s.querySelector('tbody tr').getBoundingClientRect().top-s.getBoundingClientRect().top]"""
    before = scroll.evaluate(anchor)
    seq = page.locator("#sequence").inner_text()
    expect(page.locator("#sequence")).not_to_have_text(seq, timeout=45_000)
    assert before == scroll.evaluate(anchor), "incoming messages moved held history"
    page.get_by_role("tab", name="tRPC").click()
    trpc = page.locator("#trace-trpc")
    trpc.locator("tr[data-seq]").first.wait_for(timeout=45_000)
    assert not trpc.locator("tbody tr[data-seq]:not([data-protocol=trpc])").count()
    expect(trpc.locator("th[data-col=service]")).to_be_visible()
    page.get_by_role("tab", name="tN4", exact=True).click()
    assert before == scroll.evaluate(anchor), "switching tabs moved held history"
    native.locator(".follow").click()
    assert scroll.evaluate("s=>s.scrollTop") == 0
    if screenshots:
        page.screenshot(path=screenshots / f"trace-{page.viewport_size['width']}.png")
    link = native.locator(".endpoint-link").first
    link.evaluate("b=>b.click()")
    assert page.locator("#endpoint-filter").input_value()
    page.locator("#endpoint-filter").select_option("")
    page.locator('[data-page="diagnostics"]').click()
    expect(page.locator(".counter-group")).to_have_count(
        page.locator('#masks [name="trace_ports"]').count() + 1
    )
    page.locator('[data-page="monitor"]').click()
    page.locator('button[data-view="devices"]').click()
    card = page.locator('.device-record[data-device^="tha:"]:has(.thermo)').first
    card.wait_for(timeout=120_000)
    check_inventory_paths(page)
    check_version_labels(page)
    groups = page.locator('.device-record[data-device^="paths:reset_control:"]')
    if groups.count():
        groups.first.locator("button").click()
        route = modal.locator("tbody tr[tabindex]").first
        expect(route).to_be_visible()
        route.press("Enter")
        modal.get_by_role("heading", name="tN4 blocks").wait_for()
        modal.get_by_role("button", name="Close details").click()
    assert not page.locator("#device-cards .parameters").count()
    page.locator('[data-device="gateway"] .instrument').click()
    modal.get_by_role("heading", name="Gateway configuration").wait_for()
    modal.get_by_role("button", name="Close details").click()
    assert not card.get_by_role("heading", name="Raw setting values").count()
    card.locator(".instrument").click()
    expect(
        modal.get_by_role("button", name="Configuration", exact=True)
    ).to_have_attribute("aria-pressed", "true")
    modal.locator(".block-entry .block-setting").first.wait_for()
    expect(modal.get_by_role("region", name="Gateway readings")).to_be_visible()
    expect(modal.get_by_role("form", name="Thermostat target")).to_be_visible()
    expect(
        modal.locator('.block-entry .wire-field[data-label^="block id:"]')
    ).to_have_count(0)
    modal.get_by_role("button", name="Traffic", exact=True).click()
    expect(modal.get_by_role("region", name="RX frames").first).to_be_visible()
    modal.get_by_role("button", name="Device info", exact=True).click()
    modal.get_by_role("heading", name="Metadata", exact=True).wait_for()
    expect(modal.locator(".tech-field").first).to_be_visible()
    modal.get_by_role("button", name="Close details").click()
    fixture = page.evaluate("""async () => {
        const {parameters}=await import(location.origin+'/static/parameters.js');
        const table=parameters({adjustments:{tables:[{target:'heat',slots:[40,35,42,36,30]}]}});
        return [...table.querySelectorAll('th[scope=row]')].map(n=>[n.textContent,n.nextElementSibling.textContent]);
    }""")
    assert ["Wake", "68.0 °F / 20.0 °C (raw 40)"] in fixture
    assert any(name == "Away" for name, _ in fixture)
    if screenshots:
        page.screenshot(path=screenshots / f"devices-{page.viewport_size['width']}.png")
    page.locator('[data-page="operations"]').click()
    page.locator('[data-operation="catalog"]').click()
    forms = page.locator("#operations")
    for name in forms.locator('[name="command"] option').evaluate_all(
        "opts=>opts.map(o=>o.value)"
    ):
        forms.locator('[name="command"]').select_option(name)
        assert not forms.locator(
            "input:not([type=checkbox]), textarea, [contenteditable=true]"
        ).count(), name
    forms.locator('[name="command"]').select_option("read-status")
    forms.locator('[data-param="status_service"]').select_option("humidity")
    assert forms.locator('[data-param="selector"]').is_visible()
    forms.locator('[name="command"]').select_option("write-block")
    assert forms.get_by_role("button", name="Add field", exact=True).is_visible()
    forms.locator('[data-operation="raw"]').click()
    raw = forms.locator("#raw")
    raw.get_by_role("button", name="Add byte").click()
    raw.get_by_label("Payload byte", exact=True).select_option("CA")
    raw.get_by_role("button", name="Send once").click()
    expect(page.locator("#confirm")).to_be_visible()
    expect(page.locator("#review")).to_contain_text("40000001CA")
    page.locator("#confirm [data-close]").first.click()
    forms.locator('[data-operation="trpc"]').click()
    forms.locator("#trpc [name=method]").select_option("CURRENT_TEMPERATURE")
    forms.locator("#trpc button[type=submit], #trpc button:not([type])").last.click()
    expect(page.locator("#confirm")).to_be_visible()
    page.locator("#confirm [data-close]").first.click()
    assert not failures, failures


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "url", help="URL of a dashboard with live traffic and inventoried devices"
    )
    parser.add_argument(
        "--screenshots", type=Path, help="existing private output directory"
    )
    parser.add_argument(
        "--boards-only",
        action="store_true",
        help="only check synthetic 482/485 topology transitions",
    )
    args = parser.parse_args()
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for width, height in ((1440, 900), (390, 844)):
            page = browser.new_page(viewport={"width": width, "height": height})
            if args.boards_only:
                check_boards(page, args.url, args.screenshots)
                print(f"{width}x{height}: 482/485 port choices and diagnostics passed")
            else:
                check(page, args.url, args.screenshots)
                print(f"{width}x{height}: trace, frame inspector and inventory passed")
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
