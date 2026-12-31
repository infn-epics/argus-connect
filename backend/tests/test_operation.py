"""What runs around the API: retention, provisioning, the audit log, the contracts."""
import json

import jsonschema
import pytest
from sqlalchemy.exc import DBAPIError


def test_the_contracts_are_those_of_the_program(system):
    assert "up to date" in system.run("-m", "app.contract", "--check")


def test_the_schema_is_that_of_the_models(system):
    system.run("-m", "alembic", "check")


def test_messages_are_as_their_schema_says(who):
    from app.contract import ROOT
    from app.messages.types import TYPES
    examples = json.loads((ROOT / "fixtures" / "messages.json").read_text())
    assert {e["message"]["type"] for e in examples} == set(TYPES)
    for e in examples:
        m = e["message"]
        jsonschema.validate(m["payload"], json.loads((ROOT / "messages" / f"{m['type']}.v{m['schema_version']}.json").read_text()))


def test_provisioning_again_changes_nothing(who, system):
    admin = who("admin")
    c = admin.channel("euaps")
    admin.patch(f"/v1/channels/{c['id']}", json={"name": "EuAPS control room"})
    before = system.sql("select count(*) from channels")
    assert '"made": 0,' in system.run("-m", "app.provision")
    assert system.sql("select count(*) from channels") == before and admin.channel("euaps")["name"] == "EuAPS control room"


def test_channels_for_everybody_are_there_and_can_be_left(who):
    elena = who("elena")
    mine = {c["slug"] for c in elena.post("/v1/sync", json={}).json()["channels"] if c["me"]["subscribed"]}
    assert {"btf", "btf-announcements", "facility", "facility-announcements"} <= mine and "sparc" not in mine
    c = elena.channel("facility")
    elena.put(f"/v1/channels/{c['id']}/me", json={"subscribed": False})
    assert not elena.channel("facility")["me"]["subscribed"]


def test_retention(who, system):
    anna, admin = who("anna"), who("admin")
    c = anna.make("public")["id"]
    f = anna.post(f"/v1/channels/{c}/attachments", files={"file": ("a.txt", b"old file")}).json()["id"]
    old = anna.say(c, "old", attachments=[f])
    thread = anna.say(c, "old, still discussed")
    anna.say(c, "yesterday", thread_id=thread["id"])
    new = anna.say(c, "new")
    unsent = anna.post(f"/v1/channels/{c}/attachments", files={"file": ("b.txt", b"never sent")}).json()["id"]
    system.sql("update messages set created_at = now() - interval '40 days' where id in (:a, :b)", a=old["id"], b=thread["id"])
    system.sql("update attachments set created_at = now() - interval '2 days' where id = :a", a=unsent)
    [(key,)] = system.sql("select storage_key from attachments where id = :a", a=f)
    path = system.tmp / "attachments" / key[:2] / key
    assert path.exists()
    system.run("-m", "app.maintenance")
    assert anna.texts(c) == ["old", "old, still discussed", "new"]                    # the installation keeps a year
    assert anna.get(f"/v1/attachments/{unsent}").status_code == 404
    admin.patch(f"/v1/channels/{c}", json={"retention_days": 30})
    system.run("-m", "app.maintenance")
    assert anna.texts(c) == ["old, still discussed", "new"] and not path.exists()
    assert anna.get(f"/v1/attachments/{f}").status_code == 404
    # Whoever kept copies from before is told to load them again.
    [change] = anna.post("/v1/sync", json={"cursors": {c: 0}}).json()["changes"]
    assert change["complete"] is False
    assert anna.say(c, "goes on")["seq"] > new["seq"]


def test_the_audit_log_cannot_be_changed(who, system):
    anna = who("anna")
    c = anna.make("private")
    m = anna.say(c["id"], "secretword")
    anna.delete(f"/v1/messages/{m['id']}")
    log = who("admin").get("/v1/admin/audit", params={"channel": c["id"]}).json()
    assert [e["action"] for e in log] == ["message.delete", "channel.create"] and "secretword" not in str(log)
    assert log[0]["actor_account"].endswith("|epik8s-anna")
    for q in ("update audit_log set action = 'x'", "delete from audit_log", "truncate audit_log"):
        with pytest.raises(DBAPIError, match="cannot be changed"):
            system.sql(q)


def test_logs_have_no_words_and_no_tokens(who, system):
    anna = who("anna")
    c = anna.make("public")["id"]
    anna.say(c, "unmistakableword")
    anna.get("/v1/timeline", params={"q": "unmistakableword"})
    anna.post(f"/v1/channels/{c}/messages", json={"text": ["unmistakableword"]})
    lines = "".join(f.read_text() for f in system.tmp.glob("replica-*.log"))
    assert "unmistakableword" not in lines and anna.token[:40] not in lines and anna.token.rsplit(".")[-1][:30] not in lines
    assert '"route": "/v1/channels/{channel_id}/messages"' in lines


def test_health(who, system):
    anna = who("anna")
    assert anna.get("/health").json() == {"status": "ok"} and anna.get("/ready").json() == {"status": "ready"}
    meta = anna.get("/v1/meta").json()
    assert meta["scopes"] == ["btf", "sparc", "euaps"] and meta["message_types"]["chat.text"] == [1]


def test_waiting_for_a_database_that_is_not_there_yet(system):
    """The migration and the daily job start with, or before, what they need."""
    import socket
    import subprocess
    import sys
    import threading
    from sqlalchemy.engine import make_url
    real = make_url(system.env["DATABASE_URL"])
    with socket.socket() as s:          # a port where nobody listens: refused
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    late = real.set(host="127.0.0.1", port=port).render_as_string(hide_password=False)
    job = subprocess.Popen([sys.executable, "-m", "app.maintenance"], cwd=system.backend, env={**system.env, "DATABASE_URL": late},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    first = job.stdout.readline()
    assert "waiting for the database" in first and "refused" in first

    def pour(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            b.close()

    def let_in():
        while True:
            here, _ = door.accept()
            there = socket.create_connection((real.host, real.port))
            for a, b in ((here, there), (there, here)):
                threading.Thread(target=pour, args=(a, b), daemon=True).start()
    door = socket.create_server(("127.0.0.1", port))
    threading.Thread(target=let_in, daemon=True).start()
    out, _ = job.communicate(timeout=30)
    assert job.returncode == 0 and "maintenance done" in out, out


def test_after_a_restore_clients_begin_again(who):
    """The numbers of a restored channel go back. A client that is ahead of them would skip what is written next."""
    anna = who("anna")
    c = anna.make("private")["id"]
    last = anna.say(c, "one")["change_seq"]
    for cursor, told in ((last, []), (last + 50, [(c, False)])):
        got = anna.post("/v1/sync", json={"cursors": {c: cursor}}).json()["changes"]
        assert [(x["channel_id"], x["complete"]) for x in got] == told
