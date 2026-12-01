"""Dictionary-based, thread-safe in-memory storage with key expiry.

Expiry uses two complementary strategies, like Redis:

* **Lazy expiration** - every read checks the requested key and deletes it
  if its time has passed, so callers never observe an expired value.
* **Active expiration** - :meth:`InMemoryStorage.remove_expired` reclaims the
  memory of expired keys nobody reads. Expiry times are kept in a min-heap,
  so each call costs ``O(k log n)`` for ``k`` expired keys and is nearly free
  when nothing is due.

Heap entries are invalidated lazily: when a key's expiry changes, the old
entry stays in the heap and is skipped when popped. The heap is rebuilt
whenever stale entries clearly outnumber live ones.

For eviction, every key has a small metadata record: its estimated size,
its last access time, its LFU counter and its positions in two lists (all
keys and keys with an expiry). The lists make sampling a random key O(1);
removal swaps the last element into the freed slot.

Sizes are only maintained while a memory limit is set, because measuring
every write costs time and nothing else needs the running total. Without a
limit, :attr:`InMemoryStorage.used_memory` is computed on demand; setting a
limit later measures every key once.

Expiry can be paused while data is loaded from disk, and keys removed by
expiry can be recorded so that the engine logs them as ``DEL`` (see
:meth:`InMemoryStorage.take_expired`).
"""

from __future__ import annotations

import heapq
import random
import sys
import threading

from minikv.clock import Clock, SystemClock
from minikv.storage.base import StorageBackend
from minikv.storage.eviction import (
    LFU_COUNTER_MAX,
    LFU_INIT_VAL,
    EvictionPolicy,
    EvictionPool,
    MemoryConfig,
    lfu_decayed,
    lfu_incremented,
)
from minikv.storage.values import Value, copy_value, estimate_size, is_empty, validate_value

_getsizeof = sys.getsizeof

_HEAP_COMPACTION_SLACK = 64
"""Extra stale heap entries tolerated before the heap is rebuilt."""


class _KeyMeta:
    """Per-key bookkeeping for memory accounting and eviction."""

    __slots__ = ("size", "access", "counter", "pos", "vpos")

    def __init__(self, size: int, access: int, pos: int) -> None:
        self.size = size  # estimated bytes of key, value and this bookkeeping
        self.access = access  # last access, ms since the epoch
        self.counter = LFU_INIT_VAL  # LFU counter as of ``access``
        self.pos = pos  # index in ``_keys``
        self.vpos = -1  # index in ``_volatile``, -1 without expiry


_DICT_ENTRY = 40
"""Approximate bytes per dict entry (hash, key and value pointers, plus free slots)."""

_POINTER = 8

_INT = sys.getsizeof(2**40)
"""Size of a timestamp or list position (ints above 256 are separate objects)."""

PER_KEY_OVERHEAD = sys.getsizeof(_KeyMeta(0, 0, 0)) + 2 * _INT + 2 * _DICT_ENTRY + _POINTER
"""Estimated bookkeeping bytes per key: metadata with its access time and list position,
entries in the data and metadata dicts, and a slot in the key list."""

PER_EXPIRY_OVERHEAD = _DICT_ENTRY + 2 * _INT + sys.getsizeof((0, "")) + 2 * _POINTER
"""Estimated extra bytes for a key with an expiry: dict entry, timestamp, list position,
heap entry and list slots."""


def _require_str(name: str, value: object) -> None:
    """Raise :class:`TypeError` unless ``value`` is a string."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")


def _require_int(name: str, value: object) -> None:
    """Raise :class:`TypeError` unless ``value`` is an ``int`` (not ``bool``)."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")


