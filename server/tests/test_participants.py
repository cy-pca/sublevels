"""D18 (docs/EVERY_CLIENT.md §1, P2 §5): everyone on the relay in the NMDC user list, labelled by
client; NMDC users labelled " [nmdc]"."""

from nmdc_fakes import ALL, World, labelled, myinfo

from sublevels.nmdc.config import HubConfig
from sublevels.participants import (Participant, Sync, clean_version, nick_safe, read,
                                    with_label)


class Registry:
    """The relay's tree as arisrvx holds it: ``arisrv.clients`` and the room's participants."""

    def __init__(self):
        self.nodes: dict[str, str] = {}

    def client(self, cid, name, *, active=True, conns=(), kind="unknown", verified=False):
        base = f"arisrv.clients.{cid}"
        for k in [k for k in self.nodes if k.startswith(base + ".")]:
            del self.nodes[k]
        self.nodes[f"{base}.active"] = "1" if active else "0"
        self.nodes[f"{base}.username"] = name
        self.nodes[f"{base}.kind"] = kind
        self.nodes[f"{base}.verified"] = "1" if verified else "0"
        for i, c in enumerate(conns, 1):
            for k, v in {"active": "1", "pid": "", "transport": "grpc", "engine": "0",
                         "version": "", **c}.items():
                self.nodes[f"{base}.connections.n{i}.{k}"] = v

    def participant(self, room, pid, *keys):
        for k in keys:
            self.nodes[f"conf.rooms.{room}.participants.{pid}.{k}.x"] = "0"

    def get(self, path, default=None):
        return self.nodes.get(path, default)

    def _children(self, path):
        pre = path + "."
        kids = {k[len(pre):].split(".")[0] for k in self.nodes if k.startswith(pre)}
        return sorted(kids) if kids else None


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


def p(name, label="sublevels", pid="ari_1", version="0.3.1"):
    return Participant(name, pid, label, version)


def info(name, label, version="0.3.1", labels=True):
    tag = f"<{label} V:{version},M:P,H:1/0/0,S:0>"
    return f"$MyINFO $ALL {name} {f'[{label}]' if labels else ''}{tag}$ $Ariadne\x01$$0$|"


# -- the label's place -----------------------------------------------------------------------------

def test_with_label_goes_before_the_tag():
    assert with_label("hi<++ V:0.1>", "nmdc") == "hi [nmdc]<++ V:0.1>"
    assert with_label("<++ V:0.1>", "nmdc") == "[nmdc]<++ V:0.1>"
    assert with_label("hi ", "nmdc") == "hi [nmdc]"
    assert with_label("", "cyprty") == "[cyprty]"
    assert with_label("[GB] hi<x>", "nmdc") == "[GB] hi [nmdc]<x>"


def test_names_and_versions_are_made_safe():
    assert nick_safe(" a b$c|d ") == "a_b_c_d"
    assert clean_version("sublevels 0.3.1, $|<x>") == "sublevels0.3.1x"


# -- reading the registry --------------------------------------------------------------------------

def test_read_takes_open_relay_connections_with_their_labels():
    r = Registry()
    r.client("c1", "visitor42", conns=[{"pid": "ari_1"}])
    r.client("c2", "gone", active=False, conns=[{"pid": "ari_2", "active": "0"}])
    r.client("c3", "walker", conns=[{"pid": "gl_3"}])
    r.participant("standup", "gl_3", "pose", "streams")
    r.client("c4", "plain", conns=[{"pid": "ari_4", "active": "0"}, {"pid": "ari_5"}])
    r.client("c5", "nmdcuser", conns=[{"pid": "", "transport": "nmdc", "engine": "1"}])
    r.client("c6", "shell", kind="nicotina", conns=[{"pid": "n_6", "version": "nicotina 1.2"}])
    r.participant("standup", "ari_5", "intent", "presence")  # a document: no conference state
    got = {x.name: x for x in read(r, "standup", {"visitor42": ("sublevels", "0.3.1")})}
    assert set(got) == {"visitor42", "walker", "plain", "shell"}
    assert (got["visitor42"].pid, got["visitor42"].label, got["visitor42"].version) == (
        "ari_1", "sublevels", "0.3.1")
    assert got["walker"].label == "cyprty"
    assert (got["plain"].pid, got["plain"].label) == ("ari_5", "ariadne")  # its newest open one
    assert (got["shell"].label, got["shell"].version) == ("nicotina", "nicotina1.2")
    assert got["shell"].client_id == "c6" and got["shell"].username == "shell"


