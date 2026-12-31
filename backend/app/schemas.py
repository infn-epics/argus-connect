"""What the API takes and gives."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.messages.types import Action, Priority, Ref, Severity

Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", to_lower=True)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ChannelKind = Literal["public", "restricted", "private", "direct", "group", "announcement", "feed", "argus"]
MemberRole = Literal["member", "publisher", "moderator", "owner"]
Notify = Literal["all", "mentions", "none"]


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- people

class PersonOut(BaseModel):
    id: str
    name: str
    kind: str = "human"


class DirectoryPerson(PersonOut):
    online: bool = False
    scopes: list[str] = []


class AccountOut(BaseModel):
    issuer: str
    label: str
    login: Optional[str] = None
    linked_by: str
    linked_at: datetime


class MeOut(BaseModel):
    id: str
    name: str
    email: Optional[str] = None
    is_admin: bool
    # What the account in use may do now, by beamline.
    capabilities: dict[str, list[str]]
    accounts: list[AccountOut]


class LinkCodeOut(BaseModel):
    code: str
    expires_in: int


class LinkIn(In):
    code: str = Field(min_length=8, max_length=30)


# ---- channels

class MyChannel(BaseModel):
    """The person's own settings in a channel."""
    member: bool
    subscribed: bool
    role: Optional[MemberRole] = None
    favorite: bool = False
    notify: Notify = "mentions"
    muted_until: Optional[datetime] = None
    last_read_seq: int = 0


class Can(BaseModel):
    """What the person may do there. The server checks again: this is for showing or hiding a button."""
    read: bool
    post: bool
    reply: bool
    moderate: bool
    manage: bool


class ChannelOut(BaseModel):
    id: str
    kind: ChannelKind
    slug: Optional[str] = None
    # A direct conversation has no name of its own: it is called after the other person, `people`.
    name: str
    topic: str = ""
    scope: Optional[str] = None
    entity: Optional[Ref] = None
    people: list[PersonOut] = []
    last_seq: int
    purged_seq: int = 0
    last_message_at: Optional[datetime] = None
    archived_at: Optional[datetime] = None
    retention_days: Optional[int] = None
    unread: int = 0
    unread_mentions: int = 0
    me: MyChannel
    can: Can


class ChannelIn(In):
    kind: Literal["public", "restricted", "private", "announcement", "feed"]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    topic: str = Field("", max_length=500)
    scope: Optional[str] = Field(None, max_length=60, description="The beamline; none for the whole facility")
    entity: Optional[Ref] = None


class ChannelPatch(In):
    name: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]] = None
    topic: Optional[str] = Field(None, max_length=500)
    entity: Optional[Ref] = None
    archived: Optional[bool] = None
    retention_days: Optional[int] = Field(None, ge=0, le=36500, description="0: keep; administrators only")


class ConversationIn(In):
    """One other person: a direct conversation, the existing one if there is one. More: a group."""
    people: list[Id] = Field(min_length=1, max_length=50)
    name: str = Field("", max_length=80)


class MyChannelPatch(In):
    subscribed: Optional[bool] = None
    favorite: Optional[bool] = None
    notify: Optional[Notify] = None
    muted_until: Optional[datetime] = None


class ReadIn(In):
    seq: int = Field(ge=0)


class MemberOut(BaseModel):
    person: PersonOut
    role: MemberRole
    joined_at: datetime


class MemberIn(In):
    role: MemberRole = "member"


class ReceiptOut(BaseModel):
    person_id: str
    delivered_seq: int
    read_seq: int


# ---- messages

class SourceOut(BaseModel):
    name: str
    event_id: Optional[str] = None
    correlation_id: Optional[str] = None


class AttachmentOut(BaseModel):
    id: str
    name: str
    media_type: str
    size: int


class ReactionOut(BaseModel):
    emoji: str
    people: list[str]


class MessageOut(BaseModel):
    id: str
    channel_id: str
    seq: int
    change_seq: int
    type: str
    schema_version: int
    author: PersonOut
    text: str
    payload: dict[str, Any]
    severity: Optional[Severity] = None
    priority: Optional[Priority] = None
    refs: list[Ref] = []
    source: Optional[SourceOut] = None
    actions: list[Action] = []
    attachments: list[AttachmentOut] = []
    reactions: list[ReactionOut] = []
    mentions: list[str] = []
    thread_id: Optional[str] = None
    reply_to: Optional[str] = None
    reply_count: int = 0
    last_reply_at: Optional[datetime] = None
    revision: int = 1
    client_id: Optional[str] = None
    created_at: datetime
    edited_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None


class SourceIn(In):
    """Services only. The same `event_id` from the same `name` is the same message, however often it is sent."""
    name: str = Field(min_length=1, max_length=100)
    event_id: Optional[str] = Field(None, max_length=200)
    correlation_id: Optional[str] = Field(None, max_length=200)


