"""The clients connected to this replica, and what each is told.

An event names what changed; who may be told is worked out again for every event, with the rule of app/access.py and the
memberships as they are now. Nothing here remembers that somebody could read a channel a moment ago.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Callable, Iterable, Optional

from fastapi import WebSocket
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import broadcasts, metrics, views
from app.access import CLOSED, access
from app.auth.principal import Principal, forget_all
from app.db import SessionLocal
from app.models import Broadcast, BroadcastTarget, Channel, Connection, Membership, Message, Notification, Person, PersonRights, now
from app.realtime import frames
from app.realtime.bus import publish

log = logging.getLogger("connect.hub")
QUEUE = 1000
BEAT, GONE = 20, 60


@dataclass(eq=False)
class Client:
    ws: WebSocket
    principal: Principal
    token: str
    name: str = ""
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE))
    checked: float = field(default_factory=time.monotonic)
    close_code: int = 0

    def put(self, frame: str) -> None:
        try:
            self.queue.put_nowait(frame)
        except asyncio.QueueFull:
            # It will connect again and synchronize, which is cheaper than holding everything for it.
            self.end(4413)

    def end(self, code: int) -> None:
        if self.close_code:
            return
        self.close_code = code
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)


Outgoing = list[tuple[Client, BaseModel]]


class Hub:
    def __init__(self) -> None:
        self.replica = uuid.uuid4().hex[:12]
        self.clients: dict[str, Client] = {}

    # ---- who is here

    async def join(self, client: Client) -> None:
        self.clients[client.id] = client
        metrics.CONNECTED.set(len(self.clients))
        await run_in_threadpool(self._here, client)

    async def leave(self, client: Client) -> None:
        self.clients.pop(client.id, None)
        metrics.CONNECTED.set(len(self.clients))
        await run_in_threadpool(self._gone, [client.id])

    def _here(self, client: Client) -> None:
        with SessionLocal() as db:
            others = db.scalar(select(func.count()).select_from(Connection).where(
                Connection.person_id == client.principal.person_id, Connection.seen_at > now() - timedelta(seconds=GONE)))
            db.execute(insert(Connection).values(id=client.id, person_id=client.principal.person_id, replica=self.replica, client=client.name, seen_at=now())
                       .on_conflict_do_nothing())
            if not others:
                publish(db, "presence", p=client.principal.person_id, on=True)
            db.commit()

    def _gone(self, ids: Iterable[str] = (), stale: bool = False) -> None:
        with SessionLocal() as db:
            which = Connection.seen_at < now() - timedelta(seconds=GONE) if stale else Connection.id.in_(list(ids))
            left = set(db.scalars(delete(Connection).where(which).returning(Connection.person_id)))
            if left:
                still = set(db.scalars(select(Connection.person_id).where(Connection.person_id.in_(left))))
                for person_id in left - still:
                    publish(db, "presence", p=person_id, on=False)
            db.commit()

    def _beat(self, here: list[tuple[str, str, str]]) -> None:
        with SessionLocal() as db:
            if here:
                rows = [{"id": i, "person_id": p, "replica": self.replica, "client": c, "seen_at": now()} for i, p, c in here]
                db.execute(insert(Connection).values(rows).on_conflict_do_update(index_elements=["id"], set_={"seen_at": now()}))
                db.commit()
        # Also those of a replica that died without saying so.
        self._gone(stale=True)

    async def beat(self) -> None:
        while True:
            await asyncio.sleep(BEAT)
            try:
                await run_in_threadpool(self._beat, [(c.id, c.principal.person_id, c.name) for c in self.clients.values()])
            except Exception:  # noqa: BLE001: the database is away for a moment; the next beat tries again
                log.warning("presence was not renewed", exc_info=True)

    async def close_all(self) -> None:
        here = list(self.clients.values())
        for c in here:
            c.end(1012)
        if here:
            await run_in_threadpool(self._gone, [c.id for c in here])

    async def resync(self) -> None:
        frame = frames.Resync().model_dump_json()
        for c in self.clients.values():
            c.put(frame)

    # ---- events

    async def handle(self, event: dict) -> None:
        began = time.monotonic()
        if event["t"] == "people":
            forget_all()
        if not self.clients:
            return
        make: Optional[Callable] = getattr(self, f"_on_{event['t']}", None)
        if make is None:
            log.warning("an event this version does not know", extra={"event": event["t"]})
            return
        for client, frame in await run_in_threadpool(self._made, make, event, list(self.clients.values())):
            client.put(frame)
        metrics.FANOUT.observe(time.monotonic() - began)

    @staticmethod
    def _made(make: Callable, event: dict, here: list[Client]) -> list[tuple[Client, str]]:
        with SessionLocal() as db:
            out, texts = [], {}
            for client, frame in make(db, event, here):
                if id(frame) not in texts:
                    texts[id(frame)] = (frame, frame.model_dump_json())
                out.append((client, texts[id(frame)][1]))
                metrics.FRAMES.labels(type=frame.type).inc()
            return out

    @staticmethod
    def _readers(db: Session, channel: Channel, here: list[Client], seq: Optional[int] = None) -> list[tuple[Client, Optional[Membership]]]:
        """Of those connected, who may read the channel now (and the message numbered `seq`)."""
        members = {m.person_id: m for m in db.scalars(select(Membership).where(
            Membership.channel_id == channel.id, Membership.person_id.in_({c.principal.person_id for c in here})))}
        out = []
        for c in here:
            m = members.get(c.principal.person_id)
            if access(c.principal, channel, m).read and (seq is None or m is None or seq > m.visible_from_seq):
                out.append((c, m))
        return out

    def _on_message(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        channel, message = db.get(Channel, e["c"]), db.get(Message, e["m"])
        if channel is None or message is None:
            return []
        readers = self._readers(db, channel, here, message.seq)
        if not readers:
            return []
        frame = frames.MessageFrame(message=views.messages(db, [message])[0], cursor=e["s"])
        return [(c, frame) for c, _ in readers]

    def _on_channel(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        channel = db.get(Channel, e["c"])
        if channel is None:
            return []
        return [(c, frames.ChannelFrame(channel=views.channel(db, c.principal, channel, m))) for c, m in self._readers(db, channel, here)]

    def _on_member(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        """Somebody came, left or changed their settings: only they are told."""
        channel, theirs = db.get(Channel, e["c"]), [c for c in here if c.principal.person_id == e["p"]]
        if channel is None or not theirs:
            return []
        readers = {c.id: m for c, m in self._readers(db, channel, theirs)}
        return [(c, frames.ChannelFrame(channel=views.channel(db, c.principal, channel, readers[c.id])) if c.id in readers
                 else frames.ChannelRemoved(channel_id=channel.id)) for c in theirs]

    def _on_receipt(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        channel, m = db.get(Channel, e["c"]), db.get(Membership, (e["c"], e["p"]))
        if channel is None or m is None:
            return []
        frame = frames.Receipt(channel_id=channel.id, person_id=e["p"], delivered_seq=m.last_delivered_seq, read_seq=m.last_read_seq)
        # Who reads an open channel is nobody's business.
        told = here if channel.kind in CLOSED else [c for c in here if c.principal.person_id == e["p"]]
        return [(c, frame) for c, _ in self._readers(db, channel, told)]

    def _on_typing(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        channel, who = db.get(Channel, e["c"]), db.get(Person, e["p"])
        if channel is None or who is None:
            return []
        frame = frames.TypingFrame(channel_id=channel.id, person_id=who.id, name=who.display_name, on=e["on"])
        return [(c, frame) for c, _ in self._readers(db, channel, [c for c in here if c.principal.person_id != who.id])]

    def _on_presence(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        rights = db.execute(select(PersonRights.scopes, PersonRights.is_admin).where(PersonRights.person_id == e["p"])).all()
        scopes, everywhere = {s for r in rights for s in r.scopes}, any(r.is_admin for r in rights)
        frame = frames.Presence(person_id=e["p"], online=e["on"])
        return [(c, frame) for c in here if c.principal.is_admin or everywhere or scopes & set(c.principal.rights.scopes)]

    def _on_notification(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        n, theirs = db.get(Notification, e["n"]), [c for c in here if c.principal.person_id == e["p"]]
        if n is None or not theirs:
            return []
        readers = self._readers(db, db.get(Channel, n.channel_id), theirs)
        if not readers:
            return []
        frame = frames.NotificationFrame(notification=views.notifications(db, n.person_id, [n])[0])
        return [(c, frame) for c, _ in readers]

    def _on_notifications_read(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        out = []
        for c in here:
            if c.principal.person_id == e["p"]:
                left = db.scalar(select(func.count()).select_from(Notification).where(
                    Notification.person_id == e["p"], Notification.read_at.is_(None),
                    Notification.channel_id.in_(broadcasts.readable_ids(db, c.principal))))
                out.append((c, frames.NotificationsRead(unread=left or 0)))
        return out

    def _on_broadcast(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        """To whoever reads one of its channels; an acknowledgement (`p`) only to that person's other devices."""
        b = db.get(Broadcast, e["b"])
        if b is None:
            return []
        if e.get("p"):
            here = [c for c in here if c.principal.person_id == e["p"]]
        where: dict[str, set[str]] = {}
        for channel in db.scalars(select(Channel).join(BroadcastTarget).where(BroadcastTarget.broadcast_id == b.id)):
            for c, _ in self._readers(db, channel, here):
                where.setdefault(c.id, set()).add(channel.id)
        return [(c, frames.BroadcastFrame(broadcast=views.broadcasts(db, c.principal.person_id, [b], where[c.id])[0])) for c in here if c.id in where]

    def _on_people(self, db: Session, e: dict, here: list[Client]) -> Outgoing:
        """Two accounts became one person: whoever is connected as the one that is gone signs in again."""
        gone = set(db.scalars(select(Person.id).where(Person.id.in_({c.principal.person_id for c in here}), Person.merged_into.is_not(None))))
        for c in here:
            if c.principal.person_id in gone:
                c.ws.app.state.loop.call_soon_threadsafe(c.end, 4401)
        return []


hub = Hub()
