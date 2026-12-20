"""TX.WTF beside the hub: in this process (the default), a separate instance, or none.

TX.WTF (the ``txwtf`` package, ``txwtf.api.create_app``) is a FastAPI app, so in-process it is one
more ASGI app on the host's loop (``serve_asgi``), next to the hub's own HTTP API. Its settings are
TX.WTF's own environment variables (its database URL, storage path, secrets), read by TX.WTF.

The mode is ``--txwtf`` (plain python) or ``$SUBLEVELS_TXWTF``:

- ``embedded`` (the default): serve TX.WTF here, on ``--txwtf-listen`` / ``$SUBLEVELS_TXWTF_LISTEN``
  (127.0.0.1:8086). If the package is not installed, the hub warns and runs without it, unless
  ``embedded`` was asked for outright, which then stops the program.
- a URL (``https://tx.wtf``): TX.WTF runs elsewhere; the hub records where.
- ``off``: no TX.WTF.

Accounts and native sign-in through TX.WTF are M2's (roadmap D9); M1 only places the service.

**One database server (D17).** Embedded, TX.WTF uses the same server as the hub, with its own
schema: when neither ``TXWTF_API_DB_URL`` (its app's) nor ``TXWTF_DB_URL`` (its command line's)
is set, both are set from the hub's database (``sublevels.db.txwtf_url``): the same PostgreSQL URL
(schema: see docs/DATABASE.md; TX.WTF 0.6.0 reads no schema setting, so its role's
``search_path`` places its tables), the same MySQL server with the database ``txwtf``, or a
``txwtf.sqlite3`` beside the hub's SQLite file. An in-memory hub database gives TX.WTF nothing; it
then uses its own default. Its JWT secret likewise goes to both its names (``database_env``).
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("sublevels.txwtf")

DEFAULT_LISTEN = "127.0.0.1:8086"


@dataclass
class TxwtfPlan:
    mode: str  # "embedded", "external" or "off"
    url: str = ""  # where it answers ("" when off)
    listen: str = ""  # embedded: the address it is served on
    note: str = ""  # why the plan differs from what was asked, if it does

    def as_tree(self) -> dict:
        return {"mode": self.mode, "url": self.url}


def plan(asked: str | None, listen: str | None) -> TxwtfPlan:
    """What to do for ``asked`` (None: the default, embedded if TX.WTF is installed)."""
    value = (asked or "embedded").strip()
    listen = listen or DEFAULT_LISTEN
    if value == "off":
        return TxwtfPlan("off")
    if value == "embedded":
        return TxwtfPlan("embedded", f"http://{listen}", listen)
    if "://" in value:
        return TxwtfPlan("external", value)
    raise ValueError(f"--txwtf: {value!r} is not 'embedded', 'off' or a URL")


def load_app():
    """TX.WTF's ASGI app. Raises ImportError when the txwtf package is not installed."""
    from txwtf.api import create_app

    return create_app()


def database_env(db_url: str, env=None) -> dict[str, str]:
    """The ``TXWTF_*`` variables an embedded TX.WTF gets, unless they are set already.

    TX.WTF's app (``txwtf.api.create_app``) reads ``TXWTF_API_DB_URL`` (else an in-memory SQLite,
    lost at every restart) and ``TXWTF_API_JWT_SECRET`` (else a new secret each start, which
    signs everyone out); its command line and migrations read ``TXWTF_DB_URL`` and
    ``TXWTF_JWT_SECRET``. Each pair gets the same value: one the operator gave either name, else,
    for the database, one on the hub's server (``sublevels.db.txwtf_url``)."""
    from .db import redact, txwtf_url

    env = os.environ if env is None else env
    out: dict[str, str] = {}
    given = env.get("TXWTF_API_DB_URL") or env.get("TXWTF_DB_URL") or ""
    if given:
        url, schema = given, ""
    elif db_url:
        url, schema = txwtf_url(db_url, env.get("SUBLEVELS_TXWTF_DB_SCHEMA") or "txwtf")
    else:
        url, schema = "", ""
    if url:
        for name in ("TXWTF_API_DB_URL", "TXWTF_DB_URL"):
            if not env.get(name):
                out[name] = url
        if schema and not env.get("TXWTF_DB_SCHEMA"):
            out["TXWTF_DB_SCHEMA"] = schema
        if not given:
            log.info("TX.WTF: its database on the hub's server: %s%s", redact(url),
                     f" (schema {schema}: TX.WTF 0.6.0 reads none, so give its role "
                     f"search_path={schema}, docs/DATABASE.md)" if schema else "")
    secret = env.get("TXWTF_API_JWT_SECRET") or env.get("TXWTF_JWT_SECRET") or ""
    for name in ("TXWTF_API_JWT_SECRET", "TXWTF_JWT_SECRET"):
        if secret and not env.get(name):
            out[name] = secret
    if not secret:
        log.warning("TX.WTF: no TXWTF_API_JWT_SECRET: it makes a new one each start, so every "
                    "TX.WTF session (and every native sign-in to the hub) ends at a restart")
    return out


