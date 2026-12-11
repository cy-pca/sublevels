"""What a hub publishes for the hub view (C2, STATE.md "Hubs"): the user rows a table binds, ops
first and the bot leading, every field text; the share total; and the client's fixture
(client/tests/fixtures/hub_main.json, tools/make_hub_fixture.py) still in that shape."""

import json
import os
import sys

from nmdc_fakes import World
from sublevels.nmdc import HubConfig

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "..", "..", "client", "tests", "fixtures", "hub_main.json")
sys.path.insert(0, os.path.join(HERE, "..", "tools"))


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


def test_user_rows_and_share_total():
    tree = Tree()
    w = World(HubConfig(name="H"), tree=tree)
    w.login("zed", share=2048)
    w.login("amy", share=1 << 30)
    w.hub.publish()
    t = tree.values[w.hub.tree_path]
    rows = t["users"]["rows"]
    assert [r["nick"] for r in rows] == ["sublevels", "amy", "zed"]  # the bot, then by nick
    assert rows[0]["op"] == "bot" and rows[1]["share"] == "1.0 GiB" and rows[2]["share"] == "2.0 KiB"
    assert all(isinstance(v, str) for r in rows for v in r.values())
    assert t["share_total"] == "1.0 GiB" and t["users"]["count"] == 2


def test_the_fixture_has_publishs_shape():
    from make_hub_fixture import build

    with open(FIXTURE) as f:
        fixture = json.load(f)
    assert fixture == json.loads(json.dumps(build())), \
        "client/tests/fixtures/hub_main.json is stale: run server/tools/make_hub_fixture.py"


def test_rows_carry_the_dc_tag():
    """Each row's tag fields (LAYOUT §2): client and version as DC clients show them, slots, hubs,
    the raw tag, connection, e-mail and the exact share; the bot as sublevels and its version."""
    from sublevels import __version__

    tree = Tree()
    w = World(HubConfig(name="H"), tree=tree)
    w.login("ek", share=5 << 30, tag="<EiskaltDC++ V:2.6.4,M:A,H:1/0/2,S:5>", email="ek@x.org")
    w.login("air", tag="<AirDC++ V:4.21,M:P,H:0/1/0,S:3,O:2>")
    w.login("vbot", tag="<Verlihub V:1.7.0.0,M:A,H:0/0/1,S:0>")
    w.login("dcpp", tag="<++ V:0.779,M:A,H:9/9/3,S:39>")
    w.hub.publish()
    rows = {r["nick"]: r for r in tree.values[w.hub.tree_path]["users"]["rows"]}
    ek, air, vbot, bot = rows["ek"], rows["air"], rows["vbot"], rows["sublevels"]
    assert (ek["software"], ek["slots"], ek["hubs"], ek["email"], ek["share_exact"]) == (
        "EiskaltDC++ 2.6.4", "5", "1/0/2", "ek@x.org", str(5 << 30))
    assert ek["tag"] == "<EiskaltDC++ V:2.6.4,M:A,H:1/0/2,S:5>" and ek["connection"] == "LAN(T3)"
    assert (air["client"], air["version"], air["slots"], air["hubs"]) == ("AirDC++", "4.21", "3",
                                                                          "0/1/0")
    assert vbot["software"] == "Verlihub 1.7.0.0" and vbot["hubs"] == "0/0/1"
    dcpp = rows["dcpp"]  # DC++'s own tag says "++": shown as users know it, the tag's name kept
    assert (dcpp["software"], dcpp["client"], dcpp["slots"]) == ("DC++ 0.779", "++", "39")
    assert (bot["client"], bot["version"], bot["software"]) == (
        "sublevels", __version__, f"sublevels {__version__}")
    assert all(isinstance(v, str) for r in rows.values() for v in r.values())


def test_an_nmdc_users_row_says_so():
    """DM2: the app writes to an NMDC user over room DMs, so an NMDC user's row has via "nmdc";
    the bot's and a relay participant's have none."""
    from sublevels.participants import Participant

    tree = Tree()
    w = World(HubConfig(), tree=tree)
    w.login("alice")
    w.hub.set_participants([Participant("visitor42", "ari_1", "sublevels")])
    w.hub.publish()
    rows = {r["nick"]: r for r in tree.values[w.hub.tree_path]["users"]["rows"]}
    assert rows["alice"]["via"] == "nmdc"
    assert "via" not in rows["visitor42"] and "via" not in rows[w.hub.config.bot_nick]
