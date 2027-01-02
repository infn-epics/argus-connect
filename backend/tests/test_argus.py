"""`@argus` in a message: who may ask, what it may see, and that an answer always comes to an end."""
import json
import signal
import time

import pytest


@pytest.fixture
def argus(system):
    system.argus.requests.clear()
    system.argus.written.clear()
    system.argus.served = "example-model"
    system.sql("delete from argus_questions")
    yield system.argus
    system.argus.served = "example-model"


def thread(who, channel: str, root: str) -> list[dict]:
    return who.get(f"/v1/channels/{channel}/messages", params={"thread": root}).json()["messages"]


def answer(who, channel: str, root: str, state: tuple = ("done", "failed", "stopped"), n: int = 1, seconds: float = 15) -> dict:
    """The n-th answer in the thread, when it is complete."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = [m for m in thread(who, channel, root) if m["type"] == "argus.response"]
        if len(found) >= n and found[n - 1]["payload"]["state"] in state:
            return found[n - 1]
        time.sleep(0.1)
    raise AssertionError(f"no answer: {found}")


@pytest.mark.parametrize("text, named", [
    ("@argus how is the vacuum?", True), ("and you, @ARGUS?", True), ("ask @argus.", True), ("(@argus)", True), ("look @argus, please", True),
    ("write to shift@argus.example", False), ("@argus.example", False), ("@argus-mcp is down", False), ("argus is down", False), ("@arguscope", False),
    ("https://x.example/@argus", False)])
def test_its_name(text, named):
    from app.argus.ask import NAME
    assert bool(NAME.search(text)) == named


def test_an_answer_from_the_machine(who, argus):
    """Everybody in the channel sees it grow, in the thread of the question, on any replica."""
    anna, bruno = who("anna"), who("bruno", replica=1)
    c = anna.make("public")["id"]
    with bruno.live() as b, anna.live() as a:
        q = anna.say(c, "@argus what is the pressure of GUNSIP01?")
        assert q["reply_count"] == 1                                                    # it is coming, and that is said at once
        begun = b.until("message", type="argus.response")["message"]
        assert begun["payload"] == {"question_id": q["id"], "state": "writing", "sources": []} and begun["text"] == "" and begun["thread_id"] == q["id"]
        assert begun["author"]["kind"] == "argus" and begun["author"]["name"] == "ARGUS"
        done = answer(bruno, c, q["id"])
        assert a.until("notification")["notification"]["kind"] == "thread"              # once, when there is something to read
    assert done["text"].startswith("BTF:VAC:GUNSIP01:PRES reads 3.2e-09 mbar") and done["edited_at"] is None
    assert done["payload"]["state"] == "done" and done["payload"]["model"] == "example-model"
    assert done["payload"]["sources"] == [{"title": "get pv value: BTF:VAC:GUNSIP01:PRES", "kind": "live"}]
    assert [n["excerpt"][:8] for n in anna.get("/v1/notifications").json()["notifications"] if n["message_id"] == done["id"]] == ["BTF:VAC:"]


def test_documents_are_named(who, argus):
    bruno = who("bruno")
    c = bruno.make("public")["id"]
    done = answer(bruno, c, bruno.say(c, "@argus what does the manual say?")["id"])
    assert done["payload"]["sources"] == [{"title": "Ion pump manual.pdf", "kind": "document"}, {"title": "Vacuum procedures.docx", "kind": "document"},
                                          {"title": "LNF logbook", "kind": "document"}]


def test_it_can_only_read(who, argus):
    dario = who("dario")
    c = dario.make("public")["id"]
    done = answer(dario, c, dario.say(c, "@argus set the quadrupole to 10 A")["id"])
    offered = {t["function"]["name"] for r in argus.requests for t in r.get("tools", [])}
    assert offered == {"get_pv_value", "get_device", "search_documentation"}            # not set_pv, nor what shows files
    assert "There is no tool set_pv" in done["text"] and argus.written == []


def test_passwords_do_not_get_through(who, argus):
    dario = who("dario")
    c = dario.make("public")["id"]
    done = answer(dario, c, dario.say(c, "@argus which device is it?")["id"])
    assert "R12" in done["text"] and "hunter22" not in json.dumps(argus.requests) + done["text"] and "abcd-1234" not in json.dumps(argus.requests)


def test_it_is_told_the_thread_and_nothing_else(who, argus):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("private")["id"]
    anna.add(c, bruno)
    anna.say(c, "something private, said before")
    root = bruno.say(c, "The pump makes a noise")
    anna.say(c, "Since yesterday", thread_id=root["id"])
    gone = anna.say(c, "said by mistake", thread_id=root["id"])
    anna.delete(f"/v1/messages/{gone['id']}")
    anna.say(c, "@argus what do you think?", thread_id=root["id"])
    answer(anna, c, root["id"])
    sent = json.dumps(argus.requests)
    assert "The pump makes a noise" in sent and "Since yesterday" in sent
    assert "something private" not in sent and "by mistake" not in sent and "Anna" not in sent and "Bruno" not in sent
    # The second time it knows what it said.
    anna.say(c, "@argus and now?", thread_id=root["id"])
    answer(anna, c, root["id"], n=2)
    assert [m["role"] for m in argus.requests[-1]["messages"]] == ["system", "user", "user", "user", "assistant", "user"]


def test_what_came_before_somebody_stays_hidden(who, argus):
    anna, bruno = who("anna"), who("bruno")
    c = anna.make("private")["id"]
    root = anna.say(c, "from before bruno")
    anna.say(c, "also before", thread_id=root["id"])
    anna.add(c, bruno)
    system = anna.system
    system.sql("update memberships set visible_from_seq = (select last_seq from channels where id = :c) where channel_id = :c and person_id = :p", c=c, p=bruno.id)
    bruno.say(c, "@argus what was it about?", thread_id=root["id"])
    answer(anna, c, root["id"])
    assert "before" not in json.dumps([m for r in argus.requests for m in r["messages"] if m["role"] != "system"])


def test_who_may_ask(who, argus):
    """The role `argus.use`, as for ARGUS in the dashboard. Whoever does not have it is told so."""
    elena = who("elena")
    c = elena.channel("btf")["id"]
    refused = answer(elena, c, elena.say(c, "@argus how is the vacuum?")["id"])
    assert refused["payload"]["state"] == "failed" and "argus.use" in refused["text"] and argus.requests == []
    assert "ask" not in elena.get("/v1/me").json()["capabilities"]["btf"] and "ask" in who("bruno").get("/v1/me").json()["capabilities"]["btf"]


def test_only_the_data_that_everybody_there_may_see(who, argus):
    """dario is of btf and sparc. With bruno (btf) it is btf's; in the facility's channel it is no beamline's."""
    dario, bruno, carla = who("dario"), who("bruno"), who("carla")

    def tools_in(channel: str, asker) -> set:
        argus.requests.clear()
        answer(asker, channel, asker.say(channel, "@argus hello")["id"])
        return {t["function"]["name"] for t in argus.requests[0].get("tools", [])}
    direct = dario.post("/v1/conversations", json={"people": [bruno.id]}).json()["id"]
    assert "get_pv_value" in tools_in(direct, dario)
    group = dario.post("/v1/conversations", json={"people": [bruno.id, carla.id]}).json()["id"]
    assert tools_in(group, carla) == {"search_documentation"}
    assert tools_in(carla.channel("facility")["id"], carla) == {"search_documentation"}


