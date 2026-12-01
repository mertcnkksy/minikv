"""Replay append-only files written by MiniKV 0.4.0-0.7.0 (format version 1).

Those versions logged a command only when it changed the dataset, with
relative expiry turned into absolute times, but they did **not** log a ``DEL``
when a key expired. A version 1 file therefore does not say whether a later
command on a key with an expiry ran before or after that expiry had passed:

* ``SET n 5 PXAT T`` then ``INCR n``: if ``INCR`` ran before ``T`` it made
  ``6`` (expiring at ``T``); if it ran after ``T`` it created a new ``1``
  without an expiry.

When the file is loaded after ``T``, both stories are possible. The old loader
evaluated expiry against the *current* clock, which always picked the second
story and could resurrect keys without a TTL or fail with ``WRONGTYPE``.

Which commands are affected
---------------------------
Only commands that **create the key if it is missing** and run on a key whose
expiry time has passed by the time the file is loaded ("stale" below):
``INCR``/``DECR``/``INCRBY``/``DECRBY``, ``HSET``, ``HINCRBY``, ``LPUSH``,
``RPUSH``, ``SADD`` and ``SET ... KEEPTTL``. Every other logged command gives
the same result in both stories, or proves which one happened:

* ``SET`` without ``KEEPTTL``, ``DEL`` and ``FLUSHDB`` replace or remove the
  key whatever it held.
* ``HDEL``, ``SREM``, ``LPOP``, ``RPOP``, ``PERSIST``, ``PEXPIREAT`` and a
  single-key ``DEL`` were only logged when the key existed.

Evidence used to decide
-----------------------
Commands were logged in the order they ran, so their (unknown) times never
decrease. A key is *clean* while no affected command touched it since it was
last replaced (``SET`` without ``KEEPTTL``, ``DEL``, ``FLUSHDB``, or a proven
re-creation); the replayed state of a clean key is exactly its original state.
The replayer uses facts that version 1 files do guarantee:

* ``PEXPIREAT k T`` was only logged when ``T`` was in the future (``EXPIRE``
  with a past time was logged as ``DEL``), so every command up to it ran
  before ``T``.
* A command from the second list on a stale, clean key ran before that key's
  expiry.
* A creating command that *fails* on a stale, clean key (``WRONGTYPE``, not an
  integer, ...) succeeded originally, so the key had expired by then: it is
  re-created, exactly, and every later command ran after that expiry too.

Evidence is never taken from a key that is not clean: its replayed value may
differ (a list one element longer, so a later ``LPOP`` does not empty it), and
so may its type and expiry. A command that fails on such a key is resolved by
re-creating the key and marks it undetermined. The one exception is
``WRONGTYPE`` when no ``HDEL``/``SREM``/``LPOP``/``RPOP`` ran on the key since it
was last clean: affected commands never change a key's type, so the key can
only have been missing, which means it had expired.

An affected command is replayed on the key as it was ("alive", Redis'
behaviour) unless the evidence shows the key had expired, in which case the
key is deleted first. After the replay, a command is *decided* if evidence
from later commands shows it ran before the expiry. A key whose final value
depends on an undecided command, i.e. no ``SET``/``DEL``/``FLUSHDB``, proven
re-creation or new, already-passed expiry follows it, cannot be restored
exactly; what happens then is chosen with :class:`LegacyReplay`.

The guarantee that a key reported as determined has its original value was
checked by fuzzing (``tests/test_aof_legacy.py`` and larger ad-hoc runs), not
proven formally; the caller always keeps the original file.
"""

from __future__ import annotations

import bisect
import enum
from collections.abc import Sequence
from dataclasses import dataclass, field

from minikv.engine import Database
from minikv.errors import CommandError, WrongTypeError

_CREATES = frozenset({"INCR", "DECR", "INCRBY", "DECRBY", "HSET", "HINCRBY", "LPUSH", "RPUSH",
                      "SADD"})
"""Logged commands that create their key when it is missing."""

_REQUIRE_KEY = frozenset({"HDEL", "SREM", "LPOP", "RPOP", "PERSIST", "PEXPIREAT"})
"""Logged commands that were only logged when their key existed."""

