"""Memory limit configuration and the building blocks of key eviction.

MiniKV evicts keys the way Redis does, with *approximated* algorithms
instead of exact ones:

* **LRU** - when memory must be freed, a few random keys are sampled
  (``maxmemory-samples``, default 5) and the best candidates are kept in an
  :class:`EvictionPool` of 16 entries that survives between evictions. The
  key with the longest idle time in the pool is evicted.
* **LFU** - every key has an 8-bit, logarithmic access counter (a Morris
  counter). Each access increments it with probability
  ``1 / ((counter - 5) * lfu-log-factor + 1)``, and it decays by one for
  every ``lfu-decay-time`` minutes the key was not accessed. Keys with the
  lowest counter are evicted first, using the same sampling pool.
* **TTL** - among keys with an expiry, the one that expires soonest goes first.
* **Random** - a uniformly random key.

The ``allkeys-*`` policies consider every key; the ``volatile-*`` policies
only keys that have an expiry. ``noeviction`` never evicts: once the limit
is reached, commands that may grow memory are refused with an ``OOM`` error.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

LFU_INIT_VAL: Final = 5
"""Counter given to new keys, so they are not evicted before they can be used."""

LFU_COUNTER_MAX: Final = 255
"""The counter saturates at this value (it is an 8-bit counter in Redis)."""

EVICTION_POOL_SIZE: Final = 16
"""Number of candidates kept between evictions (``EVPOOL_SIZE`` in Redis)."""

MIN_SAMPLES: Final = 1
MAX_SAMPLES: Final = 64
"""Allowed range of ``maxmemory-samples``, as in Redis."""

_MS_PER_MINUTE: Final = 60_000

_MEMORY_UNITS: Final[dict[str, int]] = {
    "": 1,
    "b": 1,
    "k": 1000,
    "kb": 1024,
    "m": 1000**2,
    "mb": 1024**2,
    "g": 1000**3,
    "gb": 1024**3,
}
_MEMORY_RE: Final = re.compile(r"([0-9]+)([a-z]*)")


class EvictionPolicy(StrEnum):
    """The ``maxmemory-policy`` values, with Redis' names."""

    NOEVICTION = "noeviction"
    ALLKEYS_LRU = "allkeys-lru"
    ALLKEYS_LFU = "allkeys-lfu"
    ALLKEYS_RANDOM = "allkeys-random"
    VOLATILE_LRU = "volatile-lru"
    VOLATILE_LFU = "volatile-lfu"
    VOLATILE_RANDOM = "volatile-random"
    VOLATILE_TTL = "volatile-ttl"

    @property
    def is_lfu(self) -> bool:
        """Whether keys are ranked by access frequency (``OBJECT FREQ`` works)."""
        return self in (EvictionPolicy.ALLKEYS_LFU, EvictionPolicy.VOLATILE_LFU)

    @property
    def is_lru(self) -> bool:
        """Whether keys are ranked by idle time."""
        return self in (EvictionPolicy.ALLKEYS_LRU, EvictionPolicy.VOLATILE_LRU)

    @property
    def is_random(self) -> bool:
        """Whether a random key is evicted."""
        return self in (EvictionPolicy.ALLKEYS_RANDOM, EvictionPolicy.VOLATILE_RANDOM)

    @property
    def volatile_only(self) -> bool:
        """Whether only keys with an expiry may be evicted."""
        return self.value.startswith("volatile-")


