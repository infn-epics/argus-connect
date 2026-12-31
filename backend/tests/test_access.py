"""Who can see, read and write what, through every door."""
import uuid

import pytest

NOBODY = str(uuid.uuid4())


def doors(p, channel_id: str, message_id: str, file_id: str | None = None) -> dict:
    """The answer of each way to reach a message."""
    out = {
        "channel": p.get(f"/v1/channels/{channel_id}").status_code,
        "history": p.get(f"/v1/channels/{channel_id}/messages").status_code,
        "message": p.get(f"/v1/messages/{message_id}").status_code,
        "members": p.get(f"/v1/channels/{channel_id}/members").status_code,
        "write": p.post(f"/v1/channels/{channel_id}/messages", json={"text": "x"}).status_code,
        "react": p.put(f"/v1/messages/{message_id}/reactions/👍").status_code,
        "read": p.put(f"/v1/channels/{channel_id}/read", json={"seq": 1}).status_code,
        "upload": p.post(f"/v1/channels/{channel_id}/attachments", files={"file": ("a.txt", b"x")}).status_code,
        "listed": 200 if any(c["id"] == channel_id for c in p.get("/v1/channels").json()) else 404,
        "timeline": 200 if any(m["id"] == message_id for m in p.get("/v1/timeline", params={"limit": 200}).json()["messages"]) else 404,
        "search": 200 if p.get("/v1/timeline", params={"q": "secretword", "channel": channel_id}).json()["messages"] else 404,
        "sync": 200 if any(c["channel_id"] == channel_id for c in p.post("/v1/sync", json={"cursors": {channel_id: 0}}).json()["changes"]) else 404,
        "people": p.get("/v1/people", params={"channel_id": channel_id}).status_code,
    }
    if file_id:
        out["file"] = p.get(f"/v1/attachments/{file_id}").status_code
    return out


def with_secret(p, channel_id: str) -> tuple[str, str]:
    f = p.post(f"/v1/channels/{channel_id}/attachments", files={"file": ("plan.txt", b"secret plan")}).json()
    return p.say(channel_id, "the secretword is here", attachments=[f["id"]])["id"], f["id"]


@pytest.mark.parametrize("login", ["carla", "bruno", "admin"])
def test_a_private_channel_does_not_exist_for_others(who, login):
    anna, other = who("anna"), who(login)
    c = anna.make("private")
    m, f = with_secret(anna, c["id"])
    assert set(doors(other, c["id"], m, f).values()) == {404}
    assert doors(anna, c["id"], m, f)["file"] == 200


def test_the_answer_is_the_same_as_for_a_channel_that_is_not_there(who):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("private")
    assert bruno.get(f"/v1/channels/{c['id']}").json() == bruno.get(f"/v1/channels/{NOBODY}").json()


def test_direct_and_group_conversations_are_their_members_only(who):
    anna, bruno, dario, admin = who("anna"), who("bruno"), who("dario"), who("admin")
    for people in ([bruno.id], [bruno.id, who("elena").id]):
        c = anna.post("/v1/conversations", json={"people": people}).json()
        m, f = with_secret(anna, c["id"])
        assert bruno.get(f"/v1/messages/{m}").status_code == 200
        assert set(doors(dario, c["id"], m, f).values()) == {404}
        assert set(doors(admin, c["id"], m, f).values()) == {404}


def test_a_beamline_is_closed_to_the_others(who):
    anna, carla, dario = who("anna"), who("carla"), who("dario")
    c = anna.channel("btf")
    m, f = with_secret(anna, c["id"])
    assert set(doors(carla, c["id"], m, f).values()) == {404}
    seen = doors(dario, c["id"], m, f)
    assert set(seen.values()) <= {200, 201}, seen


def test_restricted_shows_its_name_and_not_its_content(who):
    anna, bruno, admin = who("anna"), who("bruno"), who("admin")
    c = anna.make("restricted", "Laser safety")
    m, f = with_secret(anna, c["id"])
    for p in (bruno, admin):
        got = doors(p, c["id"], m, f)
        assert (got["channel"], got["listed"]) == (200, 200)
        assert {got[k] for k in ("history", "message", "members", "write", "react", "read", "upload")} == {403}
        assert {got[k] for k in ("timeline", "search", "sync")} == {404} and got["file"] == 403
        seen = p.get(f"/v1/channels/{c['id']}").json()
        assert (seen["topic"], seen["last_seq"], seen["last_message_at"], seen["can"]["read"]) == ("", 0, None, False)
    anna.add(c["id"], bruno)
    assert bruno.get(f"/v1/attachments/{f}").content == b"secret plan"


def test_an_administrator_reads_a_restricted_channel_only_on_the_record(who, system):
    anna, admin = who("anna"), who("admin")
    c = anna.make("restricted")
    anna.say(c["id"], "internal")
    assert admin.get(f"/v1/channels/{c['id']}/messages").status_code == 403
    admin.add(c["id"], admin)
    assert admin.texts(c["id"]) == ["internal"]
    assert system.sql("select action from audit_log where channel_id = :c and actor_id = :p", c=c["id"], p=admin.id) == [("member.add",)]


