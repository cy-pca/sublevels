"""Write client/tests/fixtures/admin_main.json: the admin console's subtree (GET /admin/console)
for a hub with a few users, bans, operator actions and hub-list targets, made with the hub's own
code. The client's fake adapter loads it; server/tests/test_console.py checks it still has the
endpoint's shape.

    python tools/make_console_fixture.py [OUT]
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, os.path.join(HERE, "..", "tests"))

from nmdc_fakes import World  # noqa: E402
from sublevels.nmdc import HubConfig  # noqa: E402
from sublevels.nmdc.geo import Location  # noqa: E402
from sublevels.nmdc.hublists import Publisher  # noqa: E402
from sublevels.service import Service  # noqa: E402

FIXED = 1_800_000_000.0  # 2027-01-15T08:00:00Z: the fixture's clock


class Accounts:
    def is_registered(self, nick):
        return nick in ("joe", "mod")

    def check(self, nick, password):
        return True

    def role(self, nick):
        return {"joe": "admin", "mod": "op"}.get(nick, "user")

    def is_operator(self, nick):
        return nick in ("joe", "mod")


class Geo:
    enabled = True
    table = {"81.2.69.1": Location("GB", "England", "London", 64500, "Example Net"),
             "2.16.0.1": Location("DE")}
    asn = object()  # an ASN database is installed (P11 §6.5)

    def lookup(self, ip):
        from sublevels.nmdc.geo import UNKNOWN
        return self.table.get(ip, UNKNOWN)

    def status(self):
        return {"enabled": True, "path": "GeoLite2-City.mmdb", "loaded": True, "error": None,
                "attribution": "This hub includes GeoLite2 data created by MaxMind, available "
                               "from https://www.maxmind.com."}


def build(views: bool = False):
    """GET /admin/console's tree; with ``views``, (tree, the on-demand views' fixture:
    {people, person, geo} as /admin/console/people, /person/account:joe and /geo give them)."""
    import time as _time
    real = _time.time
    wall = [FIXED]
    _time.time = lambda: wall[0]
    import asyncio

    from sublevels.db import Database

    db = Database("sqlite+aiosqlite://").start()  # the hub's database, in memory
    db.prepare()
    try:
        w = World(HubConfig(name="Example Hub", topic="the example topic", identity_salt="fixture",
                            description="a hub for the console's fixture",
                            public_address="hub.example.org", password_requires_tls=False,
                            hub_logo_url="https://hub.example.org/logo.png",
                            hub_category="Example Network",
                            hublists=("hublist.example.org", "pinger.example.org;method=pinger"),
                            motd=("Welcome to the example hub.", "Be kind."),
                            rules=("1. No spam.", "2. Share something.")),
                  accounts=Accounts(), db=db)
        w.hub.geo = Geo()
        w.hub.txwtf_host = "hub.example.org"  # its TX.WTF at its own host, as the console names it
        w.hub.bans.wall = lambda: FIXED
        clock = [FIXED - 40]  # its samples end at the fixture's now
        w.hub.analytics.clock = lambda: clock[0]
        w.hub.analytics.tick()
        for nick, ip, at, stay in (("dave", "81.2.69.1", 3000, 1800),  # came and went
                                   ("erin", "10.0.0.5", 1200, 600)):
            wall[0] = FIXED - at
            s, _ = w.login(nick, ip=ip, client="ncdc")
            wall[0] += stay
            w.hub.disconnect(s, "closed by the client")
        wall[0] = FIXED
        for nick, ip, share in (("alice", "81.2.69.1", 5 << 30), ("bob", "2.16.0.1", 0),
                                ("carol", "10.0.0.3", 1 << 30)):
            w.login(nick, ip=ip, share=share, client="EiskaltDC++")
            clock[0] += 10
            w.hub.analytics.tick()
        s, conn = w.connect("10.0.0.9")
        w.send(s, "$Supports NoHello|", f"$Key {w.key_for(conn)}|", "$ValidateNick joe|",
               "$MyPass pw|")
        from nmdc_fakes import myinfo
        w.send(s, myinfo("joe", share=1 << 20))
        w.send(s, "<joe> !ban ip:203.0.113.7 1d spamming|", "<joe> !ban net:198.51.100.0/24 perm abuse|",
               "<joe> !topic the example topic|")
        w.connect("203.0.113.7")  # banned: refused (P11 §6.3)
        clock[0] += 10
        w.hub.analytics.tick()
        w.hub.connlog.flush()
        service = Service()
        service.hub = w.hub
        service.hublists = Publisher(w.hub)
        service.hublists.targets[0].attempts.append(
            {"target": "hublist.example.org:2501", "at": FIXED - 60, "outcome": "sent"})
        tree = asyncio.run(service.admin_console())
        tree["updated"] = "2027-01-15T08:00:00Z"
        if not views:
            return tree
        from sublevels.nmdc.console import geo_tree, people_tree, person_tree, series_tree
        extra = {"people": asyncio.run(people_tree(w.hub)),
                 "person": asyncio.run(person_tree(w.hub, "id:" + w.hub.identity_of("81.2.69.1"))),
                 "geo": asyncio.run(geo_tree(w.hub, days=365 * 30)),
                 "series": asyncio.run(series_tree(w.hub, "1h"))}
        return tree, extra
    finally:
        _time.time = real
        db.close()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, "..", "..", "client", "tests", "fixtures", "admin_main.json")
    tree, extra = build(views=True)
    for path, data in ((out, tree), (os.path.join(os.path.dirname(out), "admin_people.json"), extra)):
        with open(path, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
        print(path)
