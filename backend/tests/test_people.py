"""One person, two accounts."""


def test_the_same_verified_address_is_the_same_person(who):
    web, phone = who("anna"), who("anna", "aai")
    assert web.id == phone.id
    assert {a["linked_by"] for a in web.get("/v1/me").json()["accounts"]} == {"first_sign_in", "verified_email"}


def test_rights_are_those_of_the_account_in_use(who):
    """The dashboard's role to announce does not come along on the phone, whose provider knows nothing of it."""
    web, phone = who("anna"), who("anna", "aai")
    assert web.get("/v1/me").json()["capabilities"] == {"btf": ["ask", "broadcast", "post", "read"]}
    assert phone.get("/v1/me").json()["capabilities"] == {"btf": ["post", "read"]}
    c = web.channel("btf-announcements")
    assert phone.say(c["id"], "x", expect=403)
    mine = web.make("private")
    phone.say(mine["id"], "from the phone")
    assert web.texts(mine["id"]) == ["from the phone"]


def test_an_address_nobody_vouches_for_joins_nothing(who, system):
    anna = who("anna")
    false = who("bruno", token=system.idp.token("bruno", sub="stranger", email="anna@lnf.example", email_verified=False, name="Anna Bianchi"))
    assert false.id != anna.id


def test_joining_with_a_code(who, system):
    web, phone = who("bruno"), who("bruno.conti", "aai")
    anna = who("anna")
    assert web.id != phone.id
    shared = anna.make("private")["id"]
    anna.add(shared, web)
    alone = anna.make("private")["id"]
    anna.add(alone, phone, role="moderator")
    before = web.texts(anna.post("/v1/conversations", json={"people": [web.id]}).json()["id"])
    d1 = anna.post("/v1/conversations", json={"people": [web.id]}).json()["id"]
    d2 = anna.post("/v1/conversations", json={"people": [phone.id]}).json()["id"]
    said = phone.say(alone, "from the phone")
    phone.put(f"/v1/messages/{said['id']}/reactions/👍")
    phone.say(d2, "directly")

    code = web.post("/v1/me/link-code").json()["code"]
    assert phone.post("/v1/me/link", json={"code": "AAAA-BBBB-CCCC"}).status_code == 422
    with phone.live(replica=1) as live:
        assert phone.post("/v1/me/link", json={"code": code.lower()}).json()["id"] == web.id
        assert live.closed() == 4401
    assert phone.post("/v1/me/link", json={"code": code}).status_code == 422          # once
    phone, there = who("bruno.conti", "aai"), who("bruno.conti", "aai", replica=1)
    assert phone.id == there.id == web.id
    assert web.get(f"/v1/messages/{said['id']}").json()["author"]["id"] == web.id
    assert web.texts(shared) == [] and web.texts(alone) == ["from the phone"] and web.texts(d2) == ["directly"] and web.texts(d1) == before
    assert anna.post("/v1/conversations", json={"people": [web.id]}).json()["id"] in (d1, d2)
    assert "Bruno Conti" in [p["name"] for p in anna.get("/v1/people").json()]
    assert len([p for p in anna.get("/v1/people").json() if p["name"] == "Bruno Conti"]) == 1
    assert system.sql("select data->>'joined' from audit_log where action = 'person.link'") != []


def test_the_hub_says_what_may_be_read(who, system):
    """And when it does not answer, what may be read is not known: not everything, and not `nothing` either."""
    fabio = who("fabio", "aai")
    assert fabio.channel("btf") and not [c for c in fabio.get("/v1/channels").json() if c["scope"] == "sparc"]
    system.idp.hub_down = True
    try:
        stranger = who("gina", "aai", token=system.idp.token("gina", "aai", sub="new-one"))
        assert stranger.get("/v1/me").status_code == 503
        assert fabio.get("/v1/channels").status_code == 200                       # its last answer is young enough
    finally:
        system.idp.hub_down = False
