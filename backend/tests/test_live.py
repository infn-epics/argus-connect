"""The live connection: across replicas, after a loss, and only for who may."""
import time

import pytest

from conftest import Live


def test_a_message_reaches_the_other_replica(who):
    anna, bruno = who("anna", replica=0), who("bruno", replica=1)
    c = anna.make("public")
    with bruno.live() as b, anna.live() as a:
        m = anna.say(c["id"], "hello")
        assert b.until("message", id=m["id"])["message"]["text"] == "hello"
        assert a.until("message", id=m["id"])["message"] == anna.get(f"/v1/messages/{m['id']}").json()
        bruno.put(f"/v1/messages/{m['id']}/reactions/👍")
        assert a.until("message", id=m["id"])["message"]["reactions"][0]["people"] == [bruno.id]
        anna.delete(f"/v1/messages/{m['id']}")
        assert b.until("message", id=m["id"], text="")["message"]["deleted_at"]


def test_only_who_may_read_is_told(who):
    anna, bruno, carla, admin = who("anna"), who("bruno", replica=1), who("carla", replica=1), who("admin", replica=1)
    private = anna.make("private")
    with bruno.live() as b, carla.live() as k, admin.live() as d:
        anna.say(private["id"], "secretword")
        anna.say(anna.channel("btf")["id"], "for btf")
        assert [m["message"]["text"] for m in b.quiet("message", "channel", "typing", "receipt")] == ["for btf"]
        assert k.quiet("message", "channel", "typing", "receipt") == []
        assert "secretword" not in str(d.quiet("message")) + str(d.seen) + str(k.seen)


def test_coming_and_going_is_told_to_the_person(who):
    anna, bruno = who("anna"), who("bruno", replica=1)
    c = anna.make("private")
    with bruno.live() as b:
        anna.add(c["id"], bruno)
        assert b.until("channel", id=c["id"])["channel"]["can"]["post"]
        anna.say(c["id"], "welcome")
        b.until("message", text="welcome")
        anna.delete(f"/v1/channels/{c['id']}/members/{bruno.id}")
        assert b.until("channel.removed")["channel_id"] == c["id"]
        anna.say(c["id"], "without you")
        assert b.quiet("message") == []


def test_what_was_missed(who):
    """Away for a while: new messages, changes to old ones, deletions, replies; each once and as it is now."""
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("public")["id"]
    kept, edited, deleted = (anna.say(c, t) for t in ("kept", "to edit", "to delete"))
    cursor = deleted["change_seq"]
    assert bruno.post("/v1/sync", json={"cursors": {c: cursor}}).json()["changes"] == []
    anna.patch(f"/v1/messages/{edited['id']}", json={"text": "edited"})
    anna.patch(f"/v1/messages/{edited['id']}", json={"text": "edited twice"})
    anna.delete(f"/v1/messages/{deleted['id']}")
    anna.say(c, "new")
    anna.say(c, "reply", thread_id=kept["id"])
    [change] = bruno.post("/v1/sync", json={"cursors": {c: cursor}}).json()["changes"]
    assert change["complete"]
    assert [(m["text"], bool(m["deleted_at"]), m["reply_count"]) for m in change["messages"]] == [
        ("edited twice", False, 0), ("", True, 0), ("new", False, 0), ("reply", False, 0), ("kept", False, 1)]
    assert [m["change_seq"] for m in change["messages"]] == sorted(m["change_seq"] for m in change["messages"])


def test_too_much_was_missed(who):
    anna = who("anna")
    c = anna.make("public")["id"]
    for i in range(201):
        anna.say(c, str(i))
    [change] = anna.post("/v1/sync", json={"cursors": {c: 0}}).json()["changes"]
    assert (change["complete"], change["messages"]) == (False, [])
    [change] = anna.post("/v1/sync", json={"cursors": {c: 1}}).json()["changes"]
    assert change["complete"] and len(change["messages"]) == 200


