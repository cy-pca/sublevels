"""``sublevels client <command> [args…]``: the hub's admin and operator commands, against a running
hub (Joe, 2026-12-01; spec #113, SERVER_SETUP "Running commands against a live hub").

It joins the hub's relay as the signed-in user and calls the same room-calls the admin console
uses, under the same role checks: nothing reaches the server another way, and an op gets only what
an op may. The join is libcvc's own (``ari test``, headless, with a one-test document that makes
the call and prints its answer), the user's TX.WTF session as the relay credential.

Credentials, from the environment only (never the command line, never printed or logged):

- ``SUBLEVELS_TOKEN``: a TX.WTF session token from a signed-in session (preferred: no password in
  the environment);
- else ``SUBLEVELS_USERNAME`` and ``SUBLEVELS_PASSWORD``: signed in to TX.WTF (``POST
  /user/login``) for this command, and signed out after it; or, on a hub without TX.WTF, and
  only when asked for (``--hub-account``, or ``SUBLEVELS_TXWTF_URL=off``; never because TX.WTF
  doesn't answer, which would send a TX.WTF password to the relay), a hub account, its name and
  password the relay credential (identity.account_bearer), which the hub checks over TLS only
  (P2 §4).

Where: ``--relay URL`` (``SUBLEVELS_RELAY``, default ``grpc://127.0.0.1:7700``), ``--room``
(``SUBLEVELS_ROOM``, default ``standup``) and ``--txwtf URL`` (``SUBLEVELS_TXWTF_URL``, default
``http://127.0.0.1:8086``, the embedded one's) for a username and password.

Commands (``sublevels client help``):

    whoami                         who the hub says you are, and your roles
    kick NICK [REASON]             op
    redirect NICK ADDRESS [REASON] op
    ban TARGET DURATION [REASON]   op (perm and past op_max_ban: admin)
    unban TARGET                   op (another's ban: admin)
    bans [FILTER]                  op
    info NICK                      op
    console                        op: the console's tree, as JSON
    set KEY VALUE                  admin: a hub setting
    motd TEXT | rules TEXT         admin: replace the message of the day or the rules (- : stdin)
    accounts                       admin: the hub's own accounts (when TX.WTF is off)
    account-add NICK [ROLE]        admin: its password is printed once
    account-remove NICK            admin
    account-role NICK ROLE         admin

Exit status: 0 done; 1 the hub refused it (its answer says why); 2 a usage or credential error;
3 not allowed (forbidden); 4 the hub couldn't be reached.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from .identity import ACCOUNT_BEARER, url_host

MARK = "SUBLEVELS-CLIENT "
TOKEN_ENV = "SUBLEVELS_CLIENT_SESSION"  # how the token reaches ari: its environment only

# command -> (room-call, the arguments it takes: names, then how many may be left out at the end)
COMMANDS: dict[str, tuple[str, tuple[str, ...], int]] = {
    "whoami": ("sublevels.whoami", (), 0),
    "kick": ("sublevels.kick", ("NICK", "REASON"), 1),
    "redirect": ("sublevels.redirect", ("NICK", "ADDRESS", "REASON"), 1),
    "ban": ("sublevels.ban", ("TARGET", "DURATION", "REASON"), 1),
    "unban": ("sublevels.unban", ("TARGET",), 0),
    "bans": ("sublevels.bans", ("FILTER",), 1),
    "info": ("sublevels.info", ("NICK",), 0),
    "console": ("sublevels.console", (), 0),
    "set": ("sublevels.set", ("KEY", "VALUE"), 0),
    "motd": ("sublevels.save_doc", ("TEXT",), 0),
    "rules": ("sublevels.save_doc", ("TEXT",), 0),
    "accounts": ("sublevels.accounts", (), 0),
    "account-add": ("sublevels.account_add", ("NICK", "ROLE"), 1),
    "account-remove": ("sublevels.account_remove", ("NICK",), 0),
    "account-role": ("sublevels.account_role", ("NICK", "ROLE"), 0),
}


class Fail(Exception):
    def __init__(self, message: str, status: int = 2):
        super().__init__(message)
        self.status = status


def call_args(command: str, args: list[str], stdin=None) -> tuple[str, list[str]]:
    """The room-call and its arguments for ``command args``; Fail on a usage error."""
    if command not in COMMANDS:
        raise Fail(f"no such command: {command} (sublevels client help)")
    name, params, optional = COMMANDS[command]
    free = bool(params) and params[-1] == "REASON"  # the rest of the line, words and all
    if len(args) < len(params) - optional or (len(args) > len(params) and not free):
        shown = [f"[{x}]" if i >= len(params) - optional else x for i, x in enumerate(params)]
        raise Fail(f"usage: sublevels client {command} {' '.join(shown)}")
    if free and len(args) > len(params):
        args = args[:len(params) - 1] + [" ".join(args[len(params) - 1:])]
    if command in ("motd", "rules"):
        text = (stdin or sys.stdin).read() if args[0] == "-" else args[0]
        return name, [command, text]
    return name, list(args)


def document(name: str, args: list[str]) -> str:
    """The one-test document: the call, and its answer printed after MARK as JSON."""
    lit = json.dumps(json.dumps(args))  # a JSON array, as a DSL string literal
    call = " ".join(["(room-call", json.dumps(name)] + [f"(nth a {i})" for i in range(len(args))]) + ")"
    return f"""meta: {{ name: sublevels client, min_libcvc: 4.0.11 }}
