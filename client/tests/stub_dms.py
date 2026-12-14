#!/usr/bin/env python3
"""client/tests/stub_dms.py: a stub TX.WTF with just what the hub app's Messages (DM1,
components/sublevels/messages.ari and dm_e2ee.ari) asks of one, in the shapes of TX.WTF's own API
(txwtf/api/social.py and e2ee.py: ConversationResponse, DMResponse, GroupParticipantResponse), as
cy-pca/nicotina's tests/stub_txwtf.py does for nicotina. Python's standard library only.

  GET  /user/                          Bearer -> the signed-in account
  GET  /user/profile/{id}              403, as TX.WTF answers one who shares no group with that user
                                       and lacks UserListRead: names come from .../participants
  GET  /social/dm/conversations        Bearer -> the user's conversations, latest first
  POST /social/dm/conversations?other_user_id=N  -> the 1:1 with N, made if need be (404: no such
                                       user; 403 for one who blocks DMs, as TX.WTF's blocks do)
  GET  /social/dm/conversations/{id}/participants  -> its members
  GET  /social/dm/conversations/{id}/messages?limit=  -> DMResponse list, newest first ([] once
                                       encrypted)
  POST /social/dm/conversations/{id}/messages {content}  -> DMResponse (409 once encrypted)
  POST /social/dm/conversations/{id}/read  -> {"message": ...}
  GET  /e2ee/keys/me                   the account's published identity key, or 404 for none
  GET  /e2ee/dm/conversations/{id}/messages  -> {"messages": [...]}, opaque ciphertext
  POST /stub/reset                     (tests only, no token) everything as it started
  POST /stub/keys {user, identity_key_ed25519}  (tests only, no token) that user's published key,
                                       as nicotina would publish it (POST /e2ee/keys, which the
                                       hub app never sends: run.sh checks)

ada (id 1) has four conversations: 900 with grace (plaintext, three messages), 905 the group
"Engine crew" (ada, grace, charles; plaintext, two messages), 901 with charles (end-to-end
encrypted, two sealed messages from a device that isn't here) and 902 with mary (encrypted, empty).
carol (id 8) has none with ada: the hub fixture's carol row (a DC proxy's) carries her account, for
the Users tab's Message (alice's row is an NMDC user's, whom Message writes to over room DMs). alice (id 5) has none with ada: the
hub fixture's alice row carries her account, for the Users tab's Message. carol has one with
guest-ab12 (id 9), an NMDC guest's TX.WTF guest (DM3b), whose row is the hub fixture's zed. ivy
(id 6) has none at all. A request's token picks its user (TOKENS); --log FILE gets a JSON line per request.

    python3 -I -B stub_dms.py --port 0 --port-file FILE [--log FILE]
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

# The tests' own tokens for a stub: no secret (the stub runs on loopback for one test run).
TOKENS = {"stub-dm-token-for-ada": "ada", "stub-dm-token-for-ivy": "ivy",
          "stub-dm-token-for-carol": "carol"}
USERS = {
    "ada": {"id": 1, "name": "Ada Lovelace"},
    "grace": {"id": 2, "name": "Grace Hopper"},
    "charles": {"id": 3, "name": "Charles Babbage"},
    "mary": {"id": 4, "name": "Mary Somerville"},
    "alice": {"id": 5, "name": "Alice Ball"},
    "ivy": {"id": 6, "name": "Ivy"},
    "nadia": {"id": 7, "name": "Nadia", "blocks_dms": True},
    "carol": {"id": 8, "name": "Carol Shaw"},
    # an NMDC guest signed in as a TX.WTF guest of its own (DM3b): the hub fixture's zed row
    # carries its account, and a guest has no name of its own
    "guest-ab12": {"id": 9, "name": "guest-ab12"},
}
CONVERSATIONS = [
    {"id": 900, "members": ["ada", "grace"], "created_at": "2026-10-20T10:00:00",
     "messages": [
         ("grace", "2026-10-31T08:58:00", "Ada, did you see Charles's engine post?"),
         ("ada", "2026-10-31T09:02:00", "I did. The carry mechanism is lovely."),
         ("grace", "2026-10-31T09:10:00", "Lunch on Thursday? I'll bring the compiler notes."),
     ]},
    {"id": 905, "members": ["ada", "grace", "charles"], "group": "Engine crew",
     "created_at": "2026-10-21T10:00:00",
     "messages": [
         ("charles", "2026-10-30T17:00:00", "The mill turns again."),
         ("grace", "2026-10-30T17:05:00", "Bring it Thursday."),
     ]},
    {"id": 901, "members": ["ada", "charles"], "encrypted": True, "created_at": "2026-10-22T10:00:00",
     "sealed": [("charles", "2026-10-29T12:00:00"), ("ada", "2026-10-29T12:05:00")]},
    {"id": 902, "members": ["ada", "mary"], "encrypted": True, "created_at": "2026-10-25T10:00:00"},
    {"id": 906, "members": ["carol", "guest-ab12"], "created_at": "2026-12-13T10:00:00",
     "messages": [("guest-ab12", "2026-12-13T10:01:00", "hi from the hub")]},
]


def by_id(n):
    return next((u for u, d in USERS.items() if d["id"] == n), None)


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.convs = {c["id"]: {"id": c["id"], "members": list(c["members"]),
                                "group": c.get("group"), "encrypted": c.get("encrypted", False),
                                "created_at": c["created_at"],
                                "plain": [{"id": 80000 + 10 * c["id"] + i, "sender": m[0], "at": m[1],
                                           "content": m[2]} for i, m in enumerate(c.get("messages", []))],
                                "sealed": [{"id": 70000 + 10 * c["id"] + i, "sender": m[0], "at": m[1]}
                                           for i, m in enumerate(c.get("sealed", []))]}
                      for c in CONVERSATIONS}
        self.next_conv = 950
        self.next_dm = 90000
        self.keys = {}  # username -> its published identity key (POST /stub/keys)


def conv_response(c):
    ids = [USERS[m]["id"] for m in c["members"]]
    at = [m["at"] for m in c["plain"]] + [m["at"] for m in c["sealed"]]
    group = c["group"] is not None
    return {"id": c["id"], "name": c["group"], "is_group": group,
            "participant_1_id": None if group else ids[0],
            "participant_2_id": None if group else ids[1],
            "creator_id": ids[0], "last_message_at": max(at) if at else None,
            "created_at": c["created_at"], "default_message_ttl": None,
            "is_encrypted": c["encrypted"]}


def dm_response(c, m):
    return {"id": m["id"], "conversation_id": c["id"], "sender_id": USERS[m["sender"]]["id"],
            "content": m["content"], "content_html": None, "created_at": m["at"],
            "attachments": None, "is_paid_content": False, "price_scrip": None, "is_locked": False,
            "unlock_count": 0, "reaction_count": 0, "reactions": None, "is_system": False}


def sealed_response(c, m, user):
    mine = m["sender"] == user
    return {"id": m["id"], "conversation_id": c["id"], "sender_id": USERS[m["sender"]]["id"],
            "algorithm": "dr-v1", "envelope": None, "is_paid_content": False, "price_scrip": None,
            "unlock_count": 0, "is_ephemeral": False, "expires_at": None, "reaction_count": 0,
            "is_sender": mine, "locked": False, "created_at": m["at"],
            "ciphertext": "c3RhbmQtaW4gY2lwaGVydGV4dA==", "wrapped_key": None, "header": None}


def handler(state: State, log_path: str | None):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return None

        def handle_any(self, method):
            u = urlsplit(self.path)
            query = parse_qs(u.query)
            auth = self.headers.get("Authorization", "")
            user = TOKENS.get(auth[len("Bearer "):]) if auth.startswith("Bearer ") else None
            body = self.body() if method == "POST" else {}
            if log_path:
                with state.lock, open(log_path, "a") as f:
                    f.write(json.dumps({"method": method, "path": u.path, "query": u.query,
                                        "user": user, "body": body}) + "\n")
            if u.path == "/stub/reset" and method == "POST":
                with state.lock:
                    state.reset()
                return self.reply(200, {"reset": True})
            if u.path == "/stub/keys" and method == "POST" and body:
                with state.lock:
                    state.keys[body.get("user")] = body.get("identity_key_ed25519")
                return self.reply(200, {"kept": True})
            if user is None:
                return self.reply(401, {"detail": "Not authenticated"})
            if body is None:
                return self.reply(422, {"detail": "Invalid body"})
            parts = u.path.strip("/").split("/")
            with state.lock:
                return self.route(method, parts, query, user, body)

        def route(self, method, parts, query, user, body):
            if parts == ["user"] and method == "GET":
                return self.reply(200, {"id": USERS[user]["id"], "username": user,
                                        "name": USERS[user]["name"], "enabled": True})
            if parts[:2] == ["user", "profile"]:
                return self.reply(403, {"detail": "Access denied! (UserListRead)"})
            if parts == ["e2ee", "keys", "me"]:
                if user not in state.keys:
                    return self.reply(404, {"detail": "No keys (E2EEKeysNotFound)"})
                return self.reply(200, {"identity_key_ed25519": state.keys[user],
                                        "available_one_time_prekeys": 20})
            if parts == ["social", "dm", "conversations"]:
                if method == "GET":
                    mine = [conv_response(c) for c in state.convs.values() if user in c["members"]]
                    mine.sort(key=lambda c: c["last_message_at"] or c["created_at"], reverse=True)
                    return self.reply(200, mine)
                raw = (query.get("other_user_id") or ["0"])[0]
                other = by_id(int(raw)) if raw.isdigit() else None
                if other is None:
                    return self.reply(404, {"detail": "User not found"})
                if USERS[other].get("blocks_dms"):
                    return self.reply(403, {"detail": "This user doesn't take direct messages"})
                for c in state.convs.values():
                    if c["group"] is None and sorted(c["members"]) == sorted([user, other]):
                        return self.reply(200, conv_response(c))
                c = {"id": state.next_conv, "members": [user, other], "group": None,
                     "encrypted": False, "created_at": "2026-11-01T10:00:00", "plain": [], "sealed": []}
                state.next_conv += 1
                state.convs[c["id"]] = c
                return self.reply(200, conv_response(c))
            cid = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else None
            c = state.convs.get(cid)
            if c is None or user not in c["members"]:
                return self.reply(403 if c else 404, {"detail": "Conversation not found"})
            rest = parts[4:]
            if parts[:2] == ["social", "dm"] and rest == ["participants"]:
                return self.reply(200, [{"user_id": USERS[m]["id"], "username": m, "name": USERS[m]["name"],
                                         "avatar_url": None, "role": "owner" if i == 0 else "member",
                                         "invited_by_id": None} for i, m in enumerate(c["members"])])
            if parts[:2] == ["social", "dm"] and rest == ["messages"]:
                if method == "GET":
                    if c["encrypted"]:
                        return self.reply(200, [])
                    limit = int((query.get("limit") or ["50"])[0])
                    return self.reply(200, [dm_response(c, m) for m in reversed(c["plain"])][:limit])
                if c["encrypted"]:
                    return self.reply(409, {"detail": "Conversation is end-to-end encrypted "
                                                      "(E2EEConversationEncrypted)"})
                content = body.get("content") or ""
                if not content.strip() or len(content) > 4096:
                    return self.reply(422, {"detail": "content: 1 to 4096 characters"})
                m = {"id": state.next_dm, "sender": user, "at": "2026-11-01T10:30:00", "content": content}
                state.next_dm += 1
                c["plain"].append(m)
                return self.reply(200, dm_response(c, m))
            if parts[:2] == ["social", "dm"] and rest == ["read"]:
                return self.reply(200, {"message": "Conversation marked as read"})
            if parts[:2] == ["e2ee", "dm"] and rest == ["messages"] and method == "GET":
                return self.reply(200, {"messages": [sealed_response(c, m, user)
                                                     for m in reversed(c["sealed"])]})
            return self.reply(404, {"detail": "Not Found"})

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--port-file")
    ap.add_argument("--log")
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), handler(State(), a.log))
    if a.port_file:
        with open(a.port_file + ".tmp", "w") as f:
            f.write(str(srv.server_address[1]))
        import os
        os.replace(a.port_file + ".tmp", a.port_file)
    srv.serve_forever()


if __name__ == "__main__":
    main()
