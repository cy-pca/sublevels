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