requires: [room-call, json-parse]
relay: {{ room: standup, subscribe: [sublevels] }}
functions: |
  (defun cl-text (v) (if (is-null v) "" (if (is-string v) v (json-encode v))))
root:
  - text: sublevels client
tests:
  call: |
    ; a credential join completes after the document loads: wait for it (at most 20 s)
    (set n 0)
    (while (and (!= (cl-text (state-get "relay.status")) "joined") (< n 100))
      (sleep 0.2)
      (set n (+ n 1)))
    (set a (json-parse {lit}))
    (set r (try {call}
             (catch (e) (dict "client_error" (str-concat (cl-text (get-attr e "code")) ": "
                                                         (cl-text (get-attr e "message")))))))
    (print (str-concat "{MARK}" (json-encode r)))
"""


def hub_account(user: str, password: str) -> str:
    """A hub account's relay credential (no TX.WTF): identity.account_bearer's."""
    from .identity import account_bearer

    return account_bearer(user, password)


def session_token(env, txwtf: str) -> tuple[str, bool]:
    """The credential to join as: SUBLEVELS_TOKEN, else SUBLEVELS_USERNAME and SUBLEVELS_PASSWORD
    signed in to TX.WTF (True: made here, to sign out after), or, without TX.WTF, a hub
    account's (credential_kind says which)."""
    token = (env.get("SUBLEVELS_TOKEN") or "").strip()
    if token:
        return token, False
    user, password = env.get("SUBLEVELS_USERNAME") or "", env.get("SUBLEVELS_PASSWORD") or ""
    if not (user and password):
        raise Fail("no credential: set SUBLEVELS_TOKEN (a signed-in session's), or "
                   "SUBLEVELS_USERNAME and SUBLEVELS_PASSWORD")
    if txwtf == "off":  # asked for: --hub-account, or SUBLEVELS_TXWTF_URL=off
        return hub_account(user, password), False
    import httpx

    try:
        r = httpx.post(f"{txwtf.rstrip('/')}/user/login", timeout=10.0,
                       json={"username": user, "password": password})
    except httpx.HTTPError as e:  # never a fallback to a hub account: see the module's docstring
        raise Fail(f"{url_host(txwtf)} couldn't be reached ({type(e).__name__})", 4) from None
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 200 and body.get("two_factor_required"):
        raise Fail("this account uses email two-factor sign-in: sign in elsewhere and set "
                   "SUBLEVELS_TOKEN")
    if r.status_code != 200 or not body.get("token"):
        raise Fail(f"{url_host(txwtf)} refused the sign-in", 3)
    return str(body["token"]), True


