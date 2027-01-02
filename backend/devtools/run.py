"""FOR DEVELOPMENT ONLY: everything Connect needs, on this computer.

    DATABASE_URL=postgresql://connect:connect@127.0.0.1:55460/connect python -m devtools.run [--fresh]

A database of its own (`<name>_dev`; `--fresh` empties it), the identity provider that lets anybody be anybody
(devtools/idp.py) on 8099, an ARGUS without a model (devtools/argus.py) on 8098, two replicas on 8080 and 8082, and some messages of every kind to look at. Ctrl-C ends it.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from devtools.argus import KEY, Argus
from devtools.idp import Idp

BACKEND = Path(__file__).resolve().parent.parent
FIXTURES = BACKEND.parent / "contracts" / "fixtures" / "messages.json"
PORTS = (8080, 8082)


def database(fresh: bool) -> str:
    url = make_url(os.environ.get("DATABASE_URL", "postgresql://connect:connect@127.0.0.1:55460/connect")).set(drivername="postgresql+psycopg")
    mine = url.set(database=f"{url.database}_dev")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        if fresh:
            c.execute(text(f'drop database if exists "{mine.database}" with (force)'))
        if not c.scalar(text("select 1 from pg_database where datname = :n"), {"n": mine.database}):
            c.execute(text(f'create database "{mine.database}"'))
    admin.dispose()
    return mine.render_as_string(hide_password=False).replace("+psycopg", "")


def seed(idp: Idp, base: str) -> None:
    """One message of every type a service sends, and a few words of people. Sent again, nothing is repeated."""
    def client(login: str) -> httpx.Client:
        c = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {idp.token(login)}"}, timeout=15)
        c.get("/v1/me").raise_for_status()
        return c
    admin, anna, bruno = client("admin"), client("anna"), client("bruno")
    for login in ("carla", "dario", "elena"):
        client(login)
    channels = {c["slug"]: c["id"] for c in admin.get("/v1/channels").json()}
    if "btf-events" in channels:
        return
    feed = admin.post("/v1/channels", json={"kind": "feed", "name": "BTF events", "scope": "btf", "topic": "What the machine and its systems say"}).json()["id"]
    examples = [e["message"] for e in json.loads(FIXTURES.read_text())]
    types = sorted({m["type"] for m in examples} - {"chat.text", "chat.attachment", "chat.broadcast", "asset.reference", "logbook.entry", "argus.response", "argus.insight"})
    token = admin.post("/v1/admin/services", json={"name": "Example events", "scopes": ["btf"], "message_types": types}).json()["token"]
    with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}) as service:
        for m in examples:
            if m["type"] in types:
                service.post(f"/v1/channels/{feed}/messages", json={k: m[k] for k in ("type", "schema_version", "payload", "severity", "refs", "source", "text")}).raise_for_status()
    for who, words in ((anna, "Good morning. The beam is back since 8:40."), (bruno, "Thanks. GUNSIP01 is still a little high, I keep an eye on it."), (anna, "https://example.org/shift has the plan for today.")):
        who.post(f"/v1/channels/{channels['btf']}/messages", json={"text": words}).raise_for_status()


def main() -> None:
    url = database("--fresh" in sys.argv)
    idp, argus = Idp(8099).start(), Argus(8098).start()
    env = {**os.environ, "DATABASE_URL": url, "CONNECT_OIDC_PROVIDERS": json.dumps(idp.providers()), "CONNECT_SCOPES": "btf,sparc,euaps",
           "CONNECT_FACILITY_NAME": "LNF", "CONNECT_ATTACHMENTS_DIR": str(BACKEND / ".dev-attachments"), "CONNECT_TOKEN_PEPPER": "development",
           "CONNECT_CORS_ORIGINS": "http://localhost:5173,http://127.0.0.1:5173", "CONNECT_ARGUS": argus.settings(), "CONNECT_ARGUS_KEY": KEY}
    for args in (("-m", "alembic", "upgrade", "head"), ("-m", "app.provision")):
        subprocess.run([sys.executable, *args], cwd=BACKEND, env=env, check=True)
    replicas = [subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(p), "--log-level", "warning"], cwd=BACKEND, env=env) for p in PORTS]
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        for _ in range(100):
            try:
                if all(httpx.get(f"http://127.0.0.1:{p}/ready").status_code == 200 for p in PORTS):
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        seed(idp, f"http://127.0.0.1:{PORTS[0]}")
        print(f"""
Connect        http://127.0.0.1:{PORTS[0]} and :{PORTS[1]} (documentation: /docs)
Sign-in        {idp.issuer()} and {idp.issuer("aai")}
Dashboard      VITE_OIDC_ISSUER={idp.issuer()} VITE_CONNECT_URL=http://127.0.0.1:{PORTS[0]} npm run dev
""", flush=True)
        while all(r.poll() is None for r in replicas):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for r in replicas:
            r.terminate()


if __name__ == "__main__":
    main()
