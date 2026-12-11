"""P2: login, nicks, passwords, $MyINFO and the user list."""

import pytest

from nmdc_fakes import ALL, World, labelled, myinfo
from sublevels import __version__
from sublevels.nmdc import HubConfig
from sublevels.nmdc.myinfo import parse


def test_on_connect_lock_then_hub_name():
    w = World(HubConfig(name="Test Hub"))
    s, conn = w.connect()
    first, second = conn.take()
    assert first.startswith("$Lock EXTENDEDPROTOCOL_sublevels_")
    assert first.endswith(f" Pk=sublevels {__version__}|")  # as Verlihub's (#118)
    assert second == "$HubName Test Hub|"


def test_full_login_sequence():
    w = World(HubConfig(topic="testing"))
    s, conn = w.connect()
    conn.take()
    w.send(s, f"$Supports {ALL} |", f"$Key {w.key_for(conn)}|", "$ValidateNick alice|")
    assert conn.take() == ["$Supports NoGetINFO NoHello UserIP2 BotList HubTopic HubINFO UserCommand ZPipe0|",
                           "$Hello alice|"]
    assert s.state == "info" and s.supports >= {"NoHello", "HubTopic"}
    w.send(s, "$Version 1,0091|", "$GetNickList|", myinfo("alice"))
    assert s.state == "online"
    out = conn.take()
    assert out[0].startswith("$MyINFO $ALL sublevels ")  # the bot first
    assert out[1] == labelled(myinfo("alice"))  # the newcomer's own, labelled (D18)
    assert out[2] == "$OpList sublevels$$|"
    assert out[3] == "$BotList sublevels$$|"
    assert out[4] == "$UserIP alice 10.0.0.1|"
    assert out[5] == "$HubName sublevels - testing|"  # to every client (P2 §7)
    assert out[6] == "$HubTopic testing|"  # and to HubTopic clients
    assert out[7].startswith("<sublevels> \r\n")  # the message of the day, one message
    assert out[7].endswith("+help for the hub's commands.\r\n|") and out[7] == out[-1]


def test_others_see_hello_and_myinfo():
    w = World()
    a, ca = w.login("alice", supports="UserIP2")  # no NoHello
    b, cb = w.login("bob", supports="NoHello NoGetINFO")
    ca.take()
    cb.take()
    c, cc = w.login("carol")
    assert ca.take() == ["$Hello carol|", labelled(myinfo("carol"))]
    assert cb.take() == [labelled(myinfo("carol"))]


def test_nicklist_for_clients_without_nohello():
    w = World()
    w.login("alice")
    s, conn = w.login("bob", supports="")
    out = conn.take()
    assert "$NickList sublevels$$alice$$bob$$|" in out
    assert not any(m.startswith("$MyINFO $ALL alice") for m in out)
    w.send(s, "$GetINFO alice bob|")
    assert conn.take() == [labelled(myinfo("alice"))]
    w.send(s, "$GetINFO sublevels bob|")
    assert conn.take()[0].startswith("$MyINFO $ALL sublevels ")


def test_nogetinfo_without_nohello_gets_list_and_infos():
    w = World()
    w.login("alice")
    s, conn = w.login("bob", supports="NoGetINFO")
    out = conn.take()
    assert "$NickList sublevels$$alice$$bob$$|" in out
    assert labelled(myinfo("alice")) in out


def test_topic_in_hub_name_without_hubtopic():
    w = World(HubConfig(name="H", topic="t"))
    s, conn = w.login("alice", supports="NoHello")
    assert "$HubName H - t|" in conn.take()


def test_nick_rules():
    hub = World().hub
    assert hub.nick_problem("alice") == ""
    assert hub.nick_problem("") == "length" and hub.nick_problem("x" * 65) == "length"
    for bad in ("a b", "a$b", "a|b", "<a", "a>", "a\x01b", "a\x85b"):
        assert hub.nick_problem(bad) == "characters", bad
    assert hub.nick_problem(".a") == "dots" and hub.nick_problem("a.") == "dots"
    assert hub.nick_problem("SubLevels") == "reserved"
    assert World(HubConfig(reserved_nicks=("Admin",))).hub.nick_problem("admin") == "reserved"


def test_taken_nick_case_insensitive():
    w = World()
    w.login("Alice")
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick aLICE|")
    assert conn.take()[-1] == "$ValidateDenide aLICE|"
    assert conn.closed
    assert w.hub.counters.refusals["nick_taken"] == 1