class MessageIn(In):
    client_id: Optional[Id] = Field(None, description="Made by the client, kept when it tries again: the message is then not repeated")
    type: str = "chat.text"
    schema_version: int = 1
    text: str = ""
    payload: dict[str, Any] = {}
    severity: Optional[Severity] = None
    priority: Optional[Priority] = None
    refs: list[Ref] = Field([], max_length=20)
    attachments: list[Id] = Field([], max_length=10)
    mentions: list[Id] = Field([], max_length=50)
    thread_id: Optional[Id] = None
    reply_to: Optional[Id] = None
    actions: list[Action] = Field([], max_length=8)
    source: Optional[SourceIn] = None


class MessagePatch(In):
    text: str
    revision: Optional[int] = Field(None, description="The revision that was edited: refused when somebody changed it since")


class RevisionOut(BaseModel):
    revision: int
    text: str
    replaced_at: datetime
    replaced_by: Optional[str] = None


class MessagePage(BaseModel):
    """Oldest first. `more`: there are others in the direction asked."""
    messages: list[MessageOut]
    more: bool


class TimelinePage(BaseModel):
    """Newest first, from every channel the person may read. `next` continues it."""
    messages: list[MessageOut]
    next: Optional[str] = None


# ---- broadcasts

class TargetsIn(In):
    """`channels` by id; `scopes`: the announcement channel of each beamline; `all`: every one the author may publish to."""
    channels: list[Id] = Field([], max_length=100)
    scopes: list[str] = Field([], max_length=50)
    all: bool = False


class BroadcastIn(In):
    client_id: Optional[Id] = None
    title: Title
    text: str = Field("", max_length=4000)
    priority: Priority = "info"
    targets: TargetsIn
    expires_at: Optional[datetime] = None
    ack_required: bool = False


class BroadcastOut(BaseModel):
    id: str
    author: PersonOut
    title: str
    text: str
    priority: Priority
    # Only those the person may read.
    channel_ids: list[str]
    ack_required: bool
    created_at: datetime
    expires_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    seen_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None


class BroadcastReceiptOut(BaseModel):
    person: PersonOut
    seen_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None


class BroadcastReceipts(BaseModel):
    """`people`: who can read it as far as is known from when they were last here."""
    expected: int
    seen: int
    acknowledged: int
    people: list[BroadcastReceiptOut]


# ---- notifications and synchronization

class NotificationOut(BaseModel):
    id: str
    kind: Literal["mention", "direct", "thread", "broadcast", "message"]
    channel_id: str
    channel_name: str
    message_id: Optional[str] = None
    author: Optional[PersonOut] = None
    excerpt: str = ""
    created_at: datetime
    read_at: Optional[datetime] = None


class NotificationPage(BaseModel):
    unread: int
    notifications: list[NotificationOut]


class SyncIn(In):
    """The last `change_seq` the client has of each channel it keeps."""
    cursors: dict[str, int] = Field({}, max_length=500)


class ChannelChanges(BaseModel):
    channel_id: str
    # New and changed messages, thread replies too, by `change_seq`.
    messages: list[MessageOut]
    # False: there is more than fits, or the server was restored from a backup. Drop what is kept of the channel and load its last page again.
    complete: bool


class SyncOut(BaseModel):
    server_time: datetime
    channels: list[ChannelOut]
    changes: list[ChannelChanges]
    # Channels of the cursors that the person can no longer read: forget them.
    removed: list[str]
    broadcasts: list[BroadcastOut]
    unread_notifications: int


# ---- administration

class ServiceIn(In):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    scopes: list[str] = Field([], max_length=50)
    channels: list[Id] = Field([], max_length=100)
    message_types: list[str] = Field(min_length=1, max_length=20)
    may_broadcast: bool = False
    expires_at: Optional[datetime] = None


class ServiceOut(BaseModel):
    id: str
    name: str
    scopes: list[str]
    channels: list[str]
    message_types: list[str]
    may_broadcast: bool
    created_at: datetime
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None


class ServiceCreated(ServiceOut):
    token: str = Field(description="Shown this once")


class AuditOut(BaseModel):
    id: int
    at: datetime
    actor_id: Optional[str] = None
    actor_account: Optional[str] = None
    action: str
    object_kind: str
    object_id: str
    channel_id: Optional[str] = None
    data: dict[str, Any]


class MetaOut(BaseModel):
    service: Literal["argus-connect"] = "argus-connect"
    version: str
    api: int = 1
    facility: str
    scopes: list[str]
    message_max_chars: int
    attachment_max_bytes: int
    message_types: dict[str, list[int]]
    # What this installation has switched on: clients show nothing for what is not here.
    features: list[str]
