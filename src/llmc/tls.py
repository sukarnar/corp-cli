"""TLS setup. Certificate and hostname checks are always on; there is no switch."""

from __future__ import annotations

import getpass
import os
import secrets
import ssl
import sys
import tempfile
from pathlib import Path

from .config import Config
from .errors import TLSError


class PasswordNeeded(TLSError):
    pass


def build_context(cfg: Config, ask: bool = True) -> ssl.SSLContext:
    """ask: whether the password of a key may be asked for at the terminal."""
    if cfg.ca_only and not cfg.ca_bundle:
        raise TLSError("ca_only is set but ca_bundle is not")

    if cfg.ca_only:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # verifies, trusts nothing yet
    else:
        ctx = ssl.create_default_context()  # includes the Windows certificate store
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2

    # Python 3.13+ turns this on by default, which rejects many internal CAs.
    # Setting it explicitly gives the same behaviour on every Python version.
    if cfg.strict_x509:
        ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    else:
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT

    if cfg.ca_bundle:
        _load_ca(ctx, Path(cfg.ca_bundle))
    if cfg.client_cert:
        _load_client(ctx, Path(cfg.client_cert), cfg.client_key, ask)
    elif cfg.client_key:
        raise TLSError("client_key is set but client_cert is not")
    return ctx


def _read(path: Path, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as e:
        raise TLSError(f"cannot read {what} {path}: {e.strerror or e}") from None


def _load_ca(ctx: ssl.SSLContext, path: Path) -> None:
    data = _read(path, "CA bundle")
    try:
        if b"-----BEGIN" in data:
            ctx.load_verify_locations(cafile=str(path))
        else:  # Windows exports .cer files as DER by default
            ctx.load_verify_locations(cadata=data)
    except (ssl.SSLError, ValueError) as e:
        raise TLSError(f"CA bundle {path} is not a valid PEM or DER certificate: {e}") from None


def _password(path: Path, ask: bool) -> str:
    if (value := os.environ.get("LLMC_KEY_PASSWORD")) is not None:
        return value
    if not ask:
        raise PasswordNeeded(f"{path} needs a password", "Set LLMC_KEY_PASSWORD in Windows, and start llmc again.")
    if not sys.stdin.isatty():
        raise TLSError(f"{path} needs a password", "Set LLMC_KEY_PASSWORD.")
    return getpass.getpass(f"Password for {path.name}: ")


def _load_client(ctx: ssl.SSLContext, cert: Path, key: str | None, ask: bool) -> None:
    _read(cert, "client certificate")
    if cert.suffix.lower() in (".pfx", ".p12"):
        _load_pfx(ctx, cert, ask)
        return
    key_path = Path(key) if key else cert
    _read(key_path, "client key")
    try:
        # The callback only runs if the key is encrypted.
        ctx.load_cert_chain(str(cert), key, password=lambda: _password(key_path, ask))
    except ssl.SSLError as e:
        reason = e.reason or str(e)
        if "MISMATCH" in reason:
            message, hint = f"client_key does not match {cert}", None
        else:
            message = f"cannot load client certificate {cert}: {reason}"
            hint = "Check the key password, and that cert and key are both in PEM format."
        raise TLSError(message, hint) from None


def _load_pfx(ctx: ssl.SSLContext, path: Path, ask: bool) -> None:
    try:
        from cryptography.hazmat.primitives import serialization as ser
        from cryptography.hazmat.primitives.serialization import pkcs12
    except ImportError:
        raise TLSError(
            "reading .pfx/.p12 files needs the 'cryptography' package",
            'Install with: pip install "llmc[pfx]"',
        ) from None

    data = path.read_bytes()
    bundle = None
    for blank in (None, b""):
        try:
            bundle = pkcs12.load_pkcs12(data, blank)
            break
        except ValueError:
            pass
    if bundle is None:
        try:
            bundle = pkcs12.load_pkcs12(data, _password(path, ask).encode())
        except ValueError:
            raise TLSError(f"cannot open {path}: wrong password or damaged file") from None
    if bundle.key is None or bundle.cert is None:
        raise TLSError(f"{path} does not contain both a certificate and its private key")

    # Python's ssl module only loads keys from files, so write a short-lived one,
    # encrypted with a random one-time passphrase, and delete it straight away.
    once = secrets.token_hex(32)
    pem = bundle.key.private_bytes(
        ser.Encoding.PEM,
        ser.PrivateFormat.PKCS8,
        ser.BestAvailableEncryption(once.encode()),
    )
    for c in (bundle.cert, *bundle.additional_certs):
        pem += c.certificate.public_bytes(ser.Encoding.PEM)
    fd, name = tempfile.mkstemp(prefix="llmc-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        ctx.load_cert_chain(name, password=once)
    except ssl.SSLError as e:
        raise TLSError(f"cannot use the certificate in {path}: {e.reason or e}") from None
    finally:
        os.unlink(name)


def explain(e: ssl.SSLError, cfg: Config) -> TLSError:
    """Turn an OpenSSL error into something a person can act on."""
    if isinstance(e, ssl.SSLCertVerificationError):
        msg = e.verify_message or str(e)
        low = msg.lower()
        hint = None
        if "issuer" in low or "self-signed" in low or "self signed" in low:
            hint = "Point tls.ca_bundle (or --ca) at your company's root CA certificate."
            if cfg.ca_bundle:
                hint = f"{cfg.ca_bundle} did not issue this server's certificate."
        elif "mismatch" in low or "not valid for" in low:
            hint = "Use the host name in the server's certificate as the host in base_url."
        elif "expired" in low:
            hint = "Ask the server's owner to renew it, and check this computer's clock."
        elif cfg.strict_x509:
            hint = "The certificate may fail RFC 5280 strict checks; see tls.strict_x509."
        return TLSError(f"server certificate rejected: {msg}", hint)

    text = f"{e.reason or ''} {e}".upper().replace(" ", "_")
    if "WRONG_VERSION_NUMBER" in text or "RECORD_LAYER_FAILURE" in text:
        return TLSError("the server did not answer with TLS", "Is this an http:// port?")
    if "ALERT" in text and any(w in text for w in ("CERTIFICATE", "UNKNOWN_CA", "HANDSHAKE")):
        if cfg.client_cert:
            return TLSError(
                f"the server rejected your client certificate: {e.reason or e}",
                "It may be expired, revoked, or issued by a CA the server does not trust.",
            )
        return TLSError(
            f"the server refused the connection: {e.reason or e}",
            "It probably requires a client certificate: set tls.client_cert (or --cert).",
        )
    return TLSError(f"TLS error: {e.reason or e}")