def test_validate_nick_before_key_is_taken_and_the_key_checked_after():
    """P2 §1 (#103): the order isn't enforced (te-home's pinger sends $ValidateNick first)."""
    w = World()
    s, conn = w.connect()
    conn.take()
    w.send(s, "$Supports NoHello|", "$ValidateNick alice|", f"$Key {w.key_for(conn)}|",
           "$Version 1,0091|", "$GetNickList|", myinfo("alice"))
    assert "$Hello alice|" in conn.take() and s.online
    assert "key_mismatch" not in w.hub.counters.snapshot()["totals"]
    s2, c2 = w.connect()
    c2.take()
    w.send(s2, "$ValidateNick bob|", "$Key wrong|")
    assert "$Hello bob|" in c2.take()
    assert w.hub.counters.snapshot()["totals"]["key_mismatch"] == 1


def test_no_key_at_all_is_counted_and_a_strict_hub_closes_it():
    w = World()
    s, conn = w.connect()
    conn.take()
    w.send(s, "$ValidateNick alice|", "$Version 1,0091|", myinfo("alice"))
    assert s.online and w.hub.counters.snapshot()["totals"]["key_mismatch"] == 1
    strict = World(HubConfig(strict_key=True))
    s, conn = strict.connect()
    strict.send(s, "$ValidateNick alice|")
    assert s.state == "closed" and s.close_reason == "$ValidateNick before $Key"


def test_myinfo_for_another_nick_closes_during_login():
    w = World()
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|", myinfo("bob"))
    assert conn.closed


def test_login_timeout():
    w = World()
    s, conn = w.connect()
    w.clock.advance(29)
    assert not conn.closed
    w.clock.advance(2)
    assert conn.closed and w.hub.counters.refusals["login_timeout"] == 1
    s2, conn2 = w.login("bob")
    w.clock.advance(60)
    assert not conn2.closed


def test_capacity():
    w = World(HubConfig(max_users=1))
    w.login("alice")
    s, conn = w.connect()
    out = conn.take()
    assert out[0].startswith("<sublevels> ") and out[1] == "$HubIsFull|"
    assert conn.closed


def test_quit_on_leave():
    w = World()
    a, ca = w.login("alice")
    b, cb = w.login("bob")
    cb.take()
    w.hub.disconnect(a)
    assert cb.take() == ["$Quit alice|"]
    assert "alice" not in w.hub.users and a.id not in w.hub.sessions


def test_myinfo_updates_rate_and_identical():
    w = World()
    a, ca = w.login("alice")
    b, cb = w.login("bob")
    cb.take()
    w.send(a, myinfo("alice"))  # byte-identical: not sent
    assert cb.take() == []
    w.send(a, myinfo("alice", share=2000))  # within 10 s of login: held
    w.send(a, myinfo("alice", share=3000))  # the newest replaces it
    assert cb.take() == []
    w.clock.advance(10)
    assert cb.take() == [labelled(myinfo("alice", share=3000))]
    w.clock.advance(11)
    w.send(a, myinfo("alice", share=4000))  # past the interval: at once
    assert cb.take() == [labelled(myinfo("alice", share=4000))]


def test_myinfo_parse():
    i = parse("$MyINFO $ALL bob hello <ncdc V:1.24,M:P,H:1/2/3,S:5>$ $Cable\x05$b@x$12345$")
    assert (i.nick, i.description, i.client, i.mode, i.slots, i.hubs) == \
        ("bob", "hello ", "ncdc", "P", 5, "1/2/3")
    assert (i.connection, i.flag, i.email, i.share) == ("Cable", 5, "b@x", 12345)
    plain = parse("$MyINFO $ALL bob $ $\x01$$0$")
    assert plain.mode == "?" and plain.tag == "" and plain.share == 0
    assert parse("$MyINFO $ALL bob only$two$") is None
    v6 = parse("$MyINFO $ALL bob <c V:1,M:AP,H:1/0/0,S:1>$ $x\x01$$1$", ipv6=True)
    assert v6.mode == "P"


def test_myinfo_bad_shape_is_dropped():
    w = World()
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|", "$MyINFO $ALL alice nope|")
    assert s.state == "info" and not conn.closed


class Accounts:
    def __init__(self, registered):
        self.registered = registered

    def is_registered(self, nick):
        return nick in self.registered

    def check(self, nick, password):
        return self.registered.get(nick) == password

    def is_operator(self, nick):
        return nick == "op"


NMDCS = "nmdcs://hub.example:411"


def test_a_registered_nick_logs_in_over_plain_nmdc_and_is_warned():
    # P2 §4 (Joe, 2026-12-11): a hub account's password is taken over plain NMDC by default, and
    # its user is told, last, to connect over TLS (a TX.WTF account's never is:
    # test_txwtf_accounts)
    w = World(HubConfig(nmdcs_address=NMDCS), accounts=Accounts({"alice": "pw"}))
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|")
    assert conn.take()[-1] == "$GetPass|"
    w.send(s, "$MyPass pw|", myinfo("alice"))
    out = conn.take()
    assert s.online
    assert out[-1].startswith("<sublevels> alice, you logged in with your password over an "
                              "unencrypted connection") and NMDCS in out[-1], out[-1]


