"""Core abstractions for defining commands."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from minikv.auth import Secret
from minikv.clock import Clock
from collections import deque

from minikv.errors import InvalidIntegerError, WrongArityError, WrongTypeError
from minikv.responses import Response
from minikv.storage import StorageBackend
from minikv.storage.values import HASH, LIST, SET, STRING, Value, type_name
from minikv.utils import parse_int64


class PersistenceControl(Protocol):
    """Operations that persistence commands (``SAVE``, ``BGSAVE``...) need."""

    def save(self) -> None:
        """Write a snapshot synchronously."""
        ...

    def background_save(self) -> None:
        """Start writing a snapshot in the background."""
        ...

    def background_rewrite_aof(self) -> None:
        """Start compacting the append-only file in the background."""
        ...

    def last_save_time(self) -> int:
        """Return the Unix time (seconds) of the last successful snapshot."""
        ...


@dataclass(slots=True, eq=False)
class Session:
    """Per-connection state that commands may read or change.

    The server keeps one session per client connection and passes it to
    :meth:`~minikv.Database.execute`. The embedded API passes none: it has no
    network connection to authenticate.

    Attributes:
        password: The server's password (``requirepass``), or ``None``.
        authenticated: Whether the connection may run commands that need
            authentication; true from the start when there is no password.
        name: Client name set with ``HELLO ... SETNAME`` (not used otherwise).
    """

    password: Secret | None = field(default=None, repr=False)
    authenticated: bool = field(init=False)
    name: str | None = None

    def __post_init__(self) -> None:
        self.authenticated = self.password is None


@dataclass(slots=True)
class CommandContext:
    """Runtime resources available to command handlers.

    Grouping dependencies in one object keeps handler signatures stable as
    new subsystems are added (for example per-client connection state).

    Attributes:
        storage: The storage backend holding the data.
        clock: The time source; handlers must never call :mod:`time` directly.
        persistence: Persistence controls, or ``None`` for a pure in-memory database.
        loading: Whether commands are being replayed from disk. Like Redis, a
            replayed command never deletes a key because an expiry time it
            sets is already in the past; the key expires after loading.
        session: The calling connection's :class:`Session` while a command
            runs, or ``None`` for the embedded API.
    """

    storage: StorageBackend
    clock: Clock
    persistence: PersistenceControl | None = None
    loading: bool = False
    session: Session | None = None
    _propagate: list[list[str]] | None = field(default=None, repr=False)

    def now_ms(self) -> int:
        """Return the current time in milliseconds since the Unix epoch."""
        return self.clock.time_ms()

    def propagate_as(self, *commands: Sequence[str]) -> None:
        """Record what should be written to the append-only log for this command.

        By default a command that modified the dataset is logged verbatim.
        Handlers whose effect depends on the current time (``EXPIRE``,
        ``SET ... EX``) must call this with an equivalent, time-independent
        form, so that replaying the log later reproduces the same state.
        """
        self._propagate = [list(command) for command in commands]

    def reset_propagation(self) -> None:
        """Forget any recorded propagation (called by the engine per command)."""
        self._propagate = None

    def propagation(self, default: Sequence[str]) -> list[list[str]]:
        """Return the commands to log, falling back to ``default``."""
        return self._propagate if self._propagate is not None else [list(default)]


type CommandHandler = Callable[[CommandContext, Sequence[str]], Response]
"""A handler receives the context and the arguments (without the command name)."""


def require_int(text: str) -> int:
    """Parse a command argument as a signed 64-bit integer.

    Raises:
        InvalidIntegerError: If ``text`` is not a valid integer.
    """
    value = parse_int64(text)
    if value is None:
        raise InvalidIntegerError()
    return value


def _lookup(ctx: CommandContext, key: str, expected: str) -> Value | None:
    value = ctx.storage.get(key)
    if value is not None and type_name(value) != expected:
        raise WrongTypeError()
    return value


def get_string(ctx: CommandContext, key: str) -> str | None:
    """Return the string at ``key``, or ``None``; raise ``WRONGTYPE`` for other types."""
    return _lookup(ctx, key, STRING)  # type: ignore[return-value]


def get_hash(ctx: CommandContext, key: str) -> dict[str, str] | None:
    """Return the hash at ``key`` (by reference), or ``None``; ``WRONGTYPE`` otherwise."""
    return _lookup(ctx, key, HASH)  # type: ignore[return-value]


def get_list(ctx: CommandContext, key: str) -> deque[str] | None:
    """Return the list at ``key`` (by reference), or ``None``; ``WRONGTYPE`` otherwise."""
    return _lookup(ctx, key, LIST)  # type: ignore[return-value]


def get_set(ctx: CommandContext, key: str) -> set[str] | None:
    """Return the set at ``key`` (by reference), or ``None``; ``WRONGTYPE`` otherwise."""
    return _lookup(ctx, key, SET)  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """Declarative description of a command.

    Attributes:
        name: Command name; normalised to upper case.
        handler: Function that executes the command.
        arity: Redis-style arity counting the command name itself. A positive
            value means "exactly N tokens"; a negative value means "at least
            ``abs(N)`` tokens". For example ``GET key`` has arity ``2`` and
            ``DEL key [key ...]`` has arity ``-2``.
        summary: One-line description shown by ``HELP``.
        usage: Usage synopsis, e.g. ``"GET key"``.
        denyoom: Whether the command may grow memory and is therefore refused
            with an ``OOM`` error when the memory limit is exceeded and nothing
            can be evicted (Redis' ``denyoom`` command flag).
        no_auth: Whether a connection may run the command before it has
            authenticated (Redis' ``no-auth`` flag: ``AUTH`` and ``HELLO``).
    """

    name: str
    handler: CommandHandler
    arity: int
    summary: str
    usage: str
    denyoom: bool = False
    no_auth: bool = False

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("command name must be a non-empty string")
        if self.arity == 0:
            raise ValueError("arity must be non-zero")
        object.__setattr__(self, "name", self.name.strip().upper())

    def accepts(self, token_count: int) -> bool:
        """Return ``True`` if ``token_count`` tokens satisfy this command's arity."""
        if self.arity > 0:
            return token_count == self.arity
        return token_count >= -self.arity

    def validate_arity(self, token_count: int) -> None:
        """Raise :class:`WrongArityError` if ``token_count`` is not accepted."""
        if not self.accepts(token_count):
            raise WrongArityError(self.name)
