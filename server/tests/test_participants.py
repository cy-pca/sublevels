"""D18 (docs/EVERY_CLIENT.md §1, P2 §5): everyone on the relay in the NMDC user list, labelled by
client; NMDC users labelled " [nmdc]"."""

from nmdc_fakes import World, labelled, myinfo

from sublevels.nmdc.config import HubConfig
from sublevels.participants import (Participant, Sync, clean_version, nick_safe, read,
                                    with_label)


class Registry:
    """The relay's tree as arisrvx holds it: ``arisrv.clients`` and the room's participants."""

    def __init__(self):
        self.nodes: dict[str, str] = {}

    def client(self, cid, name, *, active=True, conns=(), kind="unknown"):
        base = f"arisrv.clients.{cid}"
        self.nodes[f"{base}.active"] = "1" if active else "0"
        self.nodes[f"{base}.username"] = name
        self.nodes[f"{base}.kind"] = kind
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

def test_hello_labels_a_guest_by_its_name_and_an_account_by_its_own():
    w = World(HubConfig())
    a, ca = w.login("alice")
    w.hub.set_participants([p("guest-1a2b", "ariadne", version=""), p("ada", "ariadne", "a_2", "")])
    ca.take()
    guest = {"id": "guest:grpc:127.0.0.1:5000"}
    assert w.hub.declare(guest, "sublevels", "0.3.1", "guest-1a2b") == {
        "ok": True, "label": "sublevels", "name": "guest-1a2b"}
    assert ca.take() == [info("guest-1a2b", "sublevels")]
    assert w.hub.declared["guest-1a2b"] == ("sublevels", "0.3.1")
    account = {"id": "txwtf:7", "name": "ada"}
    assert w.hub.declare(account, "nicotina", "1.0", "someone-else")["name"] == "ada"
    assert ca.take() == [info("ada", "nicotina", "1.0")]
    assert not w.hub.declare(guest, "nmdc")["ok"]  # nmdc is the hub's own
    assert not w.hub.declare({"id": "guest:x"}, "sublevels")["ok"]  # no name


def test_a_relay_client_may_keep_or_take_a_name_the_participant_list_has():
    # The relay keeps its clients' names unique; the hub can't tell whose a listed one is.
    w = World(HubConfig())
    w.hub.set_participants([p("guest-1a2b", "ariadne")])
    assert w.hub.native_name({"id": "guest:grpc:127.0.0.1:5000"}, "guest-1a2b") == (
        "guest-1a2b", "")


# -- names (P2 §3, D18 step 2) ---------------------------------------------------------------------

def reserved_hub(*names):
    from sublevels.reserved import ReservedNames, fold
    w = World(HubConfig())
    w.hub.reserved = ReservedNames(None)
    w.hub.reserved.names = {fold(n) for n in names}
    return w


class Closer(Registry):
    def __init__(self):
        super().__init__()
        self.closed = []

    def disconnect(self, principal):
        self.closed.append(principal)


def test_a_signed_in_or_linked_client_is_listed_under_its_account():
    r = Registry()
    r.client("c1", "guest-77aa", conns=[{"pid": "ari_1"}])
    w = reserved_hub("tfx")
    assert w.hub.declare({"id": "txwtf:1", "name": "tfx", "via": "link"}, "sublevels", "", "",
                         "c1")["ok"]
    got = read(r, "standup", w.hub.declared, w.hub.claims)
    assert [(x.name, x.username, x.account, x.label) for x in got] == [
        ("tfx", "guest-77aa", "tfx", "sublevels")]
    a, ca = w.login("alice")
    ca.take()
    Sync(w.hub, r, "standup", w.clock.call_later).step()
    assert ca.take() == [info("tfx", "sublevels", "0")]


def test_an_impostor_on_the_relay_is_kept_out_of_nmdc_logged_and_closed():
    r = Closer()
    r.client("c1", "TFX", conns=[{"pid": "ari_1"}])  # took an account's name with server.set
    r.client("c2", "ｔｆｘ2", conns=[{"pid": "ari_2"}])  # not an account's
    r.client("c3", "guest-0c3d", conns=[{"pid": "gl_3"}])  # a pure conference client
    w = reserved_hub("tfx", "ada")
    w.hub.declare({"id": "guest:grpc:10.0.0.9:5"}, "sublevels", "", "TFX", "c1")
    a, ca = w.login("alice")
    ca.take()
    sync = Sync(w.hub, r, "standup", w.clock.call_later)
    sync.step()
    assert set(w.hub.participants) == {"ｔｆｘ2", "guest-0c3d"}
    assert all(not m.startswith(("$Hello TFX", "$MyINFO $ALL TFX ")) for m in ca.take())
    assert r.closed == ["guest:grpc:10.0.0.9:5"]
    logged = [x for x in w.hub.actions if x["action"] == "refused_name"]
    assert len(logged) == 1 and logged[0]["target"] == "TFX"
    r.client("c3", "Ada", conns=[{"pid": "gl_3"}])  # one with no hello: hidden, not closed
    sync.step()
    sync.step()  # logged once each
    assert set(w.hub.participants) == {"ｔｆｘ2"}
    assert r.closed == ["guest:grpc:10.0.0.9:5"]
    assert [x["target"] for x in w.hub.actions if x["action"] == "refused_name"] == ["TFX", "Ada"]


def test_the_owner_keeps_its_name_on_the_relay():
    r = Registry()
    r.client("c1", "tfx", conns=[{"pid": "ari_1"}])
    w = reserved_hub("tfx")
    w.hub.declare({"id": "txwtf:1", "name": "tfx"}, "sublevels", "", "", "c1")
    Sync(w.hub, r, "standup", w.clock.call_later).step()
    assert set(w.hub.participants) == {"tfx"} and not w.hub.actions


def test_a_hub_accounts_name_is_owned_too():
    class Accounts:
        def is_registered(self, nick):
            return nick.casefold() == "hubop"
    w = World(HubConfig(), accounts=Accounts())
    assert w.hub.name_owned("HubOp") and not w.hub.name_owned("someone")


def test_hello_refuses_a_client_id_that_isnt_one():
    w = World(HubConfig())
    assert not w.hub.declare({"id": "guest:x"}, "sublevels", "", "", "c1.x")["ok"]