def test_sync_keeps_the_last_list_when_the_registry_cant_be_read():
    w = World(HubConfig())
    w.hub.set_participants([p("visitor42")])

    class Broken:
        def _children(self, path):
            raise RuntimeError("relay away")
    Sync(w.hub, Broken(), "standup", w.clock.call_later).step()
    assert set(w.hub.participants) == {"visitor42"}


# -- in the NMDC user list -------------------------------------------------------------------------

def test_an_arrival_gets_hello_and_its_myinfo_and_a_departure_quit():
    w = World(HubConfig())
    a, ca = w.login("alice", supports="")  # no NoHello: $Hello first
    ca.take()
    w.hub.set_participants([p("visitor42")])
    assert ca.take() == ["$Hello visitor42|", info("visitor42", "sublevels")]
    w.hub.set_participants([p("visitor42")])  # unchanged: nothing sent
    assert ca.take() == []
    w.hub.set_participants([p("visitor42", "cyprty", version="1")])
    assert ca.take() == [info("visitor42", "cyprty", "1")]
    w.hub.set_participants([p("Visitor42")])  # a new name, if only in case: quit, then hello
    assert ca.take() == ["$Quit visitor42|", "$Hello Visitor42|", info("Visitor42", "sublevels")]
    w.hub.set_participants([])
    assert ca.take() == ["$Quit Visitor42|"]


def test_the_user_list_nick_list_and_getinfo_have_them():
    w = World(HubConfig())
    w.hub.set_participants([p("visitor42"), p("walker", "cyprty", "gl_1", "")])
    _, conn = w.login("alice")
    out = conn.take()
    assert info("visitor42", "sublevels") in out and info("walker", "cyprty", "0") in out
    s, c = w.login("bob", supports="")
    nicklist = next(m for m in c.take() if m.startswith("$NickList "))
    assert "visitor42$$" in nicklist and "walker$$" in nicklist
    w.send(s, "$GetINFO walker bob|")
    assert c.take() == [info("walker", "cyprty", "0")]


def test_a_participants_name_is_taken_on_nmdc_and_an_nmdc_user_wins_a_clash():
    w = World(HubConfig())
    w.hub.set_participants([p("visitor42")])
    assert w.hub.nick_problem("VISITOR42") == "taken"
    w.hub.set_participants([])
    a, ca = w.login("alice")
    w.hub.set_participants([p("alice"), p("visitor42")])
    assert set(w.hub.participants) == {"visitor42"}


def test_labels_off_leaves_nmdc_myinfo_verbatim_and_writes_only_the_tag():
    w = World(HubConfig(client_labels=False))
    a, ca = w.login("alice")
    ca.take()
    w.login("bob")
    w.hub.set_participants([p("visitor42")])
    out = ca.take()
    assert myinfo("bob") in out and info("visitor42", "sublevels", labels=False) in out


def test_nmdc_users_are_labelled_and_the_original_kept_for_the_identical_check():
    w = World(HubConfig())
    a, ca = w.login("alice")
    b, cb = w.login("bob")
    ca.take()
    cb.take()
    assert w.hub.users["alice"].info_text == myinfo("alice")  # as written
    w.clock.advance(30)
    w.send(a, myinfo("alice"))  # byte-identical to what alice wrote: not sent again
    assert cb.take() == []
    w.send(a, myinfo("alice", description="away"))
    assert cb.take() == [labelled(myinfo("alice", description="away"))]


def test_published_rows_and_count_have_them():
    tree = Tree()
    w = World(HubConfig(), tree=tree)
    w.login("alice")
    w.hub.set_participants([p("visitor42")])
    w.hub.publish()
    users = next(v for k, v in tree.values.items() if k.startswith("sublevels.hubs."))["users"]
    assert users["count"] == 2
    row = next(r for r in users["rows"] if r["nick"] == "visitor42")
    assert row["client"] == "sublevels" and row["description"] == "[sublevels]"
    assert users["names"].endswith("visitor42")


# -- private messages ------------------------------------------------------------------------------

class Bridge:
    def __init__(self):
        self.sent = []

    def online(self, s):
        pass

    offline = updated = online

    def dm_to(self, s, pid, target, body):
        self.sent.append((s.nick, pid, target, body))

    def reserves(self, k):
        return False

    def pm(self, s, target, body):
        return False


