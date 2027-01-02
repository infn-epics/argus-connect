"""The tests talk to two replicas, real processes on one real database, over HTTP and WebSocket as a client does.

DATABASE_URL names a server; the tests make a database of their own there (`<name>_test`), empty at every run.
"""
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
from devtools.argus import KEY, Argus  # noqa: E402
from devtools.idp import Idp  # noqa: E402

URL = make_url(os.environ.get("DATABASE_URL", "postgresql://connect:connect@127.0.0.1:55460/connect")).set(drivername="postgresql+psycopg")
# A sign-in service that never answers.
AWAY = {"kind": "roles", "issuer": "http://127.0.0.1:1/realms/away", "audience": "epik8s-services"}
TEST_URL = URL.set(database=f"{URL.database}_test")
# For a test that imports a part of the program: its settings are read at the import.
os.environ.setdefault("DATABASE_URL", URL.render_as_string(hide_password=False).replace("+psycopg", ""))


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class System:
    """Two replicas and what they need."""
    backend = BACKEND

    def __init__(self, tmp: Path):
        self.idp = Idp(lifetime=300).start()
        self.argus = Argus().start()
        self.tmp = tmp
        self.env = {**os.environ, "DATABASE_URL": TEST_URL.render_as_string(hide_password=False).replace("+psycopg", ""),
                    "CONNECT_OIDC_PROVIDERS": json.dumps([*self.idp.providers(), AWAY]), "CONNECT_SCOPES": "btf,sparc,euaps", "CONNECT_FACILITY_NAME": "LNF",
                    "CONNECT_ATTACHMENTS_DIR": str(tmp / "attachments"), "CONNECT_ATTACHMENT_MAX_BYTES": "1000000", "CONNECT_WRITES_PER_MINUTE": "6000",
                    "CONNECT_TOKEN_PEPPER": "test",
                    "CONNECT_ARGUS": self.argus.settings(seconds=8, per_minute=600), "CONNECT_ARGUS_KEY": KEY}
        admin = create_engine(URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f'drop database if exists "{TEST_URL.database}" with (force)'))
            c.execute(text(f'create database "{TEST_URL.database}"'))
        admin.dispose()
        self.run("-m", "alembic", "upgrade", "head")
        self.run("-m", "app.provision")
        self.db = create_engine(TEST_URL)
        self.ports, self.processes = [], []
        for _ in range(2):
            self.start()
        self.bases = [f"http://127.0.0.1:{p}" for p in self.ports]
        for i in range(2):
            self.wait(i)

    def run(self, *args: str, **env) -> str:
        r = subprocess.run([sys.executable, *args], cwd=BACKEND, env={**self.env, **env}, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    def start(self, index: int | None = None) -> None:
        port = _port() if index is None else self.ports[index]
        log = open(self.tmp / f"replica-{port}.log", "a")
        p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"], cwd=BACKEND, env=self.env,
                             stdout=log, stderr=log)
        if index is None:
            self.ports.append(port)
            self.processes.append(p)
        else:
            self.processes[index] = p

    def wait(self, index: int) -> None:
        for _ in range(150):
            try:
                if httpx.get(f"{self.bases[index]}/ready").status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        raise AssertionError((self.tmp / f"replica-{self.ports[index]}.log").read_text()[-4000:])

    def stop(self) -> None:
        for p in self.processes:
            p.terminate()
        for p in self.processes:
            p.wait(10)
        self.db.dispose()

    def sql(self, q: str, **kw):
        with self.db.begin() as c:
            r = c.execute(text(q), kw)
            return r.fetchall() if r.returns_rows else r.rowcount


