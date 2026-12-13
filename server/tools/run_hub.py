"""Run the NMDC hub alone, on plain asyncio with the standard library only (no pycvc, no arisrvx,
no HTTP): for interop runs and the soak, where the hub is what is measured. Settings are the
``SUBLEVELS_*`` variables (``HubConfig.from_env``), with the hub's accounts from
``SUBLEVELS_ACCOUNTS_FILE`` when it is set. With ``SUBLEVELS_DB_URL`` or a data directory it keeps
the hub's database (D17), as the service does; that needs SQLAlchemy, SQLModel, Alembic and the
backend's async driver. It writes ``hub.stats()`` as JSON to
``--stats FILE`` every second and on exit, and stops on SIGTERM or SIGINT. With ``--p8-relay DIR``
every ``$ConnectToMe`` between users goes through a logging relay in this process, which writes
the client-to-client connections, decrypted, to DIR (tools/p8_relay.py; interop captures only).

    python tools/run_hub.py [--stats FILE] [--p8-relay DIR]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from sublevels.nmdc import Hub, HubConfig, start_listeners  # noqa: E402


async def main(stats_path: str, p8_relay: str = "", ask_cert: bool = False,
               accounts_source: str = "") -> int:
    cfg = HubConfig.from_env()
    from sublevels.nmdc.accounts import Accounts

    db = None
    if cfg.db_url or cfg.data_dir:
        from sublevels.db import open_database

        db = await asyncio.to_thread(open_database, cfg)
    accounts = Accounts(db) if db is not None else (
        Accounts.from_json(cfg.accounts_file) if cfg.accounts_file else None)
    if accounts is not None and accounts_source:
        # the accounts file's stand for TX.WTF's: the hub applies TX.WTF's rules to them (P2 §4,
        # a password over TLS only), with no TX.WTF to ask (interop only)
        accounts.source = accounts_source
    hub = Hub(cfg, accounts=accounts, db=db)
    await hub.load_async()
    loop = asyncio.get_running_loop()
    if db is not None:
        accounts.start(loop.call_later, loop)
    listeners = await start_listeners(hub)
    for proto, host, port in listeners.addresses():
        print(f"listening {proto} {host} {port}", flush=True)
    relay = None
    if p8_relay:
        from p8_relay import Relay, install
        from sublevels.dc.tls import ensure_cert

        cert, key = ((cfg.tls_cert, cfg.tls_key) if cfg.tls_cert and cfg.tls_key
                     else ensure_cert(p8_relay, "relay"))
        relay = Relay(p8_relay, cert, key, ask_cert=ask_cert)
        port = await relay.start("127.0.0.1", 0)
        install(hub, relay)
        print(f"p8 relay 127.0.0.1 {port} -> {p8_relay}", flush=True)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    def dump():
        if stats_path:
            tmp = stats_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(hub.stats(), f)
            os.replace(tmp, stats_path)

    while not stop.is_set():
        dump()
        try:
            await asyncio.wait_for(stop.wait(), 1.0)
        except TimeoutError:
            pass
    await listeners.close(hub)
    if relay is not None:
        await relay.close()
    dump()
    if db is not None:
        accounts.stop()
        await asyncio.to_thread(db.close)
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--stats", default="")
    p.add_argument("--p8-relay", default="", help="DIR: relay and log client-to-client connections")
    p.add_argument("--p8-relay-ask-cert", action="store_true",
                   help="the relay asks connecting clients for a certificate")
    p.add_argument("--accounts-source", default="", choices=["", "txwtf"],
                   help="txwtf: SUBLEVELS_ACCOUNTS_FILE's accounts stand for TX.WTF's")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="[hub] %(name)s: %(levelname)s: %(message)s")
    sys.exit(asyncio.run(main(a.stats, a.p8_relay, a.p8_relay_ask_cert, a.accounts_source)))
