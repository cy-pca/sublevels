"""P9 §2: hub-list pingers, and $HubINFO."""

import itertools

import pytest

from nmdc_fakes import World, labelled, myinfo
from sublevels import __version__
from sublevels.nmdc import HubConfig

PINGER = "NoHello NoGetINFO BotINFO"


def world(**kw):
    kw.setdefault("public_address", "hub.example.org")
    return World(HubConfig(name="Test Hub", topic="the $topic", owner="op@example.org",
                           max_users=500, min_share=1024, min_slots=2, max_hubs=10, **kw))


def test_hub_lists_hubinfo_in_its_supports():
    w = world()
    s, conn = w.login("alice")
    assert "$Supports NoGetINFO NoHello UserIP2 BotList HubTopic HubINFO UserCommand ZPipe0|" in conn.messages()


def test_a_pinger_is_answered_and_not_announced():
    w = world()
    a, ca = w.login("alice", share=5000)
    ca.take()
    p, cp = w.login("pinger", supports=PINGER, share=0)
    assert p.pinger and p.state == "online"
    out = cp.take()
    assert labelled(myinfo("alice", share=5000)) in out  # it reads the user list
    assert "$HubTopic the &#36;topic|" not in out  # no HubTopic in its $Supports
    assert not any(m.startswith("<sublevels>") for m in out)  # no message of the day
    assert ca.take() == []  # nobody hears of it
    assert list(w.hub.users) == ["alice"] and list(w.hub.pingers) == [p.id]
    w.send(p, "$BotINFO te-home.net pinger|")
    assert cp.take() == [f"$HubINFO Test Hub$hub.example.org:411$the &#36;topic$500$1024$2$10$"
                         f"sublevels {__version__}$op@example.org$$CP1252|"]  # no category set
    assert w.hub.stats()["users"] == 1 and w.hub.stats()["pingers"] == 1
    assert w.hub.counters.snapshot()["totals"]["pinger_visits"] == 1
    v = w.hub.visits[-1]
    assert (v["nick"], v["address"], v["botinfo"]) == ("pinger", "10.0.0.1", "te-home.net pinger")


def test_a_pinger_may_not_chat_search_or_connect():
    w = world()
    a, ca = w.login("alice")
    p, cp = w.login("pinger", supports=PINGER, share=0)
    ca.take()
    w.send(p, "<pinger> hello|", "$To: alice From: pinger $<pinger> hi|",
           "$Search 10.0.0.1:412 F?F?0?1?x|", "$ConnectToMe alice 10.0.0.1:412|",
           "$RevConnectToMe pinger alice|", myinfo("pinger", share=99))
    assert ca.take() == []
    assert w.hub.counters.snapshot()["drops"]["pinger"] == 5


def test_a_pinger_is_closed_after_a_minute():
    w = world()
    p, cp = w.login("pinger", supports=PINGER, share=0)
    w.clock.advance(59)
    assert not cp.closed
    w.clock.advance(2)
    assert cp.closed and p.close_reason == "pinger time limit" and not w.hub.pingers


def test_botinfo_from_a_user_takes_it_out_of_the_user_list():
    w = world()
    a, ca = w.login("alice")
    p, cp = w.login("checker", supports="NoHello NoGetINFO")
    ca.take()
    assert "checker" in w.hub.users
    w.send(p, "$BotINFO dchublist.biz|")
    assert ca.take() == ["$Quit checker|"]
    assert p.pinger and "checker" not in w.hub.users and p.id in w.hub.pingers
    assert cp.take()[-1].startswith("$HubINFO Test Hub$")
    assert w.hub.visits[-1]["botinfo"] == "dchublist.biz"


def test_botinfo_before_myinfo():
    w = world()
    s, conn = w.connect()
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", "$ValidateNick pinger|",
           "$BotINFO pwiam|", myinfo("pinger", share=0))
    assert s.pinger and s.state == "online" and "pinger" not in w.hub.users
    assert w.hub.visits[-1]["botinfo"] == "pwiam"


def test_hubinfo_never_gives_a_loopback_address():
    for addr in ("", "127.0.0.1:411", "localhost", "[::1]:411"):
        w = world(public_address=addr)
        assert w.hub.listed_address() == ""
        assert w.hub.hub_info().startswith("$HubINFO Test Hub$$")
    assert world(public_address="hub.example.org:4012").hub.listed_address() == \
        "hub.example.org:4012"
    assert world(public_address="[2001:db8::1]:411").hub.listed_address() == "[2001:db8::1]:411"


ICON = "https://sublevels.net/favicon.ico"
LOGO = "https://sublevels.net/wp-content/uploads/2019/12/cropped-sublevels-void-crop.png"


