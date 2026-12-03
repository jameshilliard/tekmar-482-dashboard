"""Durable presentation copies; never write to the capture to pin a frame."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import aiosqlite

from .archive_view import detail, summary
from .database import reserve_private_file, transaction
from .frame_log import FrameLog, Row

MAX_PINS = 64
MAX_NOTE = 1200
_APP_ID = 0x544E3450  # TN4P, distinct from capture files.


class FramePins:
    def __init__(self, log: FrameLog, wake: Callable[[], None]) -> None:
        self.log = log
        self.wake = wake
        self.revision = uuid4().hex
        self._lock = asyncio.Lock()

    def check_archive(self, archive_id: str) -> None:
        if archive_id != self.log.archive_id:
            raise ValueError("This frame belongs to a different archive")

    def _url(self, frame_id: int) -> str:
        return f"/#viewfinder/pinned/{self.log.archive_id}/{frame_id}"

    @asynccontextmanager
    async def _db(
        self, *, write: bool = False
    ) -> AsyncIterator[aiosqlite.Connection | None]:
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        path = (
            state / "tekmarshark" / "pins" / f"{UUID(self.log.archive_id).hex}.sqlite3"
        ).absolute()
        async with self._lock:
            if not write and not await asyncio.to_thread(path.exists):
                yield None
                return
            if write:
                await asyncio.to_thread(reserve_private_file, path)
            async with aiosqlite.connect(
                path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True
            ) as db:
                ((app_id,),) = await db.execute_fetchall("PRAGMA application_id")
                ((version,),) = await db.execute_fetchall("PRAGMA user_version")
                if (
                    write
                    and (app_id, version) == (0, 0)
                    and not await db.execute_fetchall(
                        "SELECT 1 FROM sqlite_master LIMIT 1"
                    )
                ):
                    await db.execute("PRAGMA auto_vacuum=FULL")
                    async with transaction(db, immediate=True):
                        await db.execute("""CREATE TABLE IF NOT EXISTS pins(
                            frame_id INTEGER PRIMARY KEY, record TEXT NOT NULL, note TEXT NOT NULL,
                            wire_offset INTEGER, updated_at REAL NOT NULL)""")
                        await db.execute(f"PRAGMA application_id={_APP_ID}")
                        await db.execute("PRAGMA user_version=1")
                elif (app_id, version) != (_APP_ID, 1):
                    raise ValueError("Not a supported Viewfinder pin database")
                ((vacuum,),) = await db.execute_fetchall("PRAGMA auto_vacuum")
                if vacuum != 1:
                    raise ValueError("Viewfinder pins require auto_vacuum=FULL")
                yield db

    async def list(self) -> Row:
        pins: list[Row] = []
        async with self._db() as db:
            if db is not None:
                for i, record, note, offset, at in await db.execute_fetchall(
                    "SELECT frame_id, record, note, wire_offset, updated_at FROM pins ORDER BY updated_at DESC, frame_id DESC"
                ):
                    pins.append(
                        {
                            **summary(json.loads(record)),
                            "note": note,
                            "wire_offset": offset,
                            "updated_at": at,
                            "url": self._url(i),
                        }
                    )
        return {"archive_id": self.log.archive_id, "pins": pins}

    async def inspect(self, frame_id: int, *, layout: bool) -> Row | None:
        async with self._db() as db:
            if db is None:
                return None
            rows = list(
                await db.execute_fetchall(
                    "SELECT record, note, wire_offset, updated_at FROM pins WHERE frame_id=?",
                    (frame_id,),
                )
            )
        if not rows:
            return None
        record, note, offset, at = rows[0]
        return {
            **await detail(json.loads(record), layout=layout),
            "note": note,
            "wire_offset": offset,
            "updated_at": at,
        }

    async def put(
        self, archive_id: str, frame_id: int, note: str, offset: int | None
    ) -> Row:
        self.check_archive(archive_id)
        note = note.strip()
        if not note or len(note) > MAX_NOTE:
            raise ValueError(f"A note must contain 1 to {MAX_NOTE} characters")
        # An existing pin remains editable even after capture retention evicts it.
        captured = await self.log.record(frame_id)
        changed = False
        async with self._db(write=True) as db:
            assert db is not None
            async with transaction(db, immediate=True):
                existing = list(
                    await db.execute_fetchall(
                        "SELECT record, note, wire_offset FROM pins WHERE frame_id=?",
                        (frame_id,),
                    )
                )
                if existing:
                    record, old_note, old_offset = existing[0]
                    captured = json.loads(record)
                if not captured or not captured.get("wire_hex"):
                    raise ValueError(
                        "No archived wire frame with that ID (missing, expired or a gap)"
                    )
                if (
                    offset is not None
                    and not 0 <= offset < len(captured["wire_hex"]) // 2
                ):
                    raise ValueError("wire_offset is outside the captured wire frame")
                if not existing:
                    ((count,),) = await db.execute_fetchall("SELECT count(*) FROM pins")
                    if count >= MAX_PINS:
                        raise ValueError(
                            f"Viewfinder is full ({MAX_PINS} pins); unpin a frame first"
                        )
                    await db.execute(
                        "INSERT INTO pins VALUES(?,?,?,?,?)",
                        (
                            frame_id,
                            json.dumps(captured, separators=(",", ":")),
                            note,
                            offset,
                            time.time(),
                        ),
                    )
                    changed = True
                elif (note, offset) != (old_note, old_offset):
                    await db.execute(
                        "UPDATE pins SET note=?, wire_offset=?, updated_at=? WHERE frame_id=?",
                        (note, offset, time.time(), frame_id),
                    )
                    changed = True
        if changed:
            self._changed()
        return {
            "archive_id": archive_id,
            "frame_id": frame_id,
            "url": self._url(frame_id),
            "changed": changed,
        }

    async def remove(self, archive_id: str, frame_id: int) -> Row:
        self.check_archive(archive_id)
        async with self._db(write=True) as db:
            assert db is not None
            async with (
                transaction(db, immediate=True),
                db.execute("DELETE FROM pins WHERE frame_id=?", (frame_id,)) as cursor,
            ):
                removed = cursor.rowcount == 1
        if removed:
            self._changed()
        return {"frame_id": frame_id, "removed": removed}

    def _changed(self) -> None:
        self.revision = uuid4().hex
        self.wake()
