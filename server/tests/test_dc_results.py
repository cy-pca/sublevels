"""FU2c (docs/CLIENT_FILES.md): a search's results served incrementally, ``sublevels.files.results``
with a cursor (``since``): the rows changed after it, paged; ``reset``, ``expired`` and ``done``;
the per-search store's caps; an older client's whole set; and one account never reading
another's."""

import hashlib

from nmdc_fakes import World

from sublevels.dc import files as F
from sublevels.dc import proxy as X
from sublevels.dc import tth as T
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "account": "42", "name": "joe"}
ANN = {"id": "txwtf:7", "account": "7", "name": "ann"}


def tth(i) -> str:
    return T.base32(hashlib.sha256(f"file {i}".encode()).digest()[:24])


def world(**kw):
    w = World(HubConfig(public_address="203.0.113.5:411", **kw))
    m = X.ProxyManager(w.hub, cert="c", key="k", clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    return w, m


def sr(s, nick, i, free=1, name=None):
    return (f"$SR {nick} Music\\{name or f'song {i}.flac'}\x05{900 + i} {free}/3\x05"
            f"TTH:{tth(i)} (1.2.3.4:411)\x05joe|")


def test_the_rows_changed_since_a_cursor_paged():
    w, m = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    b, _ = w.login("bob", ip="10.0.0.2")
    sid = F.search(w.hub, JOE, "song")["id"]
    for i in range(5):
        w.send(a, sr(a, "alice", i))
    r = F.results(w.hub, JOE, sid, since=0, limit=3)
    assert r["ok"] and [x["tth"] for x in r["rows"]] == [tth(0), tth(1), tth(2)]
    assert r["more"] and r["seq"] == 3 and not r["reset"] and not r["expired"]
    r = F.results(w.hub, JOE, sid, since=r["seq"], limit=3)
    assert [x["tth"] for x in r["rows"]] == [tth(3), tth(4)] and not r["more"] and r["seq"] == 5
    assert F.results(w.hub, JOE, sid, since=5)["rows"] == []  # nothing new
    # bob has file 1 too: its row comes again, whole, with both users (an upsert)
    w.send(b, sr(b, "bob", 1, free=2))
    r = F.results(w.hub, JOE, sid, since=5)
    assert [x["tth"] for x in r["rows"]] == [tth(1)] and r["seq"] == 6
    assert r["rows"][0]["sources"] == [{"nick": "alice", "free": 1, "total": 3},
                                       {"nick": "bob", "free": 2, "total": 3}]
    assert r["rows"][0]["free"] == 3
    assert not r["done"]
    w.clock.advance(w.hub.limits.sr_window + 1)  # the search's window is over
    r = F.results(w.hub, JOE, sid, since=6)
    assert r["done"] and r["rows"] == []
    assert F.results(w.hub, JOE, sid, since=0, limit=10_000)["rows"].__len__() == 5  # at most 500


def test_a_cursor_that_isnt_this_searchs_resets():
    w, m = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    sid = F.search(w.hub, JOE, "song")["id"]
    for i in range(3):
        w.send(a, sr(a, "alice", i))
    for bad in (99, -1):  # ahead of the search (another run's, another search's), or nonsense
        r = F.results(w.hub, JOE, sid, since=bad)
        assert r["reset"] and len(r["rows"]) == 3 and r["seq"] == 3
    assert not F.results(w.hub, JOE, sid, since="x")["ok"]


def test_a_search_expires_after_10_minutes_or_when_pushed_out():
    w, m = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    first = F.search(w.hub, JOE, "song")["id"]
    w.send(a, sr(a, "alice", 0))
    w.clock.advance(X.RESULTS_FOR - 1)
    assert not F.results(w.hub, JOE, first, since=0)["expired"]
    w.clock.advance(2)  # 10 minutes after its last result
    r = F.results(w.hub, JOE, first, since=0)
    assert r["expired"] and r["rows"] == [] and r["done"]
    assert F.results(w.hub, JOE, first)["expired"]  # the older form says so too
    ids = []
    for _ in range(X.SEARCHES_KEPT + 1):
        w.clock.advance(10)
        ids.append(F.search(w.hub, JOE, "song")["id"])
    assert F.results(w.hub, JOE, ids[0], since=0)["expired"]  # pushed out
    assert not F.results(w.hub, JOE, ids[-1], since=0)["expired"]
    assert len(m.proxies["joe"].found) == X.SEARCHES_KEPT


def test_an_older_client_gets_the_whole_set():
    w, m = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    b, _ = w.login("bob", ip="10.0.0.2")
    sid = F.search(w.hub, JOE, "song")["id"]
    w.send(a, sr(a, "alice", 0))
    w.send(a, sr(a, "alice", 1))
    w.send(b, sr(b, "bob", 1))
    r = F.results(w.hub, JOE, sid)
    assert r["ok"] and [x["tth"] for x in r["results"]] == [tth(1), tth(0)]  # the most shared first
    assert "rows" not in r


def test_the_caps_hold():
    w, m = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    sid = F.search(w.hub, JOE, "song")["id"]
    f = m.proxies["joe"].found[sid]
    for i in range(X.RESULT_ROWS + 20):  # straight into the store: past the per-responder cap
        f.take(X.S.Result("u%d" % (i % 7), f"song {i}.flac", 10, tth(i), 1, 3, "hub"), w.clock())
    assert len(f.rows) == X.RESULT_ROWS and f.dropped == 20
    for n in range(X.ROW_SOURCES + 5):
        f.take(X.S.Result(f"user{n}", "song 0.flac", 10, tth(0), 1, 3, "hub"), w.clock())
    assert len(f.rows[tth(0)]["sources"]) == X.ROW_SOURCES
    assert len(f.raw) <= X.RESULT_ROWS * 2
    r = F.results(w.hub, JOE, sid, since=0, limit=10_000)
    assert len(r["rows"]) == F.RESULTS_LIMIT and r["more"]


def test_one_account_never_reads_anothers_search():
    w, m = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    joes = F.search(w.hub, JOE, "song")["id"]
    w.send(a, sr(a, "alice", 0, name="joes secret song.flac"))
    anns = F.search(w.hub, ANN, "other")["id"]
    assert anns != joes  # one hub-wide counter
    # ann guessing joe's id, with a cursor of 0 or a stale one: nothing of joe's
    for since in (None, 0, 1, 5):
        r = F.results(w.hub, ANN, joes, since=since)
        assert r["expired"] and r.get("rows", r.get("results")) == []
    assert F.results(w.hub, JOE, joes, since=0)["rows"][0]["name"] == "joes secret song.flac"
    # a search id from a proxy that has gone (its account's next proxy starts afresh) is expired,
    # not another search's results
    m.drop(m.proxies["joe"], "its client is gone")
    again = F.search(w.hub, JOE, "song")["id"]
    assert again != joes and F.results(w.hub, JOE, joes, since=1)["expired"]


def test_search_ids_start_at_a_random_point_each_run():
    _, m1 = world()
    _, m2 = world()
    assert m1.next_search_id() != m2.next_search_id()
