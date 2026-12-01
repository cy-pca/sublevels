"""Hub text as Joe's EiskaltDC++ login to thistledown showed it should be (spec #73, from a capture of
paladin's Verlihub): $HubName <name> - <topic> to every client, the MOTD and any several-line bot
text as one message, a configurable bot (P3 §4, P6 §3), and a utf-8 hub (P1 §2)."""

import pytest

from nmdc_fakes import World, myinfo
from sublevels import __version__
from sublevels.nmdc import HubConfig
from test_nmdc_p6 import bot, login, world


def test_hubname_has_the_topic_or_the_description():
    w = World(HubConfig(name="sublevels cybernetic imperium // thistledown", topic="",
                        description="a hub for testing"))
    s, conn = w.connect()
    # with $Lock, the name alone, as Verlihub sends it: hub lists' pingers (te-home's) take this
    # one as the name (P2 §7, #101)
    assert conn.take()[1] == "$HubName sublevels cybernetic imperium // thistledown|"
    # after login, " - " and the description: EiskaltDC++ takes what is before " - " as the name
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", "$ValidateNick alice|",
           "$Version 1,0091|", "$GetNickList|", myinfo("alice"))
    assert "$HubName sublevels cybernetic imperium // thistledown - a hub for testing|" in conn.take()
    w.hub.set_topic("now with a topic")
    assert w.hub.hub_name_line() == \
        "$HubName sublevels cybernetic imperium // thistledown - now with a topic|"
    assert World(HubConfig(name="Bare", description="")).hub.hub_name_line() == "$HubName Bare|"
    assert World(HubConfig(name="a - b")).hub.settings()["name_warning"]
    assert not World(HubConfig(name="a b")).hub.settings()["name_warning"]


def test_the_bot_is_renamed_live():
    w = world()
    a, ca = login(w, "alice", supports="NoHello NoGetINFO BotList")
    b, cb = login(w, "boss")
    ca.take()
    cb.take()
    w.send(b, "<boss> !bot nick Hubbot|")
    assert bot(cb) == []  # the answer comes from the bot under its new nick
    out = ca.take()
    assert out[0] == "$Quit sublevels|"
    assert out[1].startswith("$MyINFO $ALL Hubbot the hub<sublevels V:")
    assert out[2].startswith("$OpList Hubbot$$")
    assert out[3] == "$BotList Hubbot$$|"
    assert w.hub.nick_problem("sublevels") == "" and w.hub.nick_problem("hubbot") == "reserved"
    w.send(b, "<boss> !bot description keeps the lights on|")
    assert ca.take() == [f"$MyINFO $ALL Hubbot keeps the lights on<sublevels V:{__version__},"
                         "M:A,H:0/0/1,S:0>$ $Hub\x01$$0$|"]
    w.send(a, "<alice> +rules|")
    assert ca.take()[-1].startswith("<Hubbot> ")  # every later bot line
    assert [x["target"] for x in list(w.hub.actions)[-2:]] == ["bot_nick", "bot_description"]


def test_a_bot_nick_is_checked_and_only_admins_may_set_it():
    w = world()
    a, ca = login(w, "alice")
    o, co = login(w, "op")
    b, cb = login(w, "boss")
    for c in (ca, co, cb):
        c.take()
    w.send(o, "<op> !bot nick Mine|")
    assert [m for m in co.take() if "Only an admin" in m]
    for bad, why in (("alice", "taken"), ("op2", "registered"), ("a b", "characters")):
        with pytest.raises(ValueError, match=why):
            w.hub.set_bot(bad)
    assert w.hub.config.bot_nick == "sublevels"
    assert w.hub.set_setting("bot_nick", "Keeper", by="joe")["bot_nick"] == "Keeper"


def test_the_bot_survives_a_restart(database):
    w = world(db=database)
    w.hub.set_bot("Keeper", "keeps the hub", by="joe")
    database.flush_sync()
    w2 = world(db=database)
    w2.hub.load()
    assert (w2.hub.config.bot_nick, w2.hub.config.bot_description) == ("Keeper", "keeps the hub")
    s, conn = login(w2, "alice")
    assert any(m.startswith("<Keeper> ") for m in conn.take())


def test_a_utf8_hub():
    w = World(HubConfig(codepage="utf-8", motd=("40° in the shade", "© sublevels")))
    s, conn = w.login("alice")
    raw = bytes(conn.data)
    assert "<sublevels> \r\n40° in the shade\r\n© sublevels\r\n".encode("utf-8") in raw
    w.hub.message(s, "<alice> 40° here|".encode("utf-8"))
    w.hub.message(s, b"<alice> caf\xe9|")  # a client left on Windows-1252: not valid UTF-8
    assert [m["text"] for m in list(w.hub.chat_log)[-2:]] == ["40° here", "café"]
    assert w.hub.settings()["encoding"] == "UTF-8"


def test_the_pinger_strips_the_topic_from_the_name():
    from sublevels.hublist import pinger
    from test_hublist import hub_on, run

    async def go():
        hub, listeners, ports = await hub_on()  # its topic: "the topic"
        try:
            return await pinger.ping(f"dchub://127.0.0.1:{ports['nmdc']}")
        finally:
            await listeners.close(hub)

    got = run(go())
    assert got["name"] == "Pinged Hub" and got["topic"] == "the topic"
