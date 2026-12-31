"""The message types: the one definition of what each carries.

`python -m app.contract` writes these as JSON Schema in contracts/messages/, and both clients render by
contracts/rendering.md. A type has a version. Adding an optional field keeps it; anything else is a new version, and the
old one stays readable, because messages are kept for years.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Severity = Literal["ok", "info", "minor", "major", "invalid", "critical"]
Priority = Literal["info", "warning", "critical", "emergency"]


class Payload(BaseModel):
    # An unknown field is a mistake of the sender, or a newer version it did not name.
    model_config = ConfigDict(extra="forbid")


class ChatText(Payload):
    """A person's message. The text is the message's `text`; there is nothing else."""


class ChatAttachment(Payload):
    """Files, with or without a text. The files are the message's `attachments`."""


class ChatBroadcast(Payload):
    broadcast_id: str
    title: str = Field(max_length=200)
    ack_required: bool = False
    expires_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None


class MachineStatus(Payload):
    """What the machine, or a part of it, is doing now."""
    state: str = Field(max_length=100, description="For example `beam on`, `shutdown`, `access`")
    previous: Optional[str] = Field(None, max_length=100)
    since: Optional[datetime] = None
    details: Optional[str] = Field(None, max_length=2000)


class MachineEvent(Payload):
    title: str = Field(max_length=200)
    kind: Optional[str] = Field(None, max_length=60, description="The producer's own name for it")
    details: Optional[str] = Field(None, max_length=4000)
    occurred_at: Optional[datetime] = None
    values: dict[str, str | float | int | bool | None] = Field(default_factory=dict, description="At most a few, as read at that moment")


class Alarm(Payload):
    """An alarm as the alarm server reported it. That server owns its state: this is a copy, and may be late."""
    alarm: str = Field(max_length=400, description="The path in the alarm tree")
    pv: Optional[str] = Field(None, max_length=200)
    severity: Severity
    previous_severity: Optional[Severity] = None
    status: Optional[str] = Field(None, max_length=100)
    value: Optional[str] = Field(None, max_length=200)
    message: Optional[str] = Field(None, max_length=1000)
    occurred_at: datetime
    acknowledged_by: Optional[str] = Field(None, max_length=200)
    count: int = Field(1, ge=1, description="How many alarms this message stands for, when grouped")


class MaintenanceEvent(Payload):
    title: str = Field(max_length=200)
    state: Literal["planned", "started", "finished", "cancelled"]
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    ticket: Optional[str] = Field(None, max_length=60)
    details: Optional[str] = Field(None, max_length=4000)


class SystemEvent(Payload):
    """The cluster and the services, not the machine."""
    title: str = Field(max_length=200)
    component: Optional[str] = Field(None, max_length=200)
    state: Optional[Literal["firing", "resolved", "done"]] = None
    details: Optional[str] = Field(None, max_length=4000)


class AssetReference(Payload):
    """A record of the Knowledge Hub, shown in the conversation. The record is the first of the message's `refs`."""
    note: Optional[str] = Field(None, max_length=1000)


class LogbookEntry(Payload):
    entry_id: str = Field(max_length=60)
    title: str = Field(max_length=300)
    logbooks: list[str] = Field(default_factory=list, max_length=20)
    excerpt: Optional[str] = Field(None, max_length=2000)


class Source(Payload):
    title: str = Field(max_length=300)
    kind: str = Field(max_length=40)
    uid: Optional[str] = Field(None, max_length=100)
    url: Optional[str] = Field(None, max_length=1000, pattern=r"^https?://")


class ArgusResponse(Payload):
    """An answer of ARGUS to somebody. The answer is the message's `text`."""
    question_id: Optional[str] = None
    state: Literal["writing", "done", "stopped", "failed"] = "done"
    model: Optional[str] = Field(None, max_length=100)
    sources: list[Source] = Field(default_factory=list, max_length=50)