def test_a_pm_to_a_conference_client_is_a_room_dm_and_to_the_app_a_bot_answer():
    w = World(HubConfig())
    w.hub.bridge = Bridge()
    a, ca = w.login("alice")
    ca.take()
    w.hub.set_participants([p("visitor42"), p("walker", "cyprty", "gl_1", "")])
    ca.take()
    w.send(a, "$To: walker From: alice $<alice> hi there|")
    assert w.hub.bridge.sent == [("alice", "gl_1", "walker", "hi there")]
    assert ca.take() == []
    w.send(a, "$To: visitor42 From: alice $<alice> hello|")
    assert ca.take() == ["$To: alice From: sublevels $<sublevels> visitor42 is on the sublevels "
                         "app and can't receive private messages yet.|"]


# -- sublevels.hello -------------------------------------------------------------------------------

def test_hello_labels_a_guest_by_the_name_it_took_and_an_account_by_its_own():
    w = World(HubConfig())
    a, ca = w.login("alice")
    w.hub.set_participants([p("guest-1a2b", "ariadne", version=""), p("ada", "ariadne", "a_2", "")])
    ca.take()
    guest = {"id": "guest:grpc:127.0.0.1:5000"}
    assert not w.hub.declare(guest, "sublevels")["ok"]  # no name taken at the hub yet
    assert w.hub.native_name(guest, "guest-1a2b") == ("guest-1a2b", "")  # the app's sl-me-name
    assert w.hub.declare(guest, "sublevels", "0.3.1") == {
        "ok": True, "label": "sublevels", "name": "guest-1a2b"}
    assert ca.take() == [info("guest-1a2b", "sublevels")]
    assert w.hub.declared["guest-1a2b"] == ("sublevels", "0.3.1")
    account = {"id": "txwtf:7", "name": "ada"}
    assert w.hub.declare(account, "nicotina", "1.0")["name"] == "ada"
    assert ca.take() == [info("ada", "nicotina", "1.0")]
    assert not w.hub.declare(guest, "nmdc")["ok"]  # nmdc is the hub's own


def test_a_relay_client_may_keep_or_take_a_name_the_participant_list_has():
    # The relay keeps its clients' names unique; the hub can't tell whose a listed one is.
    w = World(HubConfig())
    w.hub.set_participants([p("guest-1a2b", "ariadne")])
    assert w.hub.native_name({"id": "guest:grpc:127.0.0.1:5000"}, "guest-1a2b") == (
        "guest-1a2b", "")


def test_a_guests_own_entry_listed_as_a_conference_client_is_still_its_own():
    # The app asks for its name (sublevels.nick) before its hello, so its own entry may be listed
    # by the relay's other signs (a conference client's state, cyprty) first: by the caller's own
    # registry record (ctx.client's client_id), the name is its own, not someone else's.
    w = World(HubConfig())
    w.hub.set_participants([Participant("guest-54fb", "ari_1", "cyprty", "", "c1", "guest-54fb")])
    guest = {"id": "guest:ws:ipv4:127.0.0.1:5000"}
    assert w.hub.native_name(guest, "guest-54fb", {"client_id": "c1"}) == ("guest-54fb", "")
    other = {"id": "guest:ws:ipv4:127.0.0.1:5001"}
    for record in ({"client_id": "c2"}, {"client_id": ""}, None):  # someone else's: still taken
        assert "taken by a user online" in w.hub.native_name(other, "guest-54fb", record)[1]


# -- names (P2 §3, D18 step 2) ---------------------------------------------------------------------

def reserved_hub(*names):
    from sublevels.reserved import ReservedNames, fold
    w = World(HubConfig())
    w.hub.reserved = ReservedNames(None)
    w.hub.reserved.names = {fold(n) for n in names}
    return w


