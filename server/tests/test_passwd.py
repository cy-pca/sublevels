"""Migration gap G4: +passwd, for a registered user logged in with their password, over TLS."""

import pytest

from nmdc_fakes import World, myinfo
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts, hash_password


def accounts(db=None):
    a = Accounts(db)
    a.accounts = {}
    a.put("Dora", hash_password("one-time-pw"), "user", True)
    a.put("Oscar", hash_password("ops-pw-123"), "op")
    if db is not None:
        db.flush_sync()
    return a


def login(w, nick, password, *, tls=True):
    s, conn = w.connect("10.0.0.7", tls=tls)
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", f"$ValidateNick {nick}|",
           f"$MyPass {password}|", "$Version 1,0091|", myinfo(nick))
    return s, conn


def bot(conn) -> list[str]:
    return [m for m in conn.take() if m.startswith("<sublevels> ")]


def test_a_registered_user_changes_their_password():
    acc = accounts()
    w = World(HubConfig(), accounts=acc)
    s, conn = login(w, "dora", "one-time-pw")
    x, cx = login(w, "oscar", "ops-pw-123")
    assert s.state == "online" and s.account == "dora"
    conn.take()
    cx.take()
    w.send(s, "<dora> +passwd one-time-pw a-new-secret|")
    assert bot(conn) == ["<sublevels> Password changed. Use the new one from your next login.|"]
    assert not any("a-new-secret" in m or "one-time-pw" in m for m in cx.take())  # no one else
    assert acc.check("dora", "a-new-secret") and not acc.check("dora", "one-time-pw")
    assert acc.role("dora") == "user" and acc.location_exempt("dora")  # kept
    assert not any("a-new-secret" in str(e) or "one-time-pw" in str(e) for e in w.hub.actions)
    assert [e["action"] for e in w.hub.actions][-1] == "passwd"
    s2, c2 = login(w, "dora", "a-new-secret")
    assert s2.state == "online"


def test_the_new_password_alone_from_a_session_logged_in_with_it():
    """#109: +passwd <new>, the session having logged in with its password."""
    acc = accounts()
    w = World(HubConfig(), accounts=acc)
    s, conn = login(w, "dora", "one-time-pw")
    conn.take()
    w.send(s, "<dora> +passwd only-the-new-one|")
    assert bot(conn) == ["<sublevels> Password changed. Use the new one from your next login.|"]
    assert acc.check("dora", "only-the-new-one")


def test_by_private_message_to_the_bot():
    acc = accounts()
    w = World(HubConfig(), accounts=acc)
    s, conn = login(w, "dora", "one-time-pw")
    conn.take()
    w.send(s, "$To: sublevels From: dora $<dora> +passwd one-time-pw by-pm-secret|")
    assert any("Password changed" in m and m.startswith("$To: dora From: sublevels")
               for m in conn.take())
    assert acc.check("dora", "by-pm-secret")


@pytest.mark.parametrize("line,why", [
    ("+passwd", "Usage: +passwd [<current password>] <new password>"),
    ("+passwd one-time-pw a-new-secret extra", "Usage:"),
    ("+passwd one-time-pw short", "8 to 128 characters"),
    ("+passwd one-time-pw one-time-pw", "That is your current password."),
    ("+passwd guess something-long", "That is not your current password."),
])
def test_refusals(line, why):
    acc = accounts()
    w = World(HubConfig(), accounts=acc)
    s, conn = login(w, "dora", "one-time-pw")
    conn.take()
    w.send(s, f"<dora> {line}|")
    assert any(why in m for m in bot(conn))
    assert acc.check("dora", "one-time-pw")


def test_only_for_accounts_and_only_over_tls():
    acc = accounts()
    w = World(HubConfig(), accounts=acc)
    g, cg = w.login("guest")
    cg.take()
    w.send(g, "<guest> +passwd a b|")
    assert any("for registered nicks" in m for m in bot(cg))
    w = World(HubConfig(password_requires_tls=False), accounts=acc)
    w2 = World(HubConfig(password_requires_tls=True), accounts=acc)
    s, conn = login(w, "dora", "one-time-pw", tls=False)  # this hub takes plain passwords
    conn.take()
    w.send(s, "<dora> +passwd one-time-pw plain-is-allowed-here|")
    assert any("Password changed" in m for m in bot(conn))
    s, conn = login(w2, "dora", "plain-is-allowed-here", tls=False)
    assert conn.closed  # this one takes passwords over TLS only: never reaches +passwd


def test_help_lists_it_for_accounts_only():
    w = World(HubConfig(), accounts=accounts())
    s, conn = login(w, "dora", "one-time-pw")
    g, cg = w.login("guest")
    conn.take()
    cg.take()
    w.send(s, "<dora> +help|")
    w.send(g, "<guest> +help|")
    assert any("+passwd" in m for m in bot(conn)) and not any("+passwd" in m for m in bot(cg))


def test_wrong_current_passwords_count_as_wrong_logins():
    w = World(HubConfig(), accounts=accounts())
    s, conn = login(w, "dora", "one-time-pw")
    for _ in range(5):
        w.send(s, "<dora> +passwd guess something-long|")
    assert conn.closed and s.close_reason == "password retries exhausted"
    s, conn = login(w, "dora", "one-time-pw")
    assert conn.closed  # the same window as $MyPass: try again later


def test_kept_in_the_database(database):
    acc = accounts(database)
    w = World(HubConfig(), accounts=acc, db=database)
    s, conn = login(w, "dora", "one-time-pw")
    w.send(s, "<dora> +passwd one-time-pw kept-in-the-db|")
    database.flush_sync()
    again = Accounts(database)
    again.load(database.read_sync(Accounts.fetch))
    assert again.check("dora", "kept-in-the-db") and again.location_exempt("dora")