class Person:
    """Somebody with a client, on one of the replicas."""

    def __init__(self, system: System, login: str, realm: str = "epik8s", replica: int = 0, token: str | None = None):
        self.system, self.login, self.realm, self.replica = system, login, realm, replica
        self.token = token or system.idp.token(login, realm)
        self.http = httpx.Client(base_url=system.bases[replica], headers={"Authorization": f"Bearer {self.token}"}, timeout=15)
        self.id = None
        r = self.http.get("/v1/me")
        if r.status_code == 200:
            self.id = r.json()["id"]

    def __getattr__(self, name):
        return getattr(self.http, name)

    def channel(self, slug: str) -> dict:
        return next(c for c in self.http.get("/v1/channels").json() if c["slug"] == slug)

    def say(self, channel_id: str, text: str, expect: int = 201, **more) -> dict:
        r = self.http.post(f"/v1/channels/{channel_id}/messages", json={"text": text, **more})
        assert r.status_code == expect, r.text
        return r.json()

    def make(self, kind: str = "private", name: str | None = None, scope: str | None = "btf", expect: int = 201) -> dict:
        r = self.http.post("/v1/channels", json={"kind": kind, "name": name or f"{kind} {uuid.uuid4().hex[:6]}", "scope": scope})
        assert r.status_code == expect, r.text
        return r.json()

    def add(self, channel_id: str, other: "Person", role: str = "member", expect: int = 200):
        r = self.http.put(f"/v1/channels/{channel_id}/members/{other.id}", json={"role": role})
        assert r.status_code == expect, r.text

    def texts(self, channel_id: str) -> list[str]:
        r = self.http.get(f"/v1/channels/{channel_id}/messages", params={"limit": 200})
        assert r.status_code == 200, r.text
        return [m["text"] for m in r.json()["messages"]]

    def live(self, replica: int | None = None, token: str | None = None) -> "Live":
        return Live(self, self.replica if replica is None else replica, token or self.token)


class Live:
    """A WebSocket, signed in."""

    def __init__(self, who: Person, replica: int, token: str, hello: bool = True):
        self.opened = connect(who.system.bases[replica].replace("http", "ws") + "/v1/ws", open_timeout=10)
        self.ws = self.opened.__enter__()
        self.seen: list[dict] = []
        if hello:
            self.send(type="hello", token=token, client="test")
            self.welcome = self.until("welcome")

    def send(self, **frame) -> None:
        self.ws.send(json.dumps(frame))

    def next(self, timeout: float = 5) -> dict:
        frame = json.loads(self.ws.recv(timeout=timeout))
        self.seen.append(frame)
        return frame

    def until(self, type_: str, timeout: float = 6, **having) -> dict:
        """The next frame of this type whose content is this; what comes before it is in `seen`."""
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            try:
                f = self.next(left)
            except TimeoutError:
                break
            inside = f.get(type_.split(".")[0]) if isinstance(f.get(type_.split(".")[0]), dict) else f
            if f["type"] == type_ and all(inside.get(k) == v for k, v in having.items()):
                return f
        raise AssertionError(f"no {type_} {having}; there were {[(f['type'], str(f)[:120]) for f in self.seen[-8:]]}")

    def quiet(self, *types: str, seconds: float = 0.7) -> list[dict]:
        """What arrives of these types for a while: a test that somebody is NOT told uses this."""
        out, end = [], time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                f = self.next(left)
            except TimeoutError:
                break
            if f["type"] in types:
                out.append(f)
        return out

    def closed(self, timeout: float = 8) -> int:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                self.next(max(0.05, end - time.monotonic()))
            except TimeoutError:
                break
            except ConnectionClosed as e:
                return e.rcvd.code if e.rcvd else 1006
        raise AssertionError("still open")

    def close(self) -> None:
        self.ws.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


@pytest.fixture(scope="session")
def system(tmp_path_factory):
    s = System(tmp_path_factory.mktemp("connect"))
    yield s
    s.stop()


@pytest.fixture
def who(system):
    """who("anna"), who("anna", replica=1), who("fabio", "aai")"""
    made = []

    def make(login: str, realm: str = "epik8s", **kw) -> Person:
        made.append(Person(system, login, realm, **kw))
        return made[-1]
    yield make
    for p in made:
        p.http.close()
