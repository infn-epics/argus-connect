from datetime import datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import broadcasts, provision, views
from app.access import channels_of, expected_readers
from app.audit import audit
from app.auth import people
from app.auth.principal import Principal, person, signed_in
from app.config import settings
from app.db import get_db
from app.models import Channel, Connection, Identity, Membership, Message, Notification, Person, PersonRights, now
from app.problems import refuse
from app.ratelimit import take
from app.realtime.bus import publish
from app.schemas import (AccountOut, ChannelChanges, DirectoryPerson, LinkCodeOut, LinkIn, MeOut, NotificationPage, SyncIn, SyncOut)

router = APIRouter(prefix="/v1", tags=["me"])
ONLINE_SECONDS = 60
SYNC_LIMIT = 200


@router.get("/me", response_model=MeOut)
def me(p: Principal = Depends(signed_in), db: Session = Depends(get_db)):
    """Who I am here, and what I may do in each beamline with the account in use. Also for an account without a role."""
    row = db.get(Person, p.person_id)
    accounts = db.scalars(select(Identity).where(Identity.person_id == p.person_id).order_by(Identity.linked_at))
    return MeOut(id=row.id, name=row.display_name, email=row.email, is_admin=p.is_admin,
                 capabilities={s: sorted(c) for s, c in p.rights.by_scope.items()},
                 accounts=[AccountOut(issuer=i.issuer, label=settings.providers[i.issuer].label if i.issuer in settings.providers else i.issuer,
                                      login=i.login, linked_by=i.linked_by, linked_at=i.linked_at) for i in accounts])


@router.post("/me/link-code", response_model=LinkCodeOut)
def link_code(p: Principal = Depends(person), db: Session = Depends(get_db)):
    """A code to enter in my other account (the dashboard's, or ARGUS Field's), to be one person in both."""
    code, seconds = people.make_code(db, p.person_id)
    audit(db, p, "person.link_code", "person", p.person_id)
    db.commit()
    return LinkCodeOut(code=code, expires_in=seconds)


