import uuid
from datetime import datetime, timedelta, timezone


def announce(p, expect=201, **body):
    r = p.post("/v1/broadcasts", json={"title": "Access at 15:00", "text": "Shutter closed", "priority": "warning", "targets": {"scopes": ["btf"]}, **body})
    assert r.status_code == expect, r.text
    return r.json()


def test_an_announcement(who):
    anna, bruno, carla, elena = who("anna"), who("bruno", replica=1), who("carla", replica=1), who("elena")
    with bruno.live() as b, carla.live() as k:
        a = announce(anna, ack_required=True)
        assert b.until("broadcast", id=a["id"])["broadcast"]["acknowledged_at"] is None
        m = b.until("message", type="chat.broadcast")["message"] if not [f for f in b.seen if f["type"] == "message"] else next(
            f["message"] for f in b.seen if f["type"] == "message")
        assert m["payload"]["broadcast_id"] == a["id"] and m["priority"] == "warning"
        assert not k.quiet("broadcast", "message", "notification")
    assert a["id"] in {x["id"] for x in bruno.get("/v1/broadcasts/active").json()}
    assert a["id"] not in {x["id"] for x in carla.get("/v1/broadcasts/active").json()}
    assert carla.get(f"/v1/broadcasts/{a['id']}").status_code == 404 and carla.post(f"/v1/broadcasts/{a['id']}/acknowledge").status_code == 404
    elena.post(f"/v1/broadcasts/{a['id']}/seen")
    def told(p):
        return [n for n in p.get("/v1/notifications", params={"unread": True}).json()["notifications"] if n["message_id"] == m["id"]]
    assert len(told(bruno)) == len(told(elena)) == 1
    with bruno.live(replica=0) as phone:
        bruno.post(f"/v1/broadcasts/{a['id']}/acknowledge")
        assert phone.until("broadcast", id=a["id"])["broadcast"]["acknowledged_at"]
        phone.until("notifications.read")
    assert told(bruno) == [] and len(told(elena)) == 1            # confirmed by one; the other only saw it
    r = anna.get(f"/v1/broadcasts/{a['id']}/receipts").json()
    state = {x["person"]["id"]: (bool(x["seen_at"]), bool(x["acknowledged_at"])) for x in r["people"]}
    assert state[bruno.id] == (True, True) and state[elena.id] == (True, False) and carla.id not in state and anna.id not in state
    assert r["acknowledged"] == 1 and r["seen"] == 2 and r["expected"] == len(state)
    assert bruno.get(f"/v1/broadcasts/{a['id']}/receipts").status_code == 403


def test_reading_is_not_acknowledging(who):
    """A receipt of the chat, an acknowledgement of an announcement: two things, and neither is a machine alarm's."""
    anna, bruno = who("anna"), who("bruno")
    a = announce(anna, ack_required=True)
    c = a["channel_ids"][0]
    bruno.put(f"/v1/channels/{c}/read", json={"seq": 10 ** 6})
    assert bruno.get(f"/v1/broadcasts/{a['id']}").json()["acknowledged_at"] is None
    assert a["id"] in {x["id"] for x in bruno.get("/v1/broadcasts/active").json()}


def test_who_may_announce(who):
    anna, bruno, admin = who("anna"), who("bruno"), who("admin")
    announce(bruno, expect=403)
    announce(anna, expect=403, targets={"scopes": ["sparc"]})
    announce(anna, expect=403, targets={"scopes": ["btf", "sparc"]})
    announce(anna, expect=403, targets={"channels": [who("carla").channel("sparc")["id"]]})
    announce(anna, expect=403, targets={"channels": [bruno.make("private")["id"]]})
    announce(anna, expect=422, targets={})
    # `all` is every channel one may announce to, not every channel.
    assert len(announce(anna, targets={"all": True})["channel_ids"]) == 1
    assert len(announce(admin, targets={"all": True})["channel_ids"]) == 4
    # The whole facility is not a beamline's to address.
    facility = next(c for c in anna.get("/v1/channels").json() if c["slug"] == "facility-announcements")
    announce(anna, expect=403, targets={"channels": [facility["id"]]})


def test_once_all_or_nothing_and_one_notification(who, system):
    anna, dario = who("anna"), who("dario")
    key = str(uuid.uuid4())
    here, there = anna.channel("btf")["id"], anna.channel("btf-announcements")["id"]
    a = announce(anna, client_id=key, targets={"channels": [here, there]})
    assert announce(anna, expect=200, client_id=key, targets={"channels": [here, there]})["id"] == a["id"]
    told = [n for n in dario.get("/v1/notifications", params={"kind": "broadcast"}).json()["notifications"] if n["excerpt"] == "Shutter closed"]
    ids = {m for (m,) in system.sql("select message_id::text from broadcast_targets where broadcast_id = :b", b=a["id"])}
    assert len([n for n in told if n["message_id"] in ids]) == 1
    before = system.sql("select count(*) from messages")
    announce(anna, expect=403, targets={"channels": [here, who("carla").channel("sparc")["id"]]})
    assert system.sql("select count(*) from messages") == before


def test_expired_and_withdrawn(who):
    anna, bruno = who("anna"), who("bruno", replica=1)
    announce(anna, expect=422, expires_at="2020-01-01T00:00:00Z")
    soon = announce(anna, expires_at=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat())
    a = announce(anna)
    message = next(m for m in anna.get(f"/v1/channels/{a['channel_ids'][0]}/messages").json()["messages"] if m["payload"].get("broadcast_id") == a["id"])
    assert anna.delete(f"/v1/messages/{message['id']}").json()["problem"]["code"] == "cancel_broadcast"
    assert bruno.post(f"/v1/broadcasts/{a['id']}/cancel").status_code == 403
    with bruno.live() as b:
        anna.post(f"/v1/broadcasts/{a['id']}/cancel")
        assert b.until("broadcast", id=a["id"])["broadcast"]["cancelled_at"]
    assert bruno.get(f"/v1/messages/{message['id']}").json()["payload"]["cancelled_at"]
    import time
    time.sleep(1.1)
    assert not {soon["id"], a["id"]} & {x["id"] for x in bruno.get("/v1/broadcasts/active").json()}
