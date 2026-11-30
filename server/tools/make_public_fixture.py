"""Write client/tests/fixtures/public_hubs.json: what sublevels.public_lists and
sublevels.public_hubs answer for a hub configured with one list (hublist/public.py), made with the
hub's own code over a made-up list. client/tests/public_hubs_view.ari loads it.

    python tools/make_public_fixture.py [OUT]
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from sublevels.hublist.listxml import render  # noqa: E402
from sublevels.hublist.public import PublicLists  # noqa: E402

FIXED = 1_800_000_000.0


def build() -> dict:
    entries = [
        {"address": "nmdcs://paladin.example.net:4111", "name": "paladin", "description":
         "the sublevels hub", "users": 120, "share": 9 << 40, "min_share": 5 << 30, "min_slots": 2,
         "max_hubs": 10, "max_users": 1000, "country": "US", "kp": "SHA256/PALADINKEY"},
        {"address": "dchub://wintermute.example.net:411", "name": "wintermute", "description":
         "the other one", "users": 64, "share": 3 << 40, "min_share": 0, "min_slots": 1,
         "max_hubs": 0, "max_users": 500, "country": "GB", "kp": ""},
        {"address": "dchub://hub.example.org:411", "name": "Example Hub", "description": "this hub",
         "users": 3, "share": 6 << 30, "min_share": 0, "min_slots": 0, "max_hubs": 0,
         "max_users": 10000, "country": "DE", "kp": ""},
    ]
    xml = render(entries, lambda a: 98.0, name="test list", url="https://lists.example/",
                 now=FIXED)
    pl = PublicLists(lambda: {"te": "https://lists.example/hublist.xml"},
                     fetch_fn=lambda url: xml, clock=lambda: FIXED,
                     here=lambda: {"dchub://hub.example.org:411"})
    hubs = asyncio.run(pl.hubs("te"))
    return {"sources": pl.listing(), "list": hubs}


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, "..", "..", "client", "tests", "fixtures", "public_hubs.json")
    with open(out, "w") as f:
        json.dump(build(), f, indent=1, sort_keys=True)
        f.write("\n")
    print(out)