class ArgusInsight(Payload):
    """Something ARGUS noticed by itself, or a summary it prepared."""
    title: str = Field(max_length=200)
    kind: Literal["summary", "correlation", "handover", "observation"] = "observation"
    model: Optional[str] = Field(None, max_length=100)
    sources: list[Source] = Field(default_factory=list, max_length=50)


# type -> {version: payload}
TYPES: dict[str, dict[int, type[Payload]]] = {
    "chat.text": {1: ChatText},
    "chat.attachment": {1: ChatAttachment},
    "chat.broadcast": {1: ChatBroadcast},
    "machine.status": {1: MachineStatus},
    "machine.event": {1: MachineEvent},
    "alarm.raised": {1: Alarm},
    "alarm.updated": {1: Alarm},
    "alarm.acknowledged": {1: Alarm},
    "alarm.cleared": {1: Alarm},
    "maintenance.event": {1: MaintenanceEvent},
    "system.event": {1: SystemEvent},
    "asset.reference": {1: AssetReference},
    "logbook.entry": {1: LogbookEntry},
    "argus.response": {1: ArgusResponse},
    "argus.insight": {1: ArgusInsight},
}
# What a person may send. A broadcast has its own door (routers/broadcasts.py); the rest comes from services.
HUMAN_TYPES = ("chat.text", "chat.attachment", "asset.reference")
SERVICE_TYPES = tuple(t for t in TYPES if t not in ("chat.broadcast", "argus.response", "argus.insight"))

EntityKind = Literal["site", "area", "building", "room", "beamline", "accelerator", "experiment", "subsystem",
                     "asset", "position", "equipment", "beam_element", "ticket", "document", "activity"]


class Ref(BaseModel):
    """A record of the ARGUS Knowledge Hub. `uid` identifies it; `label` is only what it was called when this was written."""
    model_config = ConfigDict(extra="forbid")
    kind: EntityKind
    uid: str = Field(min_length=1, max_length=100)
    workspace: Optional[str] = Field(None, max_length=100)
    label: Optional[str] = Field(None, max_length=300)


ActionKind = Literal["open_asset", "open_dashboard", "live_values", "trend", "documentation", "locate_3d", "ask_argus",
                     "discuss", "create_ticket", "create_logbook_entry"]


class Action(BaseModel):
    """Something a client may offer beside the message. It names a thing to do, never a program or a request to run."""
    model_config = ConfigDict(extra="forbid")
    kind: ActionKind
    label: Optional[str] = Field(None, max_length=60)
    target: dict[str, str] = Field(default_factory=dict, description="What it is about: `pv`, `uid`, `path`...")


class PayloadError(ValueError):
    def __init__(self, message: str, field: Optional[str] = None):
        super().__init__(message)
        self.field = field


def check(type_: str, version: int, payload: Any) -> dict:
    """The payload as it is stored, or why it is not one of this type."""
    versions = TYPES.get(type_)
    if versions is None:
        raise PayloadError(f"There is no message type {type_}", "type")
    model = versions.get(version)
    if model is None:
        raise PayloadError(f"{type_} has no version {version}", "schema_version")
    try:
        return model.model_validate(payload or {}).model_dump(mode="json", exclude_none=True)
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise PayloadError(f"{where or type_}: {first['msg']}", f"payload.{where}" if where else "payload") from e


def summary(type_: str, payload: dict) -> str:
    """The words of a machine message, for the search and for clients that show one line."""
    p = payload
    if type_ == "machine.status":
        return " ".join(x for x in (p.get("state"), p.get("details")) if x)
    if type_.startswith("alarm."):
        return " ".join(x for x in (p.get("pv") or p.get("alarm"), p.get("severity"), p.get("status"), p.get("message")) if x)
    if type_ == "logbook.entry":
        return " ".join(x for x in (p.get("title"), p.get("excerpt")) if x)
    if type_ == "system.event":
        return " ".join(x for x in (p.get("title"), p.get("component"), p.get("details")) if x)
    if type_ == "asset.reference":
        return p.get("note") or ""
    return " ".join(x for x in (p.get("title"), p.get("details")) if x)
