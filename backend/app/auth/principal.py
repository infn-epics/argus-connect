"""Who is asking, for every door: REST, the WebSocket, and later ARGUS on somebody's behalf."""
from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, Header
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth import people, tokens
from app.auth.rights import NOTHING, Rights, RightsUnavailable, rights_of
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import Person, PersonRights, ServiceToken, now
from app.problems import refuse

SERVICE_PREFIX = "acs_"


@dataclass(frozen=True)
class ServiceGrant:
    token_id: str
    scopes: tuple = ()
    channel_ids: tuple = ()
    message_types: tuple = ()
    may_broadcast: bool = False


@dataclass(frozen=True)
class Principal:
    person_id: str
    name: str
    account: str                                # "<issuer>|<subject>" or "service:<id>", for the audit log
    rights: Rights = NOTHING
    expires_at: Optional[datetime] = None
    service: Optional[ServiceGrant] = None
    issuer: str = field(default="")

    @property
    def is_admin(self) -> bool:
        return self.rights.is_admin

    def can(self, capability: str, scope: Optional[str]) -> bool:
        return self.rights.can(capability, scope)


_cache: dict[str, tuple[float, Principal]] = {}
_lock = threading.Lock()
CACHE_SECONDS = 30.0


def forget_all() -> None:
    """Accounts were joined or a service's token was revoked, here or on another replica."""
    with _lock:
        _cache.clear()


def hash_service_token(raw: str) -> str:
    return hashlib.sha256((settings.token_pepper + raw).encode()).hexdigest()


def authenticate(db: Session, raw: str) -> Principal:
    """The principal of a token, or a 401/503. Remembered for half a minute, and never past the token's end."""
    key = hashlib.sha256(raw.encode()).hexdigest()
    with _lock:
        known = _cache.get(key)
    if known and time.monotonic() - known[0] < CACHE_SECONDS and (known[1].expires_at is None or known[1].expires_at > now()):
        return known[1]
    principal = _service(db, raw) if raw.startswith(SERVICE_PREFIX) else _person(db, raw)
    with _lock:
        if len(_cache) > 5000:
            _cache.clear()
        _cache[key] = (time.monotonic(), principal)
    return principal


def _person(db: Session, raw: str) -> Principal:
    try:
        provider, claims = tokens.verify(raw)
    except tokens.BadToken as e:
        raise refuse(401, str(e), headers={"WWW-Authenticate": "Bearer"}) from e
    except tokens.ProviderAway as e:
        raise refuse(503, str(e), headers={"Retry-After": "10"}) from e
    try:
        rights = rights_of(provider, claims, raw)
    except RightsUnavailable as e:
        raise refuse(503, str(e), headers={"Retry-After": "10"}) from e
    person = people.person_for(db, provider, claims)
    values = {"scopes": list(rights.scopes), "is_admin": rights.is_admin, "seen_at": now(),
              "capabilities": {s: sorted(c) for s, c in rights.by_scope.items()}}
    db.execute(insert(PersonRights).values(person_id=person.id, issuer=provider.issuer, **values)
               .on_conflict_do_update(index_elements=["person_id", "issuer"], set_=values))
    db.commit()
    return Principal(person_id=person.id, name=person.display_name, account=f"{provider.issuer}|{claims['sub']}", rights=rights,
                     issuer=provider.issuer, expires_at=datetime.fromtimestamp(claims["exp"], timezone.utc))


def _service(db: Session, raw: str) -> Principal:
    row = db.scalar(select(ServiceToken).where(ServiceToken.token_hash == hash_service_token(raw)))
    if row is None or row.revoked_at or (row.expires_at and row.expires_at <= now()):
        raise refuse(401, "This service token is not valid", headers={"WWW-Authenticate": "Bearer"})
    if row.last_used_at is None or now() - row.last_used_at > timedelta(minutes=5):
        row.last_used_at = now()
        db.commit()
    person = db.get(Person, row.person_id)
    return Principal(person_id=person.id, name=person.display_name, account=f"service:{row.id}", expires_at=row.expires_at,
                     service=ServiceGrant(row.id, tuple(row.scopes), tuple(row.channel_ids), tuple(row.message_types), row.may_broadcast))


def authenticate_once(raw: str) -> Principal:
    """For the WebSocket, which has no request session."""
    db = SessionLocal()
    try:
        return authenticate(db, raw)
    finally:
        db.close()


def signed_in(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)) -> Principal:
    """Anybody with a valid token, also without any right here: only for /v1/me."""
    scheme, _, raw = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not raw.strip():
        raise refuse(401, "Sign in to use ARGUS Connect", headers={"WWW-Authenticate": "Bearer"})
    return authenticate(db, raw.strip())


def current(principal: Principal = Depends(signed_in)) -> Principal:
    """Somebody with a right in some beamline, or a service. An account without a role gets nothing."""
    if principal.service is None and not principal.rights.any:
        raise refuse(403, "Your account has no role on a beamline here. Ask an administrator.", code="no_role")
    return principal


def person(principal: Principal = Depends(current)) -> Principal:
    if principal.service is not None:
        raise refuse(403, "A service cannot do this")
    return principal


def admin(principal: Principal = Depends(person)) -> Principal:
    if not principal.is_admin:
        raise refuse(403, "Only a platform administrator can do this")
    return principal