def test_announcements_and_feeds_are_not_for_everybody_to_write(who):
    anna, bruno, admin = who("anna"), who("bruno"), who("admin")
    c = anna.channel("btf-announcements")
    assert bruno.say(c["id"], "hi", expect=403)["problem"]["code"] == "forbidden"
    m = anna.say(c["id"], "from who may")
    assert bruno.say(c["id"], "a reply", expect=403, thread_id=m["id"])
    assert not bruno.get(f"/v1/channels/{c['id']}").json()["can"]["post"]
    bruno.make("announcement", expect=403)
    anna.make("feed", expect=403)
    feed = admin.make("feed")
    assert bruno.say(feed["id"], "hi", expect=403)


def test_without_a_role_there_is_nothing(who):
    for p in (who("norole"), who("gina", "aai")):
        assert p.get("/v1/me").json()["capabilities"] == {}
        for path in ("/v1/channels", "/v1/timeline", "/v1/people", "/v1/notifications", "/v1/broadcasts/active"):
            assert p.get(path).json()["problem"]["code"] == "no_role"
        assert p.post("/v1/sync", json={}).status_code == 403


def test_losing_the_beamline_ends_the_membership_in_fact(who, system):
    """Being in a channel does not outlive the right on its beamline."""
    dario = who("dario")
    anna = who("anna")
    c = anna.make("private")
    anna.add(c["id"], dario)
    m = anna.say(c["id"], "secretword")
    assert dario.get(f"/v1/messages/{m['id']}").status_code == 200
    moved = who("dario", token=system.idp.token("dario", beamlines=["sparc"]))
    assert moved.id == dario.id
    assert set(doors(moved, c["id"], m["id"]).values()) == {404}


@pytest.mark.parametrize("change", [
    {"iss": "http://127.0.0.1:1/realms/epik8s"}, {"aud": "another-app"}, {"exp": 1}, {"sub": None}, {"exp": None},
])
def test_tokens_that_are_not_good(system, change):
    import httpx
    token = system.idp.token("anna", **change)
    assert httpx.get(f"{system.bases[0]}/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_tokens_signed_by_somebody_else_or_by_nobody(system):
    import httpx
    import jwt
    from devtools.idp import Idp
    claims = jwt.decode(system.idp.token("admin"), options={"verify_signature": False})
    forged = [jwt.encode(claims, Idp().key, algorithm="RS256", headers={"kid": "dev"}), jwt.encode(claims, None, algorithm="none"),
              jwt.encode(claims, "x" * 64, algorithm="HS256", headers={"kid": "dev"}), "rubbish", "acs_rubbish"]
    for token in forged:
        assert httpx.get(f"{system.bases[0]}/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_a_sign_in_service_that_is_away_is_not_a_bad_token(system):
    """Otherwise a network policy that forgets Keycloak looks as if everybody's sign-in had gone wrong."""
    import httpx
    token = system.idp.token("anna", iss="http://127.0.0.1:1/realms/away")
    r = httpx.get(f"{system.bases[0]}/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert (r.status_code, r.json()["problem"]["code"]) == (503, "unavailable") and r.headers["retry-after"]


def test_the_directory_is_of_my_beamlines(who):
    anna, bruno, carla, dario = who("anna"), who("bruno"), who("carla"), who("dario")
    names = {p["name"] for p in carla.get("/v1/people").json()}
    assert {"Carla Deluca", "Dario Esposito"} <= names and "Bruno Conti" not in names
    assert next(p for p in carla.get("/v1/people").json() if p["id"] == dario.id)["scopes"] == ["sparc"]
    r = carla.post("/v1/conversations", json={"people": [bruno.id]})
    assert r.status_code == 422 and r.json() == carla.post("/v1/conversations", json={"people": [NOBODY]}).json()
    assert anna.get("/v1/people", params={"q": "bru con"}).json()[0]["id"] == bruno.id


def test_only_owners_manage(who):
    anna, bruno, dario = who("anna"), who("bruno"), who("dario")
    c = anna.make("private")
    anna.add(c["id"], bruno)
    bruno.add(c["id"], dario, expect=403)
    assert bruno.patch(f"/v1/channels/{c['id']}", json={"name": "mine"}).status_code == 403
    assert bruno.delete(f"/v1/channels/{c['id']}/members/{anna.id}").status_code == 403
    assert anna.delete(f"/v1/channels/{c['id']}/members/{anna.id}").json()["problem"]["code"] == "last_owner"
    anna.add(c["id"], who("carla"), expect=422)                          # not of this beamline
    assert anna.patch(f"/v1/channels/{c['id']}", json={"retention_days": 1}).status_code == 403
    anna.add(c["id"], bruno, role="owner")
    assert anna.delete(f"/v1/channels/{c['id']}/members/{anna.id}").status_code == 204
    assert anna.get(f"/v1/channels/{c['id']}").status_code == 404


def test_an_archived_channel_is_only_read(who):
    anna = who("anna")
    c = anna.make("public")
    m = anna.say(c["id"], "before")
    assert anna.patch(f"/v1/channels/{c['id']}", json={"archived": True}).json()["archived_at"]
    assert anna.say(c["id"], "after", expect=403)["problem"]["code"] == "archived"
    assert anna.patch(f"/v1/messages/{m['id']}", json={"text": "x"}).status_code == 403
    assert anna.texts(c["id"]) == ["before"]
    assert who("admin").patch(f"/v1/channels/{anna.channel('btf')['id']}", json={"archived": True}).status_code == 409
