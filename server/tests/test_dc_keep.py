"""What the hub keeps of each account's DC proxy (FU2, sublevels.dc.keep): its queue and its
settings in the hub's database, by TX.WTF user id; downloads into TX.WTF storage going on while the
client is away and after a restart (CLIENT_FILES Q1), with the account checked and nothing shared
meanwhile; the account's settings on every device. The #200 review's findings are tested here by
name (B1, B2, S1-S6)."""

import asyncio
import time

import pytest

from nmdc_fakes import World
from sublevels.dc import files
from sublevels.dc import proxy as X
from sublevels.dc import tls
from sublevels.dc.keep import MAX_AGE, Kept
from sublevels.dc.queue import Item, Queue
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "name": "Joe", "account": "42"}
JOE_LOWER = {"id": "txwtf:77", "name": "joe", "account": "77"}  # another TX.WTF account (B1)
TTH = "LWPNACQDBZRYXW3VHJVCJ64QBZNGHOHHHZWCLNQ"


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return tls.ensure_cert(str(tmp_path_factory.mktemp("tls")))


class Store:
    """The embedded TX.WTF's accounts, as the proxy checks them (storage.TxwtfStore.account)."""

    def __init__(self):
        self.users = {42: {"username": "Joe", "enabled": True},
                      77: {"username": "joe", "enabled": True}}
        self.asked = 0

    async def account(self, user_id):
        self.asked += 1
        u = self.users.get(user_id)
        return dict(u) if u else None


def world(cert, kept=None, store=None, **kw):
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert=cert[0], key=cert[1], clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    if kept is not None:
        m.kept = kept
    m.store = store
    w.hub.dc = m
    return w, m


def item(i, state="queued", **kw):
    it = Item(i, TTH, 1000, f"file{i}.flac", "/Downloads", ["alice", "bob"], state=state, **kw)
    return it.row()


def hold(monkeypatch):
    """Downloads that start and then wait, as one waits for its sources."""
    gate = asyncio.Event()

    async def fetch(self, *a, **kw):
        await gate.wait()
        return {"ok": False, "error": "stopped", "failed": {}}
    monkeypatch.setattr(X.Proxy, "fetch", fetch)
    return gate


def record_shares(monkeypatch):
    shared = []
    monkeypatch.setattr(X.Proxy, "set_roots", lambda self, roots: (shared.append(
        (self.user_id, [r.tag for r in roots])), setattr(self, "roots", list(roots))))
    return shared


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)


def stop_all(m):
    for p in list(m.proxies.values()):
        m.drop(p, "the test is over")


# -- the database ---------------------------------------------------------------------------------

def test_the_queue_and_settings_outlive_a_restart_by_user_id(database):
    k = Kept(database)
    k.save_item(42, "Joe", item(1))
    k.save_item(42, "Joe", item(2, state="done", result={"file_id": 7, "url": "https://s3/x?sig"}))
    k.save_item(42, "Joe", item(3, state="running"))
    k.save_item(42, "Joe", item(4, state="failed", error="nobody has it"))
    k.drop_item(42, 4)
    k.save_item(77, "joe", item(1, state="done"))  # another account, the same folded nick
    k.save_item(9, "old", item(1, created=time.time() - MAX_AGE - 60))  # its sources are gone
    k.save_settings(42, "Joe", downloads_folder="/Music",
                    share_roots=[{"tag": "music", "name": "Music"}])
    database.flush_sync()
    again = Kept(database)
    assert asyncio.run(again.load())
    # at startup only what is still to do (S6), each account's own
    assert [r["id"] for r in again.queues[42]] == [1, 3] and 77 not in again.queues
    assert again.next_ids == {42: 4, 77: 2, 9: 2}  # no new row reuses a kept id
    assert again.settings[42] == {"username": "Joe", "downloads_folder": "/Music",
                                  "share_roots": [{"tag": "music", "name": "Music"}]}
    assert again.pending() == {42: "Joe"}  # the old one failed at load (S3)
    database.flush_sync()
    # the history, when the account's client opens its proxy; no presigned URL kept (S5)
    new = asyncio.run(again.load_history(42))
    assert [r["id"] for r in new] == [2] and new[0]["result"] == {"file_id": 7}
    assert [r["id"] for r in again.queues[42]] == [1, 2, 3]
    again.evict(42)
    assert [r["id"] for r in again.queues[42]] == [1, 3]
    third = Kept(database)
    asyncio.run(third.load())
    assert asyncio.run(third.load_history(9))[0]["state"] == "failed"


