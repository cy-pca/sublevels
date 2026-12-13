"""FU2c part 2 (docs/CLIENT_FILES.md): a proxy's latest search's results pushed to its account's own
subtree, ``sublevels.files.<key>.search``, which only that account's connections read (scope.py):
what changed, in numbered batches, at most every PUSH_EVERY seconds; ``done`` once the search's
window is over; replaced by the next search and cleared when the proxy goes. Nothing is written
when the relay doesn't scope reads."""

import hashlib
import json

from nmdc_fakes import World

from sublevels.dc import files as F
from sublevels.dc import proxy as X
from sublevels.dc import tth as T
from sublevels.nmdc import HubConfig

JOE = {"id": "txwtf:42", "account": "42", "name": "joe"}
BASE = "sublevels.files.u42.search"


class Tree:
    """A state tree as set_tree writes it: the subtree at a key replaced, the children it doesn't
    name removed."""

    def __init__(self):
        self.root = {}

    def set_tree(self, key, value):
        *up, last = key.split(".")
        node = self.root
        for k in up:
            node = node.setdefault(k, {})
            if not isinstance(node, dict):
                raise AssertionError(f"{key}: a value above it")
        node[last] = self._copy(value)

    def _copy(self, v):
        return {str(k): self._copy(x) for k, x in v.items()} if isinstance(v, dict) else str(v)

    def get(self, key):
        node = self.root
        for k in key.split("."):
            if not isinstance(node, dict) or k not in node:
                return None
            node = node[k]
        return node

    def batches(self):
        n = int(self.get(f"{BASE}.n"))
        return [json.loads(self.get(f"{BASE}.batch.{i}")) for i in range(1, n + 1)]


def tth(i) -> str:
    return T.base32(hashlib.sha256(f"file {i}".encode()).digest()[:24])


def sr(nick, i, free=1):
    return (f"$SR {nick} Music\\song {i}.flac\x05{900 + i} {free}/3\x05"
            f"TTH:{tth(i)} (1.2.3.4:411)\x05joe|")


def world(scoped=True):
    tree = Tree()
    w = World(HubConfig(public_address="203.0.113.5:411"), tree=tree)
    m = X.ProxyManager(w.hub, cert="c", key="k", clock=w.clock)
    m.listener, m.address, m.port = object(), "203.0.113.5:412", 412
    w.hub.dc = m
    w.hub.read_scoped = scoped
    return w, m, tree


def test_the_latest_search_is_pushed_in_batches_of_what_changed():
    w, m, tree = world()
    a, _ = w.login("alice", ip="10.0.0.1")
    b, _ = w.login("bob", ip="10.0.0.2")
    r = F.search(w.hub, JOE, "song")
    assert r["ok"] and r["path"] == BASE
    assert tree.get(BASE) == {"id": str(r["id"]), "n": "0", "done": "", "full": ""}
    for i in range(3):
        w.send(a, sr("alice", i))
    assert tree.get(f"{BASE}.n") == "0"  # not before PUSH_EVERY
    w.clock.advance(X.PUSH_EVERY)
    (one,) = tree.batches()
    assert [x["tth"] for x in one["rows"]] == [tth(0), tth(1), tth(2)] and one["seq"] == 3
    # bob has file 1 too: its row again, whole, with both users (an upsert), and only it
    w.send(b, sr("bob", 1, free=2))
    w.clock.advance(X.PUSH_EVERY)
    two = tree.batches()[1]
    assert [x["tth"] for x in two["rows"]] == [tth(1)] and two["seq"] == 4
    assert [s["nick"] for s in two["rows"][0]["sources"]] == ["alice", "bob"]
    # the cursor is sublevels.files.results's: a client falling back to polling goes on from it
    assert F.results(w.hub, JOE, r["id"], since=two["seq"])["rows"] == []
    assert tree.get(f"{BASE}.done") == ""
    w.clock.advance(w.hub.limits.sr_window)
    assert tree.get(f"{BASE}.done") == "1"
    # the next search replaces it: no batch of the last one is left
    w.clock.advance(10)
    r2 = F.search(w.hub, JOE, "song")
    assert tree.get(BASE) == {"id": str(r2["id"]), "n": "0", "done": "", "full": ""}
    w.clock.advance(10)  # one search in 10 s
    r3 = F.search(w.hub, JOE, "song")
    w.clock.advance(w.hub.limits.sr_window - 9)  # r2's window is over, r3's isn't
    assert tree.get(f"{BASE}.id") == str(r3["id"]) and tree.get(f"{BASE}.done") == ""
    w.clock.advance(10)
    assert tree.get(f"{BASE}.done") == "1"
    m.drop(m.proxies["joe"], "its client is gone")
    assert tree.get("sublevels.files.u42") == {}


def test_a_flush_writes_what_waits_in_batches_then_full(monkeypatch):
    monkeypatch.setattr(X, "PUSH_ROWS", 2)
    monkeypatch.setattr(X, "PUSH_BATCHES", 5)
    w, m, tree = world()
    sid = F.search(w.hub, JOE, "song")["id"]
    a, _ = w.login("alice", ip="10.0.0.1")
    for i in range(7):
        w.send(a, sr("alice", i))
    w.clock.advance(X.PUSH_EVERY)
    got = tree.batches()
    assert [len(b["rows"]) for b in got] == [2, 2, 2, 1] and got[-1]["seq"] == 7
    b, _ = w.login("bob", ip="10.0.0.2")
    for i in range(7, 12):  # from another user (one user's results to a search are capped)
        w.send(b, sr("bob", i))
    w.clock.advance(X.PUSH_EVERY)
    assert tree.get(f"{BASE}.n") == "5" and tree.get(f"{BASE}.full") == "1"
    assert m.proxies["joe"].push_full and not m.proxies["joe"].push_due  # nothing more pushed
    last = tree.batches()[-1]["seq"]  # the client polls the rest from the last batch's cursor
    assert [x["tth"] for x in F.results(w.hub, JOE, sid, since=last)["rows"]] == \
        [tth(i) for i in range(9, 12)]


def test_nothing_is_pushed_when_the_relay_doesnt_scope_reads():
    w, m, tree = world(scoped=False)
    a, _ = w.login("alice", ip="10.0.0.1")
    r = F.search(w.hub, JOE, "song")
    assert r["ok"] and "path" not in r
    w.send(a, sr("alice", 0))
    w.clock.advance(w.hub.limits.sr_window + 1)
    assert tree.get("sublevels.files") is None
    assert len(F.results(w.hub, JOE, r["id"], since=0)["rows"]) == 1  # polled as before


def test_a_hub_accounts_results_go_under_its_hashed_key():
    w, m, tree = world()
    me = {"id": "account:joe", "name": "joe"}
    r = F.search(w.hub, me, "song")
    from sublevels.scope import files_path
    assert r["path"] == f"{files_path('account:joe')}.search"
    assert tree.get(r["path"])["id"] == str(r["id"]) and tree.get("sublevels.files.u42") is None
