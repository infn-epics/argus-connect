"""Verifying a bearer token: whose key signed it, whom it is for, and until when it holds."""
from __future__ import annotations

import logging
from functools import lru_cache

import jwt
from jwt import PyJWKClient, PyJWKClientConnectionError

from app.config import Provider, settings

log = logging.getLogger("connect.auth")


class BadToken(Exception):
    pass


class ProviderAway(Exception):
    """The provider's keys cannot be fetched: whether the token is good is not known, which is not the same as bad."""


@lru_cache(maxsize=8)
def _keys(jwks_uri: str) -> PyJWKClient:
    return PyJWKClient(jwks_uri, timeout=5, cache_keys=True)


def verify(raw: str) -> tuple[Provider, dict]:
    """The provider and the claims, or BadToken, or ProviderAway."""
    try:
        # Read unverified only to choose the keys: a token is checked against the issuer it names and no other.
        issuer = str(jwt.decode(raw, options={"verify_signature": False}).get("iss") or "").rstrip("/")
        provider = settings.providers.get(issuer)
        if provider is None:
            raise BadToken("This sign-in comes from a provider that ARGUS Connect does not know")
        key = _keys(provider.jwks_uri).get_signing_key_from_jwt(raw)
        claims = jwt.decode(raw, key.key, algorithms=["RS256"], options={"verify_aud": False, "verify_iss": False,
                                                                        "require": ["exp", "iss", "sub"]}, leeway=10)
    except PyJWKClientConnectionError as e:
        log.error("the sign-in provider's keys cannot be fetched", extra={"jwks_uri": provider.jwks_uri, "error": str(e)})
        raise ProviderAway("ARGUS Connect cannot reach the sign-in service. Try again shortly.") from e
    except jwt.PyJWTError as e:
        raise BadToken("The sign-in is not valid or has expired") from e
    aud = claims.get("aud")
    audience = {aud} if isinstance(aud, str) else set(aud or [])
    if provider.kind == "hub":
        # INFN AAI's access tokens name the client in `azp`, and often only `account` in `aud` (the hub does the same).
        audience.add(claims.get("azp"))
    if not audience & set(provider.audience):
        raise BadToken("This sign-in is for another application")
    return provider, claims
