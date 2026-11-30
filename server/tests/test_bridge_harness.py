"""The room bridge through libcvc's ServerHarness (pycvc.ariadne 4.0.2+, ServerHarness(room=)):
Ariadne participants see NMDC users in the room's roster and chat with them both ways."""

import pytest

from nmdc_fakes import CP, Conn, myinfo
from sublevels.nmdc.codec import lock_to_key


@pytest.fixture
def room(harness, server):
    if server.hub.bridge is None:
        import os
        if os.environ.get("SUBLEVELS_REQUIRE_BRIDGE") == "1":
            pytest.fail("this host has no bridged-users API (SUBLEVELS_REQUIRE_BRIDGE=1)")
        pytest.skip("this host has no bridged-users API (pycvc.ariadne before 4.0.2)")
    return server.hub


def nmdc_login(hub, nick):
    conn = Conn()
    s = hub.connect(conn, "10.9.9.9", 4000)
    lock = bytes(conn.data).split(b"|", 1)[0][len(b"$Lock "):].split(b" Pk=")[0]
    for m in (b"$Supports NoHello|", b"$Key " + lock_to_key(lock) + b"|",
              f"$ValidateNick {nick}|".encode(), CP.encode(myinfo(nick, client="ncdc"))):
        hub.message(s, m)
    assert s.online
    conn.take()
    return s, conn


def test_ariadne_clients_see_nmdc_users_and_chat_with_them(room, harness):
    hub = room
    s, conn = nmdc_login(hub, "zed")
    try:
        ann = harness.connect(name="ann")
        (entry,) = [e for e in ann.roster("bridged") if e["uid"] == "zed"]
        assert entry["name"] == "zed" and entry["via"] == "nmdc" and entry["bridged"] == "1"
        assert "ncdc" in entry["detail"]

        hub.message(s, CP.encode("<zed> hello from NMDC|"))
        last = ann.chat_messages()[-1]
        assert (last["name"], last["text"], last["via"]) == ("zed", "hello from NMDC", "nmdc")

        ann.chat_post("hello from the room")
        assert conn.take()[-1] == "<ann> hello from the room|"

        ann.chat_post("just you", to=entry["pid"])
        assert conn.take()[-1] == "$To: zed From: ann $<ann> just you|"
        hub.message(s, CP.encode("$To: ann From: zed $<zed> just you too|"))
        assert ann.chat_messages(entry["pid"])[-1]["text"] == "just you too"
    finally:
        hub.disconnect(s)
    assert not [e for e in harness.connect(name="bea").roster("bridged") if e["uid"] == "zed"]