class InMemoryStorage(StorageBackend):
    """Store keys and values in memory with optional per-key expiry.

    Args:
        clock: Time source used for expiry decisions. Defaults to
            :class:`~minikv.clock.SystemClock`.
        memory: Memory limit and eviction policy. Defaults to no limit.
        rng: Random source for key sampling and LFU counters; pass a seeded
            :class:`random.Random` for reproducible evictions.
    """

    def __init__(
        self,
        clock: Clock | None = None,
        *,
        memory: MemoryConfig | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._memory = memory if memory is not None else MemoryConfig()
        self._lfu = self._memory.policy.is_lfu
        self._rng = rng if rng is not None else random.Random()
        self._data: dict[str, Value] = {}
        self._expires: dict[str, int] = {}
        self._heap: list[tuple[int, str]] = []
        self._meta: dict[str, _KeyMeta] = {}
        self._keys: list[str] = []
        self._volatile: list[str] = []
        self._used = 0  # only meaningful while self._sizing
        self._sizing = self._memory.limited
        self._pool = EvictionPool()
        self._dirty = 0
        self._expiry_paused = False
        self._record_expired = False
        self._expired: list[str] = []  # keys removed by expiry, while recording
        self._lock = threading.RLock()

    # -- internal helpers (call with the lock held) ---------------------------

    def _is_due(self, key: str, now: int) -> bool:
        expire_at = self._expires.get(key)
        return expire_at is not None and expire_at <= now and not self._expiry_paused

    def _remove(self, key: str) -> None:
        meta = self._meta.pop(key, None)
        if meta is None:
            return
        del self._data[key]
        self._expires.pop(key, None)
        self._used -= meta.size
        if meta.vpos >= 0:
            self._unlist(self._volatile, meta.vpos, volatile=True)
            self._used -= PER_EXPIRY_OVERHEAD
        self._unlist(self._keys, meta.pos, volatile=False)

    def _unlist(self, keys: list[str], index: int, *, volatile: bool) -> None:
        """Remove ``keys[index]`` in O(1) by moving the last key into its slot."""
        last = keys.pop()
        if index < len(keys):
            keys[index] = last
            if volatile:
                self._meta[last].vpos = index
            else:
                self._meta[last].pos = index

    def _expire_if_due(self, key: str) -> int:
        """Lazily delete ``key`` if its expiry time has passed; return the current time."""
        now = self._clock.time_ms()
        if self._is_due(key, now):
            self._remove(key)
            if self._record_expired:
                self._expired.append(key)
        return now

    def _track_expiry(self, key: str, expire_at: int) -> None:
        self._expires[key] = expire_at
        heapq.heappush(self._heap, (expire_at, key))
        if len(self._heap) > 2 * len(self._expires) + _HEAP_COMPACTION_SLACK:
            self._heap = [(when, name) for name, when in self._expires.items()]
            heapq.heapify(self._heap)
        meta = self._meta[key]
        if meta.vpos < 0:
            meta.vpos = len(self._volatile)
            self._volatile.append(key)
            self._used += PER_EXPIRY_OVERHEAD

    def _untrack_expiry(self, key: str) -> bool:
        """Remove the expiry of ``key``; return whether it had one."""
        if self._expires.pop(key, None) is None:
            return False
        meta = self._meta[key]
        self._unlist(self._volatile, meta.vpos, volatile=True)
        meta.vpos = -1
        self._used -= PER_EXPIRY_OVERHEAD
        return True

    def _touch(self, meta: _KeyMeta, now: int) -> None:
        """Record an access: refresh the LRU time and, under LFU, bump the counter."""
        if self._lfu:
            config = self._memory
            counter = lfu_decayed(meta.counter, meta.access, now, config.lfu_decay_time)
            meta.counter = lfu_incremented(counter, config.lfu_log_factor, self._rng.random())
        meta.access = now

    @staticmethod
    def _entry_size(key: str, value: Value) -> int:
        return _getsizeof(key) + estimate_size(value) + PER_KEY_OVERHEAD

    def _eviction_score(self, key: str, policy: EvictionPolicy, now: int) -> int:
        """Score a candidate; higher scores are evicted first."""
        meta = self._meta[key]
        if policy.is_lru:
            return now - meta.access
        if policy.is_lfu:
            decay = self._memory.lfu_decay_time
            return LFU_COUNTER_MAX - lfu_decayed(meta.counter, meta.access, now, decay)
        return -self._expires[key]  # volatile-ttl: soonest expiry first

    # -- StorageBackend API ----------------------------------------------------

    @property
    def clock(self) -> Clock:
        return self._clock

    def get(self, key: str) -> Value | None:
        _require_str("key", key)
        with self._lock:
            now = self._expire_if_due(key)
            value = self._data.get(key)
            if value is not None:
                meta = self._meta[key]
                if self._lfu:
                    self._touch(meta, now)
                else:
                    meta.access = now
            return value

    def peek(self, key: str) -> Value | None:
        _require_str("key", key)
        with self._lock:
            self._expire_if_due(key)
            return self._data.get(key)

    def touch(self, key: str) -> bool:
        _require_str("key", key)
        with self._lock:
            now = self._expire_if_due(key)
            meta = self._meta.get(key)
            if meta is None:
                return False
            self._touch(meta, now)
            return True

    def set(
        self,
        key: str,
        value: Value,
        expire_at: int | None = None,
        *,
        keep_ttl: bool = False,
        touch: bool = False,
    ) -> None:
        _require_str("key", key)
        validate_value(value)
        if expire_at is not None:
            _require_int("expire_at", expire_at)
            if keep_ttl:
                raise ValueError("expire_at and keep_ttl are mutually exclusive")
        with self._lock:
            now = self._expire_if_due(key)
            if self._sizing:  # inlined _entry_size(): set() is the hottest write path
                size = _getsizeof(key) + PER_KEY_OVERHEAD
                size += _getsizeof(value) if type(value) is str else estimate_size(value)
            else:
                size = 0
            meta = self._meta.get(key)
            if meta is None:
                self._meta[key] = _KeyMeta(size, now, len(self._keys))
                self._keys.append(key)
                self._used += size
            else:
                if size:
                    self._used += size - meta.size
                    meta.size = size
                if touch:
                    if self._lfu:
                        self._touch(meta, now)
                    else:
                        meta.access = now
            self._data[key] = value
            self._dirty += 1
            if keep_ttl:
                return
            if expire_at is not None:
                self._track_expiry(key, expire_at)
            elif meta is not None and meta.vpos >= 0:
                self._untrack_expiry(key)

    def delete(self, key: str) -> bool:
        _require_str("key", key)
        with self._lock:
            self._expire_if_due(key)
            existed = key in self._data
            if existed:
                self._remove(key)
                self._dirty += 1
            return existed

    def exists(self, key: str) -> bool:
        _require_str("key", key)
        with self._lock:
            self._expire_if_due(key)
            return key in self._data

    def keys(self) -> list[str]:
        with self._lock:
            self.remove_expired()
            return list(self._data)

    def clear(self) -> None:
        with self._lock:
            self._dirty += len(self._data)
            self._data.clear()
            self._expires.clear()
            self._heap.clear()
            self._meta.clear()
            self._keys.clear()
            self._volatile.clear()
            self._pool.clear()
            self._used = 0

    def __len__(self) -> int:
        with self._lock:
            self.remove_expired()
            return len(self._data)

    def get_expiry(self, key: str) -> int | None:
        _require_str("key", key)
        with self._lock:
            self._expire_if_due(key)
            return self._expires.get(key)

    def set_expiry(self, key: str, expire_at: int) -> bool:
        _require_str("key", key)
        _require_int("expire_at", expire_at)
        with self._lock:
            self._expire_if_due(key)
            if key not in self._data:
                return False
            self._track_expiry(key, expire_at)
            self._dirty += 1
            return True

    def clear_expiry(self, key: str) -> bool:
        _require_str("key", key)
        with self._lock:
            self._expire_if_due(key)
            removed = key in self._data and self._untrack_expiry(key)
            if removed:
                self._dirty += 1
            return removed

    def modified(self, key: str) -> None:
        _require_str("key", key)
        with self._lock:
            value = self._data.get(key)
            if value is None:
                return
            self._dirty += 1
            if is_empty(value):
                self._remove(key)
                return
            if self._sizing:
                meta = self._meta[key]
                size = self._entry_size(key, value)
                self._used += size - meta.size
                meta.size = size

    @property
    def dirty(self) -> int:
        with self._lock:
            return self._dirty

    def items(self) -> list[tuple[str, Value, int | None]]:
        with self._lock:
            self.remove_expired()
            return [
                (key, copy_value(value), self._expires.get(key))
                for key, value in self._data.items()
            ]

    def remove_expired(self) -> int:
        with self._lock:
            if self._expiry_paused:
                return 0
            now = self._clock.time_ms()
            removed = 0
            while self._heap and self._heap[0][0] <= now:
                expire_at, key = heapq.heappop(self._heap)
                if self._expires.get(key) == expire_at:
                    self._remove(key)
                    if self._record_expired:
                        self._expired.append(key)
                    removed += 1
            return removed

    # -- expiry control for persistence --------------------------------------------

    @property
    def expiry_paused(self) -> bool:
        return self._expiry_paused

    @expiry_paused.setter
    def expiry_paused(self, paused: bool) -> None:
        with self._lock:
            self._expiry_paused = bool(paused)

    @property
    def record_expired(self) -> bool:
        return self._record_expired

    @record_expired.setter
    def record_expired(self, enabled: bool) -> None:
        with self._lock:
            self._record_expired = bool(enabled)
            if not enabled:
                self._expired = []

    def take_expired(self) -> list[str]:
        if not self._expired:  # fast path for every command; callers hold the engine lock
            return []
        with self._lock:
            expired, self._expired = self._expired, []
            return expired

    # -- memory accounting and eviction ------------------------------------------

    @property
    def memory_config(self) -> MemoryConfig:
        return self._memory  # immutable; reading the attribute is atomic

    @memory_config.setter
    def memory_config(self, config: MemoryConfig) -> None:
        if not isinstance(config, MemoryConfig):
            raise TypeError(f"config must be MemoryConfig, got {type(config).__name__}")
        with self._lock:
            self._memory = config
            self._lfu = config.policy.is_lfu
            self._pool.clear()  # scores of another policy are meaningless
            if config.limited and not self._sizing:
                self._measure_all()
            self._sizing = config.limited

    def _measure_all(self) -> None:
        """Measure every key and rebuild the running total (call with the lock held)."""
        total = len(self._volatile) * PER_EXPIRY_OVERHEAD
        for key, value in self._data.items():
            size = self._entry_size(key, value)
            self._meta[key].size = size
            total += size
        self._used = total

    @property
    def used_memory(self) -> int:
        if self._sizing:
            return self._used  # an int attribute: reading it is atomic, no lock needed
        with self._lock:
            return len(self._volatile) * PER_EXPIRY_OVERHEAD + sum(
                self._entry_size(key, value) for key, value in self._data.items()
            )

    def memory_usage(self, key: str) -> int | None:
        _require_str("key", key)
        with self._lock:
            self._expire_if_due(key)
            meta = self._meta.get(key)
            if meta is None:
                return None
            size = meta.size if self._sizing else self._entry_size(key, self._data[key])
            return size + (PER_EXPIRY_OVERHEAD if meta.vpos >= 0 else 0)

    def idle_time(self, key: str) -> int | None:
        _require_str("key", key)
        with self._lock:
            now = self._expire_if_due(key)
            meta = self._meta.get(key)
            return None if meta is None else max(now - meta.access, 0)

    def access_frequency(self, key: str) -> int | None:
        _require_str("key", key)
        with self._lock:
            now = self._expire_if_due(key)
            meta = self._meta.get(key)
            if meta is None:
                return None
            return lfu_decayed(meta.counter, meta.access, now, self._memory.lfu_decay_time)

    def eviction_candidate(self) -> str | None:
        with self._lock:
            policy = self._memory.policy
            if policy is EvictionPolicy.NOEVICTION:
                return None
            candidates = self._volatile if policy.volatile_only else self._keys
            if not candidates:
                return None
            if policy.is_random:
                return candidates[self._rng.randrange(len(candidates))]
            now = self._clock.time_ms()
            while True:
                count = min(self._memory.samples, len(candidates))
                for index in self._rng.sample(range(len(candidates)), count):
                    key = candidates[index]
                    self._pool.offer(self._eviction_score(key, policy, now), key)
                # The pool may hold keys deleted (or made persistent) since they
                # were offered; skip those. Once it is empty, the next round of
                # samples always gets in, so this loop ends.
                while (key := self._pool.pop_best()) is not None:
                    meta = self._meta.get(key)
                    if meta is not None and (not policy.volatile_only or meta.vpos >= 0):
                        return key
