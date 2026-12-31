"""Who may do what in a channel. The only place that decides it: every door asks `access`, none has its own rule.

    kind           who reads it                             who writes in it
    public         everybody of its beamline                the same
    restricted     its members; the others see its name     its members
    private        its members; nobody else knows it exists its members
    group, direct  its members                              its members
    announcement   everybody of its beamline                publishers, and who may broadcast to the beamline
    feed           everybody of its beamline                services; people reply in threads
    argus          its one member                           (phase 3)

A channel without a beamline belongs to the whole facility. Being a member never outlives the right on the beamline.
An administrator manages the listed channels, but reads a restricted one only as a member, which leaves a trace, and
does not see private conversations at all.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.principal import Principal
from app.auth.rights import BROADCAST, POST, READ
from app.models import Channel, Membership, Person, PersonRights
from app.problems import refuse

CLOSED = ("private", "direct", "group", "argus")
OPEN = ("public", "announcement", "feed")


@dataclass(frozen=True)
class Access:
    see: bool = False               # know that it exists
    read: bool = False
    post: bool = False              # a new message
    reply: bool = False             # in a thread
    moderate: bool = False          # delete other people's messages
    manage: bool = False            # name, members, archive


NONE = Access()


def access(p: Principal, channel: Channel, member: Optional[Membership]) -> Access:
    if p.service is not None:
        return _service(p, channel)
    if not p.can(READ, channel.scope):
        return NONE
    live = channel.archived_at is None
    role = member.role if member else None
    if channel.kind in CLOSED:
        if member is None:
            return NONE
        return Access(see=True, read=True, post=live, reply=live, moderate=channel.kind == "private" and role in ("moderator", "owner"),
                      manage=channel.kind != "direct" and role == "owner")
    writes = live and p.can(POST, channel.scope)
    manage = role == "owner" or p.is_admin
    moderate = manage or role == "moderator"
    if channel.kind == "restricted":
        inside = member is not None
        return Access(see=True, read=inside, post=inside and writes, reply=inside and writes, moderate=moderate and inside, manage=manage)
    if channel.kind == "public":
        return Access(see=True, read=True, post=writes, reply=writes, moderate=moderate, manage=manage)
    if channel.kind == "announcement":
        publisher = role in ("publisher", "moderator", "owner") or p.can(BROADCAST, channel.scope)
        return Access(see=True, read=True, post=live and publisher, moderate=moderate, manage=manage)
    if channel.kind == "feed":
        return Access(see=True, read=True, reply=writes, moderate=moderate, manage=manage)
    return NONE


def _service(p: Principal, channel: Channel) -> Access:
    """A service writes where its token says, and reads nothing."""
    g = p.service
    named = channel.id in g.channel_ids
    if channel.archived_at or not (named or (channel.kind not in CLOSED + ("restricted",) and channel.scope in g.scopes)):
        return NONE
    return Access(see=True, post=True, reply=True)


def membership(db: Session, channel_id: str, person_id: str) -> Optional[Membership]:
    return db.get(Membership, (channel_id, person_id))


def channel_for(db: Session, p: Principal, channel_id: str, need: str = "read", lock: bool = False) -> tuple[Channel, Optional[Membership], Access]:
    """The channel, when `p` may `need` it. One that they may not know of is "not found", like one that does not exist."""
    q = select(Channel).where(Channel.id == channel_id)
    channel = db.scalar(q.with_for_update().execution_options(populate_existing=True) if lock else q)
    member = membership(db, channel_id, p.person_id) if channel else None
    a = access(p, channel, member) if channel else NONE
    if not a.see:
        raise refuse(404, "There is no such channel, or you cannot see it")
    if not getattr(a, need):
        if channel.archived_at and need in ("post", "reply"):
            raise refuse(403, "This channel is archived: it can only be read", code="archived")
        raise refuse(403, {"read": "Only its members read this channel", "post": "You cannot write in this channel",
                           "reply": "You cannot reply in this channel", "manage": "Only an owner of the channel can do this",
                           "moderate": "Only a moderator of the channel can do this"}[need])
    return channel, member, a


def channels_of(db: Session, p: Principal, need: str = "read") -> list[tuple[Channel, Optional[Membership], Access]]:
    """Every channel `p` may see or read. The query only leaves out what `access` would refuse for sure."""
    mine = {m.channel_id: m for m in db.scalars(select(Membership).where(Membership.person_id == p.person_id))}
    q = select(Channel).where(Channel.kind.not_in(CLOSED) | Channel.id.in_(list(mine)))
    out = []
    for channel in db.scalars(q.order_by(Channel.name)):
        a = access(p, channel, mine.get(channel.id))
        if getattr(a, need):
            out.append((channel, mine.get(channel.id), a))
    return out


def expected_readers(db: Session, channel: Channel, among: Optional[Iterable[str]] = None) -> set[str]:
    """The people who can read the channel as far as is known from when they were last here: whom to notify, whom a mention
    reaches, from whom an acknowledgement is expected. Never a reason to show anything to anybody."""
    # `r.scopes` is empty for an administrator without a beamline, who reads the open channels all the same.
    q = select(PersonRights.person_id, PersonRights.scopes, PersonRights.is_admin).join(Person, Person.id == PersonRights.person_id)
    q = q.where(Person.merged_into.is_(None))
    if channel.kind not in OPEN:
        q = q.join(Membership, (Membership.person_id == PersonRights.person_id) & (Membership.channel_id == channel.id))
    if among is not None:
        q = q.where(PersonRights.person_id.in_(list(among)))
    return {pid for pid, scopes, is_admin in db.execute(q) if is_admin or (channel.scope in scopes if channel.scope else scopes)}
