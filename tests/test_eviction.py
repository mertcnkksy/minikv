"""Unit tests for memory accounting, access tracking and eviction candidates."""

from __future__ import annotations

import random
import sys
from collections import deque

import pytest

from minikv.clock import ManualClock
from minikv.storage import EvictionPolicy, InMemoryStorage, MemoryConfig, parse_memory_size
from minikv.storage.eviction import (
    EVICTION_POOL_SIZE,
    LFU_COUNTER_MAX,
    LFU_INIT_VAL,
    EvictionPool,
    lfu_decayed,
    lfu_incremented,
)
from minikv.storage.memory import PER_EXPIRY_OVERHEAD, PER_KEY_OVERHEAD
from minikv.storage.values import SIZE_SAMPLES, estimate_size

MINUTE = 60_000
UNLIMITED = MemoryConfig(maxmemory=10**12)  # a limit that is never reached: sizes are tracked


def make_storage(
    clock: ManualClock,
    policy: str = "noeviction",
    *,
    samples: int = 64,
    seed: int = 1,
    **config: int,
) -> InMemoryStorage:
    """A storage with sizes tracked and ``samples`` high enough for exact LRU/LFU/TTL."""
    config.setdefault("maxmemory", 10**12)
    memory = MemoryConfig(policy=EvictionPolicy(policy), samples=samples, **config)
    return InMemoryStorage(clock, memory=memory, rng=random.Random(seed))


def assert_consistent(storage: InMemoryStorage) -> None:
    """Check the bookkeeping invariants of an InMemoryStorage."""
    keys, volatile, meta = storage._keys, storage._volatile, storage._meta
    assert sorted(keys) == sorted(storage._data) == sorted(meta)
    assert sorted(volatile) == sorted(storage._expires)
    for index, key in enumerate(keys):
        assert meta[key].pos == index
    for index, key in enumerate(volatile):
        assert meta[key].vpos == index
    assert all(meta[key].vpos == -1 for key in keys if key not in storage._expires)
    if storage._sizing:
        expected = sum(
            storage._entry_size(key, value) for key, value in storage._data.items()
        ) + len(volatile) * PER_EXPIRY_OVERHEAD
        assert storage.used_memory == expected


# --- parse_memory_size -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", 0), ("1048576", 1_048_576), ("100b", 100), ("1k", 1000), ("1kb", 1024),
        ("5MB", 5 * 1024**2), ("2m", 2_000_000), ("3g", 3_000_000_000), ("1Gb", 1024**3),
        (" 10mb ", 10 * 1024**2),
    ],
)
def test_parse_memory_size(text: str, expected: int) -> None:
    assert parse_memory_size(text) == expected


@pytest.mark.parametrize("text", ["", "-1", "1.5mb", "10xb", "mb", "1 mb", "1tb"])
def test_parse_memory_size_rejects_invalid(text: str) -> None:
    with pytest.raises(ValueError, match="invalid memory size"):
        parse_memory_size(text)


# --- MemoryConfig and EvictionPolicy ----------------------------------------------


def test_memory_config_defaults_match_redis() -> None:
    config = MemoryConfig()
    assert (config.maxmemory, config.policy, config.samples) == (0, "noeviction", 5)
    assert (config.lfu_log_factor, config.lfu_decay_time) == (10, 1)
    assert not config.limited
    assert MemoryConfig(maxmemory=1).limited


def test_memory_config_accepts_policy_names() -> None:
    config = MemoryConfig(policy="allkeys-lfu")  # type: ignore[arg-type]
    assert config.policy is EvictionPolicy.ALLKEYS_LFU


@pytest.mark.parametrize(
    "kwargs",
    [
        {"maxmemory": -1}, {"samples": 0}, {"samples": 65}, {"lfu_log_factor": -1},
        {"lfu_decay_time": -1},
    ],
)
def test_memory_config_validation(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        MemoryConfig(**kwargs)  # type: ignore[arg-type]


def test_memory_config_rejects_unknown_policy() -> None:
    with pytest.raises(ValueError):
        MemoryConfig(policy="allkeys-mru")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("policy", "lfu", "lru", "random_", "volatile"),
    [
        ("noeviction", False, False, False, False),
        ("allkeys-lru", False, True, False, False),
        ("allkeys-lfu", True, False, False, False),
        ("allkeys-random", False, False, True, False),
        ("volatile-lru", False, True, False, True),
        ("volatile-lfu", True, False, False, True),
        ("volatile-random", False, False, True, True),
        ("volatile-ttl", False, False, False, True),
    ],
)
def test_policy_properties(
    policy: str, lfu: bool, lru: bool, random_: bool, volatile: bool
) -> None:
    value = EvictionPolicy(policy)
    assert (value.is_lfu, value.is_lru, value.is_random, value.volatile_only) == (
        lfu, lru, random_, volatile,
    )


