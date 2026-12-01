"""The hub's own accounts on the relay when it has no TX.WTF (P2 §4): the authenticate hook takes a
hub account's name and password (identity.account_bearer), over TLS only, checked off the loop."""

import asyncio

import pytest

from sublevels.identity import ACCOUNT_BEARER, Authenticator, account_bearer
from sublevels.nmdc.accounts import Accounts, hash_password


class Cred:
    def __init__(self, bearer, peer="ipv4:127.0.0.1:5000", transport="grpc"):
        self.bearer, self.peer, self.transport = bearer, peer, transport


def accounts():
    a = Accounts()
    a.accounts = {}
    a.put("Dora", hash_password("dora-pw-12"), "op")
    a.put("Ada", hash_password("ada-pw-123"), "admin")
    a.put("Uma", hash_password("uma-pw-123"), "user")
    return a


def judge(auth, cred):
    return asyncio.run(auth.judge(cred))


def test_a_hub_account_signs_in_with_its_role():
    auth = Authenticator("", accounts=accounts())
    assert judge(auth, Cred(account_bearer("dora", "dora-pw-12"))) == {
        "id": "account:Dora", "account": "Dora", "name": "Dora", "roles": ["op"]}
    assert judge(auth, Cred(account_bearer("Ada", "ada-pw-123")))["roles"] == ["admin", "op"]
    assert judge(auth, Cred(account_bearer("Uma", "uma-pw-123")))["roles"] == []
    assert judge(auth, Cred(account_bearer("Dora", "wrong-pw-1"))) is None
    assert judge(auth, Cred(account_bearer("nobody", "whatever-1"))) is None
    assert judge(auth, Cred(ACCOUNT_BEARER + "!!not-base64!!")) is None
    assert account_bearer("Dora", "dora-pw-12").startswith(ACCOUNT_BEARER)
    assert "=" not in account_bearer("Dora", "dora-pw-12")  # a bearer token's characters only


def test_only_over_tls_or_from_the_hubs_own_host():
    plain = Authenticator("", accounts=accounts())
    remote = Cred(account_bearer("Dora", "dora-pw-12"), peer="ipv4:203.0.113.9:5000")
    assert judge(plain, remote) is None
    assert judge(plain, Cred(account_bearer("Dora", "dora-pw-12"), peer="ipv6:[::1]:7"))
    tls = Authenticator("", accounts=accounts(), relay_tls=True)
    assert judge(tls, remote)["id"] == "account:Dora"


def test_wrong_passwords_are_limited_per_address_and_a_retry_counts_once():
    auth = Authenticator("", accounts=accounts())
    wrong = Cred(account_bearer("Dora", "wrong-pw-0"))
    for _ in range(8):  # a client retrying its refused join with the same credential
        assert judge(auth, wrong) is None
    assert judge(auth, Cred(account_bearer("Dora", "dora-pw-12")))  # still room
    for i in range(1, 5):
        judge(auth, Cred(account_bearer("Dora", f"wrong-pw-{i}")))
    assert judge(auth, Cred(account_bearer("Dora", "dora-pw-12"))) is None  # 5 wrong: wait
    other = Cred(account_bearer("Dora", "dora-pw-12"), peer="ipv4:127.0.0.2:1")
    assert judge(auth, other)  # another address


def test_with_txwtf_a_hub_account_is_not_taken():
    auth = Authenticator("http://127.0.0.1:8086")  # TX.WTF on: no hub accounts on the relay
    assert judge(auth, Cred(account_bearer("Dora", "dora-pw-12"))) is None


def test_a_hub_admin_over_room_call(server, harness):
    """The console's calls, as a hub account (no TX.WTF): whoami, and set under its gate."""
    from pycvc.ariadne import CallError

    hub = server.hub
    old_acc, old_auth = hub.accounts, server.host._authenticate
    acc = accounts()
    hub.accounts = acc
    server.host.authenticate(Authenticator("", accounts=acc, relay_tls=True))
    try:
        admin = harness.connect(account_bearer("Ada", "ada-pw-123"), transport="ws")
        who = admin.call("sublevels.whoami")
        assert (who["id"], who["name"], who["guest"]) == ("account:Ada", "Ada", False)
        assert "admin" in who["roles"]
        assert admin.call("sublevels.set", "topic", "set by a hub account")["ok"]
        user = harness.connect(account_bearer("Uma", "uma-pw-123"), transport="ws")
        with pytest.raises(CallError) as e:
            user.call("sublevels.set", "topic", "x")
        assert e.value.code == "forbidden"
    finally:
        hub.accounts, server.host._authenticate = old_acc, old_auth