def test_an_entry_holding_an_accounts_name_is_kept_out_of_nmdc_and_logged_once():
    r = Registry()
    r.client("c1", "TFX", conns=[{"pid": "ari_1"}])  # took an account's name with server.set
    r.client("c2", "ｔｆｘ2", conns=[{"pid": "ari_2"}])  # not an account's
    r.client("c3", "guest-0c3d", conns=[{"pid": "gl_3"}])
    w = reserved_hub("tfx", "ada")
    # Even the account's own hello can't vouch for an entry: the hub can't tell whose it is.
    w.hub.declare({"id": "txwtf:1", "name": "tfx"}, "sublevels")
    a, ca = w.login("alice")
    ca.take()
    sync = Sync(w.hub, r, "standup", w.clock.call_later)
    sync.step()
    assert set(w.hub.participants) == {"ｔｆｘ2", "guest-0c3d"}
    assert all(not m.startswith(("$Hello TFX", "$MyINFO $ALL TFX ")) for m in ca.take())
    r.client("c3", "Ada", conns=[{"pid": "gl_3"}])
    sync.step()
    sync.step()  # logged once each
    assert set(w.hub.participants) == {"ｔｆｘ2"}
    assert [x["target"] for x in w.hub.actions if x["action"] == "refused_name"] == ["TFX", "Ada"]


def test_a_hello_naming_another_connection_renames_and_relabels_nothing():
    """Client ids aren't secret (ops see them): a hello carrying another connection's name or
    client id must not move that connection's name or label (libcvc 4.0.11 can't bind them)."""
    r = Registry()
    r.client("c2", "bob", conns=[{"pid": "ari_2"}])
    r.client("c3", "mallory", conns=[{"pid": "ari_3"}])
    w = reserved_hub("ada")
    linked = {"id": "txwtf:9", "name": "ada", "via": "link"}
    assert w.hub.declare(linked, "nicotina", "9")["name"] == "ada"  # its own name only
    Sync(w.hub, r, "standup", w.clock.call_later).step()
    got = {x.name: x for x in w.hub.participants.values()}
    assert set(got) == {"bob", "mallory"}  # nobody listed as ada
    assert got["bob"].label == "ariadne" and got["mallory"].label == "ariadne"


def test_a_guest_cant_take_a_conference_clients_name_at_the_hub():
    w = World(HubConfig())
    w.hub.set_participants([p("walker", "cyprty", "gl_1", ""), p("visitor42", "sublevels")])
    guest = {"id": "guest:grpc:127.0.0.1:6000"}
    assert "taken by a user online" in w.hub.native_name(guest, "Walker")[1]


def test_a_hub_accounts_name_is_owned_too():
    class Accounts:
        def is_registered(self, nick):
            return nick.casefold() == "hubop"
    w = World(HubConfig(), accounts=Accounts())
    assert w.hub.name_owned("HubOp") and not w.hub.name_owned("someone")


# -- the account on a row (DM1) --------------------------------------------------------------------

def rows_of(tree):
    """The published rows by nick, each with its account (beside the rows, rows_accounts)."""
    users = next(v for k, v in tree.values.items() if k.startswith("sublevels.hubs."))["users"]
    assert all("account" not in r for r in users["rows"])
    acc = users["rows_accounts"]
    return {r["nick"]: {**r, **({"account": acc[str(i)]} if str(i) in acc else {})}
            for i, r in enumerate(users["rows"])}


def accounts(tree):
    return {n: r.get("account", "") for n, r in rows_of(tree).items() if n != "sublevels"}


def relay(*clients):
    """A hub reading a registry of CLIENTS (cid, name, pids, verified), synced once."""
    r = Registry()
    for cid, name, pids, verified in clients:
        r.client(cid, name, conns=[{"pid": pid} for pid in pids], verified=verified)
    tree = Tree()
    w = World(HubConfig(), tree=tree)
    w.hub.read_scoped = True  # the relay scopes reads: the accounts are written
    sync = Sync(w.hub, r, "standup", w.clock.call_later)
    sync.step()
    return w, r, sync, tree


def seen(cid, verified=True):
    """A call's ctx.client, as libcvc 4.0.14 fills it."""
    return {"client_id": cid, "username": "", "verified": verified}


