"""Rows as the API gives them, many at a time: a page of messages is a handful of queries, not one per message."""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.access import Access, access
from app.auth.principal import Principal
from app.models import (Attachment, Broadcast, BroadcastReceipt, BroadcastTarget, Channel, Membership, Mention, Message, Notification,
                        Person, Reaction)
from app.schemas import (AttachmentOut, BroadcastOut, Can, ChannelOut, MessageOut, MyChannel, NotificationOut, PersonOut, ReactionOut,
                         SourceOut)

UNREAD_CAP = 100


def people(db: Session, ids: Iterable[Optional[str]]) -> dict[str, PersonOut]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    return {p.id: PersonOut(id=p.id, name=p.display_name, kind=p.kind) for p in db.scalars(select(Person).where(Person.id.in_(wanted)))}


def messages(db: Session, rows: Sequence[Message]) -> list[MessageOut]:
    if not rows:
        return []
    ids = [m.id for m in rows]
    authors = people(db, {m.author_id for m in rows})
    files, reactions, mentions = defaultdict(list), defaultdict(lambda: defaultdict(list)), defaultdict(list)
    for a in db.scalars(select(Attachment).where(Attachment.message_id.in_(ids)).order_by(Attachment.position)):
        files[a.message_id].append(AttachmentOut(id=a.id, name=a.name, media_type=a.media_type, size=a.size))
    for r in db.scalars(select(Reaction).where(Reaction.message_id.in_(ids)).order_by(Reaction.created_at)):
        reactions[r.message_id][r.emoji].append(r.person_id)
    for message_id, person_id in db.execute(select(Mention.message_id, Mention.person_id).where(Mention.message_id.in_(ids))):
        mentions[message_id].append(person_id)
    out = []
    for m in rows:
        gone = m.deleted_at is not None
        out.append(MessageOut(
            id=m.id, channel_id=m.channel_id, seq=m.seq, change_seq=m.change_seq, type=m.type, schema_version=m.schema_version,
            author=authors[m.author_id], text=m.text, payload=m.payload, severity=m.severity, priority=m.priority, refs=m.refs,
            source=SourceOut(name=m.source, event_id=m.event_id, correlation_id=m.correlation_id) if m.source else None,
            actions=m.actions, attachments=[] if gone else files[m.id],
            reactions=[] if gone else [ReactionOut(emoji=e, people=who) for e, who in reactions[m.id].items()],
            mentions=[] if gone else mentions[m.id], thread_id=m.thread_id, reply_to=m.reply_to, reply_count=m.reply_count,
            last_reply_at=m.last_reply_at, revision=m.revision, client_id=m.client_id, created_at=m.created_at, edited_at=m.edited_at,
            deleted_at=m.deleted_at))
    return out


def unread_of(db: Session, person_id: str, channel_ids: Sequence[str]) -> dict[str, int]:
    """Messages of others since the person last read, up to a hundred. A thread's replies notify, and are not counted here."""
    if not channel_ids:
        return {}
    newest = (select(Message.id).where(Message.channel_id == Membership.channel_id, Message.seq > Membership.last_read_seq,
                                       Message.seq > Membership.visible_from_seq, Message.thread_id.is_(None),
                                       Message.deleted_at.is_(None), Message.author_id != person_id)
              .limit(UNREAD_CAP).correlate(Membership).lateral())
    q = (select(Membership.channel_id, func.count(newest.c.id)).select_from(Membership).join(newest, newest.c.id.is_not(None), isouter=True)
         .where(Membership.person_id == person_id, Membership.channel_id.in_(channel_ids), Membership.subscribed)
         .group_by(Membership.channel_id))
    return dict(db.execute(q).all())


def mentions_of(db: Session, person_id: str, channel_ids: Sequence[str]) -> dict[str, int]:
    if not channel_ids:
        return {}
    return dict(db.execute(select(Notification.channel_id, func.count()).where(
        Notification.person_id == person_id, Notification.read_at.is_(None), Notification.kind.in_(("mention", "thread", "direct")),
        Notification.channel_id.in_(channel_ids)).group_by(Notification.channel_id)).all())


