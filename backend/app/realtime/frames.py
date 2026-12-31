"""What goes over the WebSocket, both ways. `python -m app.contract` writes it as contracts/asyncapi.json."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.schemas import BroadcastOut, ChannelOut, MessageOut, NotificationOut


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Hello(_In):
    """The first frame, within ten seconds. The token is here and not in the address, which proxies write in their logs."""
    type: Literal["hello"]
    token: str
    client: str = Field("", max_length=60, description="For example `web/2.13.0` or `flutter/1.4.0/android`")


class Auth(_In):
    """A renewed token, before the one in use ends. It must be of the same person."""
    type: Literal["auth"]
    token: str


class Ping(_In):
    type: Literal["ping"]


class Typing(_In):
    type: Literal["typing"]
    channel_id: str
    on: bool = True


class Delivered(_In):
    """Messages up to `seq` reached the device."""
    type: Literal["delivered"]
    channel_id: str
    seq: int = Field(ge=0)


ClientFrame = Annotated[Union[Hello, Auth, Ping, Typing, Delivered], Field(discriminator="type")]
client_frame = TypeAdapter(ClientFrame)


class Welcome(BaseModel):
    """Signed in: now call POST /v1/sync, for what was missed."""
    type: Literal["welcome"] = "welcome"
    person_id: str
    heartbeat_seconds: int
    token_expires_at: Optional[datetime]
    server_time: datetime


class Pong(BaseModel):
    type: Literal["pong"] = "pong"


class MessageFrame(BaseModel):
    """A new or a changed message: replace the one with this id, unless yours has a higher `change_seq`.

    `cursor` is how far the client now has this channel, for POST /v1/sync. It is not the message's `change_seq`: the
    message comes as it is now, which may be after a change of another message that is still to arrive."""
    type: Literal["message"] = "message"
    message: MessageOut
    cursor: int


class ChannelFrame(BaseModel):
    """A channel that is new to the person, or changed."""
    type: Literal["channel"] = "channel"
    channel: ChannelOut


class ChannelRemoved(BaseModel):
    """The person can no longer read it: forget it and its messages."""
    type: Literal["channel.removed"] = "channel.removed"
    channel_id: str


class Receipt(BaseModel):
    """How far somebody has received and read a private conversation; or the person themselves, on another device."""
    type: Literal["receipt"] = "receipt"
    channel_id: str
    person_id: str
    delivered_seq: int
    read_seq: int


class TypingFrame(BaseModel):
    type: Literal["typing"] = "typing"
    channel_id: str
    person_id: str
    name: str
    on: bool


class Presence(BaseModel):
    type: Literal["presence"] = "presence"
    person_id: str
    online: bool


class NotificationFrame(BaseModel):
    type: Literal["notification"] = "notification"
    notification: NotificationOut


class NotificationsRead(BaseModel):
    """Some were read, here or on another device: this many are left."""
    type: Literal["notifications.read"] = "notifications.read"
    unread: int


class BroadcastFrame(BaseModel):
    """An announcement to show as a banner, changed or cancelled."""
    type: Literal["broadcast"] = "broadcast"
    broadcast: BroadcastOut


class Resync(BaseModel):
    """Something may have been missed: call POST /v1/sync."""
    type: Literal["resync"] = "resync"


class ErrorFrame(BaseModel):
    type: Literal["error"] = "error"
    code: str
    error: str


SERVER_FRAMES = (Welcome, Pong, MessageFrame, ChannelFrame, ChannelRemoved, Receipt, TypingFrame, Presence, NotificationFrame,
                 NotificationsRead, BroadcastFrame, Resync, ErrorFrame)
CLIENT_FRAMES = (Hello, Auth, Ping, Typing, Delivered)
# Close codes. 4401 and 4403: sign in again; the others: connect again and synchronize.
CLOSE = {4400: "The first frame was not a valid hello", 4401: "The sign-in is not valid or has ended",
         4403: "The account has no role here", 4408: "No frame arrived in time", 4413: "The client reads too slowly",
         4503: "What the person may read cannot be checked now: try again"}
