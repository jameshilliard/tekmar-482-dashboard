"""Bounded SQLite frame archive. Only the background writer changes the database."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiosqlite

from .database import reserve_private_file, transaction

Row = dict[str, Any]

DEFAULT_RECORDS = 250_000
_QUEUE = 2048
_BATCH = 256
_COMMIT_INTERVAL = 0.2
_APP_ID = 0x544E344C  # TN4L
_VERSION = 1
_FULL_AUTO_VACUUM = 1
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FrameRange:
    after_id: int = 0
    through_id: int | None = None
    layer: str | None = None
    port: int | None = None
    message_id: int | None = None
    quality: str | None = None
    start_at: float | None = None
    end_at: float | None = None


@dataclass(slots=True)
class _Loss:
    at: float
    first_seq: int
    count: int = 1

    def record(self, run_id: str) -> Row:
        return {
            "at": self.at,
            "layer": "system",
            "direction": "gap",
            "quality": "info",
            "name": "Frame log gap",
            "run_id": run_id,
            "fields": {"dropped": self.count, "first_seq": self.first_seq},
        }

    @classmethod
    def from_batch(cls, batch: list[Row | _Loss]) -> _Loss:
        first = batch[0]
        return cls(
            first.at if isinstance(first, _Loss) else first["at"],
            first.first_seq if isinstance(first, _Loss) else first["seq"],
            sum(item.count if isinstance(item, _Loss) else 1 for item in batch),
        )


class FrameLog:
    def __init__(
        self, path: Path, max_records: int = DEFAULT_RECORDS, *, read_only: bool = False
    ) -> None:
        if max_records < 1:
            raise ValueError("frame log retention must be positive")
        self.path = path.absolute()
        self.read_only = read_only
        self.max_records = max_records
        self.run_id = uuid4().hex
        self.archive_id = ""
        # Reserve one position for the first drop even when all data slots are full.
        self.queue: asyncio.Queue[Row | _Loss | None] = asyncio.Queue(_QUEUE + 1)
        self._tail_loss: _Loss | None = None
        self.task: asyncio.Task[None] | None = None
        self.dropped = self.written = 0
        self.error: str | None = None

    def _reader(self) -> aiosqlite.Connection:
        return aiosqlite.connect(self.path.as_uri() + "?mode=ro", uri=True)

    @staticmethod
    async def _prepare(db: aiosqlite.Connection, *, writable: bool) -> str:
        ((app_id,),) = await db.execute_fetchall("PRAGMA application_id")
        ((version,),) = await db.execute_fetchall("PRAGMA user_version")
        if (
            writable
            and (app_id, version) == (0, 0)
            and not await db.execute_fetchall("SELECT 1 FROM sqlite_master LIMIT 1")
        ):
            await db.execute("PRAGMA auto_vacuum=FULL")
            async with transaction(db):
                await db.execute(f"PRAGMA application_id={_APP_ID}")
                await db.execute(f"PRAGMA user_version={_VERSION}")
                await db.execute("CREATE TABLE archive(identity TEXT NOT NULL)")
                await db.execute("INSERT INTO archive VALUES(?)", (uuid4().hex,))
                await db.execute("""CREATE TABLE frames(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
                    layer TEXT NOT NULL, port INTEGER, port_mask INTEGER NOT NULL, message_id INTEGER,
                    quality TEXT NOT NULL, record TEXT NOT NULL)""")
                for column in ("at", "layer", "port", "message_id", "quality"):
                    await db.execute(
                        f"CREATE INDEX idx_{column} ON frames({column}, id)"
                    )
        elif (app_id, version) != (_APP_ID, _VERSION):
            raise ValueError("Not a supported tekmarshark frame log")
        await FrameLog._ensure_full_vacuum(db, writable=writable)
        if writable:
            await db.execute_fetchall("PRAGMA journal_mode=WAL")
        ((identity,),) = await db.execute_fetchall("SELECT identity FROM archive")
        return str(identity)

    @staticmethod
    async def _ensure_full_vacuum(db: aiosqlite.Connection, *, writable: bool) -> None:
        async def is_full() -> bool:
            (mode,) = await db.execute_fetchall("PRAGMA auto_vacuum")
            return tuple(mode) == (_FULL_AUTO_VACUUM,)

        if await is_full():
            return
        if not writable:
            raise ValueError(
                "Frame log requires auto_vacuum=FULL; open a writable copy with --frame-log once to convert it"
            )
        await db.execute("PRAGMA auto_vacuum=FULL")
        if not await is_full():
            # Existing NONE-mode files need a one-time rebuild.
            await db.execute("VACUUM")
        if not await is_full():
            raise ValueError("Could not enable auto_vacuum=FULL on frame log")

    async def __aenter__(self) -> FrameLog:
        if self.read_only:
            async with self._reader() as db:
                self.archive_id = await self._prepare(db, writable=False)
        else:
            await asyncio.to_thread(reserve_private_file, self.path)
            db = await aiosqlite.connect(self.path)
            try:
                self.archive_id = await self._prepare(db, writable=True)
            except BaseException:
                await db.close()
                raise
            self.task = asyncio.create_task(self._write(db), name="frame log writer")
        return self

    async def __aexit__(self, *_: object) -> None:
        if task := self.task:
            self.task = None
            await self.queue.put(None)
            await task

    def status(self) -> Row:
        return {
            "enabled": True,
            "read_only": self.read_only,
            "archive_id": self.archive_id,
            "run_id": None if self.read_only else self.run_id,
            "retention_records": None if self.read_only else self.max_records,
            "queued": self.queue.qsize(),
            "written_this_run": self.written,
            "dropped_this_run": self.dropped,
            "write_error": self.error,
        }

    def offer(self, row: Row, ports: int, *, local_alerts: bool) -> None:
        if self.task is None or ("wire_hex" not in row and row["direction"] != "gap"):
            return
        if self.queue.qsize() >= self.queue.maxsize - 1:
            if self._tail_loss is None:
                _LOGGER.warning("Frame log queue full; recording a capture gap")
                self._tail_loss = _Loss(row["at"], row["seq"])
                self.queue.put_nowait(self._tail_loss)
            else:
                self._tail_loss.count += 1
            self.dropped += 1
            return
        self._tail_loss = None
        self.queue.put_nowait(
            {
                **row,
                "quality": row.get(
                    "quality", "info" if row["direction"] == "gap" else "partial"
                ),
                "run_id": self.run_id,
                "field_port_count": ports,
                "local_alerts": local_alerts,
            }
        )

    async def _insert(self, db: aiosqlite.Connection, batch: list[Row]) -> None:
        async with transaction(db):
            await db.executemany(
                "INSERT INTO frames(at,layer,port,port_mask,message_id,quality,record) VALUES(?,?,?,?,?,?,?)",
                (
                    (
                        r["at"],
                        r["layer"],
                        r.get("port"),
                        sum(1 << port for port in r.get("ports", ())),
                        r.get("message_id"),
                        r["quality"],
                        json.dumps(r, separators=(",", ":")),
                    )
                    for r in batch
                ),
            )
            await db.execute(
                "DELETE FROM frames WHERE id <= (SELECT MAX(id) FROM frames) - ?",
                (self.max_records,),
            )

    async def _write(self, db: aiosqlite.Connection) -> None:
        try:
            stop = False
            failed: _Loss | None = None
            while not stop:
                item = await self.queue.get()
                batch: list[Row | _Loss] = [failed] if failed else []
                if item is not None and self.queue.empty():
                    await asyncio.sleep(_COMMIT_INTERVAL)
                while item is not None:
                    batch.append(item)
                    if item is self._tail_loss:
                        self._tail_loss = None
                    if self.queue.empty() or len(batch) >= _BATCH:
                        break
                    item = self.queue.get_nowait()
                stop = item is None
                if not batch:
                    continue
                count = sum(not isinstance(it, _Loss) for it in batch)
                try:
                    await self._insert(
                        db,
                        [
                            it.record(self.run_id) if isinstance(it, _Loss) else it
                            for it in batch
                        ],
                    )
                except (aiosqlite.Error, OSError) as exc:
                    if self.error is None:
                        _LOGGER.exception("Could not write frame log")
                    self.error = type(exc).__name__
                    failed = _Loss.from_batch(batch)
                    self.dropped += count
                else:
                    failed = None
                    self.written += count
                    self.error = None
        finally:
            await db.close()

    async def record(self, frame_id: int) -> Row | None:
        page = await self.page(FrameRange(after_id=frame_id - 1), 1)
        if page["archive_id"] != self.archive_id:
            raise ValueError("The frame archive changed; reopen it before continuing")
        if page["records"] and (row := page["records"][0])["id"] == frame_id:
            return dict(row)
        return None

    async def previous_sources(self) -> dict[str, float]:
        """Earliest retained peer RX at an address, excluding the current capture."""
        async with self._reader() as db:
            rows = await db.execute_fetchall(
                """
                SELECT json_extract(record,'$.endpoints.from[0]') AS source, MIN(at)
                FROM frames WHERE layer='tn4' AND json_extract(record,'$.direction')='rx'
                AND coalesce(json_extract(record,'$.local_echo'),0)=0
                AND json_extract(record,'$.run_id') IS NOT ? AND source IS NOT NULL
                GROUP BY source""",
                (self.run_id,),
            )
        return {str(key): float(at) for key, at in rows}

    async def page(
        self,
        query: FrameRange,
        limit: int,
        *,
        newest_first: bool = False,
        before_id: int | None = None,
    ) -> Row:
        if (
            query.start_at is not None
            and query.end_at is not None
            and query.start_at >= query.end_at
        ):
            raise ValueError("start_at must be earlier than end_at")
        async with self._reader() as db:
            # The watermark and rows must belong to the same read snapshot.
            await db.execute("BEGIN")
            ((identity, first, last),) = await db.execute_fetchall(
                "SELECT identity, (SELECT MIN(id) FROM frames), (SELECT MAX(id) FROM frames) FROM archive"
            )
            through = (last or 0) if query.through_id is None else query.through_id
            if through > (last or 0):
                raise ValueError("through_id is beyond the committed log")
            where = ["id > ?", "id <= ?"]
            args: list[object] = [query.after_id, through]
            if before_id is not None:
                where.append("id < ?")
                args.append(before_id)
            if query.port is not None:
                where.append("(port = ? OR (port_mask & ?) != 0)")
                args.extend((query.port, 1 << query.port))
            for clause, value in (
                ("layer = ?", query.layer),
                ("message_id = ?", query.message_id),
                ("quality = ?", query.quality),
                ("at >= ?", query.start_at),
                ("at < ?", query.end_at),
            ):
                if value is not None:
                    where.append(clause)
                    args.append(value)
            rows = list(
                await db.execute_fetchall(
                    "SELECT id,record FROM frames WHERE "
                    + " AND ".join(where)
                    + (
                        " ORDER BY id DESC LIMIT ?"
                        if newest_first
                        else " ORDER BY id LIMIT ?"
                    ),
                    [*args, limit + 1],
                )
            )

        def unpack() -> list[Row]:
            return [{"id": i, **json.loads(value)} for i, value in rows[:limit]]

        records = await asyncio.to_thread(unpack) if rows else []
        return {
            "archive_id": identity,
            "oldest_id": first,
            "latest_id": last,
            "through_id": through,
            "retention_truncated": first is not None and query.after_id < first - 1,
            ("next_before_id" if newest_first else "next_after_id"): records[-1]["id"]
            if len(rows) > limit
            else None,
            "records": records,
        }