def channels(db: Session, p: Principal, found: Sequence[tuple[Channel, Optional[Membership], Access]]) -> list[ChannelOut]:
    readable = [c.id for c, _, a in found if a.read]
    unread, mentioned = unread_of(db, p.person_id, readable), mentions_of(db, p.person_id, readable)
    named = [c.id for c, _, _ in found if c.kind in ("direct", "group")]
    inside = defaultdict(list)
    if named:
        q = (select(Membership.channel_id, Person).join(Person, Person.id == Membership.person_id)
             .where(Membership.channel_id.in_(named)).order_by(Person.display_name))
        for channel_id, person in db.execute(q):
            inside[channel_id].append(PersonOut(id=person.id, name=person.display_name, kind=person.kind))
    out = []
    for c, m, a in found:
        others = [x for x in inside[c.id] if x.id != p.person_id] or inside[c.id]
        me = MyChannel(member=m is not None, subscribed=m.subscribed if m else False)
        if m:
            me = MyChannel(member=True, subscribed=m.subscribed, role=m.role, favorite=m.favorite, notify=m.notify,
                           muted_until=m.muted_until, last_read_seq=m.last_read_seq)
        out.append(ChannelOut(
            id=c.id, kind=c.kind, slug=c.slug, name=c.name or ", ".join(x.name for x in others), topic=c.topic if a.read else "", scope=c.scope,
            entity=c.entity if a.read else None, people=inside[c.id], last_seq=c.last_seq if a.read else 0, purged_seq=c.purged_seq,
            last_message_at=c.last_message_at if a.read else None, archived_at=c.archived_at, retention_days=c.retention_days,
            unread=unread.get(c.id, 0), unread_mentions=mentioned.get(c.id, 0), me=me,
            can=Can(read=a.read, post=a.post, reply=a.reply, moderate=a.moderate, manage=a.manage)))
    return out


def channel(db: Session, p: Principal, c: Channel, m: Optional[Membership]) -> ChannelOut:
    return channels(db, p, [(c, m, access(p, c, m))])[0]


def broadcasts(db: Session, person_id: str, rows: Sequence[Broadcast], readable: set[str]) -> list[BroadcastOut]:
    """`readable`: the channels the person may read. The others a broadcast went to are not named."""
    if not rows:
        return []
    ids = [b.id for b in rows]
    authors = people(db, {b.author_id for b in rows})
    where = defaultdict(list)
    for b, c in db.execute(select(BroadcastTarget.broadcast_id, BroadcastTarget.channel_id).where(BroadcastTarget.broadcast_id.in_(ids))):
        if c in readable:
            where[b].append(c)
    mine = {r.broadcast_id: r for r in db.scalars(select(BroadcastReceipt).where(
        BroadcastReceipt.broadcast_id.in_(ids), BroadcastReceipt.person_id == person_id))}
    return [BroadcastOut(id=b.id, author=authors[b.author_id], title=b.title, text=b.text, priority=b.priority, channel_ids=where[b.id],
                         ack_required=b.ack_required, created_at=b.created_at, expires_at=b.expires_at, cancelled_at=b.cancelled_at,
                         seen_at=mine[b.id].delivered_at if b.id in mine else None,
                         acknowledged_at=mine[b.id].acknowledged_at if b.id in mine else None) for b in rows]


def notifications(db: Session, person_id: str, rows: Sequence[Notification]) -> list[NotificationOut]:
    if not rows:
        return []
    said = {m.id: m for m in db.scalars(select(Message).where(Message.id.in_({n.message_id for n in rows if n.message_id})))}
    where = {c.id: c for c in db.scalars(select(Channel).where(Channel.id.in_({n.channel_id for n in rows})))}
    authors = people(db, {m.author_id for m in said.values()})
    out = []
    for n in rows:
        m, c = said.get(n.message_id), where[n.channel_id]
        author = authors.get(m.author_id) if m else None
        out.append(NotificationOut(id=n.id, kind=n.kind, channel_id=c.id, channel_name=c.name or (author.name if author else ""),
                                   message_id=n.message_id, author=author, excerpt=(m.text[:200] if m else ""), created_at=n.created_at,
                                   read_at=n.read_at))
    return out
