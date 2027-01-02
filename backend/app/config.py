"""Settings, all from the environment and read once at start.

An identity provider has a `kind`, which says where its people's rights come from:

* `roles`: the token carries them (`roles`, `beamlines`): the epik8s realm the dashboards sign in with.
* `hub`: the token only says who it is; the ARGUS Knowledge Hub says which workspaces the person may read
  (INFN AAI, which ARGUS Field signs in with).

    CONNECT_OIDC_PROVIDERS='[
      {"kind": "roles", "issuer": "https://keycloak.example/realms/epik8s", "audience": "epik8s-services"},
      {"kind": "hub", "issuer": "https://idp.example/auth/realms/aai", "audience": "argus-knowledge-hub",
       "hub_url": "https://argus-hub-api.example", "scopes": {"sparc-lab": "sparc"},
       "email_domains": ["infn.it", "*.infn.it"]}]'
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional


class ConfigError(RuntimeError):
    pass


def _list(value) -> tuple[str, ...]:
    if isinstance(value, str):
        value = value.split(",")
    return tuple(str(v).strip() for v in value or () if str(v).strip())


@dataclass(frozen=True)
class Provider:
    kind: str
    issuer: str
    jwks_uri: str
    audience: tuple[str, ...]
    label: str = ""
    # `hub` only: where to ask, and which scope each workspace is (default: the workspace's id).
    hub_url: str = ""
    scopes: dict = field(default_factory=dict)
    # The e-mail domains this provider is the authority for: an address there counts as verified.
    email_domains: tuple[str, ...] = ()


def _providers(raw: str) -> dict[str, Provider]:
    try:
        items = json.loads(raw or "[]")
    except ValueError as e:
        raise ConfigError(f"CONNECT_OIDC_PROVIDERS is not valid JSON: {e}") from e
    out = {}
    for p in items:
        kind, issuer = p.get("kind"), (p.get("issuer") or "").rstrip("/")
        if kind not in ("roles", "hub") or not issuer:
            raise ConfigError("Each provider needs an issuer and a kind, `roles` or `hub`")
        audience = _list(p.get("audience"))
        if not audience:
            raise ConfigError(f"Provider {issuer} has no audience: any client's token would be accepted")
        if kind == "hub" and not p.get("hub_url"):
            raise ConfigError(f"Provider {issuer} needs hub_url")
        out[issuer] = Provider(
            kind=kind, issuer=issuer, audience=audience, label=p.get("label") or issuer,
            jwks_uri=p.get("jwks_uri") or f"{issuer}/protocol/openid-connect/certs",
            hub_url=(p.get("hub_url") or "").rstrip("/"),
            scopes={str(k): str(v).lower() for k, v in (p.get("scopes") or {}).items()},
            email_domains=tuple(d.lower() for d in _list(p.get("email_domains"))))
    return out


@dataclass(frozen=True)
class Argus:
    """`@argus` in a message is answered (app/argus/). In CONNECT_ARGUS:

        {"llm_url": "https://gateway.example/v1", "model": "qwen", "proxy": "http://proxy.example:3128",
         "tools": {"btf": "http://argus-mcp.btf.svc:8000/sse"}, "documents": "http://rag-mcp.ai.svc:8080/mcp"}
    """
    llm_url: str                # OpenAI-compatible
    model: str
    key: str = ""               # CONNECT_ARGUS_KEY
    proxy: str = ""             # only for the model; the tools are inside the cluster
    tools: dict = field(default_factory=dict)               # beamline -> its argus-mcp server
    documents: str = ""         # the documentation search
    extra: dict = field(default_factory=dict)               # more fields of the model's requests
    seconds: int = 150
    at_once: int = 3            # answers being written, on each replica
    per_minute: int = 6         # questions of one person, to each replica


def _argus(raw: str, key: str) -> Optional[Argus]:
    if not raw.strip():
        return None
    try:
        a = json.loads(raw)
        known = {k: a.pop(k) for k in ("llm_url", "model", "proxy", "documents", "extra", "seconds", "at_once", "per_minute") if a.get(k)}
        tools = {str(s).lower(): str(u) for s, u in (a.pop("tools", None) or {}).items()}
    except (ValueError, AttributeError) as e:
        raise ConfigError(f"CONNECT_ARGUS is not valid: {e}") from e
    if not known.get("llm_url") or not known.get("model"):
        raise ConfigError("CONNECT_ARGUS needs llm_url and model")
    if [k for k, v in a.items() if v]:
        raise ConfigError(f"CONNECT_ARGUS has unknown entries: {', '.join(a)}")
    known["llm_url"] = known["llm_url"].rstrip("/")
    return Argus(key=key, tools=tools, **known)


@dataclass(frozen=True)
class Settings:
    database_url: str
    providers: dict[str, Provider]
    # The beamlines of this installation: each gets its channels (app/provision.py). Lower case.
    scopes: tuple[str, ...]
    facility_name: str
    cors_origins: tuple[str, ...]
    attachments_dir: str
    attachment_max_bytes: int
    message_max_chars: int
    # How long messages are kept, unless a channel says otherwise; 0 keeps them.
    retention_days: int
    metrics_port: int
    # Requests a person may make in a minute that write something, on each replica.
    writes_per_minute: int
    token_pepper: str
    pool_size: int
    # None: `@argus` is only a word.
    argus: Optional[Argus] = None


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "")
    try:
        return int(raw) if raw != "" else default
    except ValueError as e:
        raise ConfigError(f"{name} is not a number: {raw}") from e


def database_url() -> str:
    raw = os.environ.get("DATABASE_URL")
    if not raw:
        raise ConfigError("DATABASE_URL is not set")
    # The driver is this program's choice, not the Secret's.
    for prefix in ("postgresql://", "postgres://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix):]
    return raw


def load() -> Settings:
    return Settings(
        database_url=database_url(),
        providers=_providers(os.environ.get("CONNECT_OIDC_PROVIDERS", "")),
        scopes=tuple(s.lower() for s in _list(os.environ.get("CONNECT_SCOPES", ""))),
        facility_name=os.environ.get("CONNECT_FACILITY_NAME", "Facility"),
        cors_origins=_list(os.environ.get("CONNECT_CORS_ORIGINS", "")),
        attachments_dir=os.environ.get("CONNECT_ATTACHMENTS_DIR", "/data/attachments"),
        attachment_max_bytes=_int("CONNECT_ATTACHMENT_MAX_BYTES", 25 * 1024 * 1024),
        message_max_chars=_int("CONNECT_MESSAGE_MAX_CHARS", 8000),
        retention_days=_int("CONNECT_RETENTION_DAYS", 365),
        metrics_port=_int("CONNECT_METRICS_PORT", 0),
        writes_per_minute=_int("CONNECT_WRITES_PER_MINUTE", 120),
        token_pepper=os.environ.get("CONNECT_TOKEN_PEPPER", ""),
        pool_size=_int("CONNECT_DB_POOL", 10),
        argus=_argus(os.environ.get("CONNECT_ARGUS", ""), os.environ.get("CONNECT_ARGUS_KEY", "")),
    )


settings = load()
