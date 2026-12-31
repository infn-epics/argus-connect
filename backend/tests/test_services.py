import uuid

import httpx


def service(who, system, **body):
    r = who("admin").post("/v1/admin/services", json={"name": "alarm bridge", "scopes": ["btf"], "message_types": ["alarm.raised", "machine.status"], **body})
    assert r.status_code == 201, r.text
    s = r.json()
    return s, httpx.Client(base_url=system.bases[1], headers={"Authorization": f"Bearer {s['token']}"}, timeout=10)


ALARM = {"type": "alarm.raised", "payload": {"alarm": "/BTF/VAC/GUNSIP01", "pv": "BTF:VAC:GUNSIP01", "severity": "major", "status": "HIHI",
                                             "occurred_at": "2026-12-31T10:00:00Z"}}


def test_a_service_writes_where_it_may_and_reads_nothing(who, system):
    admin, bruno = who("admin"), who("bruno")
    feed = admin.make("feed", "BTF alarms", "btf")["id"]
    s, bridge = service(who, system)
    body = {**ALARM, "source": {"name": "alarm-server", "event_id": "e1", "correlation_id": "k"}}
    r = bridge.post(f"/v1/channels/{feed}/messages", json=body)
    assert r.status_code == 201, r.text
    m = r.json()
    assert (m["author"]["kind"], m["severity"], m["text"]) == ("service", "major", "BTF:VAC:GUNSIP01 major HIHI")
    again = bridge.post(f"/v1/channels/{feed}/messages", json=body)
    assert again.status_code == 200 and again.json()["id"] == m["id"]
    assert [x["id"] for x in bruno.get("/v1/timeline", params={"type": "alarm", "severity": "major", "channel": feed}).json()["messages"]] == [m["id"]]
    assert bruno.say(feed, "looking", thread_id=m["id"])                             # an event can be discussed

    for path in (f"/v1/channels/{feed}/messages", "/v1/channels", "/v1/timeline", "/v1/people", f"/v1/messages/{m['id']}", "/v1/admin/audit"):
        assert bridge.get(path).status_code == 403, path
    sparc = who("carla").channel("sparc")["id"]
    private = who("anna").make("private")["id"]
    for target in (sparc, private, str(uuid.uuid4())):
        assert bridge.post(f"/v1/channels/{target}/messages", json=body).status_code == 404
    assert bridge.post(f"/v1/channels/{feed}/messages", json={"text": "chat", "source": {"name": "x"}}).status_code == 403
    assert bridge.post(f"/v1/channels/{feed}/messages", json=ALARM).status_code == 422
    assert bridge.post(f"/v1/channels/{feed}/messages", json={**body, "payload": {"alarm": "x"}, "source": {"name": "a", "event_id": "2"}}).status_code == 422
    assert bridge.post("/v1/broadcasts", json={"title": "x", "targets": {"scopes": ["btf"]}}).status_code == 403

    assert admin.delete(f"/v1/admin/services/{s['id']}").status_code == 204
    import time
    time.sleep(0.5)                                                                   # the other replica hears of it
    assert bridge.post(f"/v1/channels/{feed}/messages", json=body).status_code == 401


def test_a_service_that_may_announce(who, system):
    _, monitor = service(who, system, may_broadcast=True)
    r = monitor.post("/v1/broadcasts", json={"title": "Cooling stopped", "priority": "critical", "targets": {"scopes": ["btf"]}})
    assert r.status_code == 201 and r.json()["author"]["kind"] == "service"


def test_administration_is_for_administrators(who):
    anna, admin = who("anna"), who("admin")
    assert anna.get("/v1/admin/services").status_code == anna.get("/v1/admin/audit").status_code == 403
    assert anna.post("/v1/admin/services", json={"name": "x", "scopes": ["btf"], "message_types": ["system.event"]}).status_code == 403
    assert "token" not in str(admin.get("/v1/admin/services").json())
    for bad in ({"scopes": ["mars"]}, {"message_types": ["argus.response"]}, {"scopes": []}):
        assert admin.post("/v1/admin/services", json={"name": "x", "scopes": ["btf"], "message_types": ["system.event"], **bad}).status_code == 422
