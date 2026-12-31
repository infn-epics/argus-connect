"""Telling every replica that something happened: PostgreSQL's NOTIFY, sent in the transaction that did it.

So an event is announced if, and only if, it is committed, and after what was committed before it in the same channel.
It carries identifiers only: each replica reads the rest itself, and checks again who may see it. What is missed while a
replica's connection is down is not lost: its clients are told to synchronize (`resync`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Awaitable, Callable

import psycopg
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings

log = logging.getLogger("connect.bus")
CHANNEL = "argus_connect"


def publish(db: Session, kind: str, **ids) -> None:
    db.execute(text("select pg_notify(:c, :p)"), {"c": CHANNEL, "p": json.dumps({"t": kind, **ids}, separators=(",", ":"))})


class Listener:
    def __init__(self, handle: Callable[[dict], Awaitable[None]], lost: Callable[[], Awaitable[None]]):
        self._handle, self._lost = handle, lost
        self._url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        self.connected = False
        self.down_since = time.monotonic()

    async def run(self) -> None:
        wait = 0.5
        again = False
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(self._url, autocommit=True, connect_timeout=5, keepalives_idle=15,
                                                                 keepalives_interval=5, keepalives_count=3) as conn:
                    await conn.execute(f"listen {CHANNEL}")
                    self.connected, wait = True, 0.5
                    if again:
                        await self._lost()
                    again = True
                    while True:
                        async for note in conn.notifies(timeout=20):
                            await self._one(note.payload)
                        # Quiet for a while: is the connection still there?
                        await conn.execute("select 1")
            except asyncio.CancelledError:
                raise
            except (psycopg.Error, OSError) as e:
                if self.connected:
                    self.down_since = time.monotonic()
                self.connected = False
                log.warning("the event connection is down, trying again", extra={"error": type(e).__name__, "wait": wait})
                await asyncio.sleep(wait)
                wait = min(wait * 2, 10)

    async def _one(self, payload: str) -> None:
        try:
            await self._handle(json.loads(payload))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001: one event that cannot be handled must not stop the others
            log.exception("an event was not delivered")
            await self._lost()