@router.post("/me/link", response_model=MeOut)
def link(body: LinkIn, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Join the account in use to the one the code was made in."""
    if not take(f"link:{p.person_id}", 5, 5):
        raise refuse(429, "Too many codes tried. Wait a minute.", headers={"Retry-After": "60"})
    into = people.use_code(db, p.person_id, body.code)
    if into is None:
        raise refuse(422, "This code is not valid or has expired", field="code")
    audit(db, p, "person.link", "person", into, joined=p.person_id)
    publish(db, "people")
    db.commit()
    # The caller's principal is of the person that was: the next request resolves the account again.
    return me(Principal(person_id=into, name=p.name, account=p.account, rights=p.rights, issuer=p.issuer), db)


@router.get("/people", response_model=list[DirectoryPerson])
def directory(q: str = Query("", max_length=100), channel_id: Optional[str] = None, online: bool = False,
              limit: int = Query(50, ge=1, le=200), p: Principal = Depends(person), db: Session = Depends(get_db)):
    """The people I can write to: those of my beamlines. With `channel_id`: those who can read that channel."""
    live = select(Connection.person_id).where(Connection.seen_at > now() - timedelta(seconds=ONLINE_SECONDS))
    rights = select(PersonRights.person_id, func.array_agg(func.array_to_string(PersonRights.scopes, ",")).label("scopes"))
    if not p.is_admin:
        rights = rights.where(PersonRights.scopes.overlap(list(p.rights.scopes)) | PersonRights.is_admin)
    rights = rights.group_by(PersonRights.person_id).subquery()
    query = (select(Person, rights.c.scopes, Person.id.in_(live).label("online")).join(rights, rights.c.person_id == Person.id)
             .where(Person.merged_into.is_(None), Person.kind == "human").order_by(func.lower(Person.display_name)))
    for word in q.split()[:5]:
        query = query.where(Person.display_name.icontains(word, autoescape=True))
    if online:
        query = query.where(Person.id.in_(live))
    if channel_id:
        channel = next((c for c, _, _ in channels_of(db, p) if c.id == channel_id), None)
        if channel is None:
            raise refuse(404, "There is no such channel, or you cannot see it")
        query = query.where(Person.id.in_(expected_readers(db, channel)))
    mine = set(settings.scopes if p.is_admin else p.rights.scopes)
    return [DirectoryPerson(id=x.id, name=x.display_name, kind=x.kind, online=on,
                            scopes=sorted({s for part in scopes for s in part.split(",")} & mine))
            for x, scopes, on in db.execute(query.limit(limit))]


@router.post("/sync", response_model=SyncOut)
def sync(body: SyncIn, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Everything a client needs when it starts or connects again: the channels, what changed in those it keeps, the
    announcements in force. Asking twice does no harm, and neither does a message that also arrives on the WebSocket."""
    provision.subscribe_by_default(db, p)
    found = channels_of(db, p, "see")
    readable = {c.id: (c, m) for c, m, a in found if a.read}
    changes, reached = [], []
    for channel_id, after in body.cursors.items():
        if channel_id not in readable:
            continue
        channel, member = readable[channel_id]
        if channel.last_seq < after:
            # Further than the channel has come: the database was restored from a backup. What is kept is of another history.
            changes.append(ChannelChanges(channel_id=channel_id, messages=[], complete=False))
            continue
        if channel.last_seq == after:
            continue
        rows = list(db.scalars(select(Message).where(Message.channel_id == channel_id, Message.change_seq > after,
                                                     Message.seq > (member.visible_from_seq if member else 0))
                               .order_by(Message.change_seq).limit(SYNC_LIMIT + 1)))
        complete = len(rows) <= SYNC_LIMIT and after >= channel.purged_seq
        changes.append(ChannelChanges(channel_id=channel_id, messages=views.messages(db, rows[:SYNC_LIMIT]) if complete else [], complete=complete))
        if member and member.last_delivered_seq < channel.last_seq:
            reached.append(channel_id)
    if reached:
        db.execute(update(Membership).where(Membership.person_id == p.person_id, Membership.channel_id.in_(reached),
                                            Membership.last_delivered_seq < select(Channel.last_seq).where(Channel.id == Membership.channel_id).scalar_subquery())
                   .values(last_delivered_seq=select(Channel.last_seq).where(Channel.id == Membership.channel_id).scalar_subquery())
                   .execution_options(synchronize_session=False))
        for channel_id in reached:
            publish(db, "receipt", c=channel_id, p=p.person_id)
        db.commit()
    unread = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.person_id == p.person_id, Notification.read_at.is_(None), Notification.channel_id.in_(list(readable))))
    return SyncOut(server_time=now(), channels=views.channels(db, p, found), changes=changes, removed=[c for c in body.cursors if c not in readable],
                   broadcasts=views.broadcasts(db, p.person_id, broadcasts.active(db, set(readable)), set(readable)), unread_notifications=unread or 0)


# ---- notifications

@router.get("/notifications", response_model=NotificationPage)
def notifications(unread: bool = False, before: Optional[datetime] = None, limit: int = Query(50, ge=1, le=200),
                  kind: Optional[Literal["mention", "direct", "thread", "broadcast", "message"]] = None,
                  p: Principal = Depends(person), db: Session = Depends(get_db)):
    """What I was told, newest first; only of the channels I can still read."""
    mine = (Notification.person_id == p.person_id, Notification.channel_id.in_(broadcasts.readable_ids(db, p)))
    q = select(Notification).where(*mine).order_by(Notification.created_at.desc()).limit(limit)
    if unread:
        q = q.where(Notification.read_at.is_(None))
    if before:
        q = q.where(Notification.created_at < before)
    if kind:
        q = q.where(Notification.kind == kind)
    count = db.scalar(select(func.count()).select_from(Notification).where(*mine, Notification.read_at.is_(None)))
    return NotificationPage(unread=count or 0, notifications=views.notifications(db, p.person_id, list(db.scalars(q))))


@router.post("/notifications/read", status_code=204)
def read_all(p: Principal = Depends(person), db: Session = Depends(get_db)):
    db.execute(update(Notification).where(Notification.person_id == p.person_id, Notification.read_at.is_(None)).values(read_at=now()))
    publish(db, "notifications_read", p=p.person_id)
    db.commit()


@router.post("/notifications/{notification_id}/read", status_code=204)
def read_one(notification_id: str, p: Principal = Depends(person), db: Session = Depends(get_db)):
    n = db.scalar(select(Notification).where(Notification.id == notification_id, Notification.person_id == p.person_id))
    if n is None:
        raise refuse(404, "There is no such notification")
    if n.read_at is None:
        n.read_at = now()
        publish(db, "notifications_read", p=p.person_id)
        db.commit()


