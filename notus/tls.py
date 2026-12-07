"""TLS for the remote API: one self-signed certificate, created on first use and kept in the data folder.

Notus Link does not trust certificate authorities. It remembers the certificate's SHA-256 fingerprint the first time
(from the QR code, or after you confirm it on the phone) and refuses anything else, the same idea as SSH host keys.
That gives encryption plus protection against a man in the middle, without any outside service.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import socket
import ssl
from pathlib import Path

from . import paths

CERT_NAME = "link-cert.pem"
KEY_NAME = "link-key.pem"


def available() -> bool:
    try:
        import cryptography  # noqa: F401
        return True
    except ImportError:
        return False


def cert_paths() -> tuple[Path, Path]:
    d = paths.data_dir()
    return d / CERT_NAME, d / KEY_NAME


def _create(cert_path: Path, key_path: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import ipaddress

    host = socket.gethostname() or "notus"
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Notus (%s)" % host)])
    now = datetime.datetime.now(datetime.timezone.utc)
    san = [x509.DNSName(host), x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def ensure_cert(regenerate: bool = False) -> tuple[Path, Path] | None:
    """Paths of the certificate and key (created if missing); None when the 'cryptography' package is not installed."""
    cert, key = cert_paths()
    if not regenerate and cert.exists() and key.exists():
        return cert, key
    if not available():
        return None
    try:
        _create(cert, key)
    except Exception:
        return None
    return cert, key


def fingerprint(cert_path: Path) -> str:
    """SHA-256 of the DER certificate, lowercase hex (64 characters)."""
    der = ssl.PEM_cert_to_DER_cert(Path(cert_path).read_text(encoding="ascii"))
    return hashlib.sha256(der).hexdigest()


def pretty(fp: str) -> str:
    """AB:CD:EF:… for showing to a person who compares it with the phone."""
    fp = fp.upper()
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))


def pretty_lines(fp: str, per_line: int = 8) -> list[str]:
    """The whole fingerprint in neat lines (32 bytes = 4 lines of 8), easy to compare with the phone, nothing cut off."""
    groups = pretty(fp).split(":")
    return [":".join(groups[i:i + per_line]) for i in range(0, len(groups), per_line)]


def server_context(cert: Path, key: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2          # no TLS 1.0 / 1.1, no SSL
    # TLS 1.2: only key exchange with forward secrecy + authenticated encryption (AES-GCM / ChaCha20-Poly1305: the
    # cipher and its message authentication code are one primitive, so a changed byte makes the record fail).
    # TLS 1.3 only has such suites. CBC + HMAC, RC4, 3DES, static RSA key exchange are not offered at all.
    ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
    ctx.options |= ssl.OP_NO_COMPRESSION | getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    ctx.load_cert_chain(str(cert), str(key))
    return ctx
