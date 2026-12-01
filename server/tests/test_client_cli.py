"""`sublevels client` (spec #113): the hub's commands as the signed-in user, through the same
role-checked room-calls the console uses; credentials from the environment only."""

import io
import json
import subprocess

import pytest

from sublevels.client_cli import (MARK, TOKEN_ENV, Fail, call_args, document, main, policy, run,
                                  session_token)


def test_commands_and_their_arguments():
    assert call_args("kick", ["bob"]) == ("sublevels.kick", ["bob"])
    assert call_args("kick", ["bob", "too", "loud"]) == ("sublevels.kick", ["bob", "too loud"])
    assert call_args("ban", ["ip:1.2.3.4", "1h", "spam"]) == (
        "sublevels.ban", ["ip:1.2.3.4", "1h", "spam"])
    assert call_args("motd", ["-"], io.StringIO("line one\nline two\n")) == (
        "sublevels.save_doc", ["motd", "line one\nline two\n"])
    assert call_args("account-add", ["newbie"]) == ("sublevels.account_add", ["newbie"])
    with pytest.raises(Fail, match=r"usage: sublevels client kick NICK \[REASON\]"):
        call_args("kick", [])
    with pytest.raises(Fail, match="usage: sublevels client set KEY VALUE"):
        call_args("set", ["topic", "a", "b"])
    with pytest.raises(Fail, match="no such command: shutdown"):
        call_args("shutdown", [])


def test_the_document_carries_any_text_exactly():
    args = ['say "hi"', "back\\slash", "two\nlines", "dollar $ and | pipe"]
    doc = document("sublevels.save_doc", args)
    lit = next(x for x in doc.splitlines() if "(json-parse " in x).split("(json-parse ", 1)[1][:-2]
    assert json.loads(json.loads(lit)) == args
    assert '(room-call "sublevels.save_doc" (nth a 0) (nth a 1) (nth a 2) (nth a 3))' in doc


def test_credentials_come_from_the_environment_only():
    with pytest.raises(Fail, match="no credential") as e:
        session_token({}, "http://127.0.0.1:8086")
    assert e.value.status == 2
    assert session_token({"SUBLEVELS_TOKEN": "tok", "SUBLEVELS_USERNAME": "u",
                          "SUBLEVELS_PASSWORD": "p"}, "x") == ("tok", False)  # the token first
    with pytest.raises(SystemExit) as e:
        main(["--password", "hunter2", "whoami"])  # never on the command line
    assert e.value.code == 2


def test_the_token_reaches_ari_in_its_environment_alone(tmp_path):
    ari = tmp_path / "ari"
    ari.write_text("#!/bin/sh\n")
    ari.chmod(0o755)
    seen = {}

    def runner(argv, **kw):
        seen["argv"], seen["env"] = argv, kw["env"]
        out = f'"{MARK}{json.dumps({"ok": True, "bans": []})}"\n'
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    env = {"SUBLEVELS_TOKEN": "s3cret-token", "SUBLEVELS_ARI": str(ari), "PATH": "/usr/bin"}
    status, answer = run("bans", [], relay="grpcs://hub.example:7700", room="standup",
                         txwtf="https://hub.example", env=env, runner=runner)
    assert status == 0 and answer == {"ok": True, "bans": []}
    assert "s3cret-token" not in " ".join(seen["argv"])
    assert seen["env"][TOKEN_ENV] == "s3cret-token" and "SUBLEVELS_TOKEN" not in seen["env"]
    assert f"txwtf={TOKEN_ENV}" in seen["argv"] and "--relay-credential" in seen["argv"]


def test_exit_status_follows_the_hubs_answer(tmp_path):
    ari = tmp_path / "ari"
    ari.write_text("#!/bin/sh\n")
    ari.chmod(0o755)
    env = {"SUBLEVELS_TOKEN": "t", "SUBLEVELS_ARI": str(ari)}

    def answering(answer):
        def runner(argv, **kw):
            out = f'"{MARK}{json.dumps(answer)}"\n' if answer is not None else "relay: lost\n"
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        return runner

    kw = dict(relay="grpc://127.0.0.1:7700", room="standup", txwtf="http://127.0.0.1:8086",
              env=env)
    forbidden = {"client_error": "forbidden: sublevels.set is for admin only"}
    assert run("set", ["topic", "x"], runner=answering(forbidden), **kw)[0] == 3
    assert run("unban", ["#9"], runner=answering({"ok": False, "error": "no ban"}), **kw)[0] == 1
    with pytest.raises(Fail) as e:
        run("bans", [], runner=answering(None), **kw)
    assert e.value.status == 4


def test_the_policy_gives_the_credential_to_the_relay_and_txwtf_only():
    p = policy("grpcs://hub.example:7700", "https://hub.example")
    assert p.splitlines() == ["allow https://hub.example:7700",
                              "credential txwtf https://hub.example:7700",
                              "allow https://hub.example", "credential txwtf https://hub.example"]


def test_without_txwtf_a_hub_account_is_the_credential(monkeypatch):
    import httpx

    from sublevels.identity import ACCOUNT_BEARER, account_bearer

    env = {"SUBLEVELS_USERNAME": "localboss", "SUBLEVELS_PASSWORD": "a-hub-pw-1"}
    assert session_token(env, "off") == (account_bearer("localboss", "a-hub-pw-1"), False)

    def refused(*a, **kw):
        raise httpx.ConnectError("nothing listens")
    monkeypatch.setattr(httpx, "post", refused)  # TX.WTF away: an error, never a hub account
    with pytest.raises(Fail) as e:
        session_token(env, "http://127.0.0.1:8086")
    assert e.value.status == 4
    assert account_bearer("localboss", "a-hub-pw-1").startswith(ACCOUNT_BEARER)
    assert policy("grpcs://hub.example:7700", "").splitlines() == [
        "allow https://hub.example:7700", "credential txwtf https://hub.example:7700"]
