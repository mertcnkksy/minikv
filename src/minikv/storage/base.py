"""Abstract storage interface.

Command handlers only interact with data through :class:`StorageBackend`.
Backends own expiry bookkeeping: expired keys must be invisible to every
read method, whether or not they have been physically removed yet. This
keeps command handlers simple and lets a future persistent backend reuse
the same contract.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from minikv.clock import Clock
from minikv.storage.eviction import MemoryConfig
from minikv.storage.values import Value


class StorageBackend(ABC):
    """Interface that every MiniKV storage backend must implement.

    Implementations must be safe to call from multiple threads. Expiry
    timestamps are absolute times in milliseconds since the Unix epoch, as
    reported by :attr:`clock`.

    Backends also track what eviction needs: an estimate of the memory each
    key uses and when (LRU) or how often (LFU) it was accessed. A key counts
    as *accessed* when a command looks it up: :meth:`get` and :meth:`touch`
    do; :meth:`peek`, :meth:`exists`, :meth:`get_expiry` and :meth:`set` do
    not. This matches which Redis commands update a key's LRU/LFU data.
    """

    @property
    @abstractmethod
    def clock(self) -> Clock:
        """The clock used to decide whether keys have expired."""

    @abstractmethod
    def get(self, key: str) -> Value | None:
        """Return the value stored at ``key``, or ``None`` if absent or expired.

        Counts as an access of the key. Container values are returned by
        reference: callers that change them in place must call
        :meth:`modified` afterwards.
        """

    @abstractmethod
    def peek(self, key: str) -> Value | None:
        """Like :meth:`get`, but without counting as an access of the key."""

    @abstractmethod
    def touch(self, key: str) -> bool:
        """Count an access of ``key`` without reading it.

        Returns:
            ``True`` if the key exists, ``False`` otherwise.
        """

    @abstractmethod
    def set(
        self,
        key: str,
        value: Value,
        expire_at: int | None = None,
        *,
        keep_ttl: bool = False,
        touch: bool = False,
    ) -> None:
        """Store ``value`` at ``key``, overwriting any existing value.

        A new key starts with fresh access data. Overwriting an existing key
        keeps its access data; commands that have not looked the key up yet
        pass ``touch=True`` to count the write as an access, as Redis does.

        Args:
            key: The key.
            value: The value.
            expire_at: Absolute expiry time in milliseconds, or ``None`` for a
                key without expiry. Ignored when ``keep_ttl`` is true.
            keep_ttl: Preserve the key's existing expiry instead of replacing it.
            touch: Count overwriting an existing key as an access.

        Raises:
            ValueError: If both ``expire_at`` and ``keep_ttl`` are given.
            TypeError: If ``value`` is not a supported :data:`~minikv.storage.values.Value`.
        """

    @abstractmethod
    def modified(self, key: str) -> None:
        """Record that the container stored at ``key`` was changed in place.

        Counts as one modification for :attr:`dirty`, and removes the key
        when the container is now empty, as Redis does.
        """

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Remove ``key``.

        Returns:
            ``True`` if a live key was removed, ``False`` otherwise.
        """

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return ``True`` if ``key`` is present and not expired."""

    @abstractmethod
    def keys(self) -> list[str]:
        """Return a snapshot list of all live keys."""

    @abstractmethod
    def clear(self) -> None:
        """Remove every key and every expiry."""

    @abstractmethod
    def __len__(self) -> int:
        """Return the number of live keys."""

    @abstractmethod
    def get_expiry(self, key: str) -> int | None:
        """Return the absolute expiry time of ``key`` in milliseconds.

        Returns:
            The expiry timestamp, or ``None`` if the key has no expiry or
            does not exist. Use :meth:`exists` to tell those cases apart.
        """

    @abstractmethod
    def set_expiry(self, key: str, expire_at: int) -> bool:
        """Set the absolute expiry time of an existing key.

        Returns:
            ``True`` if the key exists and the expiry was set, ``False`` otherwise.
        """

    @abstractmethod
    def clear_expiry(self, key: str) -> bool:
        """Make ``key`` persistent by removing its expiry.

        Returns:
            ``True`` if an expiry was removed, ``False`` if the key does not
            exist or had no expiry.
        """

    @property
    @abstractmethod
    def dirty(self) -> int:
        """Monotonic counter of explicit modifications.

        Incremented by every write that changes the dataset (``set``,
        deleting a live key, changing or removing an expiry, ``clear``).
        Removing keys because they expired does **not** count, since replaying
        absolute expiry times already reproduces those removals. Persistence
        uses this counter to decide what to log and when to snapshot.
        """

    @abstractmethod
    def items(self) -> list[tuple[str, Value, int | None]]:
        """Return a consistent snapshot of live keys.

        Container values are copied, so later in-place changes do not leak
        into the snapshot.

        Returns:
            ``(key, value, expire_at)`` tuples, where ``expire_at`` is the
            absolute expiry in milliseconds or ``None``.
        """

    @abstractmethod
    def remove_expired(self) -> int:
        """Physically delete every key whose expiry time has passed.

        Returns:
            The number of keys removed.
        """

    # -- expiry control for persistence -------------------------------------------

    @property
    @abstractmethod
    def expiry_paused(self) -> bool:
        """Whether keys are currently exempt from expiring.

        While paused, a key whose expiry time has passed stays visible and
        :meth:`remove_expired` removes nothing; expiry times are kept. Used
        while data is loaded from disk, like Redis, so that a replayed command
        sees the key exactly as it did when it first ran.
        """

    @expiry_paused.setter
    @abstractmethod
    def expiry_paused(self, paused: bool) -> None: ...

    @property
    @abstractmethod
    def record_expired(self) -> bool:
        """Whether keys removed because they expired are remembered for :meth:`take_expired`."""

    @record_expired.setter
    @abstractmethod
    def record_expired(self, enabled: bool) -> None: ...

    @abstractmethod
    def take_expired(self) -> list[str]:
        """Return the keys removed by expiry (lazily or actively) since the last call.

        The keys come in removal order and are forgotten once returned. The
        engine logs them as ``DEL``, as Redis does, so that replaying the
        append-only file never depends on the clock. Only recorded while
        :attr:`record_expired` is on, so a backend used on its own never
        accumulates them.
        """

    # -- memory accounting and eviction -------------------------------------------

    @property
    @abstractmethod
    def memory_config(self) -> MemoryConfig:
        """The memory limit and eviction policy."""

    @memory_config.setter
    @abstractmethod
    def memory_config(self, config: MemoryConfig) -> None:
        """Replace the memory limit and eviction policy."""

    @property
    @abstractmethod
    def used_memory(self) -> int:
        """Estimated memory used by all live keys, values and their bookkeeping, in bytes."""

    @abstractmethod
    def memory_usage(self, key: str) -> int | None:
        """Estimated memory used by ``key`` in bytes, or ``None`` if it does not exist."""

    @abstractmethod
    def idle_time(self, key: str) -> int | None:
        """Milliseconds since ``key`` was last accessed, or ``None`` if it does not exist."""

    @abstractmethod
    def access_frequency(self, key: str) -> int | None:
        """The (decayed) LFU counter of ``key``, or ``None`` if it does not exist.

        The counter only changes while an LFU policy is configured.
        """

    @abstractmethod
    def eviction_candidate(self) -> str | None:
        """Choose the next key to evict according to :attr:`memory_config`.

        The key is not removed; the caller deletes it.

        Returns:
            A key, or ``None`` if the policy forbids eviction or no key is eligible.
        """
