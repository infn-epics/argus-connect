import threading
import uuid


def test_written_once_however_often_it_is_sent(who):
    """The phone sends again what it does not know arrived: to the other replica, at the same time."""
    c = who("anna").make("public")
    a, b = who("anna"), who("anna", replica=1)
    body = {"client_id": str(uuid.uuid4()), "text": "only once"}
    answers = []
    ts = [threading.Thread(target=lambda p=p: answers.append(p.post(f"/v1/channels/{c['id']}/messages", json=body))) for p in (a, b) * 5]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted({r.status_code for r in answers}) == [200, 201], [r.text for r in answers]
    assert [r.status_code for r in answers].count(201) == 1 and len({r.json()["id"] for r in answers}) == 1
    assert a.texts(c["id"]) == ["only once"]
    other = a.make("public")
    assert a.post(f"/v1/channels/{other['id']}/messages", json=body).status_code == 409


def test_numbers_have_no_holes_and_no_doubles(who):
    c = who("anna").make("public")
    people = [who(n, replica=i % 2) for i, n in enumerate(("anna", "bruno", "dario", "elena"))]
    ts = [threading.Thread(target=lambda p=p: [p.say(c["id"], f"{p.login} {i}") for i in range(15)]) for p in people]
    [t.start() for t in ts]
    [t.join() for t in ts]
    got = people[0].get(f"/v1/channels/{c['id']}/messages", params={"limit": 200}).json()["messages"]
    assert [m["seq"] for m in got] == list(range(1, 61))
    for p in people:
        assert [m["text"] for m in got if m["author"]["id"] == p.id] == [f"{p.login} {i}" for i in range(15)]


def test_edit_and_delete(who):
    anna, bruno, elena = who("anna"), who("bruno"), who("elena")
    c = anna.make("public")
    m = bruno.say(c["id"], "the presure is high")
    assert elena.patch(f"/v1/messages/{m['id']}", json={"text": "x"}).status_code == 403
    e = bruno.patch(f"/v1/messages/{m['id']}", json={"text": "the pressure is high", "revision": 1}).json()
    assert (e["text"], e["revision"], e["seq"]) == ("the pressure is high", 2, m["seq"]) and e["edited_at"] and e["change_seq"] > m["change_seq"]
    assert bruno.patch(f"/v1/messages/{m['id']}", json={"text": "x", "revision": 1}).json()["problem"]["code"] == "stale"
    assert elena.delete(f"/v1/messages/{m['id']}").status_code == 403
    assert elena.get(f"/v1/messages/{m['id']}/revisions").status_code == 403
    d = anna.delete(f"/v1/messages/{m['id']}").json()                     # the channel's owner
    assert d["deleted_at"] and d["text"] == ""
    assert [r["text"] for r in anna.get(f"/v1/messages/{m['id']}/revisions").json()] == ["the presure is high", "the pressure is high"]
    assert bruno.patch(f"/v1/messages/{m['id']}", json={"text": "back"}).status_code == 410
    assert not anna.get("/v1/timeline", params={"q": "presure", "channel": c["id"]}).json()["messages"]


def test_threads(who):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("public")
    root = anna.say(c["id"], "vacuum?")
    r1 = bruno.say(c["id"], "checking", thread_id=root["id"])
    r2 = anna.say(c["id"], "thanks", thread_id=r1["id"])                    # to the reply: the same thread
    assert r2["thread_id"] == root["id"]
    assert anna.texts(c["id"]) == ["vacuum?"]
    page = anna.get(f"/v1/channels/{c['id']}/messages", params={"thread": root["id"]}).json()["messages"]
    assert [m["text"] for m in page] == ["vacuum?", "checking", "thanks"] and page[0]["reply_count"] == 2
    bruno.delete(f"/v1/messages/{r1['id']}")
    assert anna.get(f"/v1/messages/{root['id']}").json()["reply_count"] == 1
    other = anna.make("public")
    assert anna.say(other["id"], "x", expect=422, thread_id=root["id"])
    assert anna.say(other["id"], "x", expect=422, reply_to=root["id"])


def test_reactions(who):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("public")
    m = anna.say(c["id"], "beam on")
    anna.put(f"/v1/messages/{m['id']}/reactions/🎉")
    got = bruno.put(f"/v1/messages/{m['id']}/reactions/🎉").json()
    assert got["reactions"] == [{"emoji": "🎉", "people": [anna.id, bruno.id]}]
    assert bruno.put(f"/v1/messages/{m['id']}/reactions/🎉").json()["change_seq"] == got["change_seq"]
    assert bruno.delete(f"/v1/messages/{m['id']}/reactions/🎉").json()["reactions"][0]["people"] == [anna.id]
    for bad in ("hello", "<b>", "a", "1"):
        assert bruno.put(f"/v1/messages/{m['id']}/reactions/{bad}").status_code in (404, 422)


