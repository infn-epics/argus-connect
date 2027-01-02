import base64
import json
import uuid
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import and_, literal, or_, select, tuple_
from sqlalchemy.orm import Session

from app import views
from app.access import channel_for, channels_of
from app.argus import ask
from app.auth.principal import Principal, current, person
from app.config import settings
from app.db import get_db
from app.messages import service
from app.messages.service import Draft, Filters
from app.models import Attachment, Membership, Message, MessageRevision
from app.problems import refuse
from app.ratelimit import take, writes
from app.schemas import AttachmentOut, Id, MessageIn, MessageOut, MessagePage, MessagePatch, RevisionOut, TimelinePage
from app.storage import TooLarge, clean_name, media_type, store

router = APIRouter(prefix="/v1", tags=["messages"])


def filters(type: Annotated[list[str], Query(description="A type, or its first word: `alarm`")] = [],
            severity: Annotated[list[str], Query()] = [], author: Optional[Id] = None, source: Optional[str] = None,
            entity: Annotated[Optional[str], Query(description="A Knowledge Hub uid the message refers to")] = None,
            since: Optional[datetime] = None, until: Optional[datetime] = None,
            q: Annotated[Optional[str], Query(max_length=200, description="Words, or how they begin")] = None) -> Filters:
    return Filters(type=type, severity=severity, author=author, source=source, entity=entity, since=since, until=until, q=q)


@router.post("/channels/{channel_id}/messages", response_model=MessageOut, status_code=201)
def post(channel_id: Id, body: MessageIn, response: Response, p: Principal = Depends(current), db: Session = Depends(get_db)):
    """Write a message. Sent again with the same `client_id` (or, by a service, the same event) it answers 200 with the
    message there is, and nothing is written twice."""
    writes(p.person_id)
    m, new = service.post(db, p, channel_id, Draft(
        type=body.type, schema_version=body.schema_version, text=body.text, payload=body.payload, client_id=body.client_id, severity=body.severity,
        priority=body.priority, refs=[r.model_dump(exclude_none=True) for r in body.refs], attachments=body.attachments, mentions=body.mentions,
        thread_id=body.thread_id, reply_to=body.reply_to, actions=[a.model_dump(exclude_none=True) for a in body.actions],
        source=body.source.name if body.source else None, event_id=body.source.event_id if body.source else None,
        correlation_id=body.source.correlation_id if body.source else None))
    if new:
        ask.asked(db, p, m)
    db.commit()
    if not new:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return views.messages(db, [m])[0]


