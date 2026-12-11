"""TX.WTF's usernames are registered nicks (P2 §3, spec #91): no guest takes one, on NMDC or in
the app, compared after NFKC and case folding; the list is cached, refreshed, and kept through an
outage (reserved.py)."""

import asyncio

import pytest

from nmdc_fakes import World
from sublevels.nmdc import HubConfig
from sublevels.reserved import ReservedNames, fold, install_refresh_hook, refusal, txwtf_loader


def run(c):
    return asyncio.run(c)


def names(*n):
    async def load():
        return list(n)
    return ReservedNames(load)


def world(reserved, **kw):
    w = World(HubConfig(**kw))
    w.hub.reserved = reserved
    return w


def nmdc_login(w, nick):
    s, conn = w.connect()
    conn.take()
    w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", f"$ValidateNick {nick}|")
    return s, conn


def test_fold():
    assert fold("TFX") == fold("tfx") == fold("ｔｆｘ") and fold("Straße") == fold("STRASSE")


@pytest.mark.parametrize("nick", ["tfx", "TFX", "Tfx"])
def test_an_accounts_nick_is_refused_on_nmdc(nick):
    r = names("tfx")
    run(r.refresh())
    w = world(r)
    s, conn = nmdc_login(w, nick)
    out = conn.take()
    assert f"<sublevels> {refusal(nick)}|" in out and out[-1] == f"$ValidateDenide {nick}|"
    assert s.state == "closed" and w.hub.counters.snapshot()["refusals"]["nick_account"] == 1


def test_a_full_width_nick_on_a_utf8_hub():
    r = names("tfx")
    run(r.refresh())
    w = world(r, codepage="utf-8")
    s, conn = w.connect()
    conn.take()
    w.hub.message(s, b"$Supports NoHello|")
    from sublevels.nmdc.codec import CodePage

    w.hub.message(s, CodePage("cp1252").encode(f"$Key {w.key_for(conn)}|"))  # binary, as sent
    assert w.hub.counters.snapshot()["totals"].get("key_mismatch", 0) == 0
    w.hub.message(s, "$ValidateNick ｔｆｘ|".encode("utf-8"))
    assert s.state == "closed" and "$ValidateDenide ｔｆｘ|".encode("utf-8") in bytes(conn.data)


def test_other_nicks_and_no_list():
    r = names("tfx")
    run(r.refresh())
    s, _ = nmdc_login(world(r), "visitor")
    assert s.state != "closed"
    s, _ = nmdc_login(world(ReservedNames(None)), "tfx")  # no list at all: logins go ahead
    assert s.state != "closed"


def test_a_nick_taken_before_its_account_existed_is_kept():
    r = names()
    run(r.refresh())
    w = world(r)
    s, _ = w.login("newbie")
    r.load = names("newbie").load
    run(r.refresh())  # the account is created now
    assert s.state == "online"  # kept until they leave
    s2, _ = nmdc_login(w, "NEWBIE")
    assert s2.state == "closed"


def test_the_app_rename_and_a_linked_account():
    r = names("tfx")
    run(r.refresh())
    w = world(r, allow_guests=True)
    got, why = w.hub.native_name({"id": "guest:ws:1"}, "TFX")
    assert got == "" and why == refusal("TFX")
    assert w.hub.native_name({"id": "txwtf:1", "name": "tfx"}) == ("tfx", "")  # its own


def test_refresh_and_an_outage():
    calls = {"names": ["tfx"], "fail": False}

    async def load():
        if calls["fail"]:
            raise OSError("TX.WTF's database is away")
        return calls["names"]

    r = ReservedNames(load)
    assert not r.known and not r.holds("tfx")
    assert run(r.refresh()) and r.holds("TFX")
    calls["names"] = ["tfx", "ana"]
    run(r.refresh())
    assert r.holds("Ana")
    calls["fail"] = True
    assert not run(r.refresh()) and r.holds("ana") and "away" in r.error  # the last list kept


def test_the_loader_reads_txwtfs_user_table(tmp_path):
    import sqlalchemy as sa

    path = tmp_path / "txwtf.sqlite3"
    e = sa.create_engine(f"sqlite:///{path}")
    with e.begin() as c:
        c.execute(sa.text('CREATE TABLE "user" (id INTEGER PRIMARY KEY, username VARCHAR(256))'))
        c.execute(sa.text("INSERT INTO \"user\" (username) VALUES ('tfx'), ('Ana')"))
    r = ReservedNames(txwtf_loader(f"sqlite+aiosqlite:///{path}"))
    assert run(r.refresh()) and r.holds("TFX") and r.holds("ana") and not r.holds("bob")


def test_an_account_change_reads_the_list_again_soon():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    seen = []
    r = ReservedNames(None)
    r.soon = lambda loop=None: seen.append(1)
    app = FastAPI()

    @app.post("/user/register")
    def register():
        return {"ok": True}

    @app.get("/user/")
    def me():
        return {}

    install_refresh_hook(app, r)
    c = TestClient(app)
    c.get("/user/")
    assert seen == []
    c.post("/user/register")
    assert seen == [1]


def test_each_accounts_spelling_is_kept_for_its_login():
    # TX.WTF matches a username exactly and the hub folds nicks: a client typing TFX logs in as
    # its account, Tfx. Two accounts folding to one name (TX.WTF allows it) leave the nick as typed.
    r = names("Tfx", "dora", "Ada", "ada")
    assert run(r.refresh())
    assert r.spelling("TFX") == "Tfx" and r.spelling("tfx") == "Tfx"
    assert r.spelling("DORA") == "dora"
    assert r.spelling("ADA") == "ADA" and r.spelling("ada") == "ada"
    assert r.spelling("nobody") == "nobody"
