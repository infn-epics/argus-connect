"""`@argus` in a message: the answer is written in its thread, by whichever replica is free (app/argus/worker.py).

Here is the part that the database sees. The answer is there from the beginning, empty and `writing`, so everybody in the
channel knows that it is coming; a row of `argus_questions` says that somebody still has to write it. What ARGUS is given:

* the message that names it and, when that is in a thread, the thread. Never the rest of the conversation.
* the tools of one beamline: the channel's, or the only one that everybody in a private conversation has. So an answer
  holds nothing that one of its readers may not see. Without such a beamline it has the documents only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional, Sequence

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.access import CLOSED, membership
from app.audit import audit
from app.auth.principal import Principal, ServiceGrant
from app.auth.rights import ASK
from app.config import settings
from app.db import SessionLocal
from app.messages.service import _notify, changed, next_seq
from app.messages.types import check
from app.metrics import ARGUS, MESSAGES
from app.models import ArgusQuestion, Channel, Membership, Message, Person, PersonRights, now
from app.ratelimit import take
from app.realtime.bus import publish

# One ARGUS, the same after a restore.
ARGUS_ID = "00000000-0000-4000-8000-0000000a7905"
ME = Principal(person_id=ARGUS_ID, name="ARGUS", account="argus", service=ServiceGrant("argus"))
# Not in an address (`shift@argus.example`), nor at the beginning of a longer name (`@argus-mcp`).
NAME = re.compile(r"(?<![\w@./-])@argus(?![\w-]|\.\w)", re.IGNORECASE)
LEASE = timedelta(seconds=60)
ATTEMPTS = 2
THREAD_MESSAGES, THREAD_CHARS, ONE_CHARS = 20, 12000, 2000


def exist(db: Session) -> None:
    db.execute(insert(Person).values(id=ARGUS_ID, kind="argus", display_name="ARGUS", email_verified=False, created_at=now()).on_conflict_do_nothing())


def asked(db: Session, p: Principal, m: Message) -> None:
    """After a person's message was written and before the commit, while the channel is locked."""
    if settings.argus is None or p.service is not None or not m.type.startswith("chat.") or not NAME.search(m.text):
        return
    channel = db.get(Channel, m.channel_id)
    scope = _scope(db, channel)
    if not p.can(ASK, scope):
        refusal = "You cannot ask ARGUS here: your account does not have the role for it (argus.use). An administrator can give it."
    elif not take(f"argus:{p.person_id}", settings.argus.per_minute, settings.argus.per_minute):
        refusal = "Too many questions at once. Ask again in a minute."
    else:
        refusal = ""
    exist(db)
    answer = _begin(db, channel, m, refusal)
    audit(db, p, "argus.ask", "message", m.id, channel.id, scope=scope, refused=bool(refusal))
    if refusal:
        ARGUS.labels(state="refused").inc()
        return
    db.add(ArgusQuestion(answer_id=answer.id, question_id=m.id, person_id=p.person_id, scope=scope))
    db.flush()
    publish(db, "argus")


def _scope(db: Session, channel: Channel) -> Optional[str]:
    if channel.scope or channel.kind not in CLOSED:
        return channel.scope
    have: dict[str, set[str]] = {pid: set() for pid in db.scalars(select(Membership.person_id).where(Membership.channel_id == channel.id))}
    for pid, scopes in db.execute(select(PersonRights.person_id, PersonRights.scopes).where(PersonRights.person_id.in_(list(have)))):
        have[pid] |= set(scopes)
    common = set.intersection(*have.values()) if have else set()
    return common.pop() if len(common) == 1 else None


def _begin(db: Session, channel: Channel, question: Message, refusal: str) -> Message:
    root = db.get(Message, question.thread_id) if question.thread_id else question
    seq = next_seq(channel)
    a = Message(channel_id=channel.id, seq=seq, change_seq=seq, type="argus.response", schema_version=1, author_id=ARGUS_ID, text=refusal,
                payload=check("argus.response", 1, {"question_id": question.id, "state": "failed" if refusal else "writing"}),
                refs=[], actions=[], thread_id=root.id)
    db.add(a)
    a.created_at = now()
    db.flush()
    publish(db, "message", c=channel.id, m=a.id, s=seq)
    root.reply_count += 1
    root.last_reply_at = a.created_at
    changed(db, channel, root)
    MESSAGES.labels(type=a.type).inc()
    return a


# ------------------------------------------------------------------------------------------------ for the worker

@dataclass(frozen=True)
class Turn:
    who: str                    # ARGUS, or "Colleague 1": the model does not need to know who
    text: str
    at: str


@dataclass(frozen=True)
class Job:
    answer_id: str
    channel: str                # as it is called, for the model
    scope: Optional[str]
    question: str
    thread: Sequence[Turn] = ()
    files: bool = False


