"""Private SQLite files used by the recorder and the separate presentation store."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite


def reserve_private_file(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        pass


@asynccontextmanager
async def transaction(
    db: aiosqlite.Connection, *, immediate: bool = False
) -> AsyncIterator[None]:
    await db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
