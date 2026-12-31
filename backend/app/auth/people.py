"""Accounts and the people behind them.

The dashboards and ARGUS Field sign in with different providers, so somebody has two accounts. They are one person here
when both providers vouch for the same e-mail address, or when the person says so with a code made in one account and
entered in the other. An address nobody vouches for joins nothing.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from fnmatch import fnmatch
from typing import Optional

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.config import Provider
from app.models import (Attachment, Broadcast, BroadcastReceipt, Channel, Identity, LinkCode, Membership, Mention, Message,
                        Notification, Person, PersonRights, Reaction, ServiceToken, now)

CODE_MINUTES = 10


def verified_email(provider: Provider, claims: dict) -> Optional[str]:
    email = str(claims.get("email") or "").strip()
    if "@" not in email:
        return None
    domain = email.rsplit("@", 1)[1].lower()
    if claims.get("email_verified") is True or any(fnmatch(domain, d) for d in provider.email_domains):
        return email
    return None


def _name(claims: dict) -> str:
    return str(claims.get("name") or claims.get("preferred_username") or claims.get("email") or "Somebody")[:120]


def person_for(db: Session, provider: Provider, claims: dict) -> Person:
    """The person of this account, made at their first sign-in. Commits."""
    subject = str(claims["sub"])
    identity = db.get(Identity, (provider.issuer, subject))
    email = verified_email(provider, claims)
    if identity is None:
        # Two first requests at once, or two accounts with one address: one after the other.
        for key in sorted({f"{provider.issuer}|{subject}", (email or "").lower()} - {""}):
            db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 7272))"), {"k": key})
        identity = db.get(Identity, (provider.issuer, subject), populate_existing=True)
    if identity is None:
        person = db.scalar(select(Person).where(func.lower(Person.email) == email.lower(), Person.email_verified,
                                                Person.kind == "human", Person.merged_into.is_(None))) if email else None
        how = "verified_email" if person else "first_sign_in"
        if person is None:
            person = Person(display_name=_name(claims), email=email or claims.get("email"), email_verified=bool(email))
            db.add(person)
            db.flush()
        db.add(Identity(issuer=provider.issuer, subject=subject, person_id=person.id, linked_by=how,
                        login=claims.get("preferred_username")))
    else:
        person = db.get(Person, identity.person_id)
        if person.display_name != _name(claims) and claims.get("name"):
            person.display_name = _name(claims)
        if email and not person.email_verified:
            person.email, person.email_verified = email, True
    person.last_seen_at = now()
    db.commit()
    return person


def make_code(db: Session, person_id: str) -> tuple[str, int]:
    """A code to enter in the person's other account; the one before it no longer works."""
    code = "-".join("".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(4)) for _ in range(3))
    db.execute(delete(LinkCode).where((LinkCode.person_id == person_id) | (LinkCode.expires_at < now())))
    db.add(LinkCode(code_hash=_hash(code), person_id=person_id, expires_at=now() + timedelta(minutes=CODE_MINUTES)))
    return code, CODE_MINUTES * 60


def _hash(code: str) -> str:
    return hashlib.sha256("".join(code.upper().split()).encode()).hexdigest()


def use_code(db: Session, person_id: str, code: str) -> Optional[str]:
    """Join the account in use to the person who made the code: their id, or None when the code is not valid."""
    row = db.scalar(select(LinkCode).where(LinkCode.code_hash == _hash(code), LinkCode.expires_at > now()).with_for_update())
    if row is None:
        return None
    into = row.person_id
    db.delete(row)
    if into != person_id:
        join(db, person_id, into)
    return into


def join(db: Session, source: str, into: str) -> None:
    """Everything of `source` becomes `into`'s. The audit log keeps who it was then."""
    db.execute(text("select id from persons where id in (:a, :b) order by id for update"), {"a": source, "b": into})
    rank = {"member": 0, "publisher": 1, "moderator": 2, "owner": 3}
    mine = {m.channel_id: m for m in db.scalars(select(Membership).where(Membership.person_id == into))}
    for m in list(db.scalars(select(Membership).where(Membership.person_id == source))):
        other = mine.get(m.channel_id)
        if other is None:
            db.execute(update(Membership).where(Membership.channel_id == m.channel_id, Membership.person_id == source)
                       .values(person_id=into).execution_options(synchronize_session=False))
            db.expunge(m)
            continue
        other.role = max(other.role, m.role, key=rank.__getitem__)
        other.visible_from_seq = min(other.visible_from_seq, m.visible_from_seq)
        other.last_read_seq = max(other.last_read_seq, m.last_read_seq)
        other.last_delivered_seq = max(other.last_delivered_seq, m.last_delivered_seq)
        other.favorite = other.favorite or m.favorite
        db.delete(m)
    db.flush()
    # Where both did the same thing once is enough.
    for table, key in ((Reaction, "message_id, emoji"), (Mention, "message_id"), (BroadcastReceipt, "broadcast_id"),
                       (Notification, "message_id"), (PersonRights, "issuer")):
        t = table.__tablename__
        db.execute(text(f"delete from {t} s where s.person_id = :s and ({key}) in "
                        f"(select {key} from {t} where person_id = :i)"), {"s": source, "i": into})
        db.execute(update(table).where(table.person_id == source).values(person_id=into)
                   .execution_options(synchronize_session=False))
    for column in (Message.author_id, Attachment.uploaded_by, Broadcast.author_id, Channel.created_by, Identity.person_id,
                   ServiceToken.created_by):
        db.execute(update(column.class_).where(column == source).values({column.key: into})
                   .execution_options(synchronize_session=False))
    _rekey_direct(db, source, into)
    gone, kept = db.get(Person, source), db.get(Person, into)
    if gone.email_verified and not kept.email_verified:
        kept.email, kept.email_verified = gone.email, True
    gone.merged_into, gone.email_verified = into, False
    db.flush()


def _rekey_direct(db: Session, source: str, into: str) -> None:
    """One direct conversation for two people: of two with the same person the older name wins, the other stays readable."""
    for channel in db.scalars(select(Channel).where(Channel.direct_key.like(f"%{source}%"))):
        key = direct_key(*(into if p == source else p for p in channel.direct_key.split("|")))
        channel.direct_key = None
        db.flush()
        if not db.scalar(select(Channel.id).where(Channel.direct_key == key)):
            channel.direct_key = key
            db.flush()


def direct_key(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))