def test_a_failed_read_writes_nothing_and_answers_not_ok(cert):
    # S2: a failed read is never "nothing kept" (the client would bring a device's own)
    class BadDb:
        tries = 0

        async def read(self, fn):
            BadDb.tries += 1
            raise OSError("transient")

        def op(self, fn):
            raise AssertionError("nothing is written over what the database holds")
    k = Kept(BadDb())
    assert not asyncio.run(k.load()) and not k.ok
    assert k.save_settings(42, "Joe", downloads_folder="/x") is None
    w, m = world(cert, kept=k, store=Store())
    r = files.settings(w.hub, JOE)
    assert r["ok"] is False and "can't read" in r["error"]
    assert files.share(w.hub, JOE, "set", [{"tag": "music"}])["ok"] is False
    r = files.queue(w.hub, JOE, "add", {"tth": TTH, "size": 1, "name": "a", "sources": ["alice"]})
    assert r["ok"] is False and "can't read" in r["error"]
    asyncio.run(m.tend())  # each sweep reads it again
    assert BadDb.tries == 2


def test_a_restored_queue_takes_up_where_it_was():
    class P:
        user_id, account, manager = 42, "Joe", None
    q = Queue(P(), clock=time.monotonic)
    left = q.restore([item(1), item(4, state="running", tries=2), item(5, state="done"),
                      item(6, state="waiting")])
    assert left == 3 and q.next_id == 7 and q.busy()
    assert q.items[4].state == "queued" and q.items[4].tries == 2  # the attempt that was cut off
    assert q.items[6].state == "queued"  # its wait is over
    assert q.items[5].state == "done"
    q.restore([item(4, state="done")])  # one already here stays as it is
    assert q.items[4].state == "queued"
    q2 = Queue(P(), clock=time.monotonic)
    q2.restore([item(1, state="done"), item(2, state="failed")])
    assert not q2.busy()


# -- B1: one TX.WTF user's, never another's -------------------------------------------------------

