"""docs/MIGRATION_FROM_VERLIHUB.md G3: importing bans and accounts from neutral CSV files."""

import csv
import io
import os
import time

import pytest
from fastapi.testclient import TestClient

from nmdc_fakes import World
from sublevels import migrate
from sublevels.api import create_app
from sublevels.nmdc import HubConfig
from sublevels.nmdc.accounts import Accounts
from sublevels.nmdc.bans import Bans
from sublevels.service import Service

pytest.importorskip("sqlmodel")


def data_db(d):
    """The stopped hub's database, as the hub opens it from its data directory (D17)."""
    from sublevels.db import Database, resolve_url

    return Database(resolve_url("", str(d))).start()


def FileAccounts(path):  # a JSON accounts file, as the hub reads it without a database
    return Accounts.from_json(path)


FUTURE = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
PAST = "2020-01-01T00:00:00Z"
BANS = f"""kind,value,start,end,reason,by
ip,203.0.113.7,2026-01-01T00:00:00Z,{FUTURE},spamming,oldop
net,198.51.100.0/24,2026-01-01T00:00:00Z,,abuse,oldop
range,192.0.2.0-192.0.2.9,2026-01-01T00:00:00Z,,a range,oldop
nick,flooder,2026-01-01T00:00:00Z,{FUTURE},flooding,
ip,203.0.113.8,2019-01-01T00:00:00Z,{PAST},long over,oldop
host,example.org,2026-01-01T00:00:00Z,,by host,oldop
ip,not-an-address,2026-01-01T00:00:00Z,,bad,oldop
"""


def test_bans_into_a_stopped_hubs_data_dir(tmp_path, capsys):
    f = tmp_path / "bans.csv"
    f.write_text(BANS)
    assert migrate.main(["bans", str(f), "--data-dir", str(tmp_path / "data")]) == 0
    out = capsys.readouterr().out
    # The range is two CIDRs (192.0.2.0/29 and 192.0.2.8/31): 5 bans from 4 rows.
    assert "added 5" in out and "skipped 3" in out
    assert "line 6: skipped: already ended" in out and "line 7: skipped: unknown kind 'host'" in out
    db = data_db(tmp_path / "data")
    try:
        bans = Bans(db)
        bans.load(db.read_sync(Bans.fetch))
        targets = sorted(b.target for b in bans.in_force())
        assert targets == ["ip:203.0.113.7", "net:192.0.2.0/29", "net:192.0.2.8/31",
                           "net:198.51.100.0/24", "nick:flooder"]
        perm = [b for b in bans.in_force() if b.target == "net:198.51.100.0/24"][0]
        assert perm.end is None and perm.by == "oldop" and perm.start == 1767225600.0
        assert [b for b in bans.in_force() if b.target == "nick:flooder"][0].by == "import"
        w = World(HubConfig(), db=db)  # the hub, started on that database
        s, conn = w.connect("192.0.2.9")  # in the imported range: refused before $Lock
        assert conn.closed and "abuse" not in conn.messages()[0] \
            and "a range" in conn.messages()[0]
    finally:
        db.close()


def test_bans_through_a_running_hubs_api(tmp_path, monkeypatch, capsys):
    w = World()
    service = Service()
    service.hub = w.hub
    service.admin_token = "t0ken"
    client = TestClient(create_app(service))

    def urlopen(req, timeout=10):  # the API, in process
        r = client.post(req.full_url.replace("http://hub.test", ""), content=req.data,
                        headers=dict(req.header_items()))
        if r.status_code >= 400:
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, r.status_code, "", {}, io.BytesIO(r.content))
        return io.BytesIO(r.content)

    monkeypatch.setattr(migrate.urllib.request, "urlopen", urlopen)
    f = tmp_path / "bans.csv"
    f.write_text(BANS)
    tok = tmp_path / "token"
    tok.write_text("t0ken\n")
    assert migrate.main(["bans", str(f), "--api", "http://hub.test", "--token-file", str(tok)]) == 0
    assert "added 5" in capsys.readouterr().out
    assert len(w.hub.bans.in_force()) == 5
    assert sum(1 for a in w.hub.actions if a["action"] == "ban") == 5


