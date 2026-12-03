"""Bounded SQLite frame archive. Only the background writer changes the database."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

type Row = dict[str, Any]

DEFAULT_RECORDS = 250_000
_QUEUE = 2048
_BATCH = 256
_COMMIT_INTERVAL = 0.2
_APP_ID = 0x544E344C  # TN4L
_VERSION = 1
_FULL_AUTO_VACUUM = 1
_LOGGER = logging.getLogger(__name__)


def _port_mask(row: Row) -> int:
    ports = row.get("ports", ())
    if row["direction"] == "gap":
        ports = row.get("fields", {}).get("ports", ports)
    return sum(1 << port for port in ports)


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
        self.queue: asyncio.Queue[Row | None] = asyncio.Queue(_QUEUE)
        self.task: asyncio.Task[None] | None = None
        self.dropped = self.written = self._pending_loss = 0
        self.error: str | None = None

    def _reader(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        db = sqlite3.connect(self.path, check_same_thread=False)
        try:
            (app_id,) = db.execute("PRAGMA application_id").fetchone()
            if (
                not app_id
                and db.execute("PRAGMA user_version").fetchone() == (0,)
                and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            ):
                db.execute("PRAGMA auto_vacuum=FULL")
                with db:
                    db.execute("BEGIN")
                    db.execute(f"PRAGMA application_id={_APP_ID}")
                    db.execute(f"PRAGMA user_version={_VERSION}")
                    db.execute("CREATE TABLE archive(identity TEXT NOT NULL)")
                    db.execute("INSERT INTO archive VALUES(?)", (uuid4().hex,))
                    db.execute("""CREATE TABLE frames(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
                        layer TEXT NOT NULL, port INTEGER, port_mask INTEGER NOT NULL, message_id INTEGER,
                        quality TEXT NOT NULL, record TEXT NOT NULL)""")
                    for column in ("at", "layer", "port", "message_id", "quality"):
                        db.execute(f"CREATE INDEX idx_{column} ON frames({column}, id)")
            self._verify(db)
            self._ensure_full_vacuum(db, writable=True)
            db.execute("PRAGMA journal_mode=WAL")
            return db
        except BaseException:
            db.close()
            raise

    @staticmethod
    def _verify(db: sqlite3.Connection) -> None:
        if db.execute("PRAGMA application_id").fetchone() != (_APP_ID,) or db.execute(
            "PRAGMA user_version"
        ).fetchone() != (_VERSION,):
            raise ValueError("Not a supported tekmarshark frame log")

    def _check_reader(self) -> None:
        with closing(self._reader()) as db:
            self._verify(db)
            self._ensure_full_vacuum(db, writable=False)

    @staticmethod
    def _ensure_full_vacuum(db: sqlite3.Connection, *, writable: bool) -> None:
        def is_full() -> bool:
            mode: tuple[int] | None = db.execute("PRAGMA auto_vacuum").fetchone()
            return mode == (_FULL_AUTO_VACUUM,)

        if is_full():
            return
        if not writable:
            raise ValueError(
                "Frame log requires auto_vacuum=FULL; open a writable copy with --frame-log once to convert it"
            )
        db.execute("PRAGMA auto_vacuum=FULL")
        if not is_full():
            db.execute("VACUUM")  # Existing NONE-mode files need a one-time rebuild.
        if not is_full():
            raise ValueError("Could not enable auto_vacuum=FULL on frame log")

    async def __aenter__(self) -> FrameLog:
        if self.read_only:
            await asyncio.to_thread(self._check_reader)
        else:
            db = await asyncio.to_thread(self._open)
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
            "retention_records": None if self.read_only else self.max_records,
            "queued": self.queue.qsize(),
            "written_this_run": self.written,
            "dropped_this_run": self.dropped,
            "write_error": self.error,
        }

    def offer(self, row: Row, ports: int, *, local_alerts: bool) -> None:
        if self.task is None or ("wire_hex" not in row and row["direction"] != "gap"):
            return
        try:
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
        except asyncio.QueueFull:
            if not self._pending_loss:
                _LOGGER.warning("Frame log queue full; recording a capture gap")
            self._pending_loss += 1
            self.dropped += 1

    def _insert(self, db: sqlite3.Connection, batch: list[Row]) -> None:
        with db:
            db.executemany(
                "INSERT INTO frames(at,layer,port,port_mask,message_id,quality,record) VALUES(?,?,?,?,?,?,?)",
                (
                    (
                        r["at"],
                        r["layer"],
                        r.get("port"),
                        _port_mask(r),
                        r.get("message_id"),
                        r["quality"],
                        json.dumps(r, separators=(",", ":")),
                    )
                    for r in batch
                ),
            )
            db.execute(
                "DELETE FROM frames WHERE id <= (SELECT MAX(id) FROM frames) - ?",
                (self.max_records,),
            )

    async def _write(self, db: sqlite3.Connection) -> None:
        try:
            stop = False
            while not stop:
                item = await self.queue.get()
                batch: list[Row] = []
                if item is not None and self.queue.empty():
                    await asyncio.sleep(_COMMIT_INTERVAL)
                while item is not None:
                    batch.append(item)
                    if self.queue.empty() or len(batch) == _BATCH:
                        break
                    item = self.queue.get_nowait()
                stop = item is None
                lost = self._pending_loss
                count = len(batch)
                if lost:
                    batch.append(
                        {
                            "at": time.time(),
                            "layer": "system",
                            "direction": "gap",
                            "quality": "info",
                            "name": "Frame log gap",
                            "run_id": self.run_id,
                            "fields": {"dropped": lost},
                        }
                    )
                if not batch:
                    continue
                try:
                    await asyncio.to_thread(self._insert, db, batch)
                except (sqlite3.Error, OSError) as exc:
                    if self.error is None:
                        _LOGGER.exception("Could not write frame log")
                    self.error = type(exc).__name__
                    self._pending_loss += count
                    self.dropped += count
                else:
                    self._pending_loss -= lost
                    self.written += count
                    self.error = None
        finally:
            await asyncio.to_thread(db.close)

    def page(self, query: FrameRange, limit: int) -> Row:
        if (
            query.start_at is not None
            and query.end_at is not None
            and query.start_at >= query.end_at
        ):
            raise ValueError("start_at must be earlier than end_at")
        with closing(self._reader()) as db:
            db.execute("BEGIN")  # Watermark and rows belong to the same read snapshot.
            (identity,) = db.execute("SELECT identity FROM archive").fetchone()
            (first,) = db.execute("SELECT MIN(id) FROM frames").fetchone()
            (last,) = db.execute("SELECT MAX(id) FROM frames").fetchone()
            through = (last or 0) if query.through_id is None else query.through_id
            if through > (last or 0):
                raise ValueError("through_id is beyond the committed log")
            where = ["id > ?", "id <= ?"]
            args: list[object] = [query.after_id, through]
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
            rows = db.execute(
                "SELECT id,record FROM frames WHERE "
                + " AND ".join(where)
                + " ORDER BY id LIMIT ?",
                [*args, limit + 1],
            ).fetchall()
        records = [{"id": i, **json.loads(value)} for i, value in rows[:limit]]
        return {
            "archive_id": identity,
            "oldest_id": first,
            "latest_id": last,
            "through_id": through,
            "retention_truncated": first is not None and query.after_id < first - 1,
            "next_after_id": records[-1]["id"] if len(rows) > limit else None,
            "records": records,
        }