def test_there_are_eight_policies() -> None:
    assert len(EvictionPolicy) == 8


# --- LFU counter ----------------------------------------------------------------------


def test_lfu_decay() -> None:
    assert lfu_decayed(10, 0, 59_999, 1) == 10  # same minute
    assert lfu_decayed(10, 0, 3 * MINUTE, 1) == 7
    assert lfu_decayed(10, 0, 3 * MINUTE, 2) == 9  # one full 2-minute period
    assert lfu_decayed(10, 0, 100 * MINUTE, 1) == 0
    assert lfu_decayed(10, 0, 100 * MINUTE, 0) == 10  # decay disabled
    assert lfu_decayed(10, 5 * MINUTE, 0, 1) == 10  # clock went backwards


def test_lfu_increment_is_certain_for_new_keys() -> None:
    assert lfu_incremented(LFU_INIT_VAL, 10, 0.999999) == LFU_INIT_VAL + 1
    assert lfu_incremented(0, 10, 0.999999) == 1


def test_lfu_increment_probability_shrinks() -> None:
    # At counter 6 with log factor 10 the probability is 1 / (1 * 10 + 1).
    assert lfu_incremented(6, 10, 0.09) == 7
    assert lfu_incremented(6, 10, 0.091) == 6
    assert lfu_incremented(6, 0, 0.999) == 7  # factor 0: always increments


def test_lfu_counter_saturates() -> None:
    assert lfu_incremented(LFU_COUNTER_MAX, 0, 0.0) == LFU_COUNTER_MAX


# --- EvictionPool -------------------------------------------------------------------


def test_pool_returns_best_candidates_first() -> None:
    pool = EvictionPool(size=3)
    for score, key in [(5, "a"), (1, "b"), (9, "c"), (7, "d")]:
        pool.offer(score, key)
    assert pool.keys() == ["a", "d", "c"]  # "b" was pushed out
    pool.offer(0, "e")  # worse than everything in a full pool
    assert len(pool) == 3
    assert [pool.pop_best(), pool.pop_best(), pool.pop_best(), pool.pop_best()] == [
        "c", "d", "a", None,
    ]


def test_pool_refreshes_duplicate_keys() -> None:
    pool = EvictionPool()
    pool.offer(1, "a")
    pool.offer(8, "a")
    assert pool.keys() == ["a"]
    assert pool.pop_best() == "a"


def test_pool_default_size_and_clear() -> None:
    pool = EvictionPool()
    for score in range(100):
        pool.offer(score, f"k{score}")
    assert len(pool) == EVICTION_POOL_SIZE
    pool.clear()
    assert pool.pop_best() is None
    with pytest.raises(ValueError):
        EvictionPool(size=0)


# --- size estimates -------------------------------------------------------------------


def test_estimate_size_of_strings_is_exact() -> None:
    for value in ["", "abc", "é" * 10, "\U0001f600"]:
        assert estimate_size(value) == sys.getsizeof(value)


def test_estimate_size_of_small_containers_is_exact() -> None:
    fields = {"a": "1", "bb": "22"}
    assert estimate_size(fields) == sys.getsizeof(fields) + sum(
        sys.getsizeof(item) for pair in fields.items() for item in pair
    )
    items = deque(["x", "yy", "zzz"])
    assert estimate_size(items) == sys.getsizeof(items) + sum(map(sys.getsizeof, items))
    members = {"m1", "m2"}
    assert estimate_size(members) == sys.getsizeof(members) + sum(map(sys.getsizeof, members))


def test_estimate_size_of_large_containers_samples() -> None:
    uniform = deque(f"element-{i:05d}" for i in range(1000))
    exact = sys.getsizeof(uniform) + sum(map(sys.getsizeof, uniform))
    assert estimate_size(uniform) == exact
    # Only the first SIZE_SAMPLES elements are measured: a big tail is not seen.
    skewed = deque(["s"] * SIZE_SAMPLES + ["x" * 1000] * 100)
    assert estimate_size(skewed) < sys.getsizeof(skewed) + sum(map(sys.getsizeof, skewed))


