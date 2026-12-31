import re
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import provision, views
from app.access import CLOSED, channel_for, channels_of, expected_readers, membership
from app.audit import audit
from app.auth.people import direct_key
from app.auth.principal import Principal, person
from app.auth.rights import BROADCAST, POST
from app.db import get_db
from app.models import Channel, Membership, Notification, Person, now
from app.problems import refuse
from app.ratelimit import writes
from app.realtime.bus import publish
from app.schemas import (ChannelIn, ChannelOut, ChannelPatch, ConversationIn, Id, MemberIn, MemberOut, MyChannelPatch, PersonOut, ReadIn,
                         ReceiptOut)

router = APIRouter(prefix="/v1", tags=["channels"])


@router.get("/channels", response_model=list[ChannelOut])
def list_channels(entity: Optional[str] = Query(None, description="Only those about this Knowledge Hub record, by uid"),
                  p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Every channel I can see. Those in my list have `me.subscribed`."""
    provision.subscribe_by_default(db, p)
    found = [x for x in channels_of(db, p, "see") if not entity or (x[2].read and (x[0].entity or {}).get("uid") == entity)]
    return views.channels(db, p, found)


@router.post("/channels", response_model=ChannelOut, status_code=201)
def create(body: ChannelIn, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """A channel of a beamline, or of the facility. Whoever makes it owns it."""
    writes(p.person_id)
    scope = body.scope.lower() if body.scope else None
    if not p.can(POST, scope):
        raise refuse(403, "You cannot make a channel there", field="scope")
    if body.kind == "announcement" and not p.can(BROADCAST, scope):
        raise refuse(403, "Only who may announce there makes an announcement channel", field="kind")
    if body.kind == "feed" and not p.is_admin:
        raise refuse(403, "Only an administrator makes a feed", field="kind")
    c = Channel(kind=body.kind, name=body.name, topic=body.topic.strip(), scope=scope, created_by=p.person_id,
                entity=body.entity.model_dump(exclude_none=True) if body.entity else None, slug=_slug(db, body.name, scope) if body.kind not in CLOSED else None)
    db.add(c)
    db.flush()
    m = Membership(channel_id=c.id, person_id=p.person_id, role="owner")
    db.add(m)
    audit(db, p, "channel.create", "channel", c.id, c.id, kind=c.kind, scope=scope)
    publish(db, "channel", c=c.id)
    db.commit()
    return views.channel(db, p, c, m)


def _slug(db: Session, name: str, scope: Optional[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "channel"
    if scope and not base.startswith(scope):
        base = f"{scope}-{base}"
    taken = set(db.scalars(select(Channel.slug).where(Channel.slug.startswith(base, autoescape=True))))
    return next(s for s in (base, *(f"{base}-{i}" for i in range(2, 10000))) if s not in taken)


@router.post("/conversations", response_model=ChannelOut)
def converse(body: ConversationIn, response: Response, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """A private conversation: with one person the one there is, with more a new group."""
    writes(p.person_id)
    others = list(dict.fromkeys(i for i in body.people if i != p.person_id))
    if not others:
        raise refuse(422, "Choose somebody to write to", field="people")
    _reachable(db, p, others)
    if len(others) == 1 and not body.name.strip():
        key = direct_key(p.person_id, others[0])
        c = db.scalar(select(Channel).where(Channel.direct_key == key))
        if c is None:
            c = Channel(kind="direct", direct_key=key, created_by=p.person_id)
            db.add(c)
            try:
                db.flush()
            except IntegrityError:          # the other person began it at the same moment
                db.rollback()
                c = db.scalar(select(Channel).where(Channel.direct_key == key))
            else:
                db.add_all(Membership(channel_id=c.id, person_id=i, notify="all") for i in (p.person_id, others[0]))
                publish(db, "channel", c=c.id)
                db.commit()
                response.status_code = 201
        return views.channel(db, p, c, membership(db, c.id, p.person_id))
    c = Channel(kind="group", name=body.name.strip(), created_by=p.person_id)
    db.add(c)
    db.flush()
    db.add_all([Membership(channel_id=c.id, person_id=p.person_id, role="owner", notify="all"),
                *(Membership(channel_id=c.id, person_id=i, notify="all") for i in others)])
    audit(db, p, "channel.create", "channel", c.id, c.id, kind="group", people=len(others) + 1)
    publish(db, "channel", c=c.id)
    db.commit()
    response.status_code = 201
    return views.channel(db, p, c, membership(db, c.id, p.person_id))


def _reachable(db: Session, p: Principal, ids: list[str]) -> None:
    """Only people of one's own beamlines, as the directory shows them: this must not tell who else exists."""
    facility = Channel(kind="public", scope=None)
    known = set(expected_readers(db, facility, ids))
    if not p.is_admin:
        mine = set()
        for s in p.rights.scopes:
            mine |= expected_readers(db, Channel(kind="public", scope=s), ids)
        known &= mine
    if set(ids) - known:
        raise refuse(422, "One of these people is not in your beamlines", field="people")


@router.get("/channels/{channel_id}", response_model=ChannelOut)
def get(channel_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    c, m, _ = channel_for(db, p, channel_id, "see")
    return views.channel(db, p, c, m)


@router.patch("/channels/{channel_id}", response_model=ChannelOut)
def change(channel_id: Id, body: ChannelPatch, p: Principal = Depends(person), db: Session = Depends(get_db)):
    writes(p.person_id)
    c, m, _ = channel_for(db, p, channel_id, "manage", lock=True)
    asked = body.model_dump(exclude_unset=True)
    if "retention_days" in asked and not p.is_admin:
        raise refuse(403, "Only an administrator changes how long messages are kept", field="retention_days")
    if asked.get("archived") and c.external_key:
        raise refuse(409, "This channel is made by the system and stays", field="archived")
    if body.name:
        c.name = body.name
    if body.topic is not None:
        c.topic = body.topic.strip()
    if "entity" in asked:
        c.entity = body.entity.model_dump(exclude_none=True) if body.entity else None
    if "archived" in asked:
        c.archived_at = (c.archived_at or now()) if body.archived else None
    if "retention_days" in asked:
        c.retention_days = body.retention_days
    audit(db, p, "channel.change", "channel", c.id, c.id, fields=sorted(asked))
    publish(db, "channel", c=c.id)
    db.commit()
    return views.channel(db, p, c, m)


# ---- my own settings

@router.put("/channels/{channel_id}/me", response_model=ChannelOut)
def mine(channel_id: Id, body: MyChannelPatch, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Follow or leave an open channel, mark it, choose what to be told."""
    c, m, _ = channel_for(db, p, channel_id)
    if m is None:
        m = Membership(channel_id=c.id, person_id=p.person_id, last_read_seq=c.last_seq, last_delivered_seq=c.last_seq, subscribed=False)
        db.add(m)
        m.subscribed = body.subscribed if body.subscribed is not None else True
    asked = body.model_dump(exclude_unset=True)
    if asked.get("subscribed") is False and c.kind in CLOSED + ("restricted",):
        raise refuse(409, "Leave this channel instead: DELETE /v1/channels/{id}/members/{me}", code="leave")
    for k, v in asked.items():
        if v is not None or k == "muted_until":
            setattr(m, k, v)
    db.flush()
    publish(db, "member", c=c.id, p=p.person_id)
    db.commit()
    return views.channel(db, p, c, m)


@router.put("/channels/{channel_id}/read", response_model=ReceiptOut)
def read(channel_id: Id, body: ReadIn, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """I have read up to `seq`. It only goes forward, whichever device says it, and acknowledges nothing."""
    c, m, _ = channel_for(db, p, channel_id)
    if m is None:
        return ReceiptOut(person_id=p.person_id, delivered_seq=0, read_seq=0)
    seq = min(body.seq, c.last_seq)
    row = db.execute(update(Membership).where(Membership.channel_id == c.id, Membership.person_id == p.person_id, Membership.last_read_seq < seq)
                     .values(last_read_seq=seq, last_delivered_seq=func.greatest(Membership.last_delivered_seq, seq))
                     .execution_options(synchronize_session=False)).rowcount
    seen = db.execute(update(Notification).where(Notification.person_id == p.person_id, Notification.channel_id == c.id, Notification.read_at.is_(None),
                                                 Notification.kind != "broadcast").values(read_at=now())).rowcount
    if row:
        publish(db, "receipt", c=c.id, p=p.person_id)
    if seen:
        publish(db, "notifications_read", p=p.person_id)
    db.commit()
    db.refresh(m)
    return ReceiptOut(person_id=p.person_id, delivered_seq=m.last_delivered_seq, read_seq=m.last_read_seq)


@router.get("/channels/{channel_id}/receipts", response_model=list[ReceiptOut])
def receipts(channel_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """How far each member of a private conversation has received and read. Open channels do not tell who reads them."""
    c, _, _ = channel_for(db, p, channel_id)
    if c.kind not in CLOSED:
        raise refuse(409, "Only private conversations have read receipts")
    return [ReceiptOut(person_id=m.person_id, delivered_seq=m.last_delivered_seq, read_seq=m.last_read_seq)
            for m in db.scalars(select(Membership).where(Membership.channel_id == c.id))]


# ---- members

@router.get("/channels/{channel_id}/members", response_model=list[MemberOut])
def members(channel_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    c, _, _ = channel_for(db, p, channel_id)
    q = select(Membership, Person).join(Person, Person.id == Membership.person_id).where(Membership.channel_id == c.id).order_by(func.lower(Person.display_name))
    return [MemberOut(person=PersonOut(id=x.id, name=x.display_name, kind=x.kind), role=m.role, joined_at=m.joined_at) for m, x in db.execute(q)]


@router.put("/channels/{channel_id}/members/{person_id}", response_model=MemberOut)
def put_member(channel_id: Id, person_id: Id, body: MemberIn, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Add somebody, or change what they are in the channel."""
    writes(p.person_id)
    c, _, _ = channel_for(db, p, channel_id, "manage", lock=True)
    if c.kind == "direct":
        raise refuse(409, "A direct conversation stays between two: start a group")
    m = membership(db, c.id, person_id)
    who = db.get(Person, person_id)
    if m is None:
        # An administrator may add themselves to a restricted channel: that is how they read it, and it is on record.
        if person_id != p.person_id:
            _reachable(db, p, [person_id])
        if who is None or not (c.scope is None or person_id in expected_readers(db, Channel(kind="public", scope=c.scope), [person_id])):
            raise refuse(422, "This person has no right on the channel's beamline", field="person_id")
        # What a group said before somebody came was not said to them.
        m = Membership(channel_id=c.id, person_id=person_id, role=body.role, last_read_seq=c.last_seq, last_delivered_seq=c.last_seq,
                       visible_from_seq=c.last_seq if c.kind == "group" else 0, notify="all" if c.kind == "group" else "mentions")
        db.add(m)
        audit(db, p, "member.add", "person", person_id, c.id, role=body.role)
    elif m.role != body.role:
        if m.role == "owner":
            _another_owner(db, c, person_id)
        audit(db, p, "member.role", "person", person_id, c.id, role=body.role, before=m.role)
        m.role = body.role
    db.flush()
    publish(db, "member", c=c.id, p=person_id)
    db.commit()
    return MemberOut(person=PersonOut(id=who.id, name=who.display_name, kind=who.kind), role=m.role, joined_at=m.joined_at)


@router.delete("/channels/{channel_id}/members/{person_id}", status_code=204)
def remove_member(channel_id: Id, person_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Leave, or remove somebody."""
    c, _, a = channel_for(db, p, channel_id, "see", lock=True)
    if person_id != p.person_id and not a.manage:
        raise refuse(403, "Only an owner of the channel can do this")
    if c.kind == "direct":
        raise refuse(409, "A direct conversation cannot be left: mute it instead")
    m = membership(db, c.id, person_id)
    if m is None:
        raise refuse(404, "This person is not in the channel")
    if m.role == "owner":
        _another_owner(db, c, person_id)
    db.execute(delete(Membership).where(Membership.channel_id == c.id, Membership.person_id == person_id))
    if c.kind == "group" and not db.scalar(select(func.count()).select_from(Membership).where(Membership.channel_id == c.id)):
        c.archived_at = now()
    audit(db, p, "member.remove", "person", person_id, c.id, left=person_id == p.person_id)
    publish(db, "member", c=c.id, p=person_id)
    db.commit()


def _another_owner(db: Session, c: Channel, person_id: str) -> None:
    others = db.execute(select(Membership.person_id, Membership.role).where(Membership.channel_id == c.id, Membership.person_id != person_id)).all()
    if others and not any(role == "owner" for _, role in others):
        raise refuse(409, "Make somebody else an owner first", code="last_owner")