_TTL_CHANGES = frozenset({"PERSIST", "PEXPIREAT"})

_REMOVE_ELEMENTS = frozenset({"HDEL", "SREM", "LPOP", "RPOP"})
"""Commands that delete the key when they remove its last element."""

_INFINITY = float("inf")


class LegacyReplay(enum.StrEnum):
    """What to do when a version 1 file cannot be restored exactly."""

    STRICT = "strict"
    """Refuse to load it (the default); nothing on disk is changed."""
    ASSUME_ALIVE = "assume-alive"
    """Apply undecided commands to the key as it was, as Redis would have
    logged them; keys whose expiry has passed are then removed."""
    PREVIOUS = "previous"
    """Replay the whole file as MiniKV 0.7.0 and earlier did: against the
    current clock, without the analysis."""


@dataclass(frozen=True, slots=True)
class LegacyReplayReport:
    """Outcome of replaying a version 1 file with :class:`LegacyAofReplayer`.

    Attributes:
        commands: Commands replayed.
        affected: Creating commands that ran on a stale key.
        decided_alive: Of those, proven to have run before the expiry.
        decided_expired: Of those, proven to have run after the expiry.
        undetermined_keys: Keys whose restored value depends on undecided
            commands, sorted.
    """

    commands: int
    affected: int
    decided_alive: int
    decided_expired: int
    undetermined_keys: tuple[str, ...] = field(default=())

    @property
    def exact(self) -> bool:
        """Whether the dataset was restored exactly as it was when the file was written."""
        return not self.undetermined_keys

    def describe_keys(self, limit: int = 5) -> str:
        """Name up to ``limit`` undetermined keys, for log and error messages."""
        shown = ", ".join(repr(key) for key in self.undetermined_keys[:limit])
        more = len(self.undetermined_keys) - limit
        return shown + (f" and {more} more" if more > 0 else "")