def test_a_relay_row_carries_the_txwtf_account_its_own_connection_acts_as():
    """Signed in, or linked (``via``): the record's one open connection, its device verified.
    A guest's or a hub account's calls clear it."""
    w, r, sync, tree = relay(("c1", "ada", ["ari_1"], True), ("c2", "guest-0c3d", ["ari_2"], True),
                             ("c3", "linked", ["ari_3"], True), ("c4", "hubby", ["ari_4"], True))
    w.hub.note_client(seen("c1"), {"id": "txwtf:7", "account": "7", "name": "ada"})
    w.hub.note_client(seen("c2"), {"id": "guest:grpc:127.0.0.1:5000"})
    w.hub.note_client(seen("c3"), {"id": "txwtf:9", "account": "9", "name": "bea",
                                   "via": "guest:ws:127.0.0.1:6000"})
    w.hub.note_client(seen("c4"), {"id": "account:Hubby", "account": "Hubby"})
    w.hub.note_client(None, {"id": "txwtf:8", "account": "8"})  # no record: nothing to key on
    w.hub.publish()
    assert accounts(tree) == {"ada": "7", "guest-0c3d": "", "linked": "9", "hubby": ""}
    assert all(isinstance(v, str) for row in rows_of(tree).values() for v in row.values())
    # signed out (or unlinked): the next call acts as the guest, and the account goes
    w.hub.note_client(seen("c3"), {"id": "guest:ws:127.0.0.1:6000"})
    w.hub.publish()
    assert accounts(tree)["linked"] == ""


def test_a_txwtf_guests_row_carries_its_account():
    """DM3c: an app guest linked to a TX.WTF guest of its own (``txguest:``) acts as it for its
    DMs: its row carries that guest's TX.WTF id, as a linked account's does, so Message opens
    their conversation and an NMDC login's $To: to it is kept there (DM3a)."""
    w, r, sync, tree = relay(("c5", "zed", ["ari_5"], True))
    w.hub.note_client(seen("c5"), {"id": "txguest:12", "account": "12",
                                   "name": "guest-0123456789ab", "roles": [], "guest": True,
                                   "via": "guest:ws:127.0.0.1:7000"})
    w.hub.publish()
    assert accounts(tree) == {"zed": "12"}


def test_a_client_id_several_connections_share_shows_no_account():
    """A client id is a device's, and an identifier, not a credential: every page behind the
    site's proxy with no device id hashes to one. Another connection's whoami on it must never put
    its account on this row, whose Message would then reach the caller."""
    # unverified (the page with no device identity): never
    w, r, sync, tree = relay(("cWEB", "victim", ["ari_v"], False))
    w.hub.note_client(seen("cWEB", verified=False), {"id": "guest:ws:127.0.0.1:5001"})
    w.hub.note_client(seen("cWEB", verified=False), {"id": "txwtf:666", "account": "666"})
    w.hub.publish()
    assert accounts(tree) == {"victim": ""}
    # verified, but two connections open: whose call it was can't be told
    w, r, sync, tree = relay(("cTAB", "tabs", ["ari_1", "ari_2"], True))
    w.hub.note_client(seen("cTAB"), {"id": "txwtf:666", "account": "666"})
    w.hub.publish()
    assert accounts(tree) == {"tabs": ""}
    # one connection when noted, then a second opens: the row is the newest, and shows none
    w, r, sync, tree = relay(("cDEV", "dev", ["ari_1"], True))
    w.hub.note_client(seen("cDEV"), {"id": "txwtf:7", "account": "7"})
    w.hub.publish()
    assert accounts(tree) == {"dev": "7"}
    r.client("cDEV", "dev", conns=[{"pid": "ari_1"}, {"pid": "ari_2"}], verified=True)
    sync.step()
    w.hub.publish()
    assert accounts(tree) == {"dev": ""}


def test_a_call_link_never_becomes_replaces_or_changes_a_row():
    """C4 (docs/CALLS.md §9): a call link is a second relay connection from the same device,
    admitted by a TX.WTF call token into ``call-<id>``. The registry names its call on the
    connection (libcvc's client_registry: ``connections.<n>.call``, ``sub``, ``guest``). The row
    keeps its pid and its account, and nothing new is listed; when the call ends, the same."""
    w, r, sync, tree = relay(("cADA", "ada", ["ari_1"], True))
    w.hub.note_client(seen("cADA"), {"id": "txwtf:7", "account": "7", "name": "ada"})
    w.hub.publish()
    before = rows_of(tree)
    assert accounts(tree) == {"ada": "7"}
    pid = {p.name: p.pid for p in w.hub.participants.values()}["ada"]
    # the call link: the newest connection, on ws, naming its call
    call = {"pid": "call_x1", "transport": "ws", "call": "M7MUEyGCJ0tFcMJyI1DsZQ", "sub": "7",
            "guest": "0"}
    r.client("cADA", "ada", conns=[{"pid": "ari_1"}, call], verified=True)
    sync.step()
    w.hub.publish()
    assert {p.name: p.pid for p in w.hub.participants.values()}["ada"] == pid == "ari_1"
    assert accounts(tree) == {"ada": "7"}
    assert rows_of(tree) == before
    # another device's record with a call link alone (a guest's, say): never listed
    r.client("cCALL", "guest-9f00", conns=[{**call, "pid": "call_x2", "sub": "guest:ab",
                                           "guest": "1"}], verified=True)
    sync.step()
    w.hub.publish()
    assert set(rows_of(tree)) == set(before)
    # the call over: its connection closed, the row as it was
    r.client("cADA", "ada", conns=[{"pid": "ari_1"}, {**call, "active": "0"}], verified=True)
    r.client("cCALL", "guest-9f00", active=False, conns=[{**call, "active": "0"}])
    sync.step()
    w.hub.publish()
    assert accounts(tree) == {"ada": "7"} and rows_of(tree) == before