def test_pages(who):
    anna = who("anna")
    c = anna.make("public")
    ids = [anna.say(c["id"], f"m{i}")["id"] for i in range(25)]
    url = f"/v1/channels/{c['id']}/messages"
    last = anna.get(url, params={"limit": 10}).json()
    assert [m["text"] for m in last["messages"]] == [f"m{i}" for i in range(15, 25)] and last["more"]
    first = anna.get(url, params={"limit": 20, "before": last["messages"][0]["seq"]}).json()
    assert [m["text"] for m in first["messages"]] == [f"m{i}" for i in range(15)] and not first["more"]
    assert [m["text"] for m in anna.get(url, params={"after": 20, "limit": 3}).json()["messages"]] == ["m20", "m21", "m22"]
    assert ids[12] in [m["id"] for m in anna.get(url, params={"around": ids[12], "limit": 6}).json()["messages"]]


def test_search_and_filters(who):
    anna, bruno, carla = who("anna"), who("bruno"), who("carla")
    c = anna.make("public")
    anna.say(c["id"], "BTF:VAC:GUNSIP01 è fuori soglia", refs=[{"kind": "asset", "uid": "a-1", "label": "Pump"}])
    bruno.say(c["id"], "Pressione tornata normale")

    def found(p, **q):
        return [m["text"] for m in p.get("/v1/timeline", params={"channel": c["id"], **q}).json()["messages"]]
    for q in ("gunsip", "BTF:VAC:GUNSIP01", "soglia fuori", "GUNSIP01"):
        assert found(anna, q=q) == ["BTF:VAC:GUNSIP01 è fuori soglia"], q
    assert found(anna, q="soglia normale") == [] and found(anna, q="' | !:*") == [] and found(carla, q="gunsip") == []
    assert found(anna, author=bruno.id) == ["Pressione tornata normale"]
    assert found(anna, entity="a-1") == ["BTF:VAC:GUNSIP01 è fuori soglia"]
    assert found(anna, type="chat") == ["Pressione tornata normale", "BTF:VAC:GUNSIP01 è fuori soglia"] and found(anna, type="alarm") == []
    assert found(anna, since="2999-01-01T00:00:00Z") == []
    page = anna.get("/v1/timeline", params={"channel": c["id"], "limit": 1}).json()
    rest = anna.get("/v1/timeline", params={"channel": c["id"], "limit": 1, "cursor": page["next"]}).json()
    assert page["messages"][0]["text"].startswith("Pressione") and rest["messages"][0]["text"].startswith("BTF") and rest["next"] is None
    assert anna.get("/v1/timeline", params={"cursor": "rubbish"}).status_code == 422


def test_unread_counts(who):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("private")
    anna.say(c["id"], "before he came")
    anna.add(c["id"], bruno)

    def unread(p):
        return next(x for x in p.get("/v1/channels").json() if x["id"] == c["id"])["unread"]
    assert unread(bruno) == 0
    sent = [anna.say(c["id"], f"n{i}") for i in range(3)]
    assert (unread(bruno), unread(anna)) == (3, 0)
    anna.delete(f"/v1/messages/{sent[2]['id']}")
    bruno.put(f"/v1/channels/{c['id']}/read", json={"seq": sent[0]["seq"]})
    assert unread(bruno) == 1
    bruno.put(f"/v1/channels/{c['id']}/read", json={"seq": 10 ** 9})
    assert unread(bruno) == 0
    assert bruno.put(f"/v1/channels/{c['id']}/read", json={"seq": 1}).json()["read_seq"] > 1       # never backwards
    bruno.say(c["id"], "mine")
    assert (unread(bruno), unread(anna)) == (0, 1)


def test_somebody_added_to_a_group_does_not_see_what_was_said_before(who):
    anna, bruno, dario, elena = who("anna"), who("bruno"), who("dario"), who("elena")
    c = anna.post("/v1/conversations", json={"people": [bruno.id, elena.id]}).json()
    before = anna.say(c["id"], "secretword before")
    anna.add(c["id"], dario)
    anna.say(c["id"], "after")
    assert dario.texts(c["id"]) == ["after"] and bruno.texts(c["id"]) == ["secretword before", "after"]
    assert dario.get(f"/v1/messages/{before['id']}").status_code == 404
    assert not dario.get("/v1/timeline", params={"q": "secretword", "channel": c["id"]}).json()["messages"]
    changes = dario.post("/v1/sync", json={"cursors": {c["id"]: 0}}).json()["changes"]
    assert [m["text"] for x in changes for m in x["messages"]] == ["after"]
    # An old message changed now is still not theirs.
    with dario.live() as live:
        anna.patch(f"/v1/messages/{before['id']}", json={"text": "secretword again"})
        assert not live.quiet("message")