def test_a_signed_in_native_client_speaks_in_main_chat(room, harness, server):
    """A minimal C2 (STATE.md "Hubs"): sublevels.say puts a TX.WTF user's line in the hub's main
    chat as [room]name, through the bridge, and the hub publishes its main chat for native
    clients. A guest speaks too, under a name it chose (Joe, 2026-11-30: guests are first-class),
    never an account's or an online user's."""
    from sublevels.identity import Authenticator
    from sublevels.rpc import NICK, SAY, WHOAMI

    hub = room
    s, conn = nmdc_login(hub, "yara")

    async def fetch(url, token):
        return 200, {"id": 5, "username": "webby", "enabled": True, "is_admin": False}

    old = server.host._authenticate
    server.host.authenticate(Authenticator("http://t", fetch=fetch))
    try:
        web = harness.connect("a.b.c", transport="ws")
        assert web.call(SAY, "hello from the browser") == {"ok": True, "as": "webby"}
        assert conn.take()[-1] == "<webby> hello from the browser|"
        hub.message(s, CP.encode("<yara> hello back|"))
        guest = harness.connect("", transport="ws")
        assert guest.call(SAY, "me too")["error"] == "choose a name first"
        assert guest.call(WHOAMI)["guest"] is True and guest.call(WHOAMI)["name"] == ""
        assert "taken by a user online" in guest.call(NICK, "YARA")["error"]
        assert "reserved" in guest.call(NICK, hub.config.bot_nick)["error"]
        assert "characters" in guest.call(NICK, "a|b")["error"]
        assert guest.call(NICK, "guest-1a2b") == {"ok": True, "name": "guest-1a2b"}
        assert guest.call(WHOAMI)["name"] == "guest-1a2b"
        assert guest.call(SAY, "me too", "guest-1a2b") == {"ok": True, "as": "guest-1a2b"}
        # D18: a hello is kept by the caller's own name; one naming another connection (its name,
        # its client id) moves nothing (libcvc 4.0.11 can't bind a caller to a registry entry).
        from sublevels.rpc import HELLO
        assert web.call(HELLO, "nicotina", "1", "guest-1a2b", "c0123456789abcdef")["name"] == "webby"
        assert "guest-1a2b" not in hub.declared and hub.declared["webby"] == ("nicotina", "1")
        assert conn.take()[-1] == "<guest-1a2b> me too|"
        # P3 §5: the app can't read room DMs yet (transfix/libcvc#1655), so a PM to an app user
        # says so, not "not online"; and an unknown room name still gets "not in the room".
        hub.message(s, CP.encode("$To: guest-1a2b From: yara $<yara> psst|"))
        assert conn.take()[-1] == ("$To: yara From: sublevels $<sublevels> guest-1a2b is "
                                   "on the sublevels app and can't receive private messages yet.|")
        hub.message(s, CP.encode("$To: [standup]nobody From: yara $<yara> psst|"))
        assert "is not in the room now" in conn.take()[-1]
        hub.publish()
        chat = web.get_tree(f"{hub.tree_path}.chat")
        lines = [(m["nick"], m["text"], m["kind"]) for _, m in sorted(
            chat["m"].items(), key=lambda kv: int(kv[0]))][-2:]
        assert lines == [("yara", "hello back", "chat"),
                         ("guest-1a2b", "me too", "bridged")]
        assert int(chat["head"]) == hub.chat_seq + 1
        assert chat["lines"].rsplit("\n", 1)[1].endswith("] guest-1a2b: me too")
        assert "yara" in web.get(f"{hub.tree_path}.users.names").split("\n")
        for _ in range(10):
            got = web.call(SAY, "flood")
        assert got["ok"] is False and "too fast" in got["error"]
    finally:
        server.host._authenticate = old
        hub.disconnect(s)


def test_one_main_chat_across_nmdc_the_app_and_the_room(room, harness, server):
    """D18 (EVERY_CLIENT §2, P3 §5): a line from NMDC, from the app (sublevels.say) or from the
    room's chat reaches every side once, and is never echoed back to its own side."""
    from sublevels.identity import Authenticator
    from sublevels.rpc import SAY

    hub = room
    s, conn = nmdc_login(hub, "zed")

    async def fetch(url, token):
        return 200, {"id": 7, "username": "webby", "enabled": True, "is_admin": False}

    old = server.host._authenticate
    server.host.authenticate(Authenticator("http://t", fetch=fetch))
    try:
        ann = harness.connect(name="ann")
        web = harness.connect("a.b.c", transport="ws")
        hub.message(s, CP.encode("<zed> from nmdc|"))
        ann.chat_post("from the room")
        assert web.call(SAY, "from the app")["ok"]
        nmdc = conn.take()
        room_lines = [m["text"] for m in ann.chat_messages()]
        hub.publish()
        chat = web.get_tree(f"{hub.tree_path}.chat")
        logged = [m["text"] for _, m in sorted(chat["m"].items(), key=lambda kv: int(kv[0]))]
        for text, nmdc_line in (("from nmdc", "<zed> from nmdc|"),
                                ("from the room", "<ann> from the room|"),
                                ("from the app", "<webby> from the app|")):
            assert nmdc.count(nmdc_line) == 1, (text, nmdc)  # NMDC users, the sender included
            assert room_lines.count(text) == 1, (text, room_lines)  # the room, never posted back
            assert logged.count(text) == 1, (text, logged)  # the app's view of the hub's chat
    finally:
        server.host._authenticate = old
        hub.disconnect(s)
