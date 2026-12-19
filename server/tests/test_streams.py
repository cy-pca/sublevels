"""The relay's byte streams (libcvc 4.0.17, streams.py): every one refused, saying why, and counted.

The S7 harness models no streams, so the relay's ask is made as arisrvx makes it: pycvc's own
program answers the relay's stream_admit event (``_Program.stream_admit``, which looks up the
opener's principal, runs the hook and reads its verdict), on the harness's link."""

import pytest

from nmdc_fakes import World
from sublevels import streams
from sublevels.nmdc import HubConfig
from sublevels.nmdc.counters import Counters
from sublevels.rpc import PING

REFUSED = (False, 0, streams.REASON)


class Host:
    """A host with the two decorators, as pycvc 4.0.17's has them."""

    def __init__(self):
        self.admit = self.closed = None

    def stream_admit(self, fn):
        self.admit = fn
        return fn

    def stream_closed(self, fn):
        self.closed = fn
        return fn


def test_every_stream_is_refused_and_counted():
    counters, host = Counters(), Host()
    s = streams.install(host, counters)
    assert (host.admit, host.closed) == (s.admit, s.closed)
    guest = {"id": "harness-1", "roles": []}
    account = {"id": "txwtf:7", "roles": ["user"]}
    assert host.admit(guest, "harness-1", "harness-2", "") == \
        {"allow": False, "reason": "streams are off on this hub"}
    assert host.admit(account, "harness-2", "harness-1", "offer-1")["allow"] is False
    assert counters.refusals["streams_off"] == 2


def test_a_host_without_stream_hooks_is_warned_of(caplog):
    with caplog.at_level("WARNING", logger="sublevels.streams"):
        assert streams.install(object(), Counters()) is None  # pycvc before 4.0.17
    assert "this host has no stream hooks (pycvc before 4.0.17): if its relay carries byte " \
           "streams, it admits them all" in caplog.text


def test_closed_streams_are_counted_with_their_bytes():
    w = World(HubConfig())
    w.wall = [1_800_000_000.0]
    w.hub.analytics.clock = lambda: w.wall[0]
    s = streams.install(Host(), w.hub.counters)
    w.hub.analytics.tick()
    s.admit({"id": "harness-1", "roles": []}, "harness-1", "harness-2", "")
    s.closed("rs:1", "harness-1", "harness-2", 0, "refused")  # counted as the refusal only
    assert w.hub.counters.totals["relay_streams"] == 0
    s.closed("rs:2", "harness-3", "harness-4", 4096, "done")  # none is admitted yet; FU5b's will be
    assert w.hub.counters.totals["relay_streams"] == 1
    w.wall[0] += 10
    w.clock.advance(10)
    v = w.hub.analytics.tick()
    assert v["bytes.relay{mode=stream}"] == 4096 and v["bytes.relay"] == 4096
    assert v["bytes.relay{mode=proxy}"] == 0
    assert v["refusals{reason=streams_off}"] == 1


def _relay_asks(harness, monkeypatch, principal_id, from_pid, to_pid, tag=""):
    """The relay's stream_admit event, as arisrvx hands it to the program: the verdicts sent back."""
    program = harness._program
    if not hasattr(program, "stream_admit"):
        pytest.skip("this pycvc's relay has no streams (libcvc 4.0.17)")
    verdicts = []
    monkeypatch.setattr(harness._link, "stream_verdict",
                        lambda ident, admit, rate, reason: verdicts.append((admit, rate, reason)),
                        raising=False)
    harness._run(program.stream_admit(1, [principal_id, from_pid, to_pid, tag]))
    return verdicts


def test_the_relay_is_refused_a_guests_and_an_accounts_stream(harness, server, monkeypatch):
    assert server.service.streams is not None, "pycvc 4.0.17's host has the stream hooks"
    guest = harness.connect()  # no authenticate hook here: its principal is its pid
    account = harness.client({"id": "txwtf:7", "name": "alice", "roles": ["user"]})
    before = server.hub.counters.refusals["streams_off"]
    assert _relay_asks(harness, monkeypatch, guest.pid, guest.pid, account.pid) == [REFUSED]
    assert _relay_asks(harness, monkeypatch, "txwtf:7", account.pid, guest.pid, "offer-1") == \
        [REFUSED]
    assert server.hub.counters.refusals["streams_off"] == before + 2
    # Nothing else the relay does changes: calls and reads go on as before.
    assert guest.call(PING)["pong"] is True and account.call(PING)["pong"] is True
    assert guest.get("sublevels.server.status") == "up"