def test_joe_and_joe_are_two_accounts(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        shared = record_shares(monkeypatch)
        k = Kept()
        k.save_item(42, "Joe", Item(1, TTH, 1000, "secret.pdf", "/Private", ["alice"],
                                    state="done", result={"file_id": 9,
                                                          "path": "/Private/secret.pdf"}).row())
        k.save_settings(42, "Joe", downloads_folder="/Private",
                        share_roots=[{"tag": "photos", "name": "Photos"}])
        w, m = world(cert, kept=k, store=Store())
        p, why = m.open(JOE_LOWER)
        assert p.user_id == 77 and p.queue.list() == [] and shared == []
        assert files.settings(w.hub, JOE_LOWER) == {"ok": True, "kept": False,
                                                    "downloads_folder": "", "share_roots": []}
        r = files.queue(w.hub, JOE_LOWER, "add", {"tth": TTH, "size": 5, "name": "b.flac",
                                                  "sources": ["bob"]})
        assert r["ok"] and k.queues[77][0]["name"] == "b.flac"
        assert [x["name"] for x in k.queues[42]] == ["secret.pdf"]  # 42's untouched
        # while 77's proxy holds the nick, 42 gets no proxy, and never 77's
        p42, why = m.open(JOE)
        assert p42 is None and "another account's proxy" in why
        m.drop(p, "its client is gone")
        p42, _ = m.open(JOE)
        assert p42.user_id == 42 and [i["name"] for i in p42.queue.list()] == ["secret.pdf"]
        assert shared == [(42, ["photos"])]
        stop_all(m)
    asyncio.run(go())


def test_a_restored_proxy_is_never_handed_to_another_user(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        shared = record_shares(monkeypatch)
        k = Kept()
        k.save_item(42, "Joe", item(1))
        w, m = world(cert, kept=k, store=Store())
        assert await m.restore() == 1
        p77, why = m.open(JOE_LOWER)
        assert p77 is None and "another account's proxy" in why
        assert files.share(w.hub, JOE_LOWER, "set", [{"tag": "photos"}])["ok"] is False
        assert shared == [] and m.proxies["joe"].user_id == 42
        stop_all(m)
    asyncio.run(go())


# -- restore, away, and B2's checks ----------------------------------------------------------------

def test_an_account_with_downloads_to_do_gets_its_proxy_back_away(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        shared = record_shares(monkeypatch)
        k = Kept()
        k.save_item(42, "Joe", item(1))
        k.save_item(7, "ann", item(1, state="done"))
        k.save_settings(42, "Joe", share_roots=[{"tag": "music", "name": "Music"}])
        store = Store()
        w, m = world(cert, kept=k, store=store)
        watcher, cw = w.login("watcher")
        cw.take()
        assert await m.restore() == 1 and store.asked == 1
        p = m.proxies["joe"]
        assert p.user_id == 42 and p.away and "ann" not in m.proxies
        assert shared == []  # S1: nothing shared without its client
        assert any(x.startswith("$MyINFO $ALL Joe ") for x in cw.take())  # listed for its sources
        # S3: the first try waits for the NMDC users to reconnect
        assert p.queue.items[1].state == "queued" and p.queue.pump() == 0
        w.clock.advance(X.RESTORE_GRACE + 1)
        assert p.queue.pump() == 1 and p.queue.items[1].tries == 1
        # its client, back, takes the same proxy, and its share comes back
        assert m.open(JOE)[0] is p and not p.away and shared == [(42, ["music"])]
        stop_all(m)
    asyncio.run(go())


@pytest.mark.parametrize("user, why", [
    (None, "gone"),
    ({"username": "Joe", "enabled": False}, "disabled"),
    ({"username": "Joseph", "enabled": True}, "renamed"),
])
def test_restore_checks_the_account_first(cert, user, why):
    async def go():
        k = Kept()
        k.save_item(42, "Joe", item(1))
        k.save_item(42, "Joe", item(2, state="waiting"))
        store = Store()
        if user is None:
            del store.users[42]
        else:
            store.users[42] = user
        w, m = world(cert, kept=k, store=store)
        assert await m.restore() == 0 and not m.proxies
        assert {r["state"] for r in k.queues[42]} == {"failed"}
        assert all(why in r["error"] for r in k.queues[42])
        assert k.pending() == {}
    asyncio.run(go())


def test_restore_leaves_a_nick_an_nmdc_user_holds_and_fails_a_banned_one(cert):
    async def go():
        k = Kept()
        k.save_item(42, "Joe", item(1))
        w, m = world(cert, kept=k, store=Store())
        nmdc, _ = w.login("Joe")  # an NMDC user has the nick: a later round
        assert await m.restore() == 0 and k.pending() == {42: "Joe"}
        w.hub.close(nmdc, "gone")
        w.hub.bans.add("nick", "joe", 3600, "testing", "op")
        assert await m.restore() == 0
        assert k.queues[42][0]["state"] == "failed" and "banned" in k.queues[42][0]["error"]
    asyncio.run(go())


def test_an_away_proxy_is_checked_and_dropped_when_its_account_is_disabled(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        store = Store()
        w, m = world(cert, kept=Kept(), store=store)
        p, _ = m.open(JOE)
        p.queue.restore([item(1)])
        p.queue.pump()
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert p.away and m.proxies["joe"] is p  # its downloads go on without its client
        store.users[42]["enabled"] = False
        w.clock.advance(X.CHECK_EVERY)
        m.sweep()
        await settle()
        assert "joe" not in m.proxies
        assert m.kept.queues[42][0]["state"] == "failed"
        assert "disabled" in m.kept.queues[42][0]["error"]
    asyncio.run(go())


# -- S1: sharing only with the client --------------------------------------------------------------

def test_an_away_proxy_shares_nothing_until_its_client_is_back(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        shared = record_shares(monkeypatch)
        w, m = world(cert, kept=Kept(), store=Store())
        assert files.share(w.hub, JOE, "set", [{"tag": "music", "name": "Music"}])["ok"]
        p = m.proxies["joe"]
        p.queue.restore([item(1)])
        p.queue.pump()
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert p.away and p.roots == [] and p.index is None  # nothing served or searched
        assert m.kept.settings[42]["share_roots"] == [{"tag": "music", "name": "Music"}]
        m.touch(JOE)  # its client's whoami
        assert not p.away and [r.tag for r in p.roots] == ["music"]
        assert shared == [(42, ["music"]), (42, ["music"])]
        stop_all(m)
    asyncio.run(go())


def test_going_away_kills_the_shares_handed_out_before(cert, monkeypatch):
    # the uploads already connected stop too (upload.Share.alive), not only new connections
    async def go():
        hold(monkeypatch)
        from sublevels.dc.share import ShareIndex
        w, m = world(cert, kept=Kept(), store=Store())
        p, _ = m.open(JOE)
        p.index = ShareIndex([])
        before = p.upload_share()
        assert before.alive()
        p.queue.restore([item(1)])
        p.queue.pump()
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert p.away and not before.alive() and p.upload_share() is None
        p.index = ShareIndex([])  # shared again with its client
        again = p.upload_share()
        assert again.alive()
        m.drop(p, "the test is over")  # a dropped proxy serves nothing either
        assert not again.alive()
    asyncio.run(go())


# -- S3: hub-wide bounds ------------------------------------------------------------------------------

def test_away_proxies_and_their_downloads_are_capped_hub_wide(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        k = Kept()
        store = Store()
        for uid in range(100, 106):
            store.users[uid] = {"username": f"user{uid}", "enabled": True}
            k.save_item(uid, f"user{uid}", item(1))
            k.save_item(uid, f"user{uid}", item(2))
        w, m = world(cert, kept=k, store=store, dc_proxy_downloads=3)
        m.away_max, m.away_downloads = 4, 5
        assert await m.restore() == 4  # the rest wait for room
        w.clock.advance(X.RESTORE_GRACE + 1)
        for p in m.proxies.values():
            p.queue.pump()
        assert m.away_running() == 5
        # a proxy whose client leaves while the away ones are at the cap waits for its client
        p, _ = m.open(JOE)
        p.queue.add(TTH, 1000, "a.flac", ["alice"])
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert "joe" not in m.proxies and m.kept.pending()[42] == "Joe"
        stop_all(m)
    asyncio.run(go())


def test_a_busy_proxy_outlives_its_client_and_an_idle_one_doesnt(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        w, m = world(cert, kept=Kept(), store=Store())
        p, _ = m.open(JOE)
        p.queue.restore([item(1)])
        p.queue.pump()
        m.open({"id": "txwtf:7", "name": "ann", "account": "7"})
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert "joe" in m.proxies and "ann" not in m.proxies
        stop_all(m)
        m.kept = Kept()
        p2, _ = m.open(JOE)
        p2.queue.restore([item(2, state="done")])
        w.clock.advance(X.IDLE + 1)
        m.sweep()
        assert "joe" not in m.proxies
    asyncio.run(go())


def test_switching_the_proxy_off_and_on_brings_back_the_downloads_to_do(cert, monkeypatch):
    async def go():
        hold(monkeypatch)
        w, m = world(cert, kept=Kept(), store=Store())
        p, _ = m.open(JOE)
        p.queue.add(TTH, 1000, "a.flac", ["alice"])
        p.queue.pump()
        w.hub.set_setting("dc_proxy", False)
        assert "joe" not in m.proxies
        assert await m.restore() == 0  # not while it's off
        w.hub.set_setting("dc_proxy", True)
        await settle()
        p2 = m.proxies["joe"]
        assert p2 is not p and p2.away and p2.queue.items[1].state == "queued"
        stop_all(m)
    asyncio.run(go())


# -- settings, and S4's bounds --------------------------------------------------------------------

def test_the_settings_are_the_accounts_on_every_device(cert):
    w, m = world(cert, kept=Kept(), store=Store())
    r = files.settings(w.hub, JOE)
    assert r == {"ok": True, "kept": False, "downloads_folder": "", "share_roots": []}
    r = files.settings(w.hub, JOE, "set", {"downloads_folder": "Music//Pink Floyd/"})
    assert r["ok"] and r["kept"] and r["downloads_folder"] == "/Music/Pink Floyd"
    assert not files.settings(w.hub, JOE, "set", {"downloads_folder": "/a/../b"})["ok"]
    assert files.settings(w.hub, {"id": "guest:x", "name": "g"})["ok"] is False
    other = {"id": "txwtf:42", "name": "Joe", "account": "42"}  # another device
    assert files.settings(w.hub, other)["downloads_folder"] == "/Music/Pink Floyd"
    # a hub with no TX.WTF storage to download into keeps no folder
    w2, m2 = world(cert, kept=Kept(), store=None)
    r = files.settings(w2.hub, JOE, "set", {"downloads_folder": "/Music"})
    assert r["ok"] is False and "storage" in r["error"]


def test_what_a_user_sends_is_bounded_before_it_is_kept(cert):
    # S4: a 70 kB nick or tag never reaches a TEXT column
    w, m = world(cert, kept=Kept(), store=Store())
    r = files.queue(w.hub, JOE, "add", {"tth": TTH, "size": 1, "name": "a",
                                        "sources": ["n" * 70000]})
    assert r["ok"] is False and "64 characters" in r["error"]
    r = files.share(w.hub, JOE, "set", [{"tag": "t" * 70000, "name": "x"}])
    assert r["ok"] is False and "128 characters" in r["error"]
    r = files.share(w.hub, JOE, "set", [{"tag": "music", "name": "n" * 300}])
    assert r["ok"] is False and "255 characters" in r["error"]
    it = Item(1, TTH, 1, "a", "/D", ["s"] * 40, error="e" * 9999,
              failed={f"x{i}" * 50: "why" * 200 for i in range(40)})
    row = it.row()
    assert len(row["sources"]) == 16 and len(row["error"]) == 500
    assert len(row["failed"]) == 16 and all(len(k) <= 64 and len(v) <= 200
                                            for k, v in row["failed"].items())
    assert m.kept.queues == {}


# -- the re-review (S-1 to S-4) ----------------------------------------------------------------------

def finishing(monkeypatch):
    """Downloads that run until the test finishes them, by (user id, name)."""
    gates, started = {}, []

    async def fetch(self, tth, size, name, *a, **kw):
        started.append((self.user_id, name))
        ev = gates.setdefault((self.user_id, name), asyncio.Event())
        await ev.wait()
        return {"ok": True, "file_id": 1, "failed": {}}
    monkeypatch.setattr(X.Proxy, "fetch", fetch)
    return gates, started


def test_the_away_slots_go_round_fairly_and_age_comes_first(cert, monkeypatch):
    # S-1: three away accounts with ten downloads each share the 4 hub-wide slots fairly, and a
    # download finishing gives its slot to the account served least recently, not to its own
    async def go():
        gates, started = finishing(monkeypatch)
        k, store = Kept(), Store()
        for uid in (1, 2, 3):
            store.users[uid] = {"username": f"u{uid}", "enabled": True}
            for i in range(1, 11):
                k.save_item(uid, f"u{uid}", Item(i, TTH, 1000, f"u{uid}-{i}", "/D",
                                                 ["alice"]).row())
        w, m = world(cert, kept=k, store=store, dc_proxy_downloads=3)
        assert await m.restore() == 3
        w.clock.advance(X.RESTORE_GRACE + 1)
        m.sweep()
        await settle()
        run = {uid: m.proxies[f"u{uid}"].queue.running() for uid in (1, 2, 3)}
        assert sum(run.values()) == 4 and min(run.values()) >= 1, run
        first = started[0]
        twice = next(uid for uid, n in run.items() if n == 2)
        assert first[0] == twice  # served first, and again when its turn came round
        gates[first].set()  # its download finishes: the slot goes to someone else
        await settle()
        run2 = {uid: m.proxies[f"u{uid}"].queue.running() for uid in (1, 2, 3)}
        assert run2[twice] == 1 and sum(run2.values()) == 4, run2
        # the age is checked before the cap: an old download fails though no slot is free
        p = m.proxies["u3"]
        oldest = min(i for i, it in p.queue.items.items() if it.state == "queued")
        p.queue.items[oldest].created -= MAX_AGE + 60
        m.sweep()
        assert p.queue.items[oldest].state == "failed" and "7 days" in p.queue.items[oldest].error
        stop_all(m)
    asyncio.run(go())


def test_a_restore_round_stops_at_the_first_tx_wtf_error_and_never_holds_up_the_sweep(cert):
    # S-2: TX.WTF slow and failing: one lookup, not one per account; the sweep loop's tend runs
    # as a task
    class Slow:
        asked = 0

        async def account(self, uid):
            Slow.asked += 1
            await asyncio.sleep(0.2)
            raise OSError("TX.WTF's database doesn't answer")

    async def go():
        k = Kept()
        for uid in range(1, 11):
            k.save_item(uid, f"u{uid}", item(1))
        w, m = world(cert, kept=k, store=Slow())
        t = time.monotonic()
        await m.tend()
        assert Slow.asked == 1 and time.monotonic() - t < 1.0
        assert k.pending() and not m.proxies  # nothing failed: a later round tries again
        m._restored_at = -1e9
        t = time.monotonic()
        m._spawn_tend()
        m._spawn_tend()  # one at a time
        assert time.monotonic() - t < 0.05 and m._tending is not None
        await m._tending
        assert Slow.asked == 2
    asyncio.run(go())


def test_a_proxy_opened_while_the_read_failed_takes_its_rows_when_it_recovers(cert, monkeypatch):
    # S-3: no new download may reuse a kept row's id
    class Res:
        def __init__(self, v):
            self.v = v

        def mappings(self):
            return self

        def all(self):
            return self.v

    class Db:
        fail = True
        rows = [dict(user_id=42, username="Joe",
                     **{**item(1), "name": "pending.flac", "sources": '["alice"]',
                        "failed": "{}", "result": "{}"})]

        async def read(self, fn):
            if self.fail:
                raise OSError("transient")

            class Conn:
                n = 0

                async def execute(c, q):
                    c.n += 1
                    return Res([] if c.n == 1 else (Db.rows if c.n == 2 else [(42, 1)]))
            return await fn(Conn())

        def op(self, fn):
            pass

    async def go():
        hold(monkeypatch)
        db = Db()
        k = Kept(db)
        await k.load()
        w, m = world(cert, kept=k, store=Store())
        p, _ = m.open(JOE)
        assert p.queue.next_id == 1 and not k.ok
        db.fail = False
        await m.tend()
        assert k.ok and sorted(p.queue.items) == [1] and p.queue.next_id == 2
        r = files.queue(w.hub, JOE, "add", {"tth": "A" * 39, "size": 5, "name": "new.flac",
                                            "sources": ["a"]})
        assert r["ok"], r
        assert [(x["id"], x["name"]) for x in k.queues[42]] == [(1, "pending.flac"),
                                                                 (2, "new.flac")]
        stop_all(m)
    asyncio.run(go())


def test_kept_json_fits_mysql_text_in_bytes(cert):
    # S-4: 16 roots of emoji at the call's limits; escaped, they came to 73,936 bytes
    written = []

    class Db:
        def op(self, fn):
            class Conn:
                async def execute(c, stmt, params=None):
                    if params:
                        written.extend(params)
            asyncio.run(fn(Conn()))
    w, m = world(cert, kept=Kept(Db()), store=Store())
    roots = [{"tag": f"{i:02d}" + "😀" * 126, "name": f"{i:02d}" + "😀" * 253} for i in range(16)]
    from sublevels.dc.share import Root
    assert all(Root.parse(r) for r in roots)
    m.kept.save_settings(42, "Joe", share_roots=roots)
    m.kept.save_item(42, "Joe", Item(1, TTH, 1, "😀" * 60, "/" + "😀" * 500, ["😀" * 64] * 16,
                                     error="😀" * 500,
                                     failed={f"{i:02d}" + "😀" * 62: "😀" * 200
                                             for i in range(16)}).row())
    big = max(len(v.encode("utf-8")) for row in written for v in row.values()
              if isinstance(v, str))
    assert big < 30_000, big  # MySQL's TEXT: 65,535 bytes
    assert "😀" in written[0]["share_roots"]  # UTF-8, not \u escapes
