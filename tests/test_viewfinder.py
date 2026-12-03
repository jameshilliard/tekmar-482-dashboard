import asyncio
import hashlib
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from tekmar_tn4 import CaptureGap, Packet

from tekmar_tn4_dashboard.app import create_app
from tekmar_tn4_dashboard.feed import Feed, Row
from tekmar_tn4_dashboard.frame_log import FrameLog
from tekmar_tn4_dashboard.frame_renderer import FrameRenderer

from .test_mcp import HEADERS


class ViewfinderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "capture.sqlite3"
        self.enterContext(
            patch.dict(os.environ, XDG_STATE_HOME=str(self.root / "state"))
        )
        self.identity = self.record(4)

    def record(self, count: int, *, keep: int = 100) -> str:
        async def seed() -> str:
            async with FrameLog(self.path, keep) as log:
                feed = Feed()
                feed.frame_log = log
                draw = FrameRenderer(feed)
                for _ in range(count):
                    draw._wire(Packet(6, bytes.fromhex("02 07010000 8000")), False)
                feed.gap(CaptureGap(1))
            return log.archive_id

        return asyncio.run(seed())

    def client(self, **kwargs) -> TestClient:
        return TestClient(
            create_app(None, frame_log=FrameLog(self.path, read_only=True), **kwargs)
        )

    def mcp(self, c, name, *, fail=False, **args):
        res = c.post(
            "/mcp",
            headers=HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        ).json()["result"]
        self.assertEqual(res.get("isError", False), fail, res)
        return res if fail else res["structuredContent"]

    def test_history_snapshot_filter_and_matching_mcp_decode(self) -> None:
        with self.client() as c:
            url = "/api/viewfinder/history"
            first = c.get(url, params={"limit": 2}).json()
            self.assertEqual([r["id"] for r in first["records"]], [5, 4])
            self.assertNotIn("wire_hex", first["records"][1])
            self.record(1)
            query = {
                "limit": 2,
                "archive_id": self.identity,
                "through_id": first["through_id"],
                "before_id": first["next_before_id"],
            }
            self.assertEqual(
                [r["id"] for r in c.get(url, params=query).json()["records"]], [3, 2]
            )
            self.assertEqual(
                c.get(url, params={"quality": "info", "layer": "system"}).json()[
                    "records"
                ][0]["id"],
                7,
            )
            self.assertEqual(c.get(url, params={"port": 4}).json()["records"], [])
            self.assertEqual(
                c.get(url, params={"archive_id": "0" * 32}).status_code, 409
            )
            for invalid in (
                {"limit": 1000},
                {"start_at": 5, "end_at": 1},
                {"port": -1},
            ):
                self.assertEqual(c.get(url, params=invalid).status_code, 422)
            detail = f"/api/viewfinder/{self.identity}/history/"
            self.assertEqual(
                c.get(detail + "4").json(),
                self.mcp(c, "archive_frame", frame_id=4, include_layout=True),
            )
            self.assertEqual(
                c.get(detail + "5").json()["current"]["quality"], "not_a_frame"
            )
            self.assertEqual(c.get(detail + "10").status_code, 404)

    def test_pins_survive_restart_and_eviction_without_changing_capture(self) -> None:
        digest = hashlib.sha256(self.path.read_bytes()).digest()
        spec = {
            "archive_id": self.identity,
            "frame_id": 2,
            "note": "Inspect <flags> & source",
            "wire_offset": 1,
        }
        url = f"/api/viewfinder/{self.identity}/pinned/2"
        with self.client() as c, c.websocket_connect("/ws") as ws:
            before = ws.receive_json()["pins_revision"]
            self.assertEqual(c.get("/api/viewfinder/pins").json()["pins"], [])
            created = self.mcp(c, "viewfinder_pin", **spec)
            self.assertTrue(created["changed"])
            self.assertEqual(created["url"], f"/#viewfinder/pinned/{self.identity}/2")
            self.assertNotEqual(ws.receive_json()["pins_revision"], before)
            self.assertFalse(self.mcp(c, "viewfinder_pin", **spec)["changed"])
            pin = c.get(url).json()
            self.assertEqual(pin["note"], spec["note"])
            self.assertEqual(pin["wire_offset"], 1)
            self.assertTrue(pin["current"]["layout"])
            self.assertEqual(
                c.get("/api/viewfinder/pins").json(), self.mcp(c, "viewfinder_pins")
            )
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).digest(), digest)
        (dbpath,) = (self.root / "state" / "tekmarshark" / "pins").glob("*.sqlite3")
        self.assertEqual(dbpath.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(dbpath)) as db:
            self.assertEqual(db.execute("PRAGMA auto_vacuum").fetchone(), (1,))

        self.record(1, keep=1)
        with self.client() as c:
            self.assertEqual(
                c.get(url.replace("/pinned/", "/history/")).status_code, 404
            )
            self.assertEqual(c.get(url).json(), pin)
            self.assertEqual(
                self.mcp(
                    c,
                    "viewfinder_frame",
                    archive_id=self.identity,
                    frame_id=2,
                    include_layout=True,
                ),
                pin,
            )
            self.mcp(
                c, "viewfinder_pin", **{**spec, "note": "Revised", "wire_offset": None}
            )
            self.assertEqual(c.get(url).json()["note"], "Revised")
            for expected in (True, False):
                self.assertIs(
                    self.mcp(
                        c, "viewfinder_unpin", archive_id=self.identity, frame_id=2
                    )["removed"],
                    expected,
                )
            self.assertEqual(c.get(url).status_code, 404)

    def test_pins_validate_scope_wire_offsets_capacity_and_access(self) -> None:
        spec = {"archive_id": self.identity, "frame_id": 2, "note": "A note"}
        with self.client() as c, patch("tekmar_tn4_dashboard.frame_pins.MAX_PINS", 1):
            for bad in (
                {"archive_id": "0" * 32},
                {"frame_id": 5},
                {"frame_id": 99},
                {"note": " "},
                {"note": "x" * 1201},
                {"wire_offset": 99},
                {"wire_offset": -1},
            ):
                self.mcp(c, "viewfinder_pin", fail=True, **{**spec, **bad})
            self.mcp(c, "viewfinder_pin", **spec)
            self.mcp(c, "viewfinder_pin", fail=True, **{**spec, "frame_id": 1})
            self.assertEqual(len(c.get("/api/viewfinder/pins").json()["pins"]), 1)
            self.assertEqual(c.post("/api/viewfinder/pins", json=spec).status_code, 405)
        with self.client(mcp_token="test") as c:
            self.assertEqual(c.post("/mcp", headers=HEADERS, json={}).status_code, 401)
        with TestClient(create_app(None)) as c:
            self.assertEqual(c.get("/api/viewfinder/history").status_code, 409)
            self.assertEqual(c.get("/api/viewfinder/pins").status_code, 409)

    def test_pin_store_rejects_an_unrelated_database(self) -> None:
        dest = self.root / "state" / "tekmarshark" / "pins" / f"{self.identity}.sqlite3"
        dest.parent.mkdir(parents=True)
        with closing(sqlite3.connect(dest)) as db:
            db.execute("CREATE TABLE unrelated(value)")
        before = dest.read_bytes()
        with self.client() as c:
            args: Row = {"archive_id": self.identity, "frame_id": 1, "note": "Test"}
            self.mcp(c, "viewfinder_pin", fail=True, **args)
        self.assertEqual(dest.read_bytes(), before)
