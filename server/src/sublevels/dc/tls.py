"""TLS between peers (spec/nmdc/P8-client.md §2.4, §2.5): TLS 1.2 and 1.3, no CA, no SNI.

- The connecting side is the TLS client. It presents its certificate when the accepting side asks
  (AirDC++ asks, and fails the handshake without one) and accepts any peer certificate.
- The accepting side is the TLS server, and asks for no certificate.
- :func:`ensure_cert`: a self-signed certificate of the hub's, made once in the state directory,
  when the hub has no NMDCS certificate to present instead.
- :func:`keyprint`: ``SHA256/`` and the unpadded base32 SHA-256 of a DER certificate, for the
  connection log; never a reason to refuse.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import os
import ssl

HANDSHAKE = 30.0  # the TLS handshake, on either side (§2.4, §8)


def keyprint(der: bytes | None) -> str:
    if not der:
        return ""
    return "SHA256/" + base64.b32encode(hashlib.sha256(der).digest()).decode().rstrip("=")


def ensure_cert(directory: str, name: str = "p2p") -> tuple[str, str]:
    """``<directory>/<name>.crt`` and ``.key``: an EC P-256 self-signed certificate, made the first
    time (the key file 0600). Returns the two paths."""
    cert, key = os.path.join(directory, f"{name}.crt"), os.path.join(directory, f"{name}.key")
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    k = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sublevels")])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
         .public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=3650))
         .sign(k, hashes.SHA256()))
    os.makedirs(directory, exist_ok=True)
    fd = os.open(key + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(cert + ".tmp", "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))
    os.replace(key + ".tmp", key)
    os.replace(cert + ".tmp", cert)
    return cert, key


def client_context(cert: str, key: str) -> ssl.SSLContext:
    """The connecting side's context: any peer certificate, ours presented when asked."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.load_cert_chain(cert, key)
    return ctx


def server_context(cert: str, key: str) -> ssl.SSLContext:
    """The accepting side's context: no client certificate asked for."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_NONE
    ctx.load_cert_chain(cert, key)
    return ctx