def test_channels_one_can_no_longer_read_are_named(who):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("private")["id"]
    assert bruno.post("/v1/sync", json={"cursors": {c: 3}}).json()["removed"] == [c]


def test_a_replica_dies(who, system):
    """Its clients go to the other one, ask what they missed, and have every message exactly once."""
    anna, bruno = who("anna", replica=0), who("bruno", replica=1)
    c = anna.make("public")["id"]
    bruno.say(c, "0")
    b = bruno.live(replica=1)
    got = {}

    def take(m):
        if m["change_seq"] >= got.get(m["id"], {"change_seq": -1})["change_seq"]:
            got[m["id"]] = m
    for i in range(1, 6):
        anna.say(c, str(i))
    for i in range(1, 6):
        take(b.until("message", text=str(i))["message"])
    system.processes[1].kill()
    system.processes[1].wait()
    try:
        assert b.closed() == 1006
        for i in range(6, 11):
            anna.say(c, str(i))
        moved = who("bruno", replica=0)
        with moved.live() as again:
            anna.say(c, "11")
            cursor = max(m["change_seq"] for m in got.values())
            for change in moved.post("/v1/sync", json={"cursors": {c: cursor}}).json()["changes"]:
                [take(m) for m in change["messages"]]
            take(again.until("message", text="11")["message"])
        assert sorted(int(m["text"]) for m in got.values()) == list(range(1, 12))
    finally:
        system.start(1)
        system.wait(1)


def test_the_event_connection_is_lost(who, system):
    """The database drops the listeners: clients are told to synchronize, and events come again."""
    anna, bruno = who("anna"), who("bruno", replica=1)
    c = anna.make("public")["id"]
    with bruno.live() as b:
        assert system.sql("select count(pg_terminate_backend(pid)) from pg_stat_activity where query ilike 'listen%' or query = 'select 1' "
                          "and datname = current_database() and pid <> pg_backend_pid()")[0][0] >= 1
        b.until("resync", timeout=15)
        anna.say(c, "heard again")
        b.until("message", text="heard again")
        assert bruno.get("/ready").status_code == 200


def test_typing_and_presence(who):
    anna, bruno, carla = who("anna"), who("bruno", replica=1), who("carla", replica=1)
    c = anna.make("private")["id"]
    anna.add(c, bruno)
    with bruno.live() as b, carla.live() as k:
        with anna.live() as a:
            assert b.until("presence", person_id=anna.id)["online"]
            assert anna.id in {p["id"] for p in bruno.get("/v1/people", params={"online": True}).json()}
            a.send(type="typing", channel_id=c)
            assert b.until("typing")["name"] == "Anna Bianchi"
            with anna.live(replica=1):                     # a second device: still here when the first goes
                a.close()
                assert not [f for f in b.quiet("presence") if f["person_id"] == anna.id]
        assert b.until("presence", person_id=anna.id)["online"] is False
        assert not [f for f in k.quiet("presence", "typing", seconds=0.3) + k.seen if f.get("person_id") == anna.id]
        # Typing where one cannot write says nothing, to anybody.
        k.send(type="typing", channel_id=c)
        assert not b.quiet("typing")


def test_receipts_in_private_conversations_only(who):
    anna, bruno = who("anna"), who("bruno", replica=1)
    c = anna.post("/v1/conversations", json={"people": [bruno.id]}).json()["id"]
    with anna.live() as a, bruno.live() as b, bruno.live(replica=0) as phone:
        m = anna.say(c, "did you get it?")
        b.until("message", id=m["id"])
        b.send(type="delivered", channel_id=c, seq=m["seq"])
        r = a.until("receipt", person_id=bruno.id)
        assert r["delivered_seq"] == m["seq"] and r["read_seq"] < m["seq"]
        bruno.put(f"/v1/channels/{c}/read", json={"seq": m["seq"]})
        assert a.until("receipt", person_id=bruno.id)["read_seq"] == m["seq"]
        assert phone.until("receipt", person_id=bruno.id, read_seq=m["seq"])         # his other device
        assert phone.until("notifications.read")
        public = anna.make("public")["id"]
        m = anna.say(public, "open")
        bruno.put(f"/v1/channels/{public}/me", json={})
        bruno.put(f"/v1/channels/{public}/read", json={"seq": m["seq"]})
        assert not a.quiet("receipt")
    assert {r["person_id"]: r["read_seq"] for r in anna.get(f"/v1/channels/{c}/receipts").json()}[bruno.id] > 0
    assert anna.get(f"/v1/channels/{public}/receipts").status_code == 409