class LegacyAofReplayer:
    """Execute the commands of a version 1 file and collect the evidence above.

    Use an instance as the ``execute`` callable of
    :func:`~minikv.persistence.aof.load_aof` inside ``database.loading()``
    (expiry paused), then call :meth:`finish`.

    Args:
        database: The database to load into.
        now_ms: The time the file is loaded at; expiry times up to it have passed.
    """

    def __init__(self, database: Database, now_ms: int) -> None:
        self._database = database
        self._storage = database.storage
        self._now = now_ms
        self._index = 0
        self._lower = -_INFINITY  # every later command ran at or after this time
        self._bound_positions: list[int] = []  # the command at a position ran before
        self._bounds: list[int] = []  # the matching bound
        self._events: dict[str, list[tuple[str, int, int | None]]] = {}
        self._tainted: set[str] = set()  # keys that are not clean
        self._emptied: set[str] = set()  # not clean, and elements were removed since
        self._last_flush = -1
        self._decided_expired = 0

    # -- replay -------------------------------------------------------------------

    def __call__(self, *command: str) -> object:
        index = self._index
        self._index += 1
        name = command[0].upper()
        args = command[1:]
        if name == "FLUSHDB":
            result = self._database.execute(*command)
            self._last_flush = index
            self._tainted.clear()
            self._emptied.clear()
            return result
        if not args:
            return self._database.execute(*command)
        key = args[0]
        expire_at = self._storage.get_expiry(key)
        stale = expire_at is not None and expire_at <= self._now
        clean = key not in self._tainted
        if name in _CREATES or (name == "SET" and _keeps_ttl(args)):
            if stale:
                assert expire_at is not None
                return self._replay_affected(command, key, expire_at, index, clean)
            return self._execute(command, key, index)
        if name == "SET":
            result = self._database.execute(*command)
            self._reset(key, index)
            return result
        if name == "DEL":
            if len(args) == 1 and stale and clean:
                self._add_bound(index, expire_at)
            result = self._database.execute(*command)
            for deleted in args:
                self._reset(deleted, index)
            return result
        if name in _REQUIRE_KEY and stale and clean:
            self._add_bound(index, expire_at)
        if name in _REMOVE_ELEMENTS and not clean:
            self._emptied.add(key)
        result = self._execute(command, key, index)
        if name == "PEXPIREAT" and len(args) > 1 and _is_int(args[1]):
            self._add_bound(index, int(args[1]))
        if name in _TTL_CHANGES:
            self._event(key, "ttl", index)
        return result

    def _execute(self, command: Sequence[str], key: str, index: int) -> object:
        """Execute a command; on a key that is not clean, a failure re-creates the key."""
        try:
            return self._database.execute(*command)
        except CommandError:
            if key not in self._tainted:
                raise  # a clean key matches the original: the file is inconsistent
            self._storage.delete(key)
            result = self._database.execute(*command)
            self._event(key, "affected", index, None)  # never decided
            return result

    def _replay_affected(
        self, command: Sequence[str], key: str, expire_at: int, index: int, clean: bool
    ) -> object:
        """Replay a creating command on a stale key (see the module documentation)."""
        if clean and self._lower >= expire_at:  # an earlier command proved this has passed
            return self._recreate(command, key, index)
        try:
            result = self._database.execute(*command)
        except CommandError as exc:
            # It succeeded originally, so the key had expired (see the module documentation).
            if clean or (isinstance(exc, WrongTypeError) and key not in self._emptied):
                self._lower = max(self._lower, expire_at)
                return self._recreate(command, key, index)
            self._storage.delete(key)
            result = self._database.execute(*command)
            self._event(key, "affected", index, None)
            return result
        self._event(key, "affected", index, expire_at)
        self._tainted.add(key)
        return result

    def _recreate(self, command: Sequence[str], key: str, index: int) -> object:
        self._storage.delete(key)
        result = self._database.execute(*command)
        self._decided_expired += 1
        self._reset(key, index, "proven")
        return result

    def _reset(self, key: str, index: int, kind: str = "reset") -> None:
        self._event(key, kind, index)
        self._tainted.discard(key)
        self._emptied.discard(key)

    def _event(self, key: str, kind: str, index: int, expire_at: int | None = None) -> None:
        self._events.setdefault(key, []).append((kind, index, expire_at))

    def _add_bound(self, index: int, bound: int | None) -> None:
        if bound is not None:
            self._bound_positions.append(index)
            self._bounds.append(bound)

    # -- analysis -----------------------------------------------------------------

    def finish(self) -> LegacyReplayReport:
        """Decide what the evidence allows.

        Call after the last command and before loading ends, while keys past
        their expiry are still present.
        """
        suffix_min = self._bounds[:]
        for i in range(len(suffix_min) - 2, -1, -1):
            suffix_min[i] = min(suffix_min[i], suffix_min[i + 1])

        def ran_before(index: int, expire_at: int) -> bool:
            position = bisect.bisect_right(self._bound_positions, index)
            return position < len(suffix_min) and suffix_min[position] <= expire_at

        affected = decided_alive = 0
        undetermined: list[str] = []
        for key, events in self._events.items():
            last_unknown = last_ttl = -1
            last_reset = self._last_flush
            for kind, index, expire_at in events:
                if kind == "affected":
                    affected += 1
                    if expire_at is not None and ran_before(index, expire_at):
                        decided_alive += 1
                    else:
                        last_unknown = index
                elif kind == "ttl":
                    last_ttl = index
                else:  # "reset" or "proven"
                    affected += kind == "proven"
                    last_reset = max(last_reset, index)
            if last_unknown < 0 or last_reset > last_unknown:
                continue
            expire_at = self._storage.get_expiry(key)
            if expire_at is not None and expire_at <= self._now and last_ttl > last_unknown:
                continue  # a later, already-passed expiry removes the key in every story
            undetermined.append(key)
        return LegacyReplayReport(
            commands=self._index,
            affected=affected,
            decided_alive=decided_alive,
            decided_expired=self._decided_expired,
            undetermined_keys=tuple(sorted(undetermined)),
        )


def _keeps_ttl(args: Sequence[str]) -> bool:
    return any(arg.upper() == "KEEPTTL" for arg in args[2:])


def _is_int(text: str) -> bool:
    return text.isdigit() or (text.startswith("-") and text[1:].isdigit())
