"""Write client/tests/fixtures/hub_main.json: what a sublevels hub publishes under
sublevels.hubs.<hub> (Hub.publish) for a hub with a few users, an op, chat, a topic and its
documents, made with the hub's own code. client/tests/hub_view.ari loads it in place of a relay's
mirror; server/tests/test_hub_view.py checks it still has publish()'s shape.

    python tools/make_hub_fixture.py [OUT]
"""

from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

from nmdc_fakes import World, myinfo  # noqa: E402
from sublevels.nmdc import HubConfig  # noqa: E402
from sublevels.nmdc.geo import Location  # noqa: E402
from sublevels.nmdc.txwtf_accounts import Grant  # noqa: E402
from sublevels.nmdc.txwtf_guests import GuestGrant  # noqa: E402
from sublevels.participants import Participant  # noqa: E402

FIXED = 1_800_000_000.0  # 2027-01-15T08:00:00Z


class Tree:
    def __init__(self):
        self.values = {}

    def set_tree(self, key, value):
        self.values[key] = value


class Geo:
    enabled = True
    asn = None
    table = {"81.2.69.1": Location("GB", "England", "London"), "2.16.0.1": Location("DE")}

    def lookup(self, ip):
        return self.table.get(ip, Location("", "", ""))

    def status(self):
        return {"enabled": True, "attribution": "GeoLite2 data by MaxMind"}


class Accounts:
    def is_registered(self, nick):
        return nick == "mod"

    def check(self, nick, password):
        return True

    def role(self, nick):
        return "op" if nick == "mod" else "user"

    def is_operator(self, nick):
        return nick == "mod"


def build() -> dict:
    real = time.time
    time.time = lambda: FIXED
    try:
        tree = Tree()
        w = World(HubConfig(name="Example Hub", topic="the example topic", password_requires_tls=False,
                            motd=("Welcome to the example hub.", "Be kind."),
                            rules=("1. No spam.", "2. Share something."),
                            country_prefix=True),  # countries shown, as NMDC users see them
                  tree=tree, accounts=Accounts())
        w.hub.read_scoped = True  # the relay scopes reads: the tree as a signed-in client reads it
        w.hub.geo = Geo()
        for nick, ip, share, tag in (
                ("alice", "81.2.69.1", 5 << 30, "<EiskaltDC++ V:2.6.4,M:A,H:1/0/2,S:5>"),
                ("bob", "2.16.0.1", 0, "<AirDC++ V:4.21,M:P,H:0/1/0,S:3,O:2>"),
                ("zed", "2.16.0.2", 0, "<AirDC++ V:4.21,M:P,H:0/1/0,S:3,O:2>")):
            w.login(nick, ip=ip, share=share, tag=tag, email=f"{nick}@example.org")
        s, conn = w.connect("10.0.0.9")
        w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", "$ValidateNick mod|",
               "$MyPass pw|", myinfo("mod", share=1 << 20))
        a = next(u for u in w.hub.users.values() if u.nick == "alice")
        # alice logged in as a TX.WTF account (P2 §4), user 5: her row's account (rows_accounts),
        # for the app's Message (DM1); bob is a guest and mod a hub account, so theirs have none
        a.grant = Grant("not-a-token", "alice", [], user_id="5")
        # zed, an NMDC guest signed in as a TX.WTF guest of its own (DM3b), user 9: its row's
        # account, for the app's Message and for Messages' "guest-ab12 · NMDC: zed"
        z = next(u for u in w.hub.users.values() if u.nick == "zed")
        z.txwtf_guest = GuestGrant("not-a-token", "9", "guest-ab12", None, "zed.0")
        # carol, a signed-in account's DC proxy (TX.WTF user 8): a relay row with an account, which
        # the app's Message writes to as a TX.WTF DM (DM1); NMDC users get a room DM (DM2)
        w.hub.set_participants([Participant("carol", "proxy:carol", "sublevels", "0.3.13", proxy=True,
                                            account="8")])
        w.send(a, "<alice> hello everyone|")
        w.hub.publish()
        return tree.values[w.hub.tree_path]
    finally:
        time.time = real


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, "..", "..", "client", "tests", "fixtures", "hub_main.json")
    with open(out, "w") as f:
        json.dump(build(), f, indent=1, sort_keys=True)
        f.write("\n")
    print(out)
