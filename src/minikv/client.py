"""A small, blocking RESP2 client for MiniKV (and Redis) servers.

Example:
    >>> from minikv.client import MiniKVClient
    >>> with MiniKVClient(port=6380) as client:          # doctest: +SKIP
    ...     client.execute("SET", "greeting", "hello")
    ...     client.execute("GET", "greeting")
    SimpleString(value='OK')
    'hello'
"""

from __future__ import annotations

import socket
import ssl
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType

from minikv.auth import Secret
from minikv.constants import DEFAULT_HOST, DEFAULT_PORT
from minikv.errors import ReplyError
from minikv.protocol import ReplyParser, encode_command
from minikv.responses import Response
from minikv.tls import create_client_context


class AuthenticationError(ConnectionError):
    """Raised when the server rejects the client's password.

    The connection is closed and no other command was sent on it.
    """


class MiniKVClient:
    """Send commands to a server over TCP and decode replies.

    The connection is opened lazily on the first command. If it is lost,
    the failing call raises :class:`ConnectionError` and the next call opens
    a fresh connection. Commands are never retried automatically, because
    resending a write that may already have been applied is unsafe.

    With a password, every new connection authenticates with ``AUTH`` before
    anything else is sent; if that fails, the connection is closed and
    :class:`AuthenticationError` is raised instead of sending the command.
    With TLS, the server's certificate and host name are always verified and
    a failed handshake never falls back to plaintext.

    Args:
        host: Server host.
        port: Server port.
        timeout: Socket timeout in seconds, or ``None`` to block forever.
        password: Password to authenticate with, or ``None``.
        username: User name for ``AUTH``; only ``default`` exists in MiniKV.
            When ``None``, the one-argument ``AUTH password`` form is used.
        tls: Connect with TLS.
        tls_ca_file: CA certificates to trust (PEM); the system's CAs if ``None``.
        tls_server_name: Name to verify the certificate against (and send as
            SNI); defaults to ``host``.
    """

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        *,
        timeout: float | None = 5.0,
        password: str | Secret | None = None,
        username: str | None = None,
        tls: bool = False,
        tls_ca_file: str | Path | None = None,
        tls_server_name: str | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._password = Secret(password) if isinstance(password, str) else password
        self._username = username
        self._ssl_context: ssl.SSLContext | None = (
            create_client_context(None if tls_ca_file is None else Path(tls_ca_file))
            if tls
            else None
        )
        self._server_name = tls_server_name or host
        self._sock: socket.socket | None = None
        self._parser = ReplyParser()

    def __repr__(self) -> str:
        security = (" tls" if self._ssl_context else "") + (" auth" if self._password else "")
        return f"<MiniKVClient {self.host}:{self.port}{security}>"

    @property
    def tls(self) -> bool:
        """Whether connections use TLS."""
        return self._ssl_context is not None

    @property
    def authenticates(self) -> bool:
        """Whether new connections authenticate with a password."""
        return self._password is not None

    @property
    def connected(self) -> bool:
        """Whether a socket is currently open."""
        return self._sock is not None

    def connect(self) -> None:
        """Open the connection if it is not open yet.

        Raises:
            ConnectionError: If the server cannot be reached or the TLS
                handshake fails (for example an untrusted certificate).
            AuthenticationError: If the server rejects the password.
        """
        if self._sock is not None:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            reason = exc.strerror or str(exc)
            raise ConnectionError(
                f"Could not connect to MiniKV at {self.host}:{self.port}: {reason}"
            ) from exc
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self._ssl_context is not None:
            try:
                sock = self._ssl_context.wrap_socket(sock, server_hostname=self._server_name)
            except (ssl.SSLError, ssl.CertificateError, OSError) as exc:
                sock.close()
                reason = getattr(exc, "verify_message", None) or getattr(exc, "reason", None)
                raise ConnectionError(
                    f"TLS handshake with {self.host}:{self.port} failed: {reason or exc}"
                ) from exc
        self._sock = sock
        self._parser = ReplyParser()
        if self._password is not None:
            self._authenticate()

    def _authenticate(self) -> None:
        """Send ``AUTH`` on the fresh connection; close it if the server refuses."""
        assert self._password is not None
        credentials = [self._password.reveal()]
        if self._username is not None:
            credentials.insert(0, self._username)
        try:
            (reply,) = self._send_and_read([["AUTH", *credentials]])
        except BaseException:
            self.close()
            raise
        if isinstance(reply, ReplyError):
            self.close()
            raise AuthenticationError(f"authentication failed: {reply}")

    def close(self) -> None:
        """Close the connection (idempotent)."""
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def execute(self, *command: str) -> Response:
        """Send one command and return its decoded reply.

        Args:
            *command: Command name and arguments.

        Returns:
            The reply value (see :mod:`minikv.responses`).

        Raises:
            ReplyError: If the server replied with an error.
            ConnectionError: If the connection failed or was closed.
            ValueError: If no command is given.
        """
        if not command:
            raise ValueError("a command is required")
        (reply,) = self._round_trip([command])
        if isinstance(reply, ReplyError):
            raise reply
        return reply

    def pipeline(self, commands: Sequence[Sequence[str]]) -> list[Response | ReplyError]:
        """Send several commands in one write and return every reply in order.

        Pipelining saves one network round trip per command. Error replies
        are returned as :class:`~minikv.errors.ReplyError` values instead of
        being raised, so one failing command does not hide the others.

        Args:
            commands: The commands to send, each a sequence of strings.

        Returns:
            One reply per command, in the same order.

        Raises:
            ConnectionError: If the connection failed or was closed.
            ValueError: If any command is empty.
        """
        if any(not command for command in commands):
            raise ValueError("pipeline commands must not be empty")
        if not commands:
            return []
        return self._round_trip(commands)

    def _round_trip(self, commands: Sequence[Sequence[str]]) -> list[Response | ReplyError]:
        """Write ``commands`` and read one reply for each."""
        self.connect()
        replies = self._send_and_read(commands)
        if any(command[0].upper() == "QUIT" for command in commands):
            self.close()  # the server closes its side; reconnect on next command
        return replies

    def _send_and_read(self, commands: Sequence[Sequence[str]]) -> list[Response | ReplyError]:
        assert self._sock is not None
        try:
            self._sock.sendall(b"".join(encode_command(command) for command in commands))
            return [self._read_reply() for _ in commands]
        except OSError as exc:
            self.close()
            if isinstance(exc, ConnectionError):
                raise
            raise ConnectionError(f"connection to {self.host}:{self.port} failed: {exc}") from exc

    def _read_reply(self) -> Response | ReplyError:
        assert self._sock is not None
        while True:
            complete, reply = self._parser.next_reply()
            if complete:
                return reply
            chunk = self._sock.recv(64 * 1024)
            if not chunk:
                raise ConnectionError("connection closed by server")
            self._parser.feed(chunk)

    def __enter__(self) -> MiniKVClient:
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
