"""An app's hub counts for its tag's H: (docs/CLIENT_MULTIHUB.md §8): sublevels.hello's ``hubs``,
normal/registered/op, in place of the hub's 1/0/0, sent to NMDC users at most once every
myinfo_interval (P2 §5)."""

from nmdc_fakes import World

from sublevels.nmdc.config import HubConfig
from sublevels.participants import Participant

GUEST = {"id": "guest:grpc:127.0.0.1:5000"}


def info(name, hubs, label="sublevels", version="0.3.17"):
    tag = f"<{label} V:{version},M:P,H:{hubs},S:0>"
    return f"$MyINFO $ALL {name} [{label}]{tag}$ $Ariadne\x01$$0$|"


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


def world(tree=None):
    """A hub with an NMDC user watching, and an app guest on the relay named guest-1a2b."""
    w = World(HubConfig(), tree=tree)
    _, conn = w.login("alice")
    w.hub.set_participants([Participant("guest-1a2b", "ari_1", "ariadne", "")])
    assert w.hub.native_name(GUEST, "guest-1a2b") == ("guest-1a2b", "")
    conn.take()
    return w, conn


def test_a_hello_without_counts_is_this_hub_alone():
    w, conn = world()
    r = w.hub.declare(GUEST, "sublevels", "0.3.17")
    assert r == {"ok": True, "label": "sublevels", "name": "guest-1a2b"}
    assert conn.take() == [info("guest-1a2b", "1/0/0")]


def test_counts_go_into_the_tag_and_the_published_row():
    tree = Tree()
    w, conn = world(tree)
    r = w.hub.declare(GUEST, "sublevels", "0.3.17", "2/1/0")
    assert r["hubs"] == "2/1/0"
    assert conn.take()[-1] == info("guest-1a2b", "2/1/0")
    w.hub.publish()
    rows = tree.values[w.hub.tree_path]["users"]["rows"]
    row = next(r for r in rows if r["nick"] == "guest-1a2b")
    assert row["hubs"] == "2/1/0" and ",H:2/1/0," in row["tag"]


def test_malformed_or_empty_counts_leave_the_last_ones():
    w, conn = world()
    w.hub.declare(GUEST, "sublevels", "0.3.17", "2/1/0")
    conn.take()
    for bad in ("", "0/0/0", "1/2", "a/b/c", "1/1/1/1", "1000/0/0", " 1/0/0"):
        r = w.hub.declare(GUEST, "sublevels", "0.3.17", bad)
        assert r["ok"] and r["hubs"] == "2/1/0", bad
    assert conn.take() == []


def test_a_change_goes_out_at_most_once_a_window():
    w, conn = world()
    w.hub.declare(GUEST, "sublevels", "0.3.17", "1/0/0")
    conn.take()
    w.hub.declare(GUEST, "sublevels", "0.3.17", "2/0/0")
    assert conn.take() == [info("guest-1a2b", "2/0/0")]
    # within the window: held, and only the newest goes out when it ends
    w.hub.declare(GUEST, "sublevels", "0.3.17", "3/0/0")
    w.hub.declare(GUEST, "sublevels", "0.3.17", "3/1/0")
    assert conn.take() == []
    w.clock.advance(w.hub.limits.myinfo_interval)
    assert conn.take() == [info("guest-1a2b", "3/1/0")]
    # the same counts again send nothing
    w.clock.advance(w.hub.limits.myinfo_interval)
    w.hub.declare(GUEST, "sublevels", "0.3.17", "3/1/0")
    assert conn.take() == []


def test_a_dc_proxy_stays_this_hub_alone():
    w, _ = world()
    proxy = Participant("ada", "proxy:7", "sublevels", "0.3.17", proxy=True, slots=3)
    w.hub.declared_hubs["ada"] = "4/0/0"
    assert ",H:1/0/0," in w.hub._participant_tag(proxy)


def test_a_first_hello_with_counts_sends_one_myinfo_with_them():
    w, conn = world()
    w.hub.declare(GUEST, "sublevels", "0.3.17", "2/0/1")
    assert conn.take() == [info("guest-1a2b", "2/0/1")]
