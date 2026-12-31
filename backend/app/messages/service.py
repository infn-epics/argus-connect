"""Writing messages. Every change takes the channel's lock and its next number, so the numbers follow the commits:
whoever has read up to N, and asks for what comes after N, cannot miss one that was still being written."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.access import Access, channel_for, expected_readers
from app.audit import audit
from app.auth.principal import Principal
from app.config import settings
from app.messages.types import HUMAN_TYPES, PayloadError, check, summary
from app.metrics import MESSAGES
from app.models import Attachment, Channel, Membership, Mention, Message, MessageRevision, Notification, Reaction, now
from app.problems import refuse
from app.realtime.bus import publish

QUIET_KINDS = ("alarm.acknowledged",)
EMOJI = re.compile(r"^[^\w\s<>&\"'\x00-\x1f]{1,16}$", re.UNICODE)


@dataclass
class Draft:
    """A message to write, whoever writes it."""
    type: str = "chat.text"
    schema_version: int = 1
    text: str = ""
    payload: dict = field(default_factory=dict)
    client_id: Optional[str] = None
    severity: Optional[str] = None
    priority: Optional[str] = None
    refs: Sequence[dict] = ()
    attachments: Sequence[str] = ()
    mentions: Sequence[str] = ()
    thread_id: Optional[str] = None
    reply_to: Optional[str] = None
    actions: Sequence[dict] = ()
    source: Optional[str] = None
    event_id: Optional[str] = None
    correlation_id: Optional[str] = None


def next_seq(channel: Channel) -> int:
    """The channel must be locked (`channel_for(lock=True)`)."""
    channel.last_seq += 1
    return channel.last_seq


def changed(db: Session, channel: Channel, message: Message) -> None:
    message.change_seq = next_seq(channel)
    db.flush()
    publish(db, "message", c=channel.id, m=message.id, s=message.change_seq)


def same_as_before(db: Session, p: Principal, channel_id: str, d: Draft) -> Optional[Message]:
    """The message this one repeats: the client sent it again, or the service did."""
    found = None
    if d.client_id:
        found = db.scalar(select(Message).where(Message.author_id == p.person_id, Message.client_id == d.client_id))
        if found and found.channel_id != channel_id:
            raise refuse(409, "This client_id was used for another message", field="client_id")
    if found is None and d.event_id:
        found = db.scalar(select(Message).where(Message.channel_id == channel_id, Message.source == d.source, Message.event_id == d.event_id))
    return found


def allowed_type(p: Principal, d: Draft) -> None:
    if p.service is None:
        if d.type not in HUMAN_TYPES:
            raise refuse(403, f"A person cannot send a {d.type} message", field="type")
        if d.source or d.actions or d.severity or d.priority:
            raise refuse(403, "Only a service gives a source, a severity, a priority or actions")
    elif d.type not in p.service.message_types:
        raise refuse(403, f"This service may not send {d.type}", field="type")
    elif not d.source:
        raise refuse(422, "A service says where its message comes from", field="source")


def post(db: Session, p: Principal, channel_id: str, d: Draft) -> tuple[Message, bool]:
    """The message, and whether it is new. Does not commit."""
    allowed_type(p, d)
    channel, member, _ = channel_for(db, p, channel_id, "reply" if d.thread_id else "post", lock=True)
    before = same_as_before(db, p, channel_id, d)
    if before:
        return before, False
    return write(db, p, channel, member, d), True


def write(db: Session, p: Principal, channel: Channel, member: Optional[Membership], d: Draft) -> Message:
    """`channel` is locked, and the right to write in it was checked."""
    try:
        payload = check(d.type, d.schema_version, d.payload)
    except PayloadError as e:
        raise refuse(422, str(e), field=e.field) from e
    text = d.text.replace("\x00", "").strip()
    if len(text) > settings.message_max_chars:
        raise refuse(422, f"The message is longer than {settings.message_max_chars} characters", field="text")
    if not text and not d.type.startswith("chat."):
        text = summary(d.type, payload)[:settings.message_max_chars]
    files = _files(db, p, channel, d.attachments)
    if d.type == "chat.text" and files:
        d.type = "chat.attachment"
    if d.type == "chat.text" and not text:
        raise refuse(422, "The message is empty", field="text")
    if d.type == "chat.attachment" and not files:
        raise refuse(422, "There is no attachment", field="attachments")
    if d.type == "asset.reference" and not d.refs:
        raise refuse(422, "Which record? `refs` is empty", field="refs")
    root = _thread(db, channel, d.thread_id)
    quoted = db.get(Message, d.reply_to) if d.reply_to else None
    if d.reply_to and (quoted is None or quoted.channel_id != channel.id or quoted.seq <= (member.visible_from_seq if member else 0)):
        raise refuse(422, "The message quoted is not in this channel", field="reply_to")

    seq = next_seq(channel)
    m = Message(channel_id=channel.id, seq=seq, change_seq=seq, type=d.type, schema_version=d.schema_version, author_id=p.person_id,
                client_id=d.client_id, text=text, payload=payload, severity=d.severity or payload.get("severity"), priority=d.priority,
                refs=list(d.refs), source=d.source, event_id=d.event_id, correlation_id=d.correlation_id, actions=list(d.actions),
                thread_id=root.id if root else None, reply_to=d.reply_to)
    db.add(m)
    channel.last_message_at = m.created_at = now()
    db.flush()
    for i, a in enumerate(files):
        a.message_id, a.position = m.id, i
    # In the order of the numbers: whoever has heard of one has heard of those before it.
    publish(db, "message", c=channel.id, m=m.id, s=seq)
    if root is not None:
        root.reply_count += 1
        root.last_reply_at = m.created_at
        changed(db, channel, root)
    if p.service is None:
        _read_by_author(db, p, channel, member, seq)
    named = _mentions(db, p, channel, m, d.mentions)
    _notify(db, p, channel, m, root, named)
    db.flush()
    MESSAGES.labels(type=m.type).inc()
    return m


def _files(db: Session, p: Principal, channel: Channel, ids: Sequence[str]) -> list[Attachment]:
    if not ids:
        return []
    found = {a.id: a for a in db.scalars(select(Attachment).where(
        Attachment.id.in_(ids), Attachment.channel_id == channel.id, Attachment.uploaded_by == p.person_id,
        Attachment.message_id.is_(None)).with_for_update())}
    if len(found) != len(set(ids)):
        raise refuse(422, "An attachment is not there any more: attach it again", field="attachments")
    return [found[i] for i in dict.fromkeys(ids)]


def _thread(db: Session, channel: Channel, thread_id: Optional[str]) -> Optional[Message]:
    if not thread_id:
        return None
    root = db.get(Message, thread_id)
    if root is None or root.channel_id != channel.id:
        raise refuse(422, "There is no such thread in this channel", field="thread_id")
    if root.thread_id:
        # One level: a reply to a reply is in the same thread.
        root = db.get(Message, root.thread_id)
    if root.deleted_at and not root.reply_count:
        raise refuse(409, "The message was deleted")
    return root


def _read_by_author(db: Session, p: Principal, channel: Channel, member: Optional[Membership], seq: int) -> None:
    """Whoever writes has read; and is from now on in the public channel they wrote in."""
    if member is None:
        db.execute(insert(Membership).values(channel_id=channel.id, person_id=p.person_id, role="member", subscribed=True, favorite=False,
                                             notify="mentions", visible_from_seq=0, last_read_seq=seq, last_delivered_seq=seq, joined_at=now())
                   .on_conflict_do_nothing())
        publish(db, "member", c=channel.id, p=p.person_id)
    else:
        member.last_read_seq = member.last_delivered_seq = seq
    seen = db.execute(update(Notification).where(Notification.person_id == p.person_id, Notification.channel_id == channel.id,
                                                 Notification.read_at.is_(None), Notification.kind != "broadcast").values(read_at=now())).rowcount
    if seen:
        publish(db, "notifications_read", p=p.person_id)


def _mentions(db: Session, p: Principal, channel: Channel, m: Message, asked: Sequence[str]) -> set[str]:
    wanted = set(asked) - {p.person_id}
    if not wanted:
        return set()
    reached = expected_readers(db, channel, wanted)
    if wanted - reached:
        raise refuse(422, "Somebody you mention cannot read this channel", code="mention_unreachable", field="mentions")
    db.add_all(Mention(message_id=m.id, person_id=i) for i in reached)
    return reached


def _notify(db: Session, p: Principal, channel: Channel, m: Message, root: Optional[Message], named: set[str]) -> None:
    """One notification each, for the strongest reason. Muted and `none` mean none, but for being named in person."""
    if m.type in QUIET_KINDS:
        return
    kinds: dict[str, str] = {}
    members = {x.person_id: x for x in db.scalars(select(Membership).where(Membership.channel_id == channel.id, Membership.person_id != p.person_id))}
    for pid, x in members.items():
        if channel.kind in ("direct", "group"):
            kinds[pid] = "direct"
        elif x.notify == "all" and x.subscribed and root is None:
            kinds[pid] = "message"
    if root is not None:
        inside = set(db.scalars(select(Message.author_id).where(Message.thread_id == root.id).distinct())) | {root.author_id}
        kinds.update({pid: "thread" for pid in inside - {p.person_id}})
    quiet = {pid for pid, x in members.items() if x.notify == "none" or (x.muted_until and x.muted_until > now())}
    kinds = {pid: k for pid, k in kinds.items() if pid not in quiet}
    kinds.update({pid: "mention" for pid in named if not (pid in members and members[pid].notify == "none")})
    if not kinds:
        return
    for pid in expected_readers(db, channel, kinds):
        n = Notification(person_id=pid, kind=kinds[pid], channel_id=channel.id, message_id=m.id)
        db.add(n)
        db.flush()
        publish(db, "notification", p=pid, n=n.id)


# ------------------------------------------------------------------------------------------------ changing one

def find(db: Session, p: Principal, message_id: str, need: str = "read", lock: bool = False) -> tuple[Message, Channel, Optional[Membership], Access]:
    """A message `p` may read; its channel locked when it is about to change. Not found and not allowed look the same."""
    where = db.scalar(select(Message.channel_id).where(Message.id == message_id))
    if where is None:
        raise refuse(404, "There is no such message")
    channel, member, a = channel_for(db, p, where, need, lock=lock)
    m = db.get(Message, message_id, populate_existing=True)
    if m is None or m.seq <= (member.visible_from_seq if member else 0):
        raise refuse(404, "There is no such message")
    return m, channel, member, a


def edit(db: Session, p: Principal, message_id: str, text: str, revision: Optional[int]) -> Message:
    m, channel, _, _ = find(db, p, message_id, lock=True)
    if m.author_id != p.person_id:
        raise refuse(403, "Only its author edits a message")
    if m.type not in ("chat.text", "chat.attachment"):
        raise refuse(409, "This message cannot be edited")
    if m.deleted_at:
        raise refuse(410, "The message was deleted")
    if channel.archived_at:
        raise refuse(403, "This channel is archived: it can only be read", code="archived")
    if revision is not None and revision != m.revision:
        raise refuse(412, "The message was changed in the meantime")
    text = text.replace("\x00", "").strip()
    if not text and m.type == "chat.text":
        raise refuse(422, "The message is empty: delete it instead", field="text")
    if len(text) > settings.message_max_chars:
        raise refuse(422, f"The message is longer than {settings.message_max_chars} characters", field="text")
    if text == m.text:
        return m
    _keep(db, p, m)
    m.text, m.edited_at, m.revision = text, now(), m.revision + 1
    changed(db, channel, m)
    audit(db, p, "message.edit", "message", m.id, channel.id, revision=m.revision)
    return m


def delete(db: Session, p: Principal, message_id: str) -> Message:
    m, channel, _, a = find(db, p, message_id, lock=True)
    if m.author_id != p.person_id and not a.moderate:
        raise refuse(403, "Only its author or a moderator deletes a message")
    if m.type == "chat.broadcast":
        raise refuse(409, "An announcement is withdrawn, not deleted", code="cancel_broadcast")
    if m.deleted_at:
        return m
    _keep(db, p, m)
    m.text, m.payload, m.refs, m.actions = "", {}, [], []
    m.deleted_at, m.deleted_by, m.revision = now(), p.person_id, m.revision + 1
    if m.thread_id:
        db.execute(update(Message).where(Message.id == m.thread_id).values(reply_count=Message.reply_count - 1))
        root = db.get(Message, m.thread_id, populate_existing=True)
        changed(db, channel, root)
    # Nobody needs to be told of it any more.
    db.execute(update(Notification).where(Notification.message_id == m.id, Notification.read_at.is_(None)).values(read_at=now()))
    changed(db, channel, m)
    audit(db, p, "message.delete", "message", m.id, channel.id, own=m.author_id == p.person_id)
    return m


def _keep(db: Session, p: Principal, m: Message) -> None:
    db.add(MessageRevision(message_id=m.id, revision=m.revision, text=m.text, replaced_by=p.person_id))


def react(db: Session, p: Principal, message_id: str, emoji: str, on: bool) -> Message:
    if not EMOJI.match(emoji):
        raise refuse(422, "This is not an emoji", field="emoji")
    m, channel, _, _ = find(db, p, message_id, lock=True)
    if m.deleted_at or channel.archived_at:
        raise refuse(409, "Nobody can react to this message any more")
    there = db.get(Reaction, (m.id, p.person_id, emoji))
    if on == (there is not None):
        return m
    if on:
        if db.scalar(select(func.count(Reaction.emoji.distinct())).where(Reaction.message_id == m.id)) >= 30:
            raise refuse(409, "This message has too many different reactions")
        db.add(Reaction(message_id=m.id, person_id=p.person_id, emoji=emoji))
    else:
        db.delete(there)
    changed(db, channel, m)
    return m


# ------------------------------------------------------------------------------------------------ reading

@dataclass
class Filters:
    type: Sequence[str] = ()
    severity: Sequence[str] = ()
    author: Optional[str] = None
    source: Optional[str] = None
    entity: Optional[str] = None
    since: Optional[datetime] = None
    until: Optional[datetime] = None
    q: Optional[str] = None

    def apply(self, query):
        if self.type:
            # `alarm` stands for every alarm message.
            exact = [t for t in self.type if "." in t]
            groups = [Message.type.like(f"{t}.%") for t in self.type if re.fullmatch(r"[a-z]+", t)]
            clause = Message.type.in_(exact)
            for g in groups:
                clause = clause | g
            query = query.where(clause)
        if self.severity:
            query = query.where(Message.severity.in_(self.severity))
        if self.author:
            query = query.where(Message.author_id == self.author)
        if self.source:
            query = query.where(Message.source == self.source)
        if self.entity:
            query = query.where(Message.refs.contains([{"uid": self.entity}]))
        if self.since:
            query = query.where(Message.created_at >= self.since)
        if self.until:
            query = query.where(Message.created_at <= self.until)
        if self.q:
            words = re.findall(r"\w+", self.q, re.UNICODE)[:12]
            if not words:
                return query.where(False)
            # Every word, the beginning of it is enough: `GUNSIP` finds BTF:VAC:GUNSIP01.
            query = query.where(Message.search.op("@@")(func.to_tsquery("simple", " & ".join(f"{w.lower()}:*" for w in words))),
                                Message.deleted_at.is_(None))
        return query