def test_a_beamline_whose_tools_are_away(who, argus):
    carla = who("carla")
    c = carla.channel("sparc")["id"]
    done = answer(carla, c, carla.say(c, "@argus what does the manual say?")["id"])
    assert done["payload"]["state"] == "done" and "Not available now: the live data of SPARC" in argus.requests[0]["messages"][0]["content"]


def test_a_tool_that_fails(who, argus):
    anna = who("anna")
    c = anna.make("public")["id"]
    done = answer(anna, c, anna.say(c, "@argus read nosuch")["id"])
    assert done["payload"]["state"] == "done" and done["payload"]["sources"] == []


def test_a_model_that_is_gone(who, argus):
    """The gateway changed its models: another one answers, and not one that cannot talk."""
    anna = who("anna")
    argus.served = "the-new-one"
    c = anna.make("public")["id"]
    done = answer(anna, c, anna.say(c, "@argus do you think so?")["id"])
    assert done["payload"]["model"] == "the-new-one" and done["text"] == "You asked about the machine, and this is my answer to it."


def test_it_comes_to_an_end(who, argus):
    bruno = who("bruno", replica=1)
    c = bruno.make("public")["id"]
    late = answer(bruno, c, bruno.say(c, "@argus be silent")["id"])
    assert late["payload"]["state"] == "failed" and "too long" in late["text"]


def test_deleting_the_question_stops_it(who, argus, system):
    bruno = who("bruno")
    c = bruno.make("public")["id"]
    q = bruno.say(c, "@argus tell me slowly")
    time.sleep(0.3)
    bruno.delete(f"/v1/messages/{q['id']}")
    assert answer(bruno, c, q["id"])["payload"]["state"] == "stopped"
    assert system.sql("select count(*) from argus_questions") == [(0,)]


def test_another_replica_goes_on(who, argus, system):
    """Stopped in the middle of an answer, politely (an update) and not (a node that died)."""
    dario = who("dario", replica=1)
    c = dario.make("public")["id"]
    slow, argus.pause = argus.pause, 0.3
    try:
        for how in (signal.SIGTERM, signal.SIGKILL):
            q = dario.say(c, "@argus tell me slowly")
            time.sleep(0.5)
            system.processes[0].send_signal(how)
            system.processes[0].wait(25)
            if how == signal.SIGKILL:
                # Nobody waits a minute in a test.
                system.sql("update argus_questions set lease_until = now() - interval '1 second' where lease_until is not null")
            done = answer(dario, c, q["id"], seconds=30)
            assert done["payload"]["state"] == "done" and done["text"].endswith("my answer to it.")
            system.start(0)
            system.wait(0)
    finally:
        argus.pause = slow


def test_sent_twice_is_asked_once(who, argus):
    anna = who("anna")
    c = anna.make("public")["id"]
    body = {"text": "@argus hello", "client_id": "0b6f3b9e-3f5c-4a50-8a0f-0e4f5a0c0001"}
    q = anna.say(c, **body)
    assert anna.say(c, expect=200, **body)["id"] == q["id"]
    answer(anna, c, q["id"])
    assert len([m for m in thread(anna, c, q["id"]) if m["type"] == "argus.response"]) == 1


def test_it_says_that_it_is_here(who, argus):
    assert "argus" in who("anna").get("/v1/meta").json()["features"]
