"""GET /admin/console (the admin console's subtree, spec/client/STATE.md "Admin"), and the client's
fixture, which must keep its shape."""

import json
import os
import sys

import pytest

pytest.importorskip("sqlalchemy")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
FIXTURE = os.path.join(HERE, "..", "..", "client", "tests", "fixtures", "admin_main.json")


def shape(v):
    """Keys all the way down; a list is the shape of its rows (all of them must agree)."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        shapes = {json.dumps(shape(x), sort_keys=True) for x in v}
        assert len(shapes) <= 1, f"rows of different shapes: {shapes}"
        return [json.loads(shapes.pop())] if shapes else []
    assert isinstance(v, str), f"every value is text: {v!r}"
    return "text"


def test_the_endpoint_and_the_fixture_agree():
    from make_console_fixture import build

    built = build()
    fixture = json.load(open(FIXTURE))
    assert shape(built) == shape(fixture), \
        "client/tests/fixtures/admin_main.json is out of date: run tools/make_console_fixture.py"


def test_the_views_and_their_fixture_agree():
    """People, a person and geography (admin_people.json) in the shape the hub gives them."""
    from make_console_fixture import build

    _, views = build(views=True)
    fixture = json.load(open(os.path.join(os.path.dirname(FIXTURE), "admin_people.json")))
    assert shape(views) == shape(fixture), \
        "client/tests/fixtures/admin_people.json is out of date: run tools/make_console_fixture.py"
    people = {r["nick"]: r for r in views["people"]["rows"]}
    assert people["joe"]["kind"] == "account" and people["joe"]["online"] == "online"
    assert people["erin"]["kind"] == "guest" and people["erin"]["online"] == ""
    assert views["geo"]["online"]["users"] == "4"
    assert {r["country"] for r in views["geo"]["history"]["countries"]} >= {"GB"}


def test_the_console_tree():
    from make_console_fixture import build

    t = build()
    assert t["role"] == "admin" and t["settings"]["name"] == "Example Hub"
    assert [u["nick"] for u in t["online"]] == ["alice", "bob", "carol", "joe"]
    assert t["online"][0]["country"] == "GB" and t["online"][3]["role"] == "admin"
    assert [b["end"] for b in t["bans"]] == ["2027-01-16T08:00:00Z", "permanent"]
    assert [a["action"] for a in t["oplog"][:2]] == ["refused_ban", "topic"]  # newest first
    assert t["stats"]["users"] == "0,1,2,3,4"
    assert {c["nick"] for c in t["connections"]} == {"dave", "erin", ""}  # "": the banned try
    assert t["policy"]["mode"] == "off" and t["docs"]["motd"].startswith("Welcome")
