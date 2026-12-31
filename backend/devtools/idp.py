"""FOR DEVELOPMENT AND TESTS ONLY: two identity providers and a Knowledge Hub that exist nowhere else.

    python -m devtools.idp [port]

* `/realms/epik8s`: like the dashboards' realm, with the roles and beamlines in the token. Signing in is choosing a name.
* `/realms/aai`: like INFN AAI, which says who somebody is and nothing else.
* `/hub/v1/me/workspaces`: what the Knowledge Hub answers for the people of `aai`.

Anybody who can reach it can be anybody. It is not in the image, and it listens on this computer only.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

VIEWER = ["pv.read", "logbook.read", "epik8s-viewer"]
OPERATOR = VIEWER + ["pv.write", "logbook.write", "argus.use", "procedure.run", "epik8s-operator"]
EXPERT = OPERATOR + ["config.edit", "ioc.control", "argus.actions", "connect.broadcast", "epik8s-expert"]
ADMIN = EXPERT + ["platform.admin", "epik8s-admin"]

# login: (name, e-mail, roles, beamlines)
EPIK8S = {
    "anna": ("Anna Bianchi", "anna@lnf.example", EXPERT, ["btf"]),
    "bruno": ("Bruno Conti", "bruno@lnf.example", OPERATOR, ["btf"]),
    "carla": ("Carla Deluca", "carla@lnf.example", OPERATOR, ["sparc"]),
    "dario": ("Dario Esposito", "dario@lnf.example", OPERATOR, ["btf", "sparc"]),
    "elena": ("Elena Fabbri", "elena@lnf.example", VIEWER, ["btf"]),
    "admin": ("Ada Amministratori", "admin@lnf.example", ADMIN, []),
    "norole": ("Nino Senzaruolo", "norole@lnf.example", [], ["btf"]),
}
# login: (name, e-mail, {workspace: may read})
AAI = {
    "anna": ("Anna Bianchi", "anna@lnf.example", {"btf-lab": True}),
    "bruno.conti": ("Bruno Conti", "bruno.conti@home.example", {"btf-lab": True, "sparc": False}),
    "fabio": ("Fabio Greco", "fabio@lnf.example", {"btf-lab": True}),
    "gina": ("Gina Leone", "gina@lnf.example", {"it-services": True}),
}


class Idp:
    def __init__(self, port: int = 0, lifetime: int = 300):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.lifetime = lifetime
        self.codes: dict[str, dict] = {}
        self.hub_down = False
        self.workspaces: dict[str, dict] = {k: dict(v[2]) for k, v in AAI.items()}
        self.server = ThreadingHTTPServer(("127.0.0.1", port), _handler(self))
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> "Idp":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def issuer(self, realm: str = "epik8s") -> str:
        return f"{self.url}/realms/{realm}"

    def token(self, login: str, realm: str = "epik8s", lifetime: int | None = None, **changed) -> str:
        now = int(time.time())
        name, email, *rest = (EPIK8S if realm == "epik8s" else AAI)[login]
        claims = {"iss": self.issuer(realm), "sub": f"{realm}-{login}", "iat": now, "exp": now + (self.lifetime if lifetime is None else lifetime),
                  "jti": secrets.token_hex(8), "preferred_username": login, "name": name, "email": email}
        if realm == "epik8s":
            claims |= {"aud": ["epik8s-services"], "azp": "epik8s-dashboard", "email_verified": True, "roles": rest[0], "beamlines": rest[1]}
        else:
            claims |= {"aud": "account", "azp": "argus-knowledge-hub"}
        return jwt.encode({k: v for k, v in (claims | changed).items() if v is not None}, self.key, algorithm="RS256", headers={"kid": "dev"})

    def providers(self) -> list[dict]:
        """CONNECT_OIDC_PROVIDERS for a Connect that trusts this."""
        return [{"kind": "roles", "issuer": self.issuer("epik8s"), "audience": "epik8s-services", "label": "EPIK8s"},
                {"kind": "hub", "issuer": self.issuer("aai"), "audience": "argus-knowledge-hub", "label": "INFN AAI", "hub_url": f"{self.url}/hub",
                 "scopes": {"btf-lab": "btf"}, "email_domains": ["lnf.example"]}]


def _handler(idp: Idp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def answer(self, status: int, body, kind: str = "application/json", **headers):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            for k, v in {"Content-Type": kind, "Content-Length": str(len(data)), "Access-Control-Allow-Origin": "*",
                         "Access-Control-Allow-Headers": "*", **headers}.items():
                self.send_header(k.replace("_", "-"), v)
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self.answer(204, "")

        def do_GET(self):
            at = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(at.query).items()}
            parts = at.path.strip("/").split("/")
            if at.path == "/hub/v1/me/workspaces":
                return self.workspaces()
            if parts[0] != "realms" or len(parts) < 3 or parts[1] not in ("epik8s", "aai"):
                return self.answer(404, {"error": "not found"})
            realm, what = parts[1], "/".join(parts[2:])
            oidc = f"{idp.issuer(realm)}/protocol/openid-connect"
            if what == ".well-known/openid-configuration":
                return self.answer(200, {"issuer": idp.issuer(realm), "authorization_endpoint": f"{oidc}/auth", "token_endpoint": f"{oidc}/token",
                                         "jwks_uri": f"{oidc}/certs", "end_session_endpoint": f"{oidc}/logout", "userinfo_endpoint": f"{oidc}/userinfo"})
            if what.endswith("/certs"):
                jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(idp.key.public_key()))
                return self.answer(200, {"keys": [jwk | {"kid": "dev", "use": "sig", "alg": "RS256"}]})
            if what.endswith("/auth"):
                if "login" in q:
                    code = secrets.token_urlsafe(16)
                    idp.codes[code] = {"login": q["login"], "realm": realm, "challenge": q.get("code_challenge"),
                                       "client": q.get("client_id"), "nonce": q.get("nonce")}
                    back = urlencode({"code": code, "state": q.get("state", "")})
                    return self.answer(302, "", Location=f"{q['redirect_uri']}{'&' if '?' in q['redirect_uri'] else '?'}{back}")
                rows = "".join(f'<p><a href="?{html.escape(urlencode({**q, "login": k}))}">{html.escape(v[0])}</a> ({k})</p>'
                               for k, v in (EPIK8S if realm == "epik8s" else AAI).items())
                return self.answer(200, f"<!doctype html><title>Development sign-in</title><h1>Who are you?</h1>{rows}", "text/html; charset=utf-8")
            if what.endswith("/logout"):
                return self.answer(302, "", Location=q.get("post_logout_redirect_uri", "/"))
            if what == "token-for":                      # for scripts: the token as it is
                return self.answer(200, idp.token(q["login"], realm), "text/plain")
            self.answer(404, {"error": "not found"})

        def do_POST(self):
            parts = urlsplit(self.path).path.strip("/").split("/")
            q = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()).items()}
            if parts[-1] != "token":
                return self.answer(404, {"error": "not found"})
            if q.get("grant_type") == "refresh_token":
                realm, _, login = q["refresh_token"].partition(":")
                client, nonce = q.get("client_id"), None
            else:
                got = idp.codes.pop(q.get("code", ""), None)
                sent = base64.urlsafe_b64encode(hashlib.sha256(q.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
                if got is None or got["challenge"] and got["challenge"] != sent:
                    return self.answer(400, {"error": "invalid_grant"})
                realm, login, client, nonce = got["realm"], got["login"], got["client"], got["nonce"]
            token = idp.token(login, realm)
            self.answer(200, {"access_token": token, "id_token": idp.token(login, realm, aud=client, azp=client, nonce=nonce), "refresh_token": f"{realm}:{login}", "token_type": "Bearer",
                              "expires_in": idp.lifetime, "refresh_expires_in": 7200})

        def workspaces(self):
            if idp.hub_down:
                return self.answer(503, {"detail": "down"})
            try:
                claims = jwt.decode(self.headers.get("Authorization", "")[7:], idp.key.public_key(), algorithms=["RS256"], options={"verify_aud": False})
                mine = idp.workspaces[claims["preferred_username"]]
            except (jwt.PyJWTError, KeyError):
                return self.answer(401, {"detail": "no"})
            self.answer(200, [{"id": k, "name": k, "is_global": False, "can_read": v} for k, v in mine.items()])

    return Handler


if __name__ == "__main__":
    idp = Idp(int(sys.argv[1]) if len(sys.argv) > 1 else 8099)
    print(f"development identity provider on {idp.url} (nobody is who they say)\nCONNECT_OIDC_PROVIDERS='{json.dumps(idp.providers())}'", flush=True)
    idp.server.serve_forever()
