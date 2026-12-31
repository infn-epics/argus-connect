"""Announcements: one message in each channel they go to, one banner, and who has seen and acknowledged it.

They inform people. They are not a machine protection or a safety system, and an acknowledgement here acknowledges no
machine alarm.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.access import access, channels_of, expected_readers, membership
from app.audit import audit
from app.auth.principal import Principal
from app.auth.rights import BROADCAST
from app.messages.service import Draft, changed, write
from app.models import Broadcast, BroadcastReceipt, BroadcastTarget, Channel, Message, Notification, now
from app.problems import refuse
from app.realtime.bus import publish
from app.schemas import BroadcastIn


def may_publish(p: Principal, channel: Channel, member) -> bool:
    if p.service is not None:
        return p.service.may_broadcast and access(p, channel, None).post
    if channel.archived_at:
        return False
    if channel.kind == "announcement":
        return access(p, channel, member).post
    # In a discussion channel an announcement interrupts everybody: it takes the right to announce, or to run the channel.
    a = access(p, channel, member)
    return a.post and channel.kind in ("public", "restricted") and (p.can(BROADCAST, channel.scope) or a.moderate)


def _targets(db: Session, p: Principal, body: BroadcastIn) -> list[str]:
    t = body.targets
    open_ = [(c, m) for c, m in ((c, None if p.service else membership(db, c.id, p.person_id)) for c in db.scalars(
        select(Channel).where(Channel.kind == "announcement", Channel.archived_at.is_(None))))]
    ids = set(t.channels)
    for scope in {s.lower() for s in t.scopes}:
        there = [c.id for c, m in open_ if c.scope == scope and may_publish(p, c, m)]
        if not there:
            raise refuse(403, f"You cannot announce to {scope}, or it has no announcement channel", field="targets.scopes")
        ids.update(there)
    if t.all:
        ids.update(c.id for c, m in open_ if may_publish(p, c, m))
    if not ids:
        raise refuse(422 if not t.all else 403, "There is no channel to announce to", field="targets")
    return sorted(ids)


def announce(db: Session, p: Principal, body: BroadcastIn) -> tuple[Broadcast, bool]:
    if body.client_id:
        before = db.scalar(select(Broadcast).where(Broadcast.author_id == p.person_id, Broadcast.client_id == body.client_id))
        if before:
            return before, False
    if body.expires_at and body.expires_at <= now():
        raise refuse(422, "It would have expired already", field="expires_at")
    ids = _targets(db, p, body)
    # In the order of their ids, as every other announcement: two at once wait for each other instead of locking.
    channels = list(db.scalars(select(Channel).where(Channel.id.in_(ids)).order_by(Channel.id).with_for_update()
                               .execution_options(populate_existing=True)))
    members = {c.id: None if p.service else membership(db, c.id, p.person_id) for c in channels}
    if len(channels) != len(ids) or not all(may_publish(p, c, members[c.id]) for c in channels):
        raise refuse(403, "You cannot announce in one of these channels", field="targets.channels")
    b = Broadcast(author_id=p.person_id, client_id=body.client_id, title=body.title, text=body.text.strip(), priority=body.priority,
                  targets=body.targets.model_dump(), ack_required=body.ack_required, expires_at=body.expires_at)
    db.add(b)
    db.flush()
    reached: set[str] = set()
    for c in channels:
        m = write(db, p, c, members[c.id], Draft(
            type="chat.broadcast", text=b.text or b.title, priority=b.priority, source=p.name if p.service else None,
            payload={"broadcast_id": b.id, "title": b.title, "ack_required": b.ack_required, "expires_at": b.expires_at}))
        db.add(BroadcastTarget(broadcast_id=b.id, channel_id=c.id, message_id=m.id))
        # Once each, however many of the channels somebody reads.
        for pid in expected_readers(db, c) - reached - {p.person_id}:
            reached.add(pid)
            n = db.scalar(insert(Notification).values(person_id=pid, kind="broadcast", channel_id=c.id, message_id=m.id, created_at=now())
                          .on_conflict_do_update(constraint="uq_notifications_message", set_={"kind": "broadcast"}).returning(Notification.id))
            publish(db, "notification", p=pid, n=n)
    if p.service is None:
        db.add(BroadcastReceipt(broadcast_id=b.id, person_id=p.person_id, acknowledged_at=now()))
    db.flush()
    audit(db, p, "broadcast.publish", "broadcast", b.id, priority=b.priority, channels=ids, ack_required=b.ack_required, reached=len(reached))
    publish(db, "broadcast", b=b.id)
    return b, True


def readable_ids(db: Session, p: Principal) -> set[str]:
    return {c.id for c, _, _ in channels_of(db, p)}


def visible(db: Session, p: Principal, broadcast_id: str) -> tuple[Broadcast, set[str]]:
    b, mine = db.get(Broadcast, broadcast_id), readable_ids(db, p)
    where = set(db.scalars(select(BroadcastTarget.channel_id).where(BroadcastTarget.broadcast_id == broadcast_id))) if b else set()
    if b is None or not (where & mine or b.author_id == p.person_id):
        raise refuse(404, "There is no such announcement")
    return b, mine


def active(db: Session, readable: set[str], limit: int = 50) -> list[Broadcast]:
    """What a banner shows now: not withdrawn, not expired."""
    if not readable:
        return []
    q = (select(Broadcast).join(BroadcastTarget).where(BroadcastTarget.channel_id.in_(readable), Broadcast.cancelled_at.is_(None),
                                                       or_(Broadcast.expires_at.is_(None), Broadcast.expires_at > now()))
         .distinct().order_by(Broadcast.created_at.desc()).limit(limit))
    return list(db.scalars(q))


def receipt(db: Session, p: Principal, broadcast_id: str, acknowledge: bool) -> tuple[Broadcast, set[str]]:
    b, mine = visible(db, p, broadcast_id)
    db.execute(insert(BroadcastReceipt).values(broadcast_id=b.id, person_id=p.person_id, delivered_at=now()).on_conflict_do_nothing())
    if acknowledge:
        done = db.execute(update(BroadcastReceipt).where(
            BroadcastReceipt.broadcast_id == b.id, BroadcastReceipt.person_id == p.person_id, BroadcastReceipt.acknowledged_at.is_(None))
            .values(acknowledged_at=now())).rowcount
        if done:
            audit(db, p, "broadcast.acknowledge", "broadcast", b.id)
            publish(db, "broadcast", b=b.id, p=p.person_id)
        # Whoever has confirmed it does not have to be told of it any more.
        if db.execute(update(Notification).where(
                Notification.person_id == p.person_id, Notification.read_at.is_(None),
                Notification.message_id.in_(select(BroadcastTarget.message_id).where(BroadcastTarget.broadcast_id == b.id)))
                .values(read_at=now()).execution_options(synchronize_session=False)).rowcount:
            publish(db, "notifications_read", p=p.person_id)
    return b, mine


def cancel(db: Session, p: Principal, broadcast_id: str) -> tuple[Broadcast, set[str]]:
    b, mine = visible(db, p, broadcast_id)
    if b.author_id != p.person_id and not p.is_admin:
        raise refuse(403, "Only its author or an administrator withdraws an announcement")
    if b.cancelled_at is None:
        b.cancelled_at, b.cancelled_by = now(), p.person_id
        for channel_id, message_id in sorted(db.execute(select(BroadcastTarget.channel_id, BroadcastTarget.message_id).where(
                BroadcastTarget.broadcast_id == b.id)).all()):
            channel = db.scalar(select(Channel).where(Channel.id == channel_id).with_for_update().execution_options(populate_existing=True))
            m: Optional[Message] = db.get(Message, message_id) if message_id else None
            if m:
                m.payload = {**m.payload, "cancelled_at": b.cancelled_at.isoformat()}
                changed(db, channel, m)
        audit(db, p, "broadcast.cancel", "broadcast", b.id)
        publish(db, "broadcast", b=b.id)
    return b, mine