def claim() -> Optional[Job]:
    """The next question nobody is answering: a new one, or one whose replica stopped without a word."""
    with SessionLocal() as db:
        q = db.scalar(select(ArgusQuestion).where(or_(ArgusQuestion.lease_until.is_(None), ArgusQuestion.lease_until < now()))
                      .order_by(ArgusQuestion.created_at).limit(1).with_for_update(skip_locked=True))
        if q is None:
            return None
        if q.attempts >= ATTEMPTS:
            answer_id = q.answer_id
            db.rollback()
            say(answer_id, "I was interrupted while answering. Ask me again.", "failed")
            return claim()
        q.attempts += 1
        q.lease_until = now() + LEASE
        job = _job(db, q)
        db.commit()
        return job


def _job(db: Session, q: ArgusQuestion) -> Job:
    question = db.get(Message, q.question_id)
    channel = db.get(Channel, question.channel_id)
    member = membership(db, channel.id, q.person_id)
    seen = Message.seq > (member.visible_from_seq if member else 0)
    related = [Message.id == question.reply_to] if question.reply_to else []
    if question.thread_id:
        related += [Message.id == question.thread_id, Message.thread_id == question.thread_id]
    before = list(db.scalars(select(Message).where(
        Message.channel_id == channel.id, or_(*related), seen, Message.seq < question.seq, Message.deleted_at.is_(None), Message.text != "")
        .order_by(Message.seq.desc()).limit(THREAD_MESSAGES))) if related else []
    names, thread, room = {}, [], THREAD_CHARS
    for m in reversed(before):
        who = "ARGUS" if m.author_id == ARGUS_ID else names.setdefault(m.author_id, f"Colleague {len(names) + 1}")
        thread.append(Turn(who, m.text[:ONE_CHARS], m.created_at.isoformat(timespec="seconds")))
    while thread and sum(len(t.text) for t in thread) > room:
        thread.pop(1 if len(thread) > 1 else 0)         # the first says what the thread is about
    return Job(answer_id=q.answer_id, channel=channel.name or "a private conversation", scope=q.scope, question=question.text,
               thread=thread, files=question.type == "chat.attachment")


def say(answer_id: str, text: str, state: str = "writing", sources: Sequence[dict] = (), model: Optional[str] = None) -> bool:
    """Write what there is of the answer. False when nobody wants it any more: the question or the answer was deleted."""
    with SessionLocal() as db:
        where = db.scalar(select(Message.channel_id).where(Message.id == answer_id))
        if where is None:
            return False
        channel = db.scalar(select(Channel).where(Channel.id == where).with_for_update().execution_options(populate_existing=True))
        m, q = db.get(Message, answer_id), db.get(ArgusQuestion, answer_id)
        if m is None or q is None:
            return False
        if m.deleted_at:
            db.delete(q)
            db.commit()
            return False
        question = db.get(Message, q.question_id)
        wanted = not question.deleted_at
        if not wanted:
            state = "stopped"
        m.text = text[:settings.message_max_chars]
        m.payload = check("argus.response", 1, {"question_id": q.question_id, "state": state, "sources": list(sources)[:50], "model": model})
        if state == "writing":
            q.lease_until = now() + LEASE
        else:
            db.delete(q)
            if wanted:
                _notify(db, ME, channel, m, db.get(Message, m.thread_id), set())
        changed(db, channel, m)
        db.commit()
        return wanted


def renew(answer_id: str) -> None:
    """It is taking long, and somebody is still at it."""
    with SessionLocal() as db:
        q = db.get(ArgusQuestion, answer_id, with_for_update=True)
        if q is not None:
            q.lease_until = now() + LEASE
        db.commit()


def give_back(answer_id: str) -> None:
    """This replica is stopping: another one begins again, at once."""
    with SessionLocal() as db:
        q = db.get(ArgusQuestion, answer_id, with_for_update=True)
        if q is not None:
            q.lease_until, q.attempts = None, max(0, q.attempts - 1)
            publish(db, "argus")
        db.commit()


def waiting() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(ArgusQuestion)) or 0


def forget(db: Session) -> None:
    """Questions of an installation whose ARGUS was turned off: nobody will answer them."""
    left = list(db.scalars(select(ArgusQuestion.answer_id)))
    db.execute(delete(ArgusQuestion))
    for answer_id in left:
        m = db.get(Message, answer_id)
        channel = db.scalar(select(Channel).where(Channel.id == m.channel_id).with_for_update().execution_options(populate_existing=True))
        m.text, m.payload = "ARGUS is not available here any more.", {**m.payload, "state": "failed"}
        changed(db, channel, m)
