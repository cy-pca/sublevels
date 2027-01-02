"""Which of the relay's public URLs ``/.well-known/sublevels`` lists (docs/CLIENT_MULTIHUB.md §3,
SERVER_SETUP.md §7): the operator's ``SUBLEVELS_RELAY_PUBLISH`` (HubConfig.relay_publish).

- ``auto`` (the default) lists the TLS transports the hub has a URL for: grpcs:// when the relay
  has one, then wss://. The plain ones (grpc://, ws://) carry sign-ins and tokens in the clear, so
  ``auto`` lists them only on a hub whose public address is loopback or private (development);
  a public hub lists them only when the set names them.
- A set of ``grpcs``, ``wss``, ``grpc`` and ``ws`` (``both`` is ``grpcs,wss``) lists only those, and
  each must have a URL, or the hub stops at start (``report``).
- ``off`` lists none: the document's ``relay`` is null, and a client takes the hub for a plain
  NMDC hub.

The list is TLS first, grpcs:// first, the order clients try them in (the client's discovery.ari):
a native host dials grpcs://, and a browser, which has no gRPC, takes the wss:// one.

Each transport's URLs are ``SUBLEVELS_RELAY_PUBLIC``'s of that scheme, else:
- grpcs://: ``grpcs://<site>:<port>`` when bin/sublevels serves the relay's gRPC planes over TLS
  (``--relay-tls``) on a state plane beyond loopback (``--state-listen``). The site is
  ``TXWTF_LOCAL_DOMAIN``, else the public address's host: the name the certificate must carry, as
  the client checks it. Behind a proxy or NAT that changes the port, give the URL in
  ``SUBLEVELS_RELAY_PUBLIC``;
- wss://: the calls' relay URL while calls are on (txwtf_calls.py; bin/sublevels makes it
  ``wss://$TXWTF_LOCAL_DOMAIN/relay-ws``, the route SERVER_SETUP §8 gives Apache).
"""

from __future__ import annotations

import ipaddress

TRANSPORTS = ("grpcs", "wss", "grpc", "ws")  # also the order they're listed in


def parse(value: str) -> tuple[str, ...]:
    """``SUBLEVELS_RELAY_PUBLISH``'s value: ("auto",), () for off, or the transports named, in
    TRANSPORTS' order. ValueError for anything else."""
    names = [t.strip().lower() for t in str(value).split(",") if t.strip()]
    if names in (["auto"], []):
        return ("auto",)
    if names == ["off"]:
        return ()
    asked = set()
    for name in names:
        if name == "both":
            asked |= {"grpcs", "wss"}
        elif name in TRANSPORTS:
            asked.add(name)
        else:
            raise ValueError(f"SUBLEVELS_RELAY_PUBLISH: {name!r} is not grpcs, wss, grpc or ws "
                             "(or the value auto, both or off)")
    return tuple(t for t in TRANSPORTS if t in asked)


def _split(address: str) -> tuple[str, str]:
    """host and port of "host:port", "[v6]:port" or a bare "host" (port "")."""
    address = address.strip()
    if address.startswith("["):
        host, _, rest = address[1:].partition("]")
        return host, rest[1:] if rest.startswith(":") else ""
    if address.count(":") == 1:
        host, _, port = address.partition(":")
        return host, port
    return address, ""


def _loopback(host: str) -> bool:
    host = host.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def derived_grpcs(config) -> tuple[str, str]:
    """The relay's grpcs:// URL from what bin/sublevels gave it: (url, "") or ("", why none)."""
    if not config.relay_tls:
        return "", "the relay serves no TLS (sublevels serve --relay-tls)"
    if not config.relay_state_listen:
        return "", ("the relay's state plane isn't known (SUBLEVELS_RELAY_STATE_LISTEN, which "
                    "bin/sublevels sets)")
    host, port = _split(config.relay_state_listen)
    if not port.isdigit():
        return "", f"the relay's state plane {config.relay_state_listen!r} has no port"
    if _loopback(host):
        return "", (f"the relay's state plane is on loopback "
                    f"(--state-listen {config.relay_state_listen})")
    site = config.relay_site or _split(config.public_address)[0]
    if not site:
        return "", "no site name for it (TXWTF_LOCAL_DOMAIN or SUBLEVELS_PUBLIC_ADDRESS)"
    return f"grpcs://{_url_host(site)}:{port}", ""