def web_env(env=None, prefix: str | None = None) -> dict[str, str]:
    """``TXWTF_WEB_DIR`` for an embedded TX.WTF: the web app installed beside it, unless set.

    TX.WTF's web app is its own package, txwtf-spa, which txwtf-full installs into the same
    prefix under share/txwtf-spa/web (cy-pca/txwtf docs/roadmap/SPA_SPLIT.md). TX.WTF 0.7.2 has
    no web app of its own, and without TXWTF_WEB_DIR looks only under its interpreter's prefix,
    so the hub names this one. Nothing when the variable is set already or no web app is
    installed: TX.WTF then serves the API alone.
    """
    env = os.environ if env is None else env
    if env.get("TXWTF_WEB_DIR"):
        return {}
    for root in [Path(prefix)] if prefix is not None else _prefixes():
        web = root / "share" / "txwtf-spa" / "web"
        if (web / "index.html").is_file():
            log.info("TX.WTF: its web app from %s", web)
            return {"TXWTF_WEB_DIR": str(web)}
    return {}


def geo_env(env=None) -> dict[str, str]:
    """``GEOIP_DATABASE_PATH`` for an embedded TX.WTF: the hub's own GeoIP database
    (``SUBLEVELS_GEOIP_DB``, bin/sublevels' ``--geoip-db``), unless set. TX.WTF places a caller
    by it for its users' country rules on calls (CALLS.md C-D7, §9's C4). Without it TX.WTF
    looks only in a few fixed paths, and finding none, takes every caller for ``ZZ``, unknown.
    The address it places is the one Apache appends to ``X-Forwarded-For`` (SERVER_SETUP §8),
    which TX.WTF trusts from loopback. Nothing when the variable is set already or the hub has
    no database."""
    env = os.environ if env is None else env
    if env.get("GEOIP_DATABASE_PATH"):
        return {}
    db = (env.get("SUBLEVELS_GEOIP_DB") or "").strip()
    if not db:
        return {}
    log.info("TX.WTF: its GeoIP database is the hub's, %s, for its users' country rules on calls",
             db)
    return {"GEOIP_DATABASE_PATH": db}


def _prefixes() -> list[Path]:
    """Where txwtf-full may be installed: this interpreter's prefix, and the prefix the txwtf
    package is installed in (<prefix>/lib/python3.12/site-packages/txwtf), in case an embedding
    interpreter (arisrvx) reports another sys.prefix."""
    roots = [Path(sys.prefix)]
    try:
        spec = importlib.util.find_spec("txwtf")
    except (ImportError, ValueError):  # not installed, or a stand-in module with no spec
        spec = None
    if spec is not None and spec.origin:
        root = Path(spec.origin).resolve().parents[4]
        if root not in roots:
            roots.append(root)
    return roots


def start(asked: str | None, listen: str | None, serve_asgi, db_url: str = "",
          extend=None) -> TxwtfPlan:
    """Carry out the plan: serve TX.WTF here with ``serve_asgi(app, host=, port=)`` if embedded,
    on the hub's database server (``db_url``) unless TX.WTF has its own. ``extend(app)`` adds the
    hub's own routes to TX.WTF's origin first (links.install: /sublevels/link)."""
    p = plan(asked, listen)
    if p.mode != "embedded":
        return p
    os.environ.update(database_env(db_url))
    os.environ.update(web_env())
    os.environ.update(geo_env())
    try:
        app = load_app()
    except ImportError as e:
        if asked:  # asked for outright: a missing package is an error
            raise SystemExit(f"sublevels: --txwtf embedded, but TX.WTF is not installed ({e}); "
                             "install txwtf-cp312, or pass --txwtf off or --txwtf URL") from e
        log.warning("TX.WTF is not installed, so it is not served here (%s). Install txwtf-cp312, "
                    "or set SUBLEVELS_TXWTF=off or a URL to say so.", e)
        return TxwtfPlan("off", note="txwtf not installed")
    if extend is not None:
        extend(app)
    host, _, port = p.listen.rpartition(":")
    serve_asgi(app, host=host.strip("[]") or "127.0.0.1", port=int(port))
    log.info("TX.WTF: serving in this process on %s", p.listen)
    return p