def test_a_pinger_gets_the_icon_the_logo_and_eleven_fields():
    """P9 §2 (Verlihub's answer): $SetIcon and $SetLogo when they are set, then $HubINFO with the
    category and the encoding, in that order."""
    w = world(hub_icon_url=ICON, hub_logo_url=LOGO, hub_category="SubLevels", codepage="cp1251")
    p, cp = w.login("pinger", supports=PINGER, share=0)
    cp.take()
    w.send(p, "$BotINFO te-home.net|")
    assert cp.take() == [f"$SetIcon {ICON}|", f"$SetLogo {LOGO}|",
                         f"$HubINFO Test Hub$hub.example.org:411$the &#36;topic$500$1024$2$10$"
                         f"sublevels {__version__}$op@example.org$SubLevels$CP1251|"]
    only_logo = world(hub_logo_url=LOGO)
    p, cp = only_logo.login("pinger", supports=PINGER, share=0)
    cp.take()
    only_logo.send(p, "$BotINFO x|")
    assert [m.split(" ", 1)[0] for m in cp.take()] == ["$SetLogo", "$HubINFO"]


def test_the_listing_settings():
    from sublevels.nmdc.config import HubConfig as C

    c = C.from_env({"SUBLEVELS_HUB_ICON_URL": ICON, "SUBLEVELS_HUB_LOGO_URL": LOGO,
                    "SUBLEVELS_HUB_CATEGORY": "SubLevels"})
    assert (c.hub_icon_url, c.hub_logo_url, c.hub_category) == (ICON, LOGO, "SubLevels")
    for bad in ("http://sublevels.net/favicon.ico", "https://a b/x.png", "https://x/$|"):
        with pytest.raises(ValueError, match="https://"):
            C.from_env({"SUBLEVELS_HUB_LOGO_URL": bad})
    with pytest.raises(ValueError, match="category"):
        C.from_env({"SUBLEVELS_HUB_CATEGORY": "a|b"})
    w = world()
    got = w.hub.set_setting("hub_logo_url", LOGO, by="joe")
    assert got["hub_logo_url"] == LOGO and got["encoding"] == "CP1252"
    assert "hub_logo_url" in got["settable"] and w.hub.actions[-1]["target"] == "hub_logo_url"
    with pytest.raises(ValueError):
        w.hub.set_setting("hub_icon_url", "ftp://x/icon.ico")
    assert w.hub.set_setting("hub_logo_url", "")["hub_logo_url"] == ""  # cleared: none is sent


@pytest.mark.parametrize("order", list(itertools.permutations(("supports", "nick", "key"))))
def test_a_pinger_burst_in_any_order_gets_hello_then_hubinfo(order):
    """P2 §1, P9 §2 (#103): te-home's pinger sends its login in one burst, $ValidateNick before
    $Key; any order reaches $Hello, and its $BotINFO gets $HubINFO."""
    w = world()
    s, conn = w.connect()
    conn.take()
    msgs = {"supports": f"$Supports {PINGER}|", "nick": "$ValidateNick TEPinger_x1|",
            "key": f"$Key {w.key_for(conn)}|"}
    w.send(s, *(msgs[o] for o in order))
    assert "$Hello TEPinger_x1|" in conn.take() and s.pinger
    w.send(s, "$Version 1,0091|", "$GetNickList|", myinfo("TEPinger_x1", share=0),
           "$BotINFO te-home.net pinger|")
    assert any(m.startswith("$HubINFO Test Hub$") for m in conn.take())
    assert s.online and not w.hub.users and list(w.hub.pingers) == [s.id]


def test_a_botinfo_before_login_is_answered_after_hello():
    w = world()
    s, conn = w.connect()
    conn.take()
    w.send(s, f"$Supports {PINGER}|", "$BotINFO te-home.net pinger|", "$ValidateNick TEPinger_x2|",
           f"$Key {w.key_for(conn)}|")
    out = conn.take()
    hello = out.index("$Hello TEPinger_x2|")
    assert any(m.startswith("$HubINFO Test Hub$") for m in out[hello + 1:])
    assert not any(m.startswith("$HubINFO") for m in out[:hello])
    w.send(s, "$Version 1,0091|", myinfo("TEPinger_x2", share=0))
    assert w.hub.visits[-1]["botinfo"] == "te-home.net pinger"


def test_a_pinger_that_waits_for_the_hubs_supports_gets_hello_and_hubinfo():
    """P2 §1 step 2 (#106): the hub answers the client's $Supports with its own at once, as
    Verlihub does; te-home's pinger sends $Supports and $Key, then waits for it before its nick."""
    w = world()
    s, conn = w.connect()
    conn.take()
    w.send(s, f"$Supports {PINGER}|", f"$Key {w.key_for(conn)}|")
    out = conn.take()
    assert [m for m in out if m.startswith("$Supports ")] == [
        "$Supports NoGetINFO NoHello UserIP2 BotList HubTopic HubINFO UserCommand ZPipe0|"]
    w.send(s, "$ValidateNick TEPinger_x3|")
    out = conn.take()
    assert "$Hello TEPinger_x3|" in out
    assert not any(m.startswith("$Supports ") for m in out)  # once per connection
    w.send(s, "$Version 1,0091|", "$GetNickList|", myinfo("TEPinger_x3", share=0),
           "$BotINFO te-home.net pinger|")
    assert any(m.startswith("$HubINFO Test Hub$") for m in conn.take())


def test_a_client_without_supports_gets_the_hubs_at_its_nick():
    w = world()
    s, conn = w.connect()
    conn.take()
    w.send(s, f"$Key {w.key_for(conn)}|", "$ValidateNick plain|")
    out = conn.take()
    assert sum(m.startswith("$Supports ") for m in out) == 1 and "$Hello plain|" in out