# --- storage: memory accounting ----------------------------------------------------


def test_sizes_are_not_maintained_without_limit(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock)
    storage.set("k", "value")
    assert not storage._sizing
    assert storage._meta["k"].size == 0
    # used_memory and memory_usage are computed on demand instead.
    expected = sys.getsizeof("k") + sys.getsizeof("value") + PER_KEY_OVERHEAD
    assert storage.memory_usage("k") == expected
    assert storage.used_memory == expected


def test_enabling_a_limit_measures_existing_keys(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock)
    storage.set("a", "1")
    storage.set("b", "2", clock.time_ms() + 1000)
    storage.set("h", {"f": "v"})
    unmeasured = storage.used_memory
    storage.memory_config = UNLIMITED
    assert storage._sizing
    assert storage.used_memory == unmeasured
    assert_consistent(storage)


def test_memory_usage_includes_expiry_overhead(clock: ManualClock) -> None:
    storage = make_storage(clock)
    storage.set("k", "v")
    plain = storage.memory_usage("k")
    assert plain is not None
    storage.set_expiry("k", clock.time_ms() + 1000)
    assert storage.memory_usage("k") == plain + PER_EXPIRY_OVERHEAD
    assert storage.memory_usage("missing") is None


def test_used_memory_follows_every_change(clock: ManualClock) -> None:
    storage = make_storage(clock)
    storage.set("s", "v")
    storage.set("s", "a much longer value than before")
    storage.set("h", {"f": "v"})
    fields = storage.get("h")
    assert isinstance(fields, dict)
    fields.update({f"f{i}": "x" * i for i in range(40)})
    storage.modified("h")
    storage.set("e", "v", clock.time_ms() + 500)
    storage.set_expiry("s", clock.time_ms() + 10_000)
    storage.clear_expiry("s")
    assert_consistent(storage)
    clock.advance(milliseconds=600)
    assert storage.remove_expired() == 1
    storage.delete("s")
    assert_consistent(storage)
    fields.clear()
    storage.modified("h")  # deletes the emptied hash
    assert storage.used_memory == 0
    assert_consistent(storage)


def test_clear_resets_accounting(clock: ManualClock) -> None:
    storage = make_storage(clock)
    for i in range(10):
        storage.set(f"k{i}", "v", clock.time_ms() + 1000 if i % 2 else None)
    storage.clear()
    assert storage.used_memory == 0
    assert_consistent(storage)


def test_random_operations_keep_bookkeeping_consistent(clock: ManualClock) -> None:
    rng = random.Random(7)
    storage = make_storage(clock)
    for _ in range(3000):
        key = f"k{rng.randrange(40)}"
        action = rng.randrange(7)
        if action == 0:
            storage.set(key, "v" * rng.randrange(20))
        elif action == 1:
            storage.set(key, "v", clock.time_ms() + rng.randrange(1, 50))
        elif action == 2:
            storage.delete(key)
        elif action == 3:
            storage.set_expiry(key, clock.time_ms() + rng.randrange(1, 50))
        elif action == 4:
            storage.clear_expiry(key)
        elif action == 5:
            storage.set(key, {str(i) for i in range(rng.randrange(1, 30))}, keep_ttl=True)
        else:
            clock.advance(milliseconds=rng.randrange(10))
            storage.remove_expired()
        if rng.random() < 0.05:
            assert_consistent(storage)
    assert_consistent(storage)


def test_memory_config_setter_type_check(clock: ManualClock) -> None:
    with pytest.raises(TypeError):
        InMemoryStorage(clock).memory_config = "allkeys-lru"  # type: ignore[assignment]


# --- storage: access tracking ---------------------------------------------------------


def test_get_and_touch_count_as_access_but_peek_does_not(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock)
    storage.set("k", "v")
    clock.advance(seconds=10)
    assert storage.idle_time("k") == 10_000
    storage.peek("k")
    storage.exists("k")
    storage.get_expiry("k")
    assert storage.idle_time("k") == 10_000
    storage.get("k")
    assert storage.idle_time("k") == 0
    clock.advance(seconds=3)
    assert storage.touch("k") is True
    assert storage.idle_time("k") == 0
    assert storage.touch("missing") is False
    assert storage.idle_time("missing") is None