@dataclass(frozen=True, slots=True)
class MemoryConfig:
    """Memory limit and eviction settings.

    Attributes:
        maxmemory: Limit in bytes for the estimated dataset size; ``0`` means
            no limit (the default, as in Redis).
        policy: What to do when the limit is reached.
        samples: Keys sampled per eviction round (``maxmemory-samples``).
            More samples approximate exact LRU/LFU better but cost more CPU.
        lfu_log_factor: How slowly the LFU counter grows (``lfu-log-factor``).
        lfu_decay_time: Minutes of inactivity per LFU counter decrement;
            ``0`` disables decay (``lfu-decay-time``).

    Raises:
        ValueError: If a value is out of range.
    """

    maxmemory: int = 0
    policy: EvictionPolicy = EvictionPolicy.NOEVICTION
    samples: int = 5
    lfu_log_factor: int = 10
    lfu_decay_time: int = 1

    def __post_init__(self) -> None:
        if self.maxmemory < 0:
            raise ValueError("maxmemory must not be negative")
        if not MIN_SAMPLES <= self.samples <= MAX_SAMPLES:
            raise ValueError(f"samples must be between {MIN_SAMPLES} and {MAX_SAMPLES}")
        if self.lfu_log_factor < 0:
            raise ValueError("lfu_log_factor must not be negative")
        if self.lfu_decay_time < 0:
            raise ValueError("lfu_decay_time must not be negative")
        object.__setattr__(self, "policy", EvictionPolicy(self.policy))

    @property
    def limited(self) -> bool:
        """Whether a memory limit is set."""
        return self.maxmemory > 0


def parse_memory_size(text: str) -> int:
    """Parse a memory size with Redis units, e.g. ``"100mb"`` or ``"1gb"``.

    ``k``/``m``/``g`` are powers of 1000 and ``kb``/``mb``/``gb`` powers of
    1024; a bare number (or ``b``) is in bytes. Units are case-insensitive.

    Raises:
        ValueError: If ``text`` is not a valid size.
    """
    match = _MEMORY_RE.fullmatch(text.strip().lower())
    if match is None or match.group(2) not in _MEMORY_UNITS:
        raise ValueError(f"invalid memory size: {text!r}")
    return int(match.group(1)) * _MEMORY_UNITS[match.group(2)]


def lfu_decayed(counter: int, last_access_ms: int, now_ms: int, decay_time: int) -> int:
    """Return ``counter`` after decaying it for the minutes since the last access.

    Args:
        counter: The stored LFU counter.
        last_access_ms: When the key was last accessed (ms since the epoch).
        now_ms: The current time.
        decay_time: Minutes per decrement; ``0`` disables decay.
    """
    if decay_time <= 0:
        return counter
    elapsed_minutes = now_ms // _MS_PER_MINUTE - last_access_ms // _MS_PER_MINUTE
    periods = max(elapsed_minutes, 0) // decay_time
    return max(counter - periods, 0)


def lfu_incremented(counter: int, log_factor: int, random_value: float) -> int:
    """Return ``counter`` after one access, incremented logarithmically.

    Args:
        counter: The current (already decayed) counter.
        log_factor: ``lfu-log-factor``; higher values make the counter grow slower.
        random_value: A uniform random number in ``[0, 1)``.
    """
    if counter >= LFU_COUNTER_MAX:
        return LFU_COUNTER_MAX
    base = max(counter - LFU_INIT_VAL, 0)
    probability = 1.0 / (base * log_factor + 1)
    return counter + 1 if random_value < probability else counter


class EvictionPool:
    """The best eviction candidates seen so far, kept between evictions.

    Each candidate has a score where higher means "evict sooner" (idle time
    for LRU, ``255 - counter`` for LFU, negated expiry time for TTL). Scores
    are not refreshed when a key is accessed later; like Redis, the pool
    trades that precision for speed. Callers must check that a popped key
    still exists and is still eligible.

    Args:
        size: Maximum number of candidates.
    """

    def __init__(self, size: int = EVICTION_POOL_SIZE) -> None:
        if size < 1:
            raise ValueError("size must be positive")
        self._size = size
        self._entries: list[tuple[int, str]] = []  # ascending by score

    def offer(self, score: int, key: str) -> None:
        """Add a candidate if the pool has room or it beats the worst entry."""
        for index, (_, existing) in enumerate(self._entries):
            if existing == key:
                del self._entries[index]
                break
        if len(self._entries) >= self._size:
            if score <= self._entries[0][0]:
                return
            del self._entries[0]
        bisect.insort(self._entries, (score, key))

    def pop_best(self) -> str | None:
        """Remove and return the candidate with the highest score, or ``None``."""
        return self._entries.pop()[1] if self._entries else None

    def clear(self) -> None:
        """Forget every candidate."""
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)

    def keys(self) -> list[str]:
        """Return the candidates from worst to best (for tests and debugging)."""
        return [key for _, key in self._entries]
