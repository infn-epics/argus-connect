"""The channels every installation starts with: a discussion and the announcements for each beamline, and the same for the
whole facility. Run after the migrations (`python -m app.provision`); running it again changes nothing, and a channel
somebody renamed keeps its new name, because it is found by its key."""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.access import channels_of
from app.auth.principal import Principal
from app.config import settings
from app.db import SessionLocal
from app.models import Channel, Membership, new_id, now

log = logging.getLogger("connect.provision")


def wanted() -> list[dict]:
    out = [
        {"external_key": "facility:general", "slug": "facility", "kind": "public", "name": settings.facility_name, "scope": None,
         "topic": "For everybody, of every beamline"},
        {"external_key": "facility:announcements", "slug": "facility-announcements", "kind": "announcement",
         "name": f"{settings.facility_name} announcements", "scope": None, "topic": "Announcements to the whole facility"},
    ]
    for s in settings.scopes:
        out += [
            {"external_key": f"scope:{s}:general", "slug": s, "kind": "public", "name": s.upper(), "scope": s, "topic": f"The control room of {s.upper()}"},
            {"external_key": f"scope:{s}:announcements", "slug": f"{s}-announcements", "kind": "announcement", "name": f"{s.upper()} announcements",
             "scope": s, "topic": f"Announcements to {s.upper()}"},
        ]
    return out


def run(db: Session) -> int:
    made = 0
    for c in wanted():
        values = {"id": new_id(), "default_subscribed": True, "last_seq": 0, "purged_seq": 0, "created_at": now(), "updated_at": now(), **c}
        made += db.scalar(insert(Channel).values(**values).on_conflict_do_nothing(index_elements=["external_key"]).returning(Channel.id)) is not None
    db.commit()
    return made


def subscribe_by_default(db: Session, p: Principal) -> None:
    """Put the channels meant for everybody in the person's list, once: whoever leaves one is not put back. What was
    written before they came is not unread."""
    missing = [c for c, m, _ in channels_of(db, p) if c.default_subscribed and m is None]
    if missing:
        db.execute(insert(Membership).values([{
            "channel_id": c.id, "person_id": p.person_id, "role": "member", "subscribed": True, "favorite": False, "notify": "mentions",
            "visible_from_seq": 0, "last_read_seq": c.last_seq, "last_delivered_seq": c.last_seq, "joined_at": now()} for c in missing])
            .on_conflict_do_nothing())
        db.commit()


def find(db: Session, key: str) -> Channel | None:
    return db.scalar(select(Channel).where(Channel.external_key == key))


if __name__ == "__main__":
    from app import logs
    from app.argus import ask
    logs.install()
    with SessionLocal() as session:
        if settings.argus is None:
            ask.forget(session)
            session.commit()
        log.info("channels provisioned", extra={"made": run(session), "scopes": list(settings.scopes)})