def test_a_connection_that_never_asked_inherits_nothing():
    """The account belongs to the connection that asked: a later connection on the same record
    (a cyprty client, say, which never calls whoami) doesn't show it, within the TTL or after."""
    w, r, sync, tree = relay(("cDEV", "dev", ["ari_1"], True))
    w.hub.note_client(seen("cDEV"), {"id": "txwtf:7", "account": "7"})
    r.client("cDEV", "dev", conns=[{"pid": "gl_9"}], verified=True)  # ari_1 gone, gl_9 came
    sync.step()
    w.hub.publish()
    assert accounts(tree) == {"dev": ""}


def test_an_account_lapses_after_the_ttl_and_the_row_is_published_again():
    """libcvc tells the hub nothing when a connection closes: a connection not heard from for
    CLIENT_ACCOUNT_TTL seconds loses its account, and the hub publishes again then, unasked."""
    from sublevels.nmdc.hub import CLIENT_ACCOUNT_TTL

    w, r, sync, tree = relay(("c1", "ada", ["ari_1"], True))
    w.hub.note_client(seen("c1"), {"id": "txwtf:7", "account": "7"})
    w.hub.publish()
    w.clock.advance(CLIENT_ACCOUNT_TTL - 1)
    w.hub.note_client(seen("c1"), {"id": "txwtf:7", "account": "7"})  # the app's whoami
    w.clock.advance(CLIENT_ACCOUNT_TTL - 1)
    assert accounts(tree) == {"ada": "7"}
    w.clock.advance(5)  # no call, no publish asked for: the expiry's own
    assert accounts(tree) == {"ada": ""}
    assert w.hub.client_accounts == {}


def test_a_client_id_gone_from_the_registry_loses_its_account_at_once():
    w, r, sync, tree = relay(("c1", "ada", ["ari_1"], True))
    w.hub.note_client(seen("c1"), {"id": "txwtf:7", "account": "7"})
    r.client("c1", "ada", active=False)
    sync.step()
    assert "c1" not in w.hub.client_accounts


def test_one_account_holds_a_bounded_number_of_client_ids():
    from sublevels.nmdc.hub import ACCOUNT_CLIENTS

    clients = [(f"c{i}", f"dev{i}", [f"ari_{i}"], True) for i in range(ACCOUNT_CLIENTS + 3)]
    w, r, sync, tree = relay(*clients)
    for i in range(ACCOUNT_CLIENTS + 3):
        w.clock.advance(1)
        w.hub.note_client(seen(f"c{i}"), {"id": "txwtf:7", "account": "7"})
    assert len(w.hub.client_accounts) == ACCOUNT_CLIENTS
    assert "c0" not in w.hub.client_accounts and f"c{ACCOUNT_CLIENTS + 2}" in w.hub.client_accounts


def test_without_the_registry_no_relay_row_has_an_account():
    tree = Tree()
    w = World(HubConfig(), tree=tree)
    w.hub.read_scoped = True  # the relay scopes reads: the accounts are written
    w.hub.set_participants([Participant("ada", "ari_1", "sublevels", client_id="c1")])
    w.hub.note_client(seen("c1"), {"id": "txwtf:7", "account": "7"})
    w.hub.publish()
    assert accounts(tree) == {"ada": ""}


def test_a_dc_proxys_row_carries_its_account():
    tree = Tree()
    w = World(HubConfig(), tree=tree)
    w.hub.read_scoped = True  # the relay scopes reads: the accounts are written
    w.hub.set_participants([Participant("ada", "proxy:ada", "sublevels", proxy=True, account="7")])
    w.hub.publish()
    assert rows_of(tree)["ada"]["account"] == "7"