def test_one_direct_conversation_for_two(who):
    anna, bruno = who("anna"), who("bruno", replica=1)
    answers = []
    ts = [threading.Thread(target=lambda a=a, b=b: answers.append(a.post("/v1/conversations", json={"people": [b.id]}))) for a, b in ((anna, bruno), (bruno, anna)) * 4]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert all(r.status_code in (200, 201) for r in answers) and len({r.json()["id"] for r in answers}) == 1
    assert anna.post("/v1/conversations", json={"people": [bruno.id]}).json()["name"] == "Bruno Conti"
    assert bruno.post("/v1/conversations", json={"people": [anna.id]}).json()["name"] == "Anna Bianchi"
    c = answers[0].json()["id"]
    assert anna.delete(f"/v1/channels/{c}/members/{anna.id}").status_code == 409


def test_what_a_person_cannot_send(who):
    anna = who("anna")
    c = anna.make("public")["id"]
    for body, status in [({"type": "alarm.raised", "payload": {}}, 403), ({"type": "chat.broadcast"}, 403), ({"type": "argus.response"}, 403),
                         ({"severity": "major", "text": "x"}, 403), ({"text": "   "}, 422), ({"text": "x" * 8001}, 422), ({"type": "nothing", "text": "x"}, 403),
                         ({"text": "x", "unknown": 1}, 422), ({"type": "chat.attachment", "text": "x"}, 422), ({"type": "asset.reference"}, 422),
                         ({"text": "x", "source": {"name": "alarm-server"}}, 403), ({"text": "x", "refs": [{"kind": "dragon", "uid": "1"}]}, 422)]:
        assert anna.post(f"/v1/channels/{c}/messages", json=body).status_code == status, body
    assert anna.texts(c) == []


def test_mentions_and_notifications(who):
    anna, bruno, carla, elena = who("anna"), who("bruno"), who("carla"), who("elena")
    c = anna.make("public")
    assert anna.say(c["id"], "@Carla", expect=422, mentions=[carla.id])["problem"]["code"] == "mention_unreachable"
    m = anna.say(c["id"], "@Bruno look", mentions=[bruno.id, anna.id])
    assert m["mentions"] == [bruno.id]

    def told(p):
        return [(n["kind"], n["excerpt"]) for n in p.get("/v1/notifications", params={"unread": True}).json()["notifications"] if n["channel_id"] == c["id"]]
    assert told(bruno) == [("mention", "@Bruno look")] and told(elena) == [] and told(anna) == []
    bruno.say(c["id"], "seen", thread_id=m["id"])
    assert told(anna) == [("thread", "seen")] and told(bruno) == []          # reading by writing
    elena.put(f"/v1/channels/{c['id']}/me", json={"notify": "all"})
    anna.say(c["id"], "to all")
    assert told(elena) == [("message", "to all")]
    elena.put(f"/v1/channels/{c['id']}/me", json={"muted_until": "2999-01-01T00:00:00Z"})
    anna.say(c["id"], "muted")
    assert told(elena) == [("message", "to all")]
    anna.delete(f"/v1/messages/{m['id']}")


def test_names_of_files():
    from app.storage import clean_name
    assert [clean_name(n) for n in ("..", "", "C:\\x\\a b.txt", "a\x07\r\nb.txt", "x" * 300 + ".pdf")] == [
        "file", "file", "a b.txt", "ab.txt", "x" * 146 + ".pdf"]


def test_attachments(who, system):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("public")["id"]

    def send(p, name, data, expect=201):
        r = p.post(f"/v1/channels/{c}/attachments", files={"file": (name, data, "text/html")})
        assert r.status_code == expect, r.text
        return r.json()
    png = send(anna, "../../etc/pa\u202esswd.png", b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    assert (png["name"], png["media_type"]) == ("passwd.png", "image/png")
    # Whatever it is called: what a browser could run is not named.
    for name, data in (("x.png", b"<svg onload=alert(1)>"), ("x.txt", b"<!DOCTYPE html><script>"), ("x.pdf", b"MZ\x00\x01"), ("x.txt", b" " * 200 + b"<html>")):
        assert send(anna, name, data)["media_type"] == "application/octet-stream", name
    assert send(anna, "notes.txt", "pressione è 1e-9".encode())["media_type"] == "text/plain"
    send(anna, "big", b"x" * 1_000_001, expect=413)
    send(anna, "empty", b"", expect=422)
    assert bruno.get(f"/v1/attachments/{png['id']}").status_code == 404         # not sent yet
    assert bruno.say(c, "stolen", expect=422, attachments=[png["id"]])
    m = anna.say(c, "", attachments=[png["id"]])
    assert m["type"] == "chat.attachment" and m["attachments"][0]["size"] == 108
    assert anna.say(c, "again", expect=422, attachments=[png["id"]])
    r = bruno.get(f"/v1/attachments/{png['id']}")
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff" and r.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in r.headers["content-security-policy"]
    anna.delete(f"/v1/messages/{m['id']}")
    assert bruno.get(f"/v1/attachments/{png['id']}").status_code == 404
    assert not list((system.tmp / "attachments").rglob("*.part"))
