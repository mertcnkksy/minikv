"""The MiniKV database engine.

:class:`Database` is the single entry point for executing commands. It wires
a storage backend, a clock and a command registry together and dispatches
tokenised commands to their handlers. It knows nothing about terminals or
sockets, which lets the CLI and the TCP server share exactly the same
execution path.

After a command that modified the dataset, the engine notifies *write
listeners* (such as the append-only file) with a time-independent form of
the command. Execution and notification happen under one lock, so the order
of logged writes always matches the order in which they were applied.

Keys removed because they expired, lazily by a command or actively by the
periodic purge, are logged as ``DEL`` before anything a later command logs,
as Redis does. While data is loaded from disk (:meth:`Database.loading`)
nothing expires, so a replayed command sees each key exactly as it did when
it first ran; keys past their expiry are purged when loading ends. Together
this makes replaying the append-only file independent of the clock.

When a memory limit is configured, the engine enforces it before every
command, as Redis does: it evicts keys chosen by the storage backend until
the estimated memory is under the limit, logs each evicted key as ``DEL``,
and refuses commands that may grow memory (``denyoom``) with an ``OOM``
error when nothing can be evicted.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

from minikv.clock import Clock, SystemClock
from minikv.commands import CommandContext, CommandRegistry, default_registry
from minikv.commands.base import PersistenceControl, Session
from minikv.errors import CommandError, NoAuthError, OutOfMemoryError, UnknownCommandError
from minikv.protocol import parse_command
from minikv.responses import Response
from minikv.storage import InMemoryStorage, MemoryConfig, StorageBackend

type WriteListener = Callable[[Sequence[Sequence[str]]], None]
"""Callback receiving the commands to log after a modifying command."""


class Database:
    """An in-memory key-value database with key expiry.

    Example:
        >>> db = Database()
        >>> db.execute("SET", "greeting", "hello", "EX", "60")
        SimpleString(value='OK')
        >>> db.execute("GET", "greeting")
        'hello'

    Args:
        storage: Storage backend to use. Defaults to a new
            :class:`~minikv.storage.InMemoryStorage` driven by ``clock``.
        registry: Command registry to use. Defaults to the built-in commands.
        clock: Time source for a default storage backend. When ``storage`` is
            given, its own clock is used and ``clock`` must be omitted or be
            that same object.
        memory: Memory limit and eviction policy. When omitted, a default
            storage backend has no limit and a given backend keeps its own
            setting.

    Raises:
        ValueError: If ``storage`` and ``clock`` disagree about the clock.
    """

    def __init__(
        self,
        storage: StorageBackend | None = None,
        registry: CommandRegistry | None = None,
        *,
        clock: Clock | None = None,
        memory: MemoryConfig | None = None,
    ) -> None:
        if storage is None:
            storage = InMemoryStorage(clock if clock is not None else SystemClock(), memory=memory)
        elif clock is not None and clock is not storage.clock:
            raise ValueError("clock must match the clock of the provided storage backend")
        elif memory is not None:
            storage.memory_config = memory
        storage.record_expired = True  # logged as DEL; see the module documentation
        self._storage: StorageBackend = storage
        self._registry: CommandRegistry = registry if registry is not None else default_registry()
        self._context = CommandContext(storage=storage, clock=storage.clock)
        self._listeners: list[WriteListener] = []
        self._lock = threading.RLock()
        self._loading = 0
        self._evicted_keys = 0

    @property
    def storage(self) -> StorageBackend:
        """The storage backend holding the data."""
        return self._storage

    @property
    def clock(self) -> Clock:
        """The clock used for expiry decisions."""
        return self._storage.clock

    @property
    def commands(self) -> CommandRegistry:
        """The registry of commands this database understands."""
        return self._registry

    @property
    def lock(self) -> threading.RLock:
        """The lock serialising command execution and write notification."""
        return self._lock

    @property
    def memory_config(self) -> MemoryConfig:
        """The memory limit and eviction policy (stored by the storage backend)."""
        return self._storage.memory_config

    @memory_config.setter
    def memory_config(self, config: MemoryConfig) -> None:
        with self._lock:
            self._storage.memory_config = config

    @property
    def used_memory(self) -> int:
        """Estimated memory used by the dataset, in bytes (see :mod:`minikv.storage.values`)."""
        return self._storage.used_memory

    @property
    def evicted_keys(self) -> int:
        """Number of keys evicted because of the memory limit since start-up."""
        with self._lock:
            return self._evicted_keys

    @contextmanager
    def loading(self, *, expire: bool = False) -> Iterator[None]:
        """Restore data from disk: suspend the memory limit and, by default, expiry.

        Like Redis, MiniKV neither evicts nor refuses commands while loading;
        the limit is enforced again by the first command afterwards. Keys do
        not expire while loading either, and a replayed ``EXPIRE`` whose time
        has passed sets the expiry instead of deleting the key, so every
        replayed command sees the key as it was when it first ran. When the
        outermost ``loading()`` ends, keys past their expiry are removed; they
        are logged as ``DEL`` the next time the engine notifies its write
        listeners (call :meth:`remove_expired` after attaching them).

        Args:
            expire: Let keys expire against the current time while loading, as
                MiniKV 0.7.0 and earlier did. Only for replaying old
                append-only files on explicit request.
        """
        with self._lock:
            self._loading += 1
            outermost = self._loading == 1
            if outermost:
                self._storage.expiry_paused = not expire
                self._context.loading = not expire
        try:
            yield
        finally:
            with self._lock:
                self._loading -= 1
                if outermost:
                    self._storage.expiry_paused = False
                    self._context.loading = False
                    self._storage.remove_expired()

    @property
    def persistence(self) -> PersistenceControl | None:
        """Persistence controls used by ``SAVE``/``BGSAVE``/``BGREWRITEAOF``."""
        return self._context.persistence

    @persistence.setter
    def persistence(self, control: PersistenceControl | None) -> None:
        self._context.persistence = control

    def add_write_listener(self, listener: WriteListener) -> None:
        """Call ``listener`` after every command that modifies the dataset."""
        with self._lock:
            self._listeners.append(listener)

    def remove_write_listener(self, listener: WriteListener) -> None:
        """Stop notifying ``listener``. Unknown listeners are ignored."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def remove_expired(self) -> int:
        """Purge keys whose expiry time has passed and log them as ``DEL``.

        The server calls this periodically (active expiration).

        Returns:
            The number of keys removed.
        """
        with self._lock:
            removed = self._storage.remove_expired()
            expired = self._storage.take_expired()
            if expired and self._listeners:
                logged = [["DEL", key] for key in expired]
                for listener in list(self._listeners):
                    listener(logged)
            return removed

    def execute(self, *command: str, session: Session | None = None) -> Response:
        """Execute a single tokenised command.

        Before dispatching, keys whose expiry has passed are purged
        (active expiration), so memory is reclaimed even for keys that are
        never read again. Then the memory limit, if any, is enforced by
        evicting keys (see the module documentation). Keys that expired are
        passed to the write listeners as ``DEL`` ahead of the command itself,
        even when the command fails.

        Args:
            *command: The command name followed by its arguments,
                e.g. ``execute("SET", "key", "value")``.
            session: The calling client's connection state (the server passes
                one per connection). A session that has not authenticated may
                only run commands flagged ``no_auth``; like Redis, unknown
                commands and wrong argument counts are reported first. The
                embedded API passes none and is never asked to authenticate.

        Returns:
            The command's response value (see :mod:`minikv.responses`).

        Raises:
            TypeError: If any token is not a string.
            CommandError: If the command is empty, unknown, called with the
                wrong number of arguments, or fails during execution.
            OutOfMemoryError: If the command may grow memory while the limit
                is exceeded and no key can be evicted.
            NoAuthError: If ``session`` has not authenticated and the command
                needs it.
            PersistenceError: If a write listener fails to log the command.
                The change has already been applied in memory.
        """
        if not command:
            raise CommandError("empty command")
        for token in command:
            if not isinstance(token, str):
                raise TypeError(f"command tokens must be str, got {type(token).__name__}")

        name, *args = command
        spec = self._registry.get(name)
        if spec is None:
            raise UnknownCommandError(name, args)
        spec.validate_arity(len(command))
        if session is not None and not session.authenticated and not spec.no_auth:
            raise NoAuthError()  # before the lock: no expiry, eviction or logging

        with self._lock:
            self._context.session = session
            storage = self._storage
            storage.remove_expired()
            dirty_before = -1
            try:
                maxmemory = storage.memory_config.maxmemory
                if (
                    maxmemory
                    and storage.used_memory > maxmemory
                    and not self._loading
                    and not self._evict(maxmemory)
                    and spec.denyoom
                ):
                    raise OutOfMemoryError()
                dirty_before = storage.dirty
                self._context.reset_propagation()
                response = spec.handler(self._context, args)
            except BaseException:
                dirty_before = -1  # a failed command is never logged
                raise
            finally:
                self._context.session = None
                expired = storage.take_expired()  # always taken, so none is logged late
                if self._listeners:
                    changed = dirty_before >= 0 and storage.dirty != dirty_before
                    if expired or changed:
                        # Expired keys first: the command ran after they were gone.
                        logged = [["DEL", key] for key in expired]
                        if changed:
                            logged += self._context.propagation(command)
                        for listener in list(self._listeners):
                            listener(logged)
            return response

    def _evict(self, maxmemory: int) -> bool:
        """Evict keys until memory is at most ``maxmemory`` (call with the lock held).

        Every evicted key is passed to the write listeners as ``DEL``, so the
        append-only file replays to the same dataset.

        Returns:
            ``True`` if memory is now within the limit, ``False`` if no key
            could be evicted.
        """
        storage = self._storage
        evicted: list[list[str]] = []
        within_limit = True
        while storage.used_memory > maxmemory:
            key = storage.eviction_candidate()
            if key is None:
                within_limit = False
                break
            if storage.delete(key):
                evicted.append(["DEL", key])
            # else: the key had expired; it is logged with the other expired keys
        if evicted:
            self._evicted_keys += len(evicted)
            for listener in list(self._listeners):
                listener(evicted)
        return within_limit

    def execute_line(self, line: str) -> Response:
        """Parse and execute a raw command line such as ``SET key "a value" EX 10``.

        Args:
            line: The raw command text.

        Returns:
            The command's response value.

        Raises:
            ParseError: If the line cannot be tokenised.
            CommandError: See :meth:`execute`.
        """
        return self.execute(*parse_command(line))
