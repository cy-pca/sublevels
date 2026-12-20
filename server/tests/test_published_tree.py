"""What the hub publishes in the relay tree, and to whom (scope.py): a guest reads what an NMDC
guest is shown, so on a hub for registered users only no chat and no user list; a user's country
as NMDC shows it (country_prefix); a user's TX.WTF id beside the rows, for signed-in principals
only; the user-count series kept by the hub's own publish; no loopback TX.WTF address."""

from nmdc_fakes import World

from sublevels import scope
from sublevels.nmdc import HubConfig
from sublevels.nmdc.geo import Location
from sublevels.nmdc.txwtf_accounts import Grant
from sublevels.service import Service

GUEST = {"id": "guest:ws:ipv4:127.0.0.1:5000"}
USERS = {"joe.tok.x": {"id": 42, "username": "joe", "enabled": True, "is_admin": False},
         # a TX.WTF guest's session (DM3c): the app's guest, signed in by its device key
         "gst.tok.x": {"id": 77, "username": "guest-0123456789ab", "enabled": True,
                       "is_guest": True}}


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


def published(**config):
    tree = Tree()
    w = World(HubConfig(**config), tree=tree)
    return w, tree


def test_the_guest_scope_covers_every_key_publish_writes_but_the_accounts():
    w, tree = published()
    w.hub.read_scoped = True
    w.login("alice")
    w.hub.publish()
    t = tree.values[w.hub.tree_path]
    keys = {k for k in t if k != "users"} | {f"users.{k}" for k in t["users"]}
    assert keys == set(scope.HUB_ANYONE) | set(scope.HUB_GUESTS) | set(scope.HUB_ACCOUNTS)


def test_a_guest_on_a_registered_only_hub_reads_no_chat_and_no_users():
    class Hub:
        tree_path = "sublevels.hubs.main"

        class config:
            allow_guests = False

    got = scope.reads(GUEST, hub=Hub)
    assert "conf" not in got and "sublevels.hubs" not in got
    for k in ("chat", "users.rows", "users.list", "users.names", "users.rows_accounts"):
        assert f"sublevels.hubs.main.{k}" not in got
    for k in ("name", "topic", "documents", "nmdcs", "users.count"):
        assert f"sublevels.hubs.main.{k}" in got
    Hub.config.allow_guests = True
    got = scope.reads(GUEST, hub=Hub)
    assert "conf" in got and "sublevels.hubs.main.chat" in got
    assert "sublevels.hubs.main.users.rows_accounts" not in got
    assert scope.reads({"id": "txwtf:42"}, hub=Hub)[:4] == list(scope.SHARED)


class Links:
    """links.Links as scope reads it: guest principal id -> the principal it's linked to."""

    def __init__(self, **linked):
        self.links = {pid: {"principal": {"id": to}} for pid, to in linked.items()}


def test_a_txwtf_guest_reads_the_accounts_and_a_plain_guest_none():
    """C4's option (a): a TX.WTF guest (txguest:, or a guest connection linked to one) reads the
    rows' TX.WTF ids, for Message and Call; a plain relay guest still reads none (#212); and on a
    hub for registered users only, no guest reads any."""
    class Hub:
        tree_path = "sublevels.hubs.main"

        class config:
            allow_guests = True

    accounts = {f"sublevels.hubs.main.{k}" for k in scope.HUB_ACCOUNTS}
    assert accounts == {"sublevels.hubs.main.users.rows_accounts",
                        "sublevels.hubs.main.users.rows_nmdc_guests"}
    assert accounts <= set(scope.reads({"id": "txguest:77"}, hub=Hub))
    linked = Links(**{GUEST["id"]: "txguest:77"})
    assert accounts <= set(scope.reads(GUEST, links=linked, hub=Hub))
    assert not accounts & set(scope.reads(GUEST, hub=Hub))
    assert not accounts & set(scope.reads(GUEST, links=Links(**{"other": "txguest:77"}), hub=Hub))
    # a TX.WTF guest is a guest still: no files, and the rest a guest's
    got = scope.reads({"id": "txguest:77"}, hub=Hub)
    assert not any(k.startswith("sublevels.files") for k in got)
    assert set(got) - accounts == set(scope.reads(GUEST, hub=Hub))
    Hub.config.allow_guests = False
    assert not accounts & set(scope.reads({"id": "txguest:77"}, hub=Hub))
    assert not accounts & set(scope.reads(GUEST, links=linked, hub=Hub))


