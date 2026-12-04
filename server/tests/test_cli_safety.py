"""The command line's footguns (Joe, 2026-12-01): a word that isn't a subcommand is an error, never
a second server; `sublevels db` and `sublevels accounts` name their database, never a default."""

import os
import subprocess
import sys

from sublevels.db import NO_DATABASE, cli_database_url

HERE = os.path.dirname(os.path.abspath(__file__))
SUBLEVELS = os.path.join(os.path.dirname(HERE), "bin", "sublevels")


def test_a_database_is_named_or_none():
    assert cli_database_url("", {}) == ""  # no default file, whatever SUBLEVELS_DATA_DIR says
    assert cli_database_url("", {"SUBLEVELS_DATA_DIR": "/var/lib/x"}) == ""
    assert cli_database_url("", {"SUBLEVELS_DB_URL": "sqlite:///x.db"}) == "sqlite+aiosqlite:///x.db"
    assert cli_database_url("postgresql://h/db", {"SUBLEVELS_DB_URL": "sqlite:///x.db"}).startswith(
        "postgresql+asyncpg://")


def test_accounts_refuse_without_a_named_database(tmp_path, capsys):
    from sublevels.nmdc.accounts import main

    env = dict(os.environ)
    os.environ.pop("SUBLEVELS_DB_URL", None)
    os.environ["SUBLEVELS_DATA_DIR"] = str(tmp_path)
    try:
        assert main(["list"]) == 2
    finally:
        os.environ.clear()
        os.environ.update(env)
    assert NO_DATABASE in capsys.readouterr().err
    assert not list(tmp_path.iterdir())  # no file made


def run(*args, shim=None):
    """bin/sublevels with this test's Python as its python3 (a checkout's launcher runs python3)."""
    if shim is not None:
        os.symlink(sys.executable, shim / "python3")
    path = os.pathsep.join(([str(shim)] if shim is not None else []) + [os.environ.get("PATH", "")])
    e = {**os.environ, "PATH": path}
    e.pop("SUBLEVELS_DB_URL", None)
    return subprocess.run(["bash", SUBLEVELS, *args], capture_output=True, text=True, env=e,
                          timeout=60)


def test_a_typo_is_an_error_not_a_server():
    r = run("acounts", "list")
    assert r.returncode == 2 and "no such command: acounts" in r.stderr


def test_db_and_accounts_read_the_hubs_env_file(tmp_path):
    db = tmp_path / "hub.sqlite3"
    env_file = tmp_path / "hub.env"
    env_file.write_text(f'# the unit\'s EnvironmentFile\nSUBLEVELS_DB_URL="sqlite:///{db}"\n'
                        "OTHER=x y\n")
    shim = tmp_path / "bin"
    shim.mkdir()
    r = run("accounts", "--env-file", str(env_file), "list", shim=shim)
    assert r.returncode == 0, r.stderr
    os.unlink(shim / "python3")
    assert f"database: sqlite+aiosqlite:///{db}" in r.stderr
    assert "RuntimeWarning" not in r.stderr  # runpy's "found in sys.modules" (accounts_cli.py)
    r = run("accounts", "list", shim=shim)
    assert r.returncode == 2 and "no database named" in r.stderr
    os.unlink(shim / "python3")
    r = run("accounts", "--env-file", str(tmp_path / "missing.env"), "list")
    assert r.returncode == 2 and "can't read" in r.stderr


def test_several_env_files_in_order_and_a_units_own(tmp_path):
    """The database's URL may be in a file of its own (/etc/hubs-db/...): --env-file repeats, in
    order, and --unit reads the unit's EnvironmentFile list from systemctl."""
    db = tmp_path / "hub.sqlite3"
    hub_env = tmp_path / "hub.env"
    hub_env.write_text("SUBLEVELS_HUB_NAME=thistledown\nSUBLEVELS_DB_URL=sqlite:///nowhere.db\n")
    db_env = tmp_path / "db.env"
    db_env.write_text(f"SUBLEVELS_DB_URL=sqlite:///{db}\n")  # a later file's value wins
    shim = tmp_path / "bin"
    shim.mkdir()
    r = run("accounts", "--env-file", str(hub_env), "--env-file", str(db_env), "list", shim=shim)
    assert r.returncode == 0 and f"database: sqlite+aiosqlite:///{db}" in r.stderr, r.stderr
    os.unlink(shim / "python3")
    (shim / "systemctl").write_text(
        "#!/bin/sh\n"
        f'echo "{hub_env} (ignore_errors=no)"\n'
        f'echo "{tmp_path / "absent.env"} (ignore_errors=yes)"\n'
        f'echo "{db_env} (ignore_errors=no)"\n')
    (shim / "systemctl").chmod(0o755)
    r = run("accounts", "--unit", "sublevels@thistledown", "list", shim=shim)
    assert r.returncode == 0 and f"database: sqlite+aiosqlite:///{db}" in r.stderr, r.stderr
