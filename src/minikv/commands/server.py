"""Server and connection utility commands: ECHO, DBSIZE, FLUSHDB, HELLO, AUTH."""

from __future__ import annotations

from collections.abc import Sequence

from minikv import __version__
from minikv.auth import DEFAULT_USER, check_credentials
from minikv.commands.base import CommandContext, CommandSpec
from minikv.errors import (
    CommandError,
    CommandSyntaxError,
    NoAuthError,
    UnsupportedProtocolError,
    WrongPassError,
)
from minikv.utils import parse_int64

from minikv.responses import OK, Response

SUPPORTED_PROTOCOL = 2
"""The only RESP version MiniKV speaks."""

HELLO_NOAUTH = (
    "HELLO must be called with the client already authenticated, otherwise the "
    "HELLO <proto> AUTH <user> <pass> option can be used to authenticate the client and "
    "select the RESP protocol version at the same time"
)
"""Redis 8's reply to ``HELLO`` on a connection that has not authenticated.

Redis 7.0 words it slightly differently ("the HELLO AUTH <user> <pass> option");
MiniKV follows the current Redis.
"""

NO_PASSWORD_CONFIGURED = (
    "AUTH <password> called without any password configured for the default user. "
    "Are you sure your configuration is correct?"
)


def cmd_echo(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``ECHO message`` - return ``message`` unchanged."""
    return args[0]


def cmd_dbsize(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``DBSIZE`` - return the number of live keys."""
    return len(ctx.storage)


def cmd_flushdb(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``FLUSHDB [ASYNC | SYNC]`` - delete every key.

    The mode is accepted for Redis compatibility; MiniKV always flushes
    synchronously.
    """
    if len(args) > 1 or (args and args[0].upper() not in ("ASYNC", "SYNC")):
        raise CommandSyntaxError()
    ctx.storage.clear()
    return OK


def cmd_hello(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HELLO [protover [AUTH username password] [SETNAME clientname]]``.

    Negotiates the protocol, optionally authenticates, and describes the
    server. Checks run in Redis' order: protocol version, options, credentials,
    then whether the connection is authenticated.

    Clients such as recent ``redis-py`` versions send ``HELLO 3`` on connect
    and fall back to RESP2 when they receive a ``NOPROTO`` error.
    """
    if args:
        version = parse_int64(args[0])
        if version is None:
            raise CommandError("Protocol version is not an integer or out of range")
        if version != SUPPORTED_PROTOCOL:
            raise UnsupportedProtocolError()
    credentials: tuple[str, str] | None = None
    name: str | None = None
    index = 1
    while index < len(args):
        option = args[index]
        remaining = len(args) - index - 1
        if option.upper() == "AUTH" and remaining >= 2:
            credentials = (args[index + 1], args[index + 2])
            index += 3
        elif option.upper() == "SETNAME" and remaining >= 1:
            name = args[index + 1]
            _validate_client_name(name)
            index += 2
        else:
            raise CommandError(f"Syntax error in HELLO option '{option}'")
    session = ctx.session
    if credentials is not None:
        if not check_credentials(session.password if session else None, *credentials):
            raise WrongPassError()
        if session is not None:
            session.authenticated = True
    if session is not None:
        if not session.authenticated:
            raise NoAuthError(HELLO_NOAUTH)
        if name is not None:
            session.name = name
    return [
        "server", "minikv",
        "version", __version__,
        "proto", SUPPORTED_PROTOCOL,
        "mode", "standalone",
        "role", "master",
        "modules", [],
    ]


def cmd_auth(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``AUTH [username] password`` - authenticate the connection.

    ``AUTH password`` authenticates the ``default`` user. A failed attempt
    never grants access and leaves an already authenticated connection as it
    was, as in Redis. The password is never logged or echoed.
    """
    if len(args) > 2:
        raise CommandSyntaxError()
    session = ctx.session
    password = session.password if session is not None else None
    if len(args) == 1:
        if password is None:
            raise CommandError(NO_PASSWORD_CONFIGURED)
        username, candidate = DEFAULT_USER, args[0]
    else:
        username, candidate = args
    if not check_credentials(password, username, candidate):
        raise WrongPassError()
    if session is not None:
        session.authenticated = True
    return OK


def _validate_client_name(name: str) -> None:
    """Reject names with spaces, newlines or other characters outside ``!``..``~``."""
    if any(not "!" <= char <= "~" for char in name):
        raise CommandError("Client names cannot contain spaces, newlines or special characters.")


SERVER_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec("ECHO", cmd_echo, 2, "Return the given message.", "ECHO message"),
    CommandSpec("DBSIZE", cmd_dbsize, 1, "Return the number of keys.", "DBSIZE"),
    CommandSpec("FLUSHDB", cmd_flushdb, -1, "Delete all keys.", "FLUSHDB [ASYNC|SYNC]"),
    CommandSpec(
        "HELLO", cmd_hello, -1, "Negotiate the protocol, authenticate, show server info.",
        "HELLO [protover [AUTH username password] [SETNAME clientname]]", no_auth=True,
    ),
    CommandSpec(
        "AUTH", cmd_auth, -2, "Authenticate the connection.", "AUTH [username] password",
        no_auth=True,
    ),
)