def offered(config, calls=None) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Every URL the hub has for its relay, by transport, and why a transport has none."""
    urls: dict[str, list[str]] = {t: [] for t in TRANSPORTS}
    for url in config.relay_public:
        scheme = url.split("://", 1)[0].lower()
        if scheme in urls and url not in urls[scheme]:
            urls[scheme].append(url)
    why: dict[str, str] = {}
    if not urls["grpcs"]:
        url, reason = derived_grpcs(config)
        if url:
            urls["grpcs"].append(url)
        else:
            why["grpcs"] = reason
    if calls is not None and calls.on and calls.url:  # the relay's WebSocket, as calls reach it
        scheme = calls.url.split("://", 1)[0].lower()
        if scheme in ("wss", "ws") and not urls[scheme]:
            urls[scheme].append(calls.url)
    if not urls["wss"]:
        why["wss"] = (f"calls are off ({calls.why or '--no-calls'}), and SUBLEVELS_RELAY_PUBLIC "
                      "names no wss:// URL" if calls is not None and not calls.on else
                      "SUBLEVELS_RELAY_PUBLIC names no wss:// URL, nor do calls")
    for t in ("grpc", "ws"):
        if not urls[t]:
            why[t] = f"SUBLEVELS_RELAY_PUBLIC names no {t}:// URL"
    return urls, why


# Addresses that are never public: the ranges the client's discovery.ari
# (sl-disc-literal-private?) takes for private
PRIVATE = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.168.0.0/16", "::/128", "::1/128", "fc00::/7", "fe80::/10"))


def private_hub(config) -> bool:
    """Whether the hub's public address is loopback, private or link-local (a development hub):
    only then does ``auto`` list plain URLs. A name, or no address, is public."""
    host = _split(config.public_address)[0].lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in n for n in PRIVATE if n.version == ip.version)


def _asked(config) -> tuple[str, ...]:
    if config.relay_publish != ("auto",):
        return config.relay_publish
    return TRANSPORTS if private_hub(config) else ("grpcs", "wss")


def urls(config, calls=None) -> list[str]:
    """The URLs the discovery document lists, in the order clients try them."""
    have, _ = offered(config, calls)
    asked = _asked(config)
    return [u for t in TRANSPORTS if t in asked for u in have[t]]


def report(config, calls=None) -> str:
    """The line the hub logs at start: what discovery lists, and why grpcs:// isn't among them.
    ValueError when the setting names a transport the hub has no URL for."""
    have, why = offered(config, calls)
    asked = config.relay_publish
    if asked != ("auto",):
        missing = [f"{t}:// ({why[t]})" for t in asked if not have[t]]
        if missing:
            raise ValueError("SUBLEVELS_RELAY_PUBLISH names " + "; ".join(missing)
                             + ", with no URL for it")
    listed = urls(config, calls)
    if not asked:
        line = "discovery: no relay (SUBLEVELS_RELAY_PUBLISH=off)"
    elif listed:
        line = "discovery: the relay at " + ", ".join(listed)
    else:
        line = "discovery: no relay URL, so clients take the hub for a plain NMDC hub"
    if asked == ("auto",) and not have["grpcs"]:
        line += f"; no grpcs:// for native clients: {why['grpcs']}"
    skipped = [u for t in TRANSPORTS if t not in _asked(config) and asked == ("auto",)
               for u in have[t]]
    if skipped:
        line += (f"; left out, in the clear on a public hub: {', '.join(skipped)} (name grpc or ws "
                 "in SUBLEVELS_RELAY_PUBLISH to list them)")
    return line