@router.get("/channels/{channel_id}/messages", response_model=MessagePage)
def history(channel_id: Id, before: Annotated[Optional[int], Query(description="Messages with a lower seq")] = None,
            after: Annotated[Optional[int], Query(description="Messages with a higher seq")] = None,
            around: Annotated[Optional[Id], Query(description="The page a message is in, to open it from a link")] = None,
            thread: Optional[Id] = None, limit: int = Query(50, ge=1, le=200), f: Filters = Depends(filters),
            p: Principal = Depends(person), db: Session = Depends(get_db)):
    """A page of the conversation, the last one by default. Replies are in their thread, not here."""
    c, m, _ = channel_for(db, p, channel_id)
    q = f.apply(select(Message).where(Message.channel_id == c.id, Message.seq > (m.visible_from_seq if m else 0)))
    if thread:
        q = q.where(or_(Message.id == thread, Message.thread_id == thread))
    elif not f.q:
        q = q.where(Message.thread_id.is_(None))
    if around:
        target = db.get(Message, around)
        if target is None or target.channel_id != c.id:
            raise refuse(404, "There is no such message")
        seq = (db.get(Message, target.thread_id) if target.thread_id else target).seq
        older = list(db.scalars(q.where(Message.seq <= seq).order_by(Message.seq.desc()).limit(limit // 2 + 1)))
        newer = list(db.scalars(q.where(Message.seq > seq).order_by(Message.seq).limit(limit // 2)))
        return MessagePage(messages=views.messages(db, older[::-1] + newer), more=len(older) > limit // 2)
    if after is not None:
        rows = list(db.scalars(q.where(Message.seq > after).order_by(Message.seq).limit(limit + 1)))
        return MessagePage(messages=views.messages(db, rows[:limit]), more=len(rows) > limit)
    if before is not None:
        q = q.where(Message.seq < before)
    rows = list(db.scalars(q.order_by(Message.seq.desc()).limit(limit + 1)))
    return MessagePage(messages=views.messages(db, rows[:limit][::-1]), more=len(rows) > limit)


@router.get("/timeline", response_model=TimelinePage)
def timeline(f: Filters = Depends(filters), channel: Annotated[list[Id], Query()] = [], scope: Optional[str] = None,
             cursor: Optional[str] = None, limit: int = Query(50, ge=1, le=200), p: Principal = Depends(person), db: Session = Depends(get_db)):
    """People, machine, alarms and ARGUS in one line, from every channel I can read; with `q`, a search."""
    ids = [c.id for c, _, _ in channels_of(db, p) if (not channel or c.id in channel) and (not scope or c.scope == scope.lower())]
    q = f.apply(select(Message).join(Membership, and_(Membership.channel_id == Message.channel_id, Membership.person_id == p.person_id), isouter=True)
                .where(Message.channel_id.in_(ids), or_(Membership.visible_from_seq.is_(None), Message.seq > Membership.visible_from_seq),
                       Message.deleted_at.is_(None)))
    if cursor:
        try:
            at, last = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            q = q.where(tuple_(Message.created_at, Message.id) < tuple_(literal(datetime.fromisoformat(at), Message.created_at.type),
                                                                        literal(str(uuid.UUID(last)), Message.id.type)))
        except (ValueError, TypeError, AttributeError) as e:
            raise refuse(422, "This is not a cursor of this list", field="cursor") from e
    rows = list(db.scalars(q.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit + 1)))
    page = rows[:limit]
    following = base64.urlsafe_b64encode(json.dumps([page[-1].created_at.isoformat(), page[-1].id]).encode()).decode() if len(rows) > limit else None
    return TimelinePage(messages=views.messages(db, page), next=following)


@router.get("/messages/{message_id}", response_model=MessageOut)
def get(message_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    m, *_ = service.find(db, p, message_id)
    return views.messages(db, [m])[0]


@router.patch("/messages/{message_id}", response_model=MessageOut)
def edit(message_id: Id, body: MessagePatch, p: Principal = Depends(person), db: Session = Depends(get_db)):
    writes(p.person_id)
    m = service.edit(db, p, message_id, body.text, body.revision)
    db.commit()
    return views.messages(db, [m])[0]


@router.delete("/messages/{message_id}", response_model=MessageOut)
def delete(message_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """The words and the files go; that there was a message, and who removed it, stays."""
    writes(p.person_id)
    m = service.delete(db, p, message_id)
    db.commit()
    return views.messages(db, [m])[0]


@router.get("/messages/{message_id}/revisions", response_model=list[RevisionOut])
def revisions(message_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """What it said before: for its author and the channel's moderators."""
    m, _, _, a = service.find(db, p, message_id)
    if m.author_id != p.person_id and not a.moderate:
        raise refuse(403, "Only its author or a moderator sees what it said before")
    return [RevisionOut(revision=r.revision, text=r.text, replaced_at=r.replaced_at, replaced_by=r.replaced_by)
            for r in db.scalars(select(MessageRevision).where(MessageRevision.message_id == m.id).order_by(MessageRevision.revision))]


@router.put("/messages/{message_id}/reactions/{emoji}", response_model=MessageOut)
def react(message_id: Id, emoji: str, p: Principal = Depends(person), db: Session = Depends(get_db)):
    writes(p.person_id)
    m = service.react(db, p, message_id, emoji, True)
    db.commit()
    return views.messages(db, [m])[0]


@router.delete("/messages/{message_id}/reactions/{emoji}", response_model=MessageOut)
def unreact(message_id: Id, emoji: str, p: Principal = Depends(person), db: Session = Depends(get_db)):
    writes(p.person_id)
    m = service.react(db, p, message_id, emoji, False)
    db.commit()
    return views.messages(db, [m])[0]


# ---- attachments

@router.post("/channels/{channel_id}/attachments", response_model=AttachmentOut, status_code=201)
def upload(channel_id: Id, file: UploadFile = File(), p: Principal = Depends(current), db: Session = Depends(get_db)):
    """A file for a message that is about to be sent. Until it is, only who uploaded it can read it, for a day."""
    c, _, a = channel_for(db, p, channel_id, "see")
    if not (a.post or a.reply):
        raise refuse(403, "You cannot write in this channel")
    if not take(f"up:{p.person_id}", 30, 15):
        raise refuse(429, "Too many files at once. Wait a minute.", headers={"Retry-After": "30"})
    db.rollback()                                    # the file may take long: hold no transaction meanwhile
    try:
        key, size, digest, head = store.save(file.file, settings.attachment_max_bytes)
    except TooLarge as e:
        raise refuse(413, f"The file is larger than {settings.attachment_max_bytes // (1024 * 1024)} MB", field="file") from e
    if size == 0:
        store.remove(key)
        raise refuse(422, "The file is empty", field="file")
    row = Attachment(channel_id=c.id, uploaded_by=p.person_id, name=clean_name(file.filename or ""), media_type=media_type(head), size=size,
                     sha256=digest, storage_key=key)
    try:
        db.add(row)
        db.commit()
    except Exception:
        store.remove(key)
        raise
    return AttachmentOut(id=row.id, name=row.name, media_type=row.media_type, size=row.size)


@router.get("/attachments/{attachment_id}", response_class=FileResponse)
def download(attachment_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """The file, for whoever may read its message now."""
    a = db.get(Attachment, attachment_id)
    missing = refuse(404, "There is no such file, or you cannot see it")
    if a is None:
        raise missing
    if a.message_id is None:
        if a.uploaded_by != p.person_id:
            raise missing
    else:
        m, *_ = service.find(db, p, a.message_id)
        if m.deleted_at:
            raise missing
    path = store.path(a.storage_key)
    if not path.is_file():
        raise refuse(410, "This file is no longer kept")
    return FileResponse(path, media_type=a.media_type, filename=a.name, content_disposition_type="attachment", headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "private, max-age=86400",
        "ETag": f'"{a.sha256}"'})


