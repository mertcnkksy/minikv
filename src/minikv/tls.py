"""TLS for the server and the client, using only the standard :mod:`ssl` module.

The listener either speaks TLS or plaintext, never both: with TLS enabled a
plaintext client fails the handshake and is disconnected. TLS 1.2 is the
minimum; TLS 1.3 is used whenever the platform's OpenSSL offers it.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from pathlib import Path


class TLSConfigError(ValueError):
    """Raised when the certificate or private key cannot be used."""


@dataclass(frozen=True, slots=True)
class TLSConfig:
    """Server TLS settings.

    Attributes:
        cert_file: PEM certificate chain (server certificate first).
        key_file: PEM private key. Encrypted keys are not supported.
        handshake_timeout: Seconds a client has to complete the handshake
            before the connection is closed.
    """

    cert_file: Path
    key_file: Path
    handshake_timeout: float = 10.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "cert_file", Path(self.cert_file))
        object.__setattr__(self, "key_file", Path(self.key_file))
        if self.handshake_timeout <= 0:
            raise ValueError("handshake_timeout must be positive")


def _refuse_encrypted_key() -> bytes:
    raise TLSConfigError("encrypted private keys are not supported")


def create_server_context(config: TLSConfig) -> ssl.SSLContext:
    """Build the server's TLS context from ``config``.

    Raises:
        TLSConfigError: If the certificate or key is missing, unreadable,
            invalid, encrypted or the two do not match. The message names the
            files, never their contents.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(config.cert_file, config.key_file, password=_refuse_encrypted_key)
    except TLSConfigError as exc:
        raise TLSConfigError(f"cannot load TLS key {config.key_file}: {exc}") from None
    except (OSError, ssl.SSLError) as exc:
        reason = getattr(exc, "strerror", None) or getattr(exc, "reason", None) or str(exc)
        raise TLSConfigError(
            f"cannot load TLS certificate {config.cert_file} and key {config.key_file}: {reason}"
        ) from None
    return context


def create_client_context(ca_file: Path | None = None) -> ssl.SSLContext:
    """Build a client TLS context that verifies the server's certificate and host name.

    Args:
        ca_file: PEM file with the certificate authorities to trust; the
            system's default CAs when ``None``.

    Raises:
        TLSConfigError: If ``ca_file`` cannot be loaded.
    """
    try:
        context = ssl.create_default_context(cafile=None if ca_file is None else str(ca_file))
    except (OSError, ssl.SSLError) as exc:
        reason = getattr(exc, "strerror", None) or getattr(exc, "reason", None) or str(exc)
        raise TLSConfigError(f"cannot load TLS CA file {ca_file}: {reason}") from None
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # create_default_context() already sets these; state them so they never regress.
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context
