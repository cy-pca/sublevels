"""What each relay principal reads (FU2c part 2, scope.py), through libcvc's ServerHarness: the tree
every connection read before, and only its own account's ``sublevels.files.<key>``, never
another's, under a guessed path or a stale one (a link that ended)."""

import asyncio

from sublevels import scope
from sublevels.links import Links

USERS = {"joe.tok.x": {"id": 42, "username": "joe", "enabled": True, "is_admin": False},
         "ann.tok.x": {"id": 7, "username": "ann", "enabled": True, "is_admin": False}}
JOES = "sublevels.files.u42.search"
ANNS = "sublevels.files.u7.search"


def test_the_scope_is_the_hubs_tree_and_the_accounts_own_files():
    shared = ["sublevels.server", "sublevels.hubs", "sublevels.hublist", "conf"]
    assert scope.reads({"id": "txwtf:42"}) == shared + ["sublevels.files.u42"]
    guest = scope.reads({"id": "guest:ws:ipv4:127.0.0.1:5000"})
    assert not any(p.startswith("sublevels.files") for p in guest)
    assert "conf" in guest and "sublevels.hubs.main.users.rows" in guest
    mine = scope.reads({"id": "account:Joe.Bloggs|x"})[-1]  # a hub account: its name hashed
    assert mine.startswith("sublevels.files.a") and mine.count(".") == 2
    assert mine != scope.reads({"id": "account:joe.bloggs|x"})[-1]


def test_an_account_reads_its_own_results_and_never_anothers(server, harness):
    from sublevels.identity import Authenticator

    host, hub = server.host, server.hub

    async def fetch(url, token):
        return (200, USERS[token]) if token in USERS else (401, {})

    auth = Authenticator("http://t", fetch=fetch)
    links = Links(lambda token: auth.session(token, "a link"))
    auth.on_admit = links.admit
    old = host._authenticate, host._read_scope
    host.authenticate(auth)
    try:
        scope.install(host, hub, links)
        assert hub.read_scoped
        host.set_tree(JOES, {"id": "5", "n": "1", "batch": {"1": '{"seq":1,"rows":[]}'}})
        host.set_tree(ANNS, {"id": "9", "n": "0"})
        joe, ann = harness.connect("joe.tok.x", transport="ws"), harness.connect("ann.tok.x")
        guest = harness.connect("", transport="ws", peer="ipv4:127.0.0.1:5000")
        for c in (joe, ann, guest):  # what every connection read before, still read
            assert c.reads("sublevels.server.version") and c.reads(f"{hub.tree_path}.name")
            assert c.get("sublevels.server.version") == server.service.version
        assert joe.get(f"{JOES}.id") == "5" and joe.get(f"{JOES}.batch.1").startswith("{")
        assert ann.get(f"{ANNS}.id") == "9"
        # another account's, by a guessed path, or the whole of sublevels.files: nothing
        for c, other in ((joe, ANNS), (ann, JOES), (guest, JOES), (guest, ANNS)):
            assert not c.reads(other) and c.get(f"{other}.id") is None
            assert c.get_tree(other) in (None, {})
            assert not c.reads("sublevels.files") and not c.reads("sublevels.files.u1")
        # a guest connection linked to joe reads joe's while linked, and not after sign-out
        pid = guest.principal["id"]
        asyncio.run(links.link(links.begin(pid), "joe.tok.x", "198.51.100.1"))
        assert guest.get(f"{JOES}.id") == "5" and not guest.reads(ANNS)
        links.unlink(pid)
        assert not guest.reads(JOES) and guest.get(f"{JOES}.id") is None  # a stale path
        # admitted again (a port used again) inherits nothing
        asyncio.run(links.link(links.begin(pid), "joe.tok.x", "198.51.100.1"))
        again = harness.connect("", transport="ws", peer="ipv4:127.0.0.1:5000")
        assert again.principal["id"] == pid and not again.reads(JOES)
        assert not guest.reads(JOES)  # the principal's other connection is re-scoped too
    finally:
        host._authenticate, host._read_scope = old
        hub.read_scoped = False
        host.set_tree("sublevels.files", {})
