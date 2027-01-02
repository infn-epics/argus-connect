"""What an account may do, in which beamline. Worked out from the token shown now, never from what was stored.

Four capabilities, each in a scope (a beamline):

    read        see and read its open channels
    post        write in them
    broadcast   publish announcements to it
    ask         have ARGUS answer there (`@argus`)

`roles` providers (the epik8s realm): the roles are in the token, and count only in the beamlines it lists.
`hub` providers (INFN AAI): the workspaces that the Knowledge Hub lets the person read, asked with their own token.
A beamline this installation does not have (CONNECT_SCOPES) gives nothing.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx

from app.config import Provider, settings

log = logging.getLogger("connect.rights")

READ, POST, BROADCAST, ASK = "read", "post", "broadcast", "ask"
# The realm's capability roles (epik8s-platform, files/keycloak/epik8s-realm.yaml). Writing needs no more than reading,
# as in the dashboard's chat before this service.
ROLE_GIVES = {"pv.read": (READ, POST), "connect.broadcast": (BROADCAST,), "argus.use": (ASK,)}
ADMIN_ROLE = "platform.admin"


class RightsUnavailable(Exception):
    """The Knowledge Hub did not answer: what the person may do is not known, which is not the same as nothing."""


@dataclass(frozen=True)
class Rights:
    by_scope: dict = field(default_factory=dict)            # scope -> frozenset of capabilities
    is_admin: bool = False

    @property
    def scopes(self) -> tuple[str, ...]:
        return tuple(sorted(self.by_scope))

    def can(self, capability: str, scope: Optional[str]) -> bool:
        if self.is_admin:
            return True
        if scope is not None:
            return capability in self.by_scope.get(scope, ())
        # The whole facility: anybody of a beamline reads and writes there; announcing to all of it is not a beamline's right.
        return capability != BROADCAST and any(capability in caps for caps in self.by_scope.values())

    @property
    def any(self) -> bool:
        return self.is_admin or any(READ in caps for caps in self.by_scope.values())


NOTHING = Rights()


def from_roles(claims: dict) -> Rights:
    roles = {str(r) for r in claims.get("roles") or []} if isinstance(claims.get("roles"), list) else set()
    beamlines = claims.get("beamlines") if isinstance(claims.get("beamlines"), list) else []
    gives = frozenset(c for role in roles for c in ROLE_GIVES.get(role, ()))
    scopes = {str(b).strip("/").lower() for b in beamlines} & set(settings.scopes)
    return Rights({s: gives for s in scopes if gives}, ADMIN_ROLE in roles)


_FRESH, _STALE = 60.0, 600.0
_asked: dict[tuple[str, str], tuple[float, Rights]] = {}
_lock = threading.Lock()


def from_hub(provider: Provider, claims: dict, raw: str) -> Rights:
    key = (provider.issuer, str(claims["sub"]))
    now = time.monotonic()
    with _lock:
        known = _asked.get(key)
    if known and now - known[0] < _FRESH:
        return known[1]
    try:
        r = httpx.get(f"{provider.hub_url}/v1/me/workspaces", headers={"Authorization": f"Bearer {raw}"}, timeout=5)
        if r.status_code in (401, 403):
            rights = NOTHING
        else:
            r.raise_for_status()
            found: dict[str, frozenset] = {}
            for w in r.json():
                scope = provider.scopes.get(w["id"], str(w["id"]).lower())
                if w.get("can_read") and scope in settings.scopes:
                    found[scope] = frozenset((READ, POST))
            rights = Rights(found)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        # A short outage of the hub does not cut people off; a long one does.
        if known and now - known[0] < _STALE:
            log.warning("the hub did not answer, its last answer is used", extra={"error": type(e).__name__})
            return known[1]
        raise RightsUnavailable("The Knowledge Hub, which says what you may read, does not answer") from e
    with _lock:
        _asked[key] = (now, rights)
        if len(_asked) > 10000:
            for old in [k for k, (t, _) in _asked.items() if now - t > _STALE]:
                del _asked[old]
    return rights


def rights_of(provider: Provider, claims: dict, raw: str) -> Rights:
    return from_roles(claims) if provider.kind == "roles" else from_hub(provider, claims, raw)