# -- DM2: NMDC private messages to the app, as room DMs ---------------------------------------------

def test_a_pm_to_an_app_that_reads_room_dms_is_a_room_dm():
    """DM2: an app connection that said in sublevels.hello it reads room DMs ("dm", on a libcvc
    with the room and chat verbs on relay: documents) gets an NMDC user's private message as a
    room DM through the bridge; an app that didn't say so still gets the bot's answer for it."""
    r = Registry()
    r.client("c1", "visitor42", conns=[{"pid": "ari_1"}])
    r.client("c2", "oldapp", conns=[{"pid": "ari_2"}])
    w = World(HubConfig())
    w.hub.bridge = Bridge()
    a, ca = w.login("alice")
    sync = Sync(w.hub, r, "standup", w.clock.call_later)
    sync.step()
    w.hub.note_reader({"client_id": "c1"}, "dm")
    w.hub.note_reader({"client_id": "c2"}, "")
    ca.take()
    w.send(a, "$To: visitor42 From: alice $<alice> hi there|")
    assert w.hub.bridge.sent == [("alice", "ari_1", "visitor42", "hi there")]
    assert ca.take() == []
    w.send(a, "$To: oldapp From: alice $<alice> hello|")
    assert len(w.hub.bridge.sent) == 1
    assert ca.take() == ["$To: alice From: sublevels $<sublevels> oldapp is on the relay and "
                         "can't receive private messages yet.|"]


def test_only_the_connection_that_said_so_reads_room_dms():
    """Kept by the one connection that said it (its pid): two open on the record, or a newer one
    since, and the bot answers instead, so nothing goes where it can't be read."""
    r = Registry()
    r.client("c1", "visitor42", conns=[{"pid": "ari_1"}, {"pid": "ari_2"}])
    w = World(HubConfig())
    w.hub.bridge = Bridge()
    a, ca = w.login("alice")
    sync = Sync(w.hub, r, "standup", w.clock.call_later)
    sync.step()
    w.hub.note_reader({"client_id": "c1"}, "dm")  # two open: whose hello can't be told
    assert w.hub.dm_readers == {}
    r.client("c1", "visitor42", conns=[{"pid": "ari_1"}])
    sync.step()
    w.hub.note_reader({"client_id": "c1"}, "dm")
    r.client("c1", "visitor42", conns=[{"pid": "ari_9"}])  # ari_1 went, ari_9 came, unheard
    sync.step()
    ca.take()
    w.send(a, "$To: visitor42 From: alice $<alice> hi|")
    assert w.hub.bridge.sent == []
    assert "can't receive private messages yet" in ca.take()[0]
    r.client("c1", "visitor42", active=False)  # the record leaves: its claim goes with it
    sync.step()
    assert "c1" not in w.hub.dm_readers


class _Registered:
    """ada's account: her nick, her password."""

    def is_registered(self, nick):
        return nick.casefold() == "ada"

    def check(self, nick, password):
        return password == "pw"

    def is_operator(self, nick):
        return False


def test_an_accounts_nmdc_login_takes_the_nick_from_its_dc_proxy_with_no_quit():
    # The account's DC proxy is listed under its username; its user then logs in from a regular
    # NMDC client with that username. The proxy leaves the lists at once, and no $Quit ada| goes
    # out, then or at the next sync: every client keeps the user who just logged in.
    w = World(HubConfig(), accounts=_Registered())
    w.hub.set_participants([Participant("ada", "proxy:ada", "sublevels", proxy=True, account="7")])
    bob, cb = w.login("bob")
    cb.take()
    s, conn = w.connect()
    w.send(s, f"$Supports {ALL}|", f"$Key {w.key_for(conn)}|", "$ValidateNick ada|", "$MyPass pw|",
           "$Version 1,0091|", "$GetNickList|", myinfo("ada"))
    assert s.online and "ada" not in w.hub.participants
    mine = [m for m in conn.messages() if m.startswith("$MyINFO $ALL ada ")]
    assert len(mine) == 1, mine  # its own, not the proxy's too
    w.hub.set_participants([Participant("ada", "proxy:ada", "sublevels", proxy=True, account="7")])
    assert "$Quit ada|" not in cb.messages() and "$Quit ada|" not in conn.messages()
    assert "ada" not in w.hub.participants