def test_over_the_relay_guests_follow_allow_guests_and_never_read_accounts(server, harness):
    from sublevels.identity import Authenticator

    host, hub = server.host, server.hub

    async def fetch(url, token):
        return (200, USERS[token]) if token in USERS else (401, {})

    old = host._authenticate, host._read_scope, hub.on_rescope, hub.config
    host.authenticate(Authenticator("http://t", fetch=fetch))
    path = hub.tree_path
    try:
        scope.install(host, hub, None)
        hub.publish()
        host.set_tree(f"{path}.users.rows_accounts", {"1": "5"})
        joe = harness.connect("joe.tok.x")
        guest = harness.connect("", transport="ws", peer="ipv4:127.0.0.1:5000")
        assert joe.get(f"{path}.users.rows_accounts.1") == "5"
        assert not guest.reads(f"{path}.users.rows_accounts.1")
        assert guest.get(f"{path}.users.rows_accounts.1") is None
        assert guest.get(f"{path}.name") == hub.config.name and guest.reads(f"{path}.chat.lines")
        hub.set_setting("allow_guests", False, by="test")  # asks every guest's scope again
        assert not guest.reads(f"{path}.chat.lines") and not guest.reads(f"{path}.users.rows.0")
        assert guest.get(f"{path}.users.names") is None and not guest.reads("conf.rooms")
        assert guest.get(f"{path}.name") == hub.config.name and guest.reads(f"{path}.users.count")
        assert joe.reads(f"{path}.chat.lines") and joe.reads(f"{path}.users.rows.0")
        hub.set_setting("allow_guests", True, by="test")
        assert guest.reads(f"{path}.chat.lines") and guest.reads(f"{path}.users.rows.0")
        # a TX.WTF guest's connection (DM3c) reads the rows' accounts: C4's option (a)
        txguest = harness.connect("gst.tok.x")
        assert txguest.get(f"{path}.users.rows_accounts.1") == "5"
        host.set_tree(f"{path}.users.rows_nmdc_guests", {"1": "1"})
        assert txguest.get(f"{path}.users.rows_nmdc_guests.1") == "1"
        assert guest.get(f"{path}.users.rows_nmdc_guests.1") is None
        assert txguest.reads(f"{path}.chat.lines")  # the rest as any guest's
    finally:
        host._authenticate, host._read_scope, hub.on_rescope, hub.config = old
        hub.read_scoped = False
        hub.publish()


def test_a_users_country_follows_country_prefix():
    for prefix, want in ((False, ""), (True, "GB")):
        w, tree = published(country_prefix=prefix)
        w.login("alice")
        u = next(u for u in w.hub.users.values() if u.nick == "alice")
        u.location = Location("GB", "England", "London")
        w.hub.publish()
        t = tree.values[w.hub.tree_path]["users"]
        assert [r["country"] for r in t["rows"] if r["nick"] == "alice"] == [want]
        assert [x["country"] for x in t["list"].values()] == [want]


def test_a_users_txwtf_id_is_beside_the_rows_and_only_with_a_scope():
    for scoped in (False, True):
        w, tree = published()
        w.hub.read_scoped = scoped
        w.login("alice")
        u = next(u for u in w.hub.users.values() if u.nick == "alice")
        u.grant = Grant("not-a-token", "alice", [], user_id="5")
        w.hub.publish()
        t = tree.values[w.hub.tree_path]["users"]
        assert all("account" not in r for r in t["rows"])
        i = next(i for i, r in enumerate(t["rows"]) if r["nick"] == "alice")
        assert t["rows_accounts"] == ({str(i): "5"} if scoped else {})


def test_an_nmdc_guests_account_is_marked_and_a_logins_not():
    """C4: an NMDC guest's TX.WTF guest (DM3b) can't answer a call (no app signs in as it), so its
    row is marked beside the accounts, and the app offers Call to a TX.WTF login's alone."""
    class TxGuest:
        user_id = "9"

    w, tree = published()
    w.hub.read_scoped = True
    w.login("alice")
    w.login("bob")
    users = {u.nick: u for u in w.hub.users.values()}
    users["alice"].grant = Grant("not-a-token", "alice", [], user_id="5")
    users["bob"].txwtf_guest = TxGuest()
    w.hub.publish()
    t = tree.values[w.hub.tree_path]["users"]
    i = {r["nick"]: str(i) for i, r in enumerate(t["rows"])}
    assert t["rows_accounts"] == {i["alice"]: "5", i["bob"]: "9"}
    assert t["rows_nmdc_guests"] == {i["bob"]: "1"}
    # unscoped: neither
    w.hub.read_scoped = False
    w.hub.publish()
    assert tree.values[w.hub.tree_path]["users"]["rows_nmdc_guests"] == {}


def test_the_hubs_publish_keeps_the_user_count_series():
    w, tree = published()
    ring = w.hub.analytics.rings["10s"]
    for t, n in ((10.0, 3), (20.0, 4)):
        ring.add(t, {"sessions.active": n})
    w.hub.publish()
    assert tree.values[w.hub.tree_path]["series"] == {"users": "3,4"}
    assert w.hub.analytics.public_series() == "3,4"


def test_a_loopback_txwtf_address_is_not_published():
    s = Service()
    for url, shown in (("http://127.0.0.1:8123", ""), ("http://localhost:8123", ""),
                       ("http://[::1]:8123", ""), ("https://tx.example.org", "https://tx.example.org"),
                       ("", "")):
        s.txwtf = {"mode": "embedded", "url": url}
        assert s.server_info()["txwtf"] == {"mode": "embedded", "url": shown}
    s.txwtf = {"mode": "embedded", "url": "http://127.0.0.1:8123"}
    s.server_info()
    assert s.txwtf["url"] == "http://127.0.0.1:8123"  # what the service keeps is its own