def test_the_warning_is_the_admins_and_only_for_a_password_over_plain():
    acc = Accounts({"alice": "pw"})
    w = World(HubConfig(nmdcs_address=NMDCS, plain_password_warning="Use {nmdcs}, {nick}."),
              accounts=acc)
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|", "$MyPass pw|", myinfo("alice"))
    assert f"<sublevels> Use {NMDCS}, alice.|" in conn.messages()
    # over TLS, or a guest, or with no NMDCS address to point at: nothing
    s, conn = w.connect(tls=True)
    w.send(s, "$Key x|", "$ValidateNick alice|", "$MyPass pw|", myinfo("alice"))
    assert not any("Use nmdcs" in m for m in conn.messages())
    g, cg = w.connect()
    w.send(g, "$Key x|", "$ValidateNick guest1|", myinfo("guest1"))
    assert g.online and not any("Use nmdcs" in m for m in cg.messages())
    w2 = World(HubConfig(), accounts=acc)
    s, conn = w2.connect()
    w2.send(s, "$Key x|", "$ValidateNick alice|", "$MyPass pw|", myinfo("alice"))
    assert s.online and not any("unencrypted" in m for m in conn.messages())
    # an admin's "" says nothing
    w.hub.set_setting("plain_password_warning", "", "admin")
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|", "$MyPass pw|", myinfo("alice"))
    assert s.online and not any("Use nmdcs" in m for m in conn.messages())


def test_an_admin_may_take_passwords_over_tls_only():
    w = World(HubConfig(nmdcs_address=NMDCS), accounts=Accounts({"alice": "pw"}))
    settings = w.hub.set_setting("password_requires_tls", "true", "admin")
    assert settings["tls"]["password_requires_tls"] is True
    assert w.hub.documents.setting("password_requires_tls", "") == "1"  # kept with the documents
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|")
    out = conn.messages()
    assert conn.closed and "TLS" in out[-2] and "$GetPass|" not in out
    assert out[-1] == f"$ForceMove {NMDCS}|"  # as for a TX.WTF account (P2 §4)
    with pytest.raises(ValueError):
        w.hub.set_setting("plain_password_warning", "x" * 501, "admin")
    with pytest.raises(ValueError):
        w.hub.set_setting("plain_password_warning", "two\nlines", "admin")


def test_registered_nick_needs_tls_when_set():
    w = World(HubConfig(password_requires_tls=True), accounts=Accounts({"alice": "pw"}))
    s, conn = w.connect()
    w.send(s, "$Key x|", "$ValidateNick alice|")
    assert conn.closed and "TLS" in conn.messages()[-1]


def test_password_login_and_bad_password():
    w = World(accounts=Accounts({"alice": "pw", "op": "pw2"}))
    s, conn = w.connect(tls=True)
    w.send(s, "$Key x|", "$ValidateNick alice|")
    assert conn.take()[-1] == "$GetPass|"
    w.send(s, "$MyPass nope|")
    assert conn.take()[-1] == "$BadPass|" and conn.closed
    s2, conn2 = w.connect(tls=True)
    w.send(s2, "$Key x|", "$ValidateNick op|", "$MyPass pw2|")
    assert conn2.take()[-1] == "$Hello op|"
    w.send(s2, myinfo("op"))
    out = conn2.take()
    assert out[0] == "$LogedIn op|" and "$OpList sublevels$$op$$|" in out


def test_bad_password_rate():
    w = World(accounts=Accounts({"alice": "pw"}))
    for _ in range(5):
        s, conn = w.connect(tls=True)
        w.send(s, "$Key x|", "$ValidateNick alice|", "$MyPass nope|")
    s, conn = w.connect(tls=True)
    w.send(s, "$Key x|", "$ValidateNick alice|")
    assert conn.closed and "$GetPass|" not in conn.messages()
    assert w.hub.counters.refusals["bad_password_rate"] == 1


def test_registered_user_reconnecting_takes_the_nick_over():
    w = World(accounts=Accounts({"alice": "pw"}))
    s1, c1 = w.connect(tls=True)
    w.send(s1, "$Key x|", "$ValidateNick alice|", "$MyPass pw|", myinfo("alice"))
    assert s1.online
    s2, c2 = w.connect(tls=True)
    w.send(s2, "$Key x|", "$ValidateNick alice|", "$MyPass pw|", myinfo("alice"))
    assert c1.closed and s2.online and w.hub.users["alice"] is s2


def test_tls_required():
    w = World(HubConfig(tls_required=True, nmdcs_address="nmdcs://hub.example:4111"))
    s, conn = w.connect()
    out = conn.take()
    assert out[-1] == "$ForceMove nmdcs://hub.example:4111|" and conn.closed
    s2, conn2 = w.connect(tls=True)
    assert conn2.take()[0].startswith("$Lock ")
