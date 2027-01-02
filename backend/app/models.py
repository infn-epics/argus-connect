"""The tables. The two things to know here:

* A channel has one counter, `last_seq`. Every change in it takes the next number: a new message (`seq`) and any
  later change of that message (`change_seq`). "Everything after N" is therefore one query, edits included.
* What a person may see is never stored: it is worked out from the token they show now (app/access.py). The rights
  kept in `person_rights` are the last ones seen, and only say whom to expect or to notify.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Computed, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


def _id():
    return mapped_column(UUID(as_uuid=False), primary_key=True, default=new_id)


def _ref(target: str, **kw):
    ondelete = kw.pop("ondelete", "CASCADE")
    return mapped_column(UUID(as_uuid=False), ForeignKey(target, ondelete=ondelete), **kw)


def _when(**kw):
    return mapped_column(DateTime(timezone=True), **kw)


# ------------------------------------------------------------------------------------------------ people

class Person(Base):
    """Somebody who writes: a person, a service or ARGUS."""
    __tablename__ = "persons"
    id: Mapped[str] = _id()
    kind: Mapped[str] = mapped_column(String, default="human")          # human | service | argus
    display_name: Mapped[str] = mapped_column(String)
    email: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # Two accounts are one person by address only when both addresses are verified.
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    # The person this one was joined into (app/auth/people.py); its messages moved there.
    merged_into: Mapped[Optional[str]] = _ref("persons.id", ondelete="SET NULL", nullable=True)
    created_at: Mapped[datetime] = _when(default=now)
    last_seen_at: Mapped[Optional[datetime]] = _when(nullable=True)
    __table_args__ = (Index("ix_persons_email", sql("lower(email)"), postgresql_where=sql("email_verified")),)


class Identity(Base):
    """An account of a person at an identity provider."""
    __tablename__ = "identities"
    issuer: Mapped[str] = mapped_column(String, primary_key=True)
    subject: Mapped[str] = mapped_column(String, primary_key=True)
    person_id: Mapped[str] = _ref("persons.id", index=True)
    login: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    linked_by: Mapped[str] = mapped_column(String)                      # first_sign_in | verified_email | code
    linked_at: Mapped[datetime] = _when(default=now)


class LinkCode(Base):
    """Made in one account, entered in the other: this is how a person says that both are theirs."""
    __tablename__ = "link_codes"
    code_hash: Mapped[str] = mapped_column(String, primary_key=True)
    person_id: Mapped[str] = _ref("persons.id", index=True)
    expires_at: Mapped[datetime] = _when()


class PersonRights(Base):
    """The rights an account had when it was last seen. Never used to let anybody in."""
    __tablename__ = "person_rights"
    person_id: Mapped[str] = _ref("persons.id", primary_key=True)
    issuer: Mapped[str] = mapped_column(String, primary_key=True)
    scopes: Mapped[list] = mapped_column(ARRAY(String), default=list)
    capabilities: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_at: Mapped[datetime] = _when(default=now)


class ServiceToken(Base):
    """A service that may write: only here, only these types of message."""
    __tablename__ = "service_tokens"
    id: Mapped[str] = _id()
    person_id: Mapped[str] = _ref("persons.id", index=True)
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    scopes: Mapped[list] = mapped_column(ARRAY(String), default=list)
    channel_ids: Mapped[list] = mapped_column(ARRAY(UUID(as_uuid=False)), default=list)
    message_types: Mapped[list] = mapped_column(ARRAY(String), default=list)
    may_broadcast: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[Optional[str]] = _ref("persons.id", ondelete="SET NULL", nullable=True)
    created_at: Mapped[datetime] = _when(default=now)
    expires_at: Mapped[Optional[datetime]] = _when(nullable=True)
    revoked_at: Mapped[Optional[datetime]] = _when(nullable=True)
    last_used_at: Mapped[Optional[datetime]] = _when(nullable=True)


# ------------------------------------------------------------------------------------------------ ARGUS

class ArgusQuestion(Base):
    """An answer that is still to be written, or to be finished (app/argus/ask.py). Gone when it is."""
    __tablename__ = "argus_questions"
    answer_id: Mapped[str] = _ref("messages.id", primary_key=True)
    question_id: Mapped[str] = _ref("messages.id", index=True)
    person_id: Mapped[str] = _ref("persons.id", index=True)
    # The beamline whose tools it may use.
    scope: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Until when somebody is at it; past, whoever had it is gone.
    lease_until: Mapped[Optional[datetime]] = _when(nullable=True)
    created_at: Mapped[datetime] = _when(default=now, index=True)


# ------------------------------------------------------------------------------------------------ channels

CHANNEL_KINDS = ("public", "restricted", "private", "direct", "group", "announcement", "feed", "argus")


class Channel(Base):
    __tablename__ = "channels"
    id: Mapped[str] = _id()
    kind: Mapped[str] = mapped_column(String)
    slug: Mapped[Optional[str]] = mapped_column(String, unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String, default="")
    topic: Mapped[str] = mapped_column(Text, default="")
    # The beamline it belongs to; none: the whole facility.
    scope: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    # What it is about in the Knowledge Hub: {"kind", "uid", "workspace", "label"}. `uid` is the identity, never the label.
    entity: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # A channel made by the system, found again by this key when the system runs again (app/provision.py).
    external_key: Mapped[Optional[str]] = mapped_column(String, unique=True, nullable=True)
    # The two people of a direct conversation, so that there is only one.
    direct_key: Mapped[Optional[str]] = mapped_column(String, unique=True, nullable=True)
    # Everybody who may read it has it in their list without asking.
    default_subscribed: Mapped[bool] = mapped_column(Boolean, default=False)
    retention_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    # Messages up to here were removed by retention: a client forgets its copies of them.
    purged_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    created_by: Mapped[Optional[str]] = _ref("persons.id", ondelete="SET NULL", nullable=True)
    created_at: Mapped[datetime] = _when(default=now)
    updated_at: Mapped[datetime] = _when(default=now, onupdate=now)
    last_message_at: Mapped[Optional[datetime]] = _when(nullable=True)
    archived_at: Mapped[Optional[datetime]] = _when(nullable=True)
    __table_args__ = (
        CheckConstraint("kind in ('" + "','".join(CHANNEL_KINDS) + "')", name="ck_channels_kind"),
        Index("ix_channels_entity", sql("(entity->>'uid')")),
    )


ROLES = ("member", "publisher", "moderator", "owner")


class Membership(Base):
    """A person in a channel. In a public channel it is a subscription; in a private one it is what lets them in."""
    __tablename__ = "memberships"
    channel_id: Mapped[str] = _ref("channels.id", primary_key=True)
    person_id: Mapped[str] = _ref("persons.id", primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String, default="member")
    # False: left a public channel that would otherwise be in the list by default.
    subscribed: Mapped[bool] = mapped_column(Boolean, default=True)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    notify: Mapped[str] = mapped_column(String, default="mentions")     # all | mentions | none
    muted_until: Mapped[Optional[datetime]] = _when(nullable=True)
    # Somebody added to a group conversation does not see what was said before.
    visible_from_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    last_read_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    last_delivered_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    joined_at: Mapped[datetime] = _when(default=now)
    __table_args__ = (
        CheckConstraint("role in ('member','publisher','moderator','owner')", name="ck_memberships_role"),
        CheckConstraint("notify in ('all','mentions','none')", name="ck_memberships_notify"),
    )


# ------------------------------------------------------------------------------------------------ messages

class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = _id()
    channel_id: Mapped[str] = _ref("channels.id")
    seq: Mapped[int] = mapped_column(BigInteger)
    change_seq: Mapped[int] = mapped_column(BigInteger)
    type: Mapped[str] = mapped_column(String)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    author_id: Mapped[str] = _ref("persons.id", ondelete="RESTRICT")
    # What the client called it: sending it again gives the same message, not a second one.
    client_id: Mapped[Optional[str]] = mapped_column(UUID(as_uuid=False), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    severity: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    priority: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # Knowledge Hub records it speaks of: [{"kind", "uid", "workspace", "label"}]
    refs: Mapped[list] = mapped_column(JSONB, default=list)
    # Where a machine message comes from. (source, event_id) is unique: an event sent twice is one message.
    source: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    event_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    actions: Mapped[list] = mapped_column(JSONB, default=list)
    # A thread is a message and the messages under it, one level deep; `reply_to` is the message quoted.
    thread_id: Mapped[Optional[str]] = _ref("messages.id", nullable=True)
    reply_to: Mapped[Optional[str]] = _ref("messages.id", ondelete="SET NULL", nullable=True)
    reply_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reply_at: Mapped[Optional[datetime]] = _when(nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _when(default=now)
    edited_at: Mapped[Optional[datetime]] = _when(nullable=True)
    deleted_at: Mapped[Optional[datetime]] = _when(nullable=True)
    deleted_by: Mapped[Optional[str]] = _ref("persons.id", ondelete="SET NULL", nullable=True)
    # `simple`: people write in Italian and English, and device names in neither.
    search: Mapped[Optional[str]] = mapped_column(TSVECTOR, Computed("to_tsvector('simple', text)", persisted=True), nullable=True)
    __table_args__ = (
        UniqueConstraint("channel_id", "seq", name="uq_messages_channel_seq"),
        UniqueConstraint("author_id", "client_id", name="uq_messages_client_id"),
        Index("uq_messages_event", "channel_id", "source", "event_id", unique=True, postgresql_where=sql("event_id is not null")),
        Index("ix_messages_channel_change", "channel_id", "change_seq"),
        Index("ix_messages_thread", "thread_id", "seq"),
        Index("ix_messages_created", "created_at"),
        Index("ix_messages_search", "search", postgresql_using="gin"),
        Index("ix_messages_refs", "refs", postgresql_using="gin", postgresql_ops={"refs": "jsonb_path_ops"}),
    )


class MessageRevision(Base):
    """What a message said before it was edited or deleted. Moderators read it; it goes with the message."""
    __tablename__ = "message_revisions"
    message_id: Mapped[str] = _ref("messages.id", primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    replaced_by: Mapped[Optional[str]] = _ref("persons.id", ondelete="SET NULL", nullable=True)
    replaced_at: Mapped[datetime] = _when(default=now)


class Reaction(Base):
    __tablename__ = "reactions"
    message_id: Mapped[str] = _ref("messages.id", primary_key=True)
    person_id: Mapped[str] = _ref("persons.id", primary_key=True)
    emoji: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[datetime] = _when(default=now)


class Mention(Base):
    __tablename__ = "mentions"
    message_id: Mapped[str] = _ref("messages.id", primary_key=True)
    person_id: Mapped[str] = _ref("persons.id", primary_key=True, index=True)


class Attachment(Base):
    __tablename__ = "attachments"
    id: Mapped[str] = _id()
    channel_id: Mapped[str] = _ref("channels.id", index=True)
    # None until the message is sent; an upload nobody sent is removed after a day.
    message_id: Mapped[Optional[str]] = _ref("messages.id", nullable=True, index=True)
    uploaded_by: Mapped[str] = _ref("persons.id", ondelete="RESTRICT")
    name: Mapped[str] = mapped_column(String)
    media_type: Mapped[str] = mapped_column(String)                     # read from the bytes, not what the client said
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String)
    storage_key: Mapped[str] = mapped_column(String)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _when(default=now)


# ------------------------------------------------------------------------------------------------ broadcasts

PRIORITIES = ("info", "warning", "critical", "emergency")


class Broadcast(Base):
    """An announcement: one message in each channel it goes to, and one banner."""
    __tablename__ = "broadcasts"
    id: Mapped[str] = _id()
    author_id: Mapped[str] = _ref("persons.id", ondelete="RESTRICT")
    client_id: Mapped[Optional[str]] = mapped_column(UUID(as_uuid=False), nullable=True)
    title: Mapped[str] = mapped_column(String)
    text: Mapped[str] = mapped_column(Text, default="")
    priority: Mapped[str] = mapped_column(String)
    targets: Mapped[dict] = mapped_column(JSONB)                        # as asked: channels, scopes, all
    ack_required: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _when(default=now)
    expires_at: Mapped[Optional[datetime]] = _when(nullable=True, index=True)
    cancelled_at: Mapped[Optional[datetime]] = _when(nullable=True)
    cancelled_by: Mapped[Optional[str]] = _ref("persons.id", ondelete="SET NULL", nullable=True)
    __table_args__ = (
        UniqueConstraint("author_id", "client_id", name="uq_broadcasts_client_id"),
        CheckConstraint("priority in ('info','warning','critical','emergency')", name="ck_broadcasts_priority"),
    )


class BroadcastTarget(Base):
    __tablename__ = "broadcast_targets"
    broadcast_id: Mapped[str] = _ref("broadcasts.id", primary_key=True)
    channel_id: Mapped[str] = _ref("channels.id", primary_key=True, index=True)
    message_id: Mapped[Optional[str]] = _ref("messages.id", ondelete="SET NULL", nullable=True)


class BroadcastReceipt(Base):
    """Seen and acknowledged by a person. It says nothing about a machine alarm, which only the alarm server clears."""
    __tablename__ = "broadcast_receipts"
    broadcast_id: Mapped[str] = _ref("broadcasts.id", primary_key=True)
    person_id: Mapped[str] = _ref("persons.id", primary_key=True)
    delivered_at: Mapped[datetime] = _when(default=now)
    acknowledged_at: Mapped[Optional[datetime]] = _when(nullable=True)


# ------------------------------------------------------------------------------------------------ the rest

class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = _id()
    person_id: Mapped[str] = _ref("persons.id")
    kind: Mapped[str] = mapped_column(String)                           # mention | direct | thread | broadcast | message
    channel_id: Mapped[str] = _ref("channels.id", index=True)
    message_id: Mapped[Optional[str]] = _ref("messages.id", nullable=True)
    created_at: Mapped[datetime] = _when(default=now)
    read_at: Mapped[Optional[datetime]] = _when(nullable=True)
    __table_args__ = (
        UniqueConstraint("person_id", "message_id", name="uq_notifications_message"),
        Index("ix_notifications_person", "person_id", "created_at"),
    )


class Connection(Base):
    """A client connected now, to one of the replicas, which renews it. Lost with the database, and no harm done."""
    __tablename__ = "connections"
    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    person_id: Mapped[str] = mapped_column(UUID(as_uuid=False), index=True)
    replica: Mapped[str] = mapped_column(String, index=True)
    client: Mapped[str] = mapped_column(String, default="")
    seen_at: Mapped[datetime] = _when(default=now)
    __table_args__ = {"prefixes": ["UNLOGGED"]}


class AuditEntry(Base):
    """Who did what. The database refuses to change or remove a row but for the retention job (migration 0001)."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = _when(default=now, index=True)
    actor_id: Mapped[Optional[str]] = mapped_column(UUID(as_uuid=False), nullable=True, index=True)
    # The account used: "<issuer>|<subject>", or "service:<id>".
    actor_account: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    action: Mapped[str] = mapped_column(String)
    object_kind: Mapped[str] = mapped_column(String)
    object_id: Mapped[str] = mapped_column(String)
    channel_id: Mapped[Optional[str]] = mapped_column(UUID(as_uuid=False), nullable=True, index=True)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    request_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