def test_notifications_arrive(who):
    anna, bruno = who("anna"), who("bruno", replica=1)
    c = anna.make("public")["id"]
    with bruno.live() as b:
        anna.say(c, "@Bruno", mentions=[bruno.id])
        n = b.until("notification")["notification"]
        assert (n["kind"], n["author"]["name"], n["channel_id"]) == ("mention", "Anna Bianchi", c)


def test_signing_in(who, system):
    anna = who("anna")
    ws = Live(anna, 0, "", hello=False)
    ws.send(type="ping")
    assert ws.closed() == 4400
    for token, code in (("rubbish", 4401), (system.idp.token("anna", exp=1), 4401), (system.idp.token("norole"), 4403)):
        ws = Live(anna, 0, "", hello=False)
        ws.send(type="hello", token=token)
        assert ws.closed() == code


def test_the_token_ends(who, system):
    anna = who("anna")
    with anna.live(token=system.idp.token("anna", lifetime=2)) as short, anna.live(token=system.idp.token("anna", lifetime=3)) as renewed:
        renewed.send(type="auth", token=system.idp.token("anna"))
        assert short.closed(20) == 4401
        time.sleep(1.5)
        renewed.send(type="ping")
        renewed.until("pong")
        renewed.send(type="auth", token=system.idp.token("bruno"))
        assert renewed.closed() == 4401


def test_a_right_taken_away_is_told(who, system):
    dario = who("dario")
    with dario.live() as d:
        d.send(type="auth", token=system.idp.token("dario", beamlines=["sparc"]))
        d.until("resync")
        who("anna").say(who("anna").channel("btf")["id"], "not for him now")
        assert not d.quiet("message")


@pytest.mark.parametrize("raw", ["not json", '{"type":"launch"}', '{"type":"typing"}'])
def test_frames_that_mean_nothing(who, raw):
    with who("anna").live() as a:
        a.ws.send(raw)
        assert a.until("error")["code"] == "invalid"
        a.send(type="ping")
        a.until("pong")


def test_a_cursor_never_passes_a_message_that_did_not_arrive(who, system):
    """A message comes as it is now, so its `change_seq` can be past another message's that is still on its way. A client
    that synchronized from there would never have that one: that is what `cursor` is for."""
    anna, bruno = who("anna"), who("bruno", replica=1)
    c = anna.make("public")["id"]
    with bruno.live() as b:
        first = anna.say(c, "one")
        second = anna.say(c, "two")
        anna.patch(f"/v1/messages/{first['id']}", json={"text": "one, changed"})
        assert [b.until("message")["cursor"] for _ in range(3)] == [1, 2, 3]
        # As it is when the replica is slower than the people: it hears of the first message after it was changed.
        system.sql("select pg_notify('argus_connect', json_build_object('t', 'message', 'c', cast(:c as text), 'm', cast(:m as text), 's', 1)::text)",
                   c=c, m=first["id"])
        late = b.until("message")
        assert (late["cursor"], late["message"]["change_seq"]) == (1, 3)
        anna.say(c, "a reply", thread_id=second["id"])
        assert [(f["cursor"], f["message"]["text"]) for f in (b.until("message"), b.until("message"))] == [(4, "a reply"), (5, "two")]


def test_an_event_that_cannot_be_handled(who, system):
    """Something was not delivered, and nobody knows what: everybody asks."""
    with who("anna").live() as a:
        system.sql("""select pg_notify('argus_connect', '{"t":"message"}')""")
        a.until("resync")
