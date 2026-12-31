import secrets
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import audit
from app.auth.principal import SERVICE_PREFIX, Principal, admin, hash_service_token
from app.config import settings
from app.db import get_db
from app.messages.types import SERVICE_TYPES
from app.models import AuditEntry, Channel, Person, ServiceToken, now
from app.problems import refuse
from app.realtime.bus import publish
from app.schemas import AuditOut, Id, ServiceCreated, ServiceIn, ServiceOut

router = APIRouter(prefix="/v1/admin", tags=["administration"])


def _out(row: ServiceToken, name: str) -> dict:
    return dict(id=row.id, name=name, scopes=row.scopes, channels=row.channel_ids, message_types=row.message_types, may_broadcast=row.may_broadcast,
                created_at=row.created_at, expires_at=row.expires_at, revoked_at=row.revoked_at, last_used_at=row.last_used_at)


@router.get("/services", response_model=list[ServiceOut])
def services(p: Principal = Depends(admin), db: Session = Depends(get_db)):
    q = select(ServiceToken, Person.display_name).join(Person, Person.id == ServiceToken.person_id).order_by(ServiceToken.created_at)
    return [_out(row, name) for row, name in db.execute(q)]


@router.post("/services", response_model=ServiceCreated, status_code=201)
def create(body: ServiceIn, p: Principal = Depends(admin), db: Session = Depends(get_db)):
    """A token for a service that writes: only in these beamlines or channels, only these types of message."""
    scopes = [s.lower() for s in body.scopes]
    if set(scopes) - set(settings.scopes):
        raise refuse(422, "There is no such beamline here", field="scopes")
    if set(body.message_types) - set(SERVICE_TYPES):
        raise refuse(422, "A service cannot send one of these types", field="message_types")
    found = set(db.scalars(select(Channel.id).where(Channel.id.in_(body.channels), Channel.kind.not_in(("direct", "group", "argus")))))
    if set(body.channels) - found:
        raise refuse(422, "One of these channels is not there, or is a private conversation", field="channels")
    if not scopes and not body.channels:
        raise refuse(422, "Where may it write? Give beamlines or channels", field="scopes")
    who = Person(kind="service", display_name=body.name)
    db.add(who)
    db.flush()
    raw = SERVICE_PREFIX + secrets.token_urlsafe(32)
    row = ServiceToken(person_id=who.id, token_hash=hash_service_token(raw), scopes=scopes, channel_ids=body.channels, message_types=body.message_types,
                       may_broadcast=body.may_broadcast, created_by=p.person_id, expires_at=body.expires_at)
    db.add(row)
    db.flush()
    audit(db, p, "service.create", "service", row.id, scopes=scopes, message_types=body.message_types, may_broadcast=body.may_broadcast)
    db.commit()
    return ServiceCreated(token=raw, **_out(row, who.display_name))


@router.delete("/services/{service_id}", status_code=204)
def revoke(service_id: Id, p: Principal = Depends(admin), db: Session = Depends(get_db)):
    row = db.get(ServiceToken, service_id)
    if row is None:
        raise refuse(404, "There is no such service")
    if row.revoked_at is None:
        row.revoked_at = now()
        audit(db, p, "service.revoke", "service", row.id)
        publish(db, "people")
        db.commit()


@router.get("/audit", response_model=list[AuditOut])
def audit_log(before: Optional[int] = None, action: Optional[str] = None, actor: Optional[Id] = None, channel: Optional[Id] = None,
              limit: int = Query(100, ge=1, le=1000), p: Principal = Depends(admin), db: Session = Depends(get_db)):
    """Newest first. It says who did what, never what a message said."""
    q = select(AuditEntry).order_by(AuditEntry.id.desc()).limit(limit)
    if before:
        q = q.where(AuditEntry.id < before)
    if action:
        q = q.where(AuditEntry.action.startswith(action, autoescape=True))
    if actor:
        q = q.where(AuditEntry.actor_id == actor)
    if channel:
        q = q.where(AuditEntry.channel_id == channel)
    return [AuditOut(id=e.id, at=e.at, actor_id=e.actor_id, actor_account=e.actor_account, action=e.action, object_kind=e.object_kind,
                     object_id=e.object_id, channel_id=e.channel_id, data=e.data) for e in db.scalars(q)]