def test_dry_run_changes_nothing(tmp_path, capsys):
    f = tmp_path / "bans.csv"
    f.write_text(BANS)
    migrate.main(["bans", str(f), "--data-dir", str(tmp_path / "data"), "--dry-run"])
    assert "would add 5" in capsys.readouterr().out
    assert not (tmp_path / "data" / "sublevels.sqlite3").exists()


def test_accounts(tmp_path, capsys):
    f = tmp_path / "accounts.csv"
    f.write_text("nick,role,location_exempt\nalice,user,\nbob,op,true\nCarol,admin,\n"
                 "bad nick,user,\nzed,emperor,\n")
    acc = tmp_path / "accounts.json"
    otp = tmp_path / "otp.csv"
    assert migrate.main(["accounts", str(f), "--accounts-file", str(acc),
                         "--one-time-passwords", str(otp)]) == 0
    out = capsys.readouterr().out
    assert "added 3, updated 0, skipped 2" in out
    assert oct(os.stat(otp).st_mode & 0o777) == "0o600"
    issued = {r["nick"]: r["one_time_password"] for r in csv.DictReader(open(otp))}
    a = FileAccounts(str(acc))
    assert a.role("bob") == "op" and a.location_exempt("bob") and a.role("carol") == "admin"
    assert a.check("alice", issued["alice"]) and not a.check("alice", "guess")
    assert issued["alice"] not in acc.read_text()  # hashed, never kept in clear
    # Again, with roles changed: passwords kept, roles updated, nothing new issued.
    f.write_text("alice,op,\n")
    assert migrate.main(["accounts", str(f), "--accounts-file", str(acc)]) == 0
    assert "added 0, updated 1" in capsys.readouterr().out
    b = FileAccounts(str(acc))
    assert b.role("alice") == "op" and b.check("alice", issued["alice"])


def test_accounts_without_passwords_handed_out(tmp_path, capsys):
    f = tmp_path / "accounts.csv"
    f.write_text("dora,user,\n")
    acc = tmp_path / "accounts.json"
    migrate.main(["accounts", str(f), "--accounts-file", str(acc)])
    assert FileAccounts(str(acc)).is_registered("dora")  # held for its owner
    assert "one-time" not in capsys.readouterr().out


def test_iso():
    assert migrate.parse_iso("2026-01-01T00:00:00Z") == 1767225600.0
    assert migrate.parse_iso("2026-01-01 00:00:00") == 1767225600.0
    assert migrate.parse_iso("") is None
    with pytest.raises(ValueError):
        migrate.parse_iso("yesterday")


def test_accounts_into_the_hubs_database(tmp_path, capsys):
    f = tmp_path / "accounts.csv"
    f.write_text("alice,user,\nbob,op,true\n")
    otp = tmp_path / "otp.csv"
    data = tmp_path / "data"
    assert migrate.main(["accounts", str(f), "--data-dir", str(data),
                         "--one-time-passwords", str(otp)]) == 0
    assert "added 2, updated 0" in capsys.readouterr().out
    issued = {r["nick"]: r["one_time_password"] for r in csv.DictReader(open(otp))}
    f.write_text("alice,admin,\n")
    assert migrate.main(["accounts", str(f), "--data-dir", str(data)]) == 0
    assert "added 0, updated 1" in capsys.readouterr().out
    db = data_db(data)
    try:
        a = Accounts(db)
        a.load(db.read_sync(Accounts.fetch))
        assert a.role("alice") == "admin" and a.check("alice", issued["alice"])
        assert a.role("bob") == "op" and a.location_exempt("bob")
    finally:
        db.close()