def test_overwrite_keeps_access_data_unless_touched(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock)
    storage.set("k", "v")
    clock.advance(seconds=5)
    storage.set("k", "w")
    assert storage.idle_time("k") == 5000
    storage.set("k", "x", touch=True)
    assert storage.idle_time("k") == 0
    storage.delete("k")
    clock.advance(seconds=5)
    storage.set("k", "new")  # a new key starts fresh
    assert storage.idle_time("k") == 0


def test_lfu_counter_tracks_accesses_and_decays(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-lfu")
    storage.set("k", "v")
    assert storage.access_frequency("k") == LFU_INIT_VAL
    storage.get("k")  # certain at the initial value
    assert storage.access_frequency("k") == LFU_INIT_VAL + 1
    assert storage.access_frequency("k") == LFU_INIT_VAL + 1  # reading it is no access
    clock.advance(seconds=180)
    assert storage.access_frequency("k") == LFU_INIT_VAL - 2
    assert storage.access_frequency("missing") is None


def test_lfu_counter_is_frozen_under_other_policies(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-lru")
    storage.set("k", "v")
    for _ in range(5):
        storage.get("k")
    assert storage.access_frequency("k") == LFU_INIT_VAL


# --- storage: eviction candidates ----------------------------------------------------


def test_noeviction_and_empty_storage_have_no_candidate(clock: ManualClock) -> None:
    assert make_storage(clock, "allkeys-lru").eviction_candidate() is None
    storage = make_storage(clock, "noeviction")
    storage.set("k", "v")
    assert storage.eviction_candidate() is None


@pytest.mark.parametrize(
    "policy", ["volatile-lru", "volatile-lfu", "volatile-random", "volatile-ttl"]
)
def test_volatile_policies_ignore_persistent_keys(clock: ManualClock, policy: str) -> None:
    storage = make_storage(clock, policy)
    for i in range(5):
        storage.set(f"p{i}", "v")
    assert storage.eviction_candidate() is None
    storage.set("v", "v", clock.time_ms() + 10_000)
    for _ in range(10):
        assert storage.eviction_candidate() == "v"


def test_lru_picks_the_least_recently_used_key(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-lru")
    for i in range(10):
        storage.set(f"k{i}", "v")
        clock.advance(seconds=1)
    storage.get("k0")
    assert storage.eviction_candidate() == "k1"


def test_lfu_picks_the_least_frequently_used_key(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-lfu", lfu_log_factor=0)
    for i in range(5):
        storage.set(f"k{i}", "v")
        for _ in range(i + 1):
            storage.get(f"k{i}")
    storage.get("k0")
    storage.get("k0")
    assert storage.eviction_candidate() == "k1"


def test_ttl_picks_the_soonest_expiry(clock: ManualClock) -> None:
    storage = make_storage(clock, "volatile-ttl")
    now = clock.time_ms()
    for i, delay in enumerate([500, 100, 900, 300]):
        storage.set(f"k{i}", "v", now + delay)
    assert storage.eviction_candidate() == "k1"


def test_random_policies_pick_eligible_keys(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-random")
    for i in range(20):
        storage.set(f"k{i}", "v")
    picked = {storage.eviction_candidate() for _ in range(200)}
    assert len(picked) > 10
    assert picked <= set(storage.keys())


def test_pool_skips_keys_deleted_since_they_were_sampled(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-lru")
    for i in range(3):
        storage.set(f"k{i}", "v")
        clock.advance(seconds=1)
    assert storage.eviction_candidate() == "k0"
    storage.delete("k0")  # k1 and k2 are still in the pool
    storage.delete("k1")
    assert storage.eviction_candidate() == "k2"


def test_sampling_approximates_lru(clock: ManualClock) -> None:
    """With 5 samples, evicted keys are mostly (not always) among the oldest."""
    storage = make_storage(clock, "allkeys-lru", samples=5, seed=3)
    for i in range(1000):
        storage.set(f"k{i:04d}", "v")
        clock.advance(milliseconds=10)
    evicted = []
    for _ in range(200):
        key = storage.eviction_candidate()
        assert key is not None
        evicted.append(int(key[1:]))
        storage.delete(key)
    assert sum(evicted) / len(evicted) < 300  # exact LRU would average 99.5
    assert max(evicted) > 200  # but it is an approximation


def test_policy_change_clears_the_pool(clock: ManualClock) -> None:
    storage = make_storage(clock, "allkeys-lru")
    storage.set("a", "v")
    storage.eviction_candidate()
    storage.memory_config = MemoryConfig(maxmemory=1, policy=EvictionPolicy.ALLKEYS_LFU)
    assert len(storage._pool) == 0