def sign_out(txwtf: str, token: str) -> None:
    import httpx

    try:
        httpx.post(f"{txwtf.rstrip('/')}/user/logout", timeout=10.0,
                   headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        pass  # it ends by itself


def find_ari(env) -> str:
    here = os.path.dirname(os.path.abspath(sys.executable))
    for c in (env.get("SUBLEVELS_ARI", ""), os.path.join(here, "ari"), shutil.which("ari") or ""):
        if c and os.access(c, os.X_OK):
            return c
    raise Fail("no ari (libcvc's headless host): install it beside sublevels, or set SUBLEVELS_ARI")


def policy(relay: str, txwtf: str) -> str:
    """The net policy: the relay (and TX.WTF, for a session) may be given the credential, and
    nothing else is reached. ``txwtf`` "": a hub account's, for the relay alone."""
    u = urlsplit(relay)
    origin = f"{'https' if u.scheme in ('grpcs', 'wss') else 'http'}://{u.netloc}"
    out = f"allow {origin}\ncredential txwtf {origin}\n"
    return out + (f"allow {txwtf}\ncredential txwtf {txwtf}\n" if txwtf else "")


def run(command: str, args: list[str], *, relay: str, room: str, txwtf: str, env=None,
        stdin=None, runner=subprocess.run) -> tuple[int, dict]:
    """Make the call; (exit status, the hub's answer)."""
    env = dict(os.environ if env is None else env)
    name, cargs = call_args(command, args, stdin)
    token, made = session_token(env, txwtf)
    try:
        ari = find_ari(env)
        with tempfile.TemporaryDirectory(prefix="sublevels-client-") as d:
            doc = os.path.join(d, "call.ari")
            with open(doc, "w", encoding="utf-8") as f:
                f.write(document(name, cargs))
            pol = os.path.join(d, "policy")
            with open(pol, "w", encoding="utf-8") as f:
                f.write(policy(relay, "" if token.startswith(ACCOUNT_BEARER) or txwtf == "off"
                               else txwtf))
            child = {k: v for k, v in env.items()
                     if k not in ("SUBLEVELS_TOKEN", "SUBLEVELS_PASSWORD")}
            child[TOKEN_ENV] = token
            p = runner([ari, "test", "--net-policy", pol, "--credential-env",
                        f"txwtf={TOKEN_ENV}", "--relay", relay, "--relay-room", room,
                        "--relay-credential", "txwtf", "--timeout", "30", doc],
                       capture_output=True, text=True, env=child, timeout=60)
    finally:
        if made:
            sign_out(txwtf, token)
    out = (p.stdout or "") + (p.stderr or "")
    line = next((x for x in out.splitlines() if MARK in x), None)
    if line is None:
        raise Fail("the hub's relay didn't admit the call: is it running, and are the credentials "
                   "right?", 4)
    text = line[line.index(MARK) + len(MARK):].strip()
    if text.endswith('"'):
        text = text[:-1]
    answer = json.loads(text)
    if not isinstance(answer, dict):
        answer = {"answer": answer}
    if "client_error" in answer:
        code = answer["client_error"].split(":", 1)[0]
        return (3 if code == "forbidden" else 1), answer
    return (1 if answer.get("ok") is False else 0), answer


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="sublevels client", add_help=False,
                                description="The hub's admin and operator commands, against a "
                                            "running hub, as the signed-in user.")
    p.add_argument("--relay", default=os.environ.get("SUBLEVELS_RELAY", "grpc://127.0.0.1:7700"))
    p.add_argument("--room", default=os.environ.get("SUBLEVELS_ROOM", "standup"))
    p.add_argument("--txwtf", default=os.environ.get("SUBLEVELS_TXWTF_URL",
                                                     "http://127.0.0.1:8086"))
    p.add_argument("--hub-account", action="store_true",
                   help="sign in as a hub account (a hub without TX.WTF): the same as --txwtf off")
    p.add_argument("command", nargs="?", default="help")
    p.add_argument("args", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    if a.command in ("help", "-h", "--help"):
        print(__doc__.split("Commands (``sublevels client help``):", 1)[1].split("Exit status")[0]
              .rstrip() + "\n\nCredentials: SUBLEVELS_TOKEN, else SUBLEVELS_USERNAME and "
              "SUBLEVELS_PASSWORD (never on the command line).")
        return 0
    try:
        status, answer = run(a.command, a.args, relay=a.relay, room=a.room,
                             txwtf="off" if a.hub_account else a.txwtf)
    except Fail as e:
        print(f"sublevels client: {e}", file=sys.stderr)
        return e.status
    if "client_error" in answer:
        print(f"sublevels client: {answer['client_error']}", file=sys.stderr)
    elif a.command == "account-add" and answer.get("password"):
        print(f"{answer['nick']} ({answer['role']}): password, shown once: {answer['password']}")
    else:
        print(json.dumps(answer, indent=1, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
