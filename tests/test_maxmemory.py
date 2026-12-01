"""The memory limit end to end: eviction, OOM errors, persistence, OBJECT and the CLI."""

from __future__ import annotations

import random
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from minikv import Database
from minikv.client import MiniKVClient
from minikv.clock import ManualClock
from minikv.commands.introspection import LFU_NOT_SELECTED, LFU_SELECTED, OBJECT_HELP
from minikv.errors import CommandError, OutOfMemoryError, ReplyError, WrongArityError
from minikv.persistence import PersistenceConfig, PersistenceManager
from minikv.storage import EvictionPolicy, InMemoryStorage, MemoryConfig
from minikv.storage.memory import PER_KEY_OVERHEAD
from minikv.cli.app import build_parser
from tests.helpers import ServerThread, free_port, spawn_minikv, stop_process, wait_for
from tests.test_eviction import assert_consistent

OOM_MESSAGE = "OOM command not allowed when used memory > 'maxmemory'."


def make_db(
    clock: ManualClock,
    maxmemory: int = 0,
    policy: str = "noeviction",
    *,
    samples: int = 64,
    **config: int,
) -> Database:
    memory = MemoryConfig(
        maxmemory=maxmemory, policy=EvictionPolicy(policy), samples=samples, **config
    )
    return Database(InMemoryStorage(clock, memory=memory, rng=random.Random(1)))


def fill(db: Database, count: int, prefix: str = "k") -> None:
    for i in range(count):
        db.execute("SET", f"{prefix}{i}", "x" * 50)


def limit(db: Database, maxmemory: int, policy: str = "noeviction", **config: int) -> None:
    """Set a memory limit on a database that was filled without one."""
    config.setdefault("samples", 64)
    db.memory_config = MemoryConfig(maxmemory=maxmemory, policy=EvictionPolicy(policy), **config)


# --- configuration -----------------------------------------------------------------------


def test_default_database_has_no_limit(db: Database) -> None:
    assert db.memory_config == MemoryConfig()
    fill(db, 100)
    assert db.evicted_keys == 0
    assert db.used_memory > 0


def test_memory_argument_configures_a_given_storage(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock)
    memory = MemoryConfig(maxmemory=1000, policy=EvictionPolicy.ALLKEYS_LRU)
    Database(storage, memory=memory)
    assert storage.memory_config is memory
    assert Database(memory=memory).memory_config is memory


# --- noeviction ----------------------------------------------------------------------------


def test_noeviction_refuses_denyoom_commands(clock: ManualClock) -> None:
    db = make_db(clock)
    fill(db, 30)
    limit(db, 2000)
    assert db.used_memory > 2000
    for command in (
        ["SET", "new", "v"], ["INCR", "n"], ["DECRBY", "n", "2"], ["HSET", "h", "f", "v"],
        ["HINCRBY", "h", "f", "1"], ["LPUSH", "l", "a"], ["RPUSH", "l", "a"], ["SADD", "s", "a"],
        ["SET", "k0", "v", "NX", "XX"],  # OOM comes before the syntax check, as in Redis
    ):
        with pytest.raises(OutOfMemoryError) as info:
            db.execute(*command)
        assert str(info.value) == OOM_MESSAGE
    # Commands that cannot grow memory still work.
    assert db.execute("GET", "k0") == "x" * 50
    assert db.execute("EXPIRE", "k1", "100") == 1
    assert db.execute("LPOP", "nolist") is None
    assert db.evicted_keys == 0


def test_arity_and_unknown_command_errors_come_before_oom(clock: ManualClock) -> None:
    db = make_db(clock, 1)
    db.execute("SET", "seed", "v")  # allowed: the dataset was empty
    with pytest.raises(WrongArityError):
        db.execute("SET", "x")
    with pytest.raises(CommandError, match="unknown command"):
        db.execute("NOSUCH")
    with pytest.raises(OutOfMemoryError):
        db.execute("SET", "x", "1")


def test_noeviction_allows_the_write_that_crosses_the_limit(clock: ManualClock) -> None:
    """The limit is checked before a command, so one write may overshoot it (as in Redis)."""
    db = make_db(clock, 2000)
    written = 0
    with pytest.raises(OutOfMemoryError):
        while True:
            db.execute("SET", f"k{written}", "x" * 50)
            written += 1
    assert db.used_memory > 2000
    assert db.used_memory - db.storage.memory_usage("k0") <= 2000  # type: ignore[operator]
    assert db.execute("DBSIZE") == written


def test_freeing_memory_allows_writes_again(clock: ManualClock) -> None:
    db = make_db(clock)
    fill(db, 30)
    limit(db, 2000)
    with pytest.raises(OutOfMemoryError):
        db.execute("SET", "new", "v")
    db.execute("FLUSHDB")
    assert db.execute("SET", "new", "v").value == "OK"  # type: ignore[union-attr]


# --- eviction ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "policy", ["allkeys-lru", "allkeys-lfu", "allkeys-random", "volatile-lru", "volatile-lfu",
               "volatile-random", "volatile-ttl"],
)
def test_every_policy_keeps_memory_under_the_limit(clock: ManualClock, policy: str) -> None:
    db = make_db(clock, 20_000, policy, samples=5)
    for i in range(1000):
        db.execute("SET", f"k{i}", "x" * 50, "EX", str(1000 + i))
        clock.advance(milliseconds=10)
    keys = db.execute("DBSIZE")  # enforces the limit before running
    assert db.used_memory <= 20_000
    assert isinstance(keys, int) and 0 < keys < 1000
    assert db.evicted_keys == 1000 - keys


def test_eviction_happens_before_the_command(clock: ManualClock) -> None:
    db = make_db(clock)
    fill(db, 20)
    limit(db, 1500, "allkeys-lru")
    assert db.used_memory > 1500
    db.execute("GET", "k0")  # even a read command enforces the limit first
    assert db.used_memory <= 1500
    assert db.evicted_keys > 0


def test_lru_evicts_least_recently_used(clock: ManualClock) -> None:
    db = make_db(clock, 0, "allkeys-lru")
    fill(db, 10)
    clock.advance(seconds=1)
    db.execute("GET", "k0")
    db.execute("GET", "k1")
    limit(db, db.used_memory - 1, "allkeys-lru")  # one key has to go
    db.execute("PING")
    assert db.execute("EXISTS", "k0", "k1") == 2
    assert db.execute("DBSIZE") == 9


def test_lfu_keeps_frequently_used_keys(clock: ManualClock) -> None:
    db = make_db(clock, 0, "allkeys-lfu", lfu_log_factor=0)
    for i in range(50):
        db.execute("SET", f"k{i}", "x" * 50)
        if i % 10 == 0:
            for _ in range(5):
                db.execute("GET", f"k{i}")
    limit(db, db.used_memory // 4, "allkeys-lfu", lfu_log_factor=0)
    db.execute("PING")
    assert db.execute("EXISTS", "k0", "k10", "k20", "k30", "k40") == 5


def test_volatile_ttl_evicts_soonest_expiry_first(clock: ManualClock) -> None:
    db = make_db(clock, 0, "volatile-ttl")
    db.execute("SET", "persistent", "v")
    for i, seconds in enumerate([50, 10, 40, 20, 30]):
        db.execute("SET", f"k{i}", "v", "EX", str(seconds))
    size = db.storage.memory_usage("k0")
    assert size is not None
    limit(db, db.used_memory - 2 * size, "volatile-ttl")
    db.execute("PING")
    assert sorted(db.execute("KEYS", "*")) == ["k0", "k2", "k4", "persistent"]  # type: ignore[type-var]


def test_volatile_policy_runs_out_of_candidates(clock: ManualClock) -> None:
    db = make_db(clock)
    fill(db, 20)  # no expiry: nothing may be evicted
    db.execute("SET", "temp", "v", "EX", "100")
    limit(db, 1000, "volatile-lru")
    with pytest.raises(OutOfMemoryError):
        db.execute("SET", "more", "v")
    assert db.execute("EXISTS", "temp") == 0  # the only volatile key was evicted first
    assert db.execute("DBSIZE") == 20


def test_evictions_reach_write_listeners_as_del(clock: ManualClock) -> None:
    db = make_db(clock)
    for i in range(5):
        db.execute("SET", f"k{i}", "x" * 50)
        clock.advance(seconds=1)
    logged: list[list[list[str]]] = []
    db.add_write_listener(logged.append)
    limit(db, db.used_memory - 1, "allkeys-lru")
    db.execute("SET", "k0", "y" * 50)
    assert logged[0] == [["DEL", "k0"]]  # evicted first (least recently used)...
    assert logged[1] == [["SET", "k0", "y" * 50]]  # ...then the command itself


def test_rejected_command_still_logs_evictions(clock: ManualClock) -> None:
    db = make_db(clock, 0, "volatile-lru")
    fill(db, 5)
    db.execute("SET", "t", "v", "EX", "100")
    logged: list[list[list[str]]] = []
    db.add_write_listener(logged.append)
    limit(db, 10, "volatile-lru")
    with pytest.raises(OutOfMemoryError):
        db.execute("SET", "x", "v")
    assert logged == [[["DEL", "t"]]]


def test_no_eviction_or_oom_while_loading(clock: ManualClock) -> None:
    db = make_db(clock, 1000, "noeviction")
    with db.loading():
        fill(db, 30)
    assert db.execute("DBSIZE") == 30
    with pytest.raises(OutOfMemoryError):
        db.execute("SET", "after", "v")

    lru = make_db(clock, 1000, "allkeys-lru")
    with lru.loading():
        fill(lru, 30)
        assert lru.evicted_keys == 0
    lru.execute("PING")
    assert lru.used_memory <= 1000


def test_aof_replay_matches_memory_after_evictions(tmp_path: Path, clock: ManualClock) -> None:
    config = PersistenceConfig(directory=tmp_path, save_rules=(), aof_enabled=True)
    db = make_db(clock, 10_000, "allkeys-lru", samples=5)
    manager = PersistenceManager(db, config)
    manager.load()
    manager.start()
    for i in range(300):
        db.execute("SET", f"k{i}", "x" * 40)
        if i % 3 == 0:
            db.execute("GET", f"k{i // 2}")
    assert db.evicted_keys > 0
    expected = sorted(db.execute("KEYS", "*"))  # type: ignore[type-var]
    manager.close(final_save=False)

    replayed = Database(clock=clock)  # no limit: the log alone must reproduce the dataset
    manager2 = PersistenceManager(replayed, config)
    manager2.load()
    assert sorted(replayed.execute("KEYS", "*")) == expected  # type: ignore[type-var]
    manager2.close(final_save=False)


def test_loading_ignores_the_limit_until_the_first_command(
    tmp_path: Path, clock: ManualClock
) -> None:
    config = PersistenceConfig(directory=tmp_path, save_rules=(), aof_enabled=True)
    writer = Database(clock=clock)
    manager = PersistenceManager(writer, config)
    manager.load()
    manager.start()
    fill(writer, 50)
    manager.close(final_save=False)

    db = make_db(clock, 1500, "allkeys-lru")
    loader = PersistenceManager(db, config)
    loader.load()
    assert db.execute("DBSIZE") == 50 - db.evicted_keys
    assert db.used_memory <= 1500  # DBSIZE itself enforced the limit
    loader.close(final_save=False)


def test_snapshot_over_the_limit_loads_fully(tmp_path: Path, clock: ManualClock) -> None:
    config = PersistenceConfig(directory=tmp_path, save_rules=())
    writer = Database(clock=clock)
    manager = PersistenceManager(writer, config)
    manager.load()
    manager.start()
    fill(writer, 50)
    writer.execute("SAVE")
    manager.close(final_save=False)

    db = make_db(clock, 1500, "allkeys-lru")
    loader = PersistenceManager(db, config)
    assert loader.load() == "snapshot"
    assert len(db.storage) == 50 and db.evicted_keys == 0  # restored completely
    assert db.used_memory > 1500
    db.execute("PING")
    assert db.used_memory <= 1500 and db.evicted_keys > 0
    loader.close(final_save=False)


def test_restart_with_a_smaller_limit_keeps_aof_and_memory_in_sync(
    tmp_path: Path, clock: ManualClock
) -> None:
    """Restarting over the limit evicts on the first command and logs the evictions."""
    config = PersistenceConfig(directory=tmp_path, save_rules=(), aof_enabled=True)
    writer = Database(clock=clock)
    manager = PersistenceManager(writer, config)
    manager.load()
    manager.start()
    fill(writer, 60)
    manager.close(final_save=False)

    limited = make_db(clock, 2000, "allkeys-random")
    manager = PersistenceManager(limited, config)
    manager.load()
    manager.start()
    limited.execute("SET", "after-restart", "v")
    survivors = sorted(limited.execute("KEYS", "*"))  # type: ignore[type-var]
    assert 0 < len(survivors) < 61
    manager.close(final_save=False)

    replayed = Database(clock=clock)
    manager = PersistenceManager(replayed, config)
    manager.load()
    assert sorted(replayed.execute("KEYS", "*")) == survivors  # type: ignore[type-var]
    manager.close(final_save=False)


def test_group_commit_persists_evictions_and_writes(
    tmp_path: Path, server_factory: Callable[..., ServerThread]
) -> None:
    """Under appendfsync always + group commit, acknowledged state survives a restart."""
    config = PersistenceConfig(
        directory=tmp_path, save_rules=(), aof_enabled=True, aof_fsync="always"
    )
    db = Database(memory=MemoryConfig(maxmemory=30_000, policy=EvictionPolicy.ALLKEYS_LRU))
    running = server_factory(db, persistence=PersistenceManager(db, config))
    client = MiniKVClient(port=running.port)
    for start in range(0, 1000, 100):  # pipelined batches: many writes per group commit
        replies = client.pipeline(
            [["SET", f"key:{i}", "x" * 60] for i in range(start, start + 100)]
        )
        assert all(getattr(reply, "value", None) == "OK" for reply in replies)
    client.execute("HSET", "hash", "f", "v")
    expected = sorted(client.execute("KEYS", "*"))  # type: ignore[arg-type]
    assert db.evicted_keys > 0 and running.server.group_commits > 0
    client.close()
    running.stop()

    replayed = Database()
    manager = PersistenceManager(replayed, config)
    manager.load()
    assert sorted(replayed.execute("KEYS", "*")) == expected  # type: ignore[type-var]
    manager.close(final_save=False)


# --- accounting through commands -------------------------------------------------------


def test_accounting_follows_commands_on_every_type(clock: ManualClock) -> None:
    db = make_db(clock, 10**12)  # sizes tracked, never evicts
    storage = db.storage
    assert isinstance(storage, InMemoryStorage)
    steps = [
        ["SET", "s", "short"], ["SET", "s", "a much longer value " * 10], ["SET", "s", "x"],
        ["SET", "t", "v", "EX", "100"], ["INCR", "n"], ["INCRBY", "n", "1000000"],
        ["HSET", "h", *[f"f{i}" if j == 0 else "v" * i for i in range(30) for j in (0, 1)]],
        ["HDEL", "h", "f1", "f2"], ["HINCRBY", "h", "count", "5"],
        ["RPUSH", "l", *[f"item-{i}" for i in range(40)]], ["LPUSH", "l", "head"],
        ["LPOP", "l", "10"], ["RPOP", "l"],
        ["SADD", "set", *[f"m{i}" for i in range(25)]], ["SREM", "set", "m1", "m2", "m3"],
        ["EXPIRE", "h", "50"], ["PERSIST", "h"], ["PEXPIRE", "set", "500"], ["DEL", "s"],
        ["HDEL", "h", *[f"f{i}" for i in range(30)], "count"],  # empties and deletes the hash
        ["RPOP", "l", "100"], ["SREM", "set", *[f"m{i}" for i in range(25)]],
        ["SET", "t", "overwritten without TTL"],
    ]
    for step in steps:
        db.execute(*step)
        assert_consistent(storage)
    assert db.execute("EXISTS", "h", "l", "set") == 0
    clock.advance(seconds=200)
    db.execute("PING")  # active expiry
    assert_consistent(storage)
    db.execute("FLUSHDB")
    assert db.used_memory == 0
    assert_consistent(storage)


def test_failed_and_large_commands_keep_accounting_correct(clock: ManualClock) -> None:
    db = make_db(clock, 10**12)
    storage = db.storage
    assert isinstance(storage, InMemoryStorage)
    db.execute("SET", "s", "text")
    db.execute("HSET", "h", "f", "9223372036854775807")
    db.execute("RPUSH", "l", *[f"element-{i}" for i in range(10_000)])
    db.execute("HSET", "big", *[x for i in range(5_000) for x in (f"field{i}", "v" * 20)])
    assert_consistent(storage)
    before = db.used_memory
    for command in (
        ["LPUSH", "s", "a"], ["HSET", "l", "f", "v"], ["SADD", "h", "m"], ["INCR", "s"],
        ["HINCRBY", "h", "f", "1"], ["SET", "s", "v", "NX", "XX"], ["SET", "s"],
        ["LPOP", "l", "-1"], ["EXPIRE", "s", "x"], ["NOSUCH", "s"],
    ):
        with pytest.raises(CommandError):
            db.execute(*command)
    assert db.used_memory == before
    assert_consistent(storage)
    # A command refused with OOM changes nothing either.
    limit(db, 1, "noeviction")
    with pytest.raises(OutOfMemoryError):
        db.execute("RPUSH", "l", *["x" * 100] * 1000)
    assert db.used_memory == before
    assert_consistent(storage)


def test_big_container_estimate_is_close_to_exact(clock: ManualClock) -> None:
    db = make_db(clock, 10**12)
    db.execute("RPUSH", "l", *[f"element-{i:06d}" for i in range(20_000)])
    items = db.storage.peek("l")
    assert items is not None
    exact = sys.getsizeof(items) + sum(sys.getsizeof(item) for item in items)
    estimate = db.storage.memory_usage("l")
    assert estimate is not None
    assert 0.98 < (estimate - PER_KEY_OVERHEAD - sys.getsizeof("l")) / exact < 1.02


# --- OBJECT ----------------------------------------------------------------------------


def test_object_freq_under_lfu(clock: ManualClock) -> None:
    db = make_db(clock, 0, "allkeys-lfu")
    db.execute("SET", "k", "v")
    assert db.execute("OBJECT", "FREQ", "k") == 5
    db.execute("GET", "k")
    assert db.execute("object", "freq", "k") == 6
    assert db.execute("OBJECT", "FREQ", "missing") is None
    with pytest.raises(CommandError) as info:
        db.execute("OBJECT", "IDLETIME", "k")
    assert info.value.message == LFU_SELECTED
    assert db.execute("OBJECT", "IDLETIME", "missing") is None


def test_object_idletime_without_lfu(clock: ManualClock, db: Database) -> None:
    db.execute("SET", "k", "v")
    clock.advance(milliseconds=5_999)
    assert db.execute("OBJECT", "IDLETIME", "k") == 5
    assert db.execute("OBJECT", "IDLETIME", "k") == 5  # OBJECT itself is no access
    db.execute("GET", "k")
    assert db.execute("OBJECT", "IDLETIME", "k") == 0
    assert db.execute("OBJECT", "FREQ", "missing") is None  # missing key before policy check
    with pytest.raises(CommandError) as info:
        db.execute("OBJECT", "FREQ", "k")
    assert info.value.message == LFU_NOT_SELECTED


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["OBJECT"], "wrong number of arguments for 'object' command"),
        (["OBJECT", "FREQ"], "wrong number of arguments for 'object|freq' command"),
        (["OBJECT", "freq", "k", "x"], "wrong number of arguments for 'object|freq' command"),
        (["OBJECT", "IDLETIME"], "wrong number of arguments for 'object|idletime' command"),
        (["OBJECT", "HELP", "x"], "wrong number of arguments for 'object|help' command"),
        (["OBJECT", "foo"], "unknown subcommand 'foo'. Try OBJECT HELP."),
        (["OBJECT", "Encoding", "k"], "unknown subcommand 'Encoding'. Try OBJECT HELP."),
    ],
)
def test_object_errors(db: Database, command: list[str], message: str) -> None:
    with pytest.raises(CommandError) as info:
        db.execute(*command)
    assert info.value.message == message


def test_object_help(db: Database) -> None:
    assert db.execute("OBJECT", "HELP") == OBJECT_HELP


# --- which commands count as an access (verified against Redis 7.0) -------------------------

SETUP: dict[str, list[list[str]]] = {
    "str": [["SET", "k", "abc"]],
    "num": [["SET", "k", "1000"]],
    "ttl": [["SET", "k", "abc", "EX", "100"]],
    "hash": [["HSET", "k", "a", "1", "b", "2"]],
    "list": [["RPUSH", "k", "a", "b", "c"]],
    "set": [["SADD", "k", "a", "b", "c"]],
}

TOUCHING = [
    ("str", ["GET", "k"]), ("str", ["SET", "k", "v"]), ("str", ["SET", "k", "v", "NX"]),
    ("str", ["SET", "k", "v", "XX"]), ("ttl", ["SET", "k", "v", "KEEPTTL"]),
    ("str", ["SET", "k", "v", "EX", "10"]), ("str", ["EXPIRE", "k", "100"]),
    ("ttl", ["EXPIRE", "k", "100", "NX"]), ("str", ["PEXPIRE", "k", "100000"]),
    ("str", ["EXPIREAT", "k", "9999999999"]), ("ttl", ["PERSIST", "k"]), ("str", ["PERSIST", "k"]),
    ("num", ["INCR", "k"]), ("num", ["INCRBY", "k", "2"]), ("num", ["DECR", "k"]),
    ("num", ["DECRBY", "k", "2"]), ("hash", ["HSET", "k", "a", "9"]),
    ("hash", ["HSET", "k", "z", "9"]), ("hash", ["HGET", "k", "a"]), ("hash", ["HMGET", "k", "a"]),
    ("hash", ["HDEL", "k", "a"]), ("hash", ["HDEL", "k", "zz"]), ("hash", ["HGETALL", "k"]),
    ("hash", ["HEXISTS", "k", "a"]), ("hash", ["HLEN", "k"]), ("hash", ["HKEYS", "k"]),
    ("hash", ["HVALS", "k"]), ("hash", ["HINCRBY", "k", "a", "1"]), ("list", ["LPUSH", "k", "x"]),
    ("list", ["RPUSH", "k", "x"]), ("list", ["LPOP", "k"]), ("list", ["RPOP", "k"]),
    ("list", ["LPOP", "k", "0"]), ("list", ["LRANGE", "k", "0", "-1"]), ("list", ["LLEN", "k"]),
    ("list", ["LINDEX", "k", "0"]), ("set", ["SADD", "k", "x"]), ("set", ["SADD", "k", "a"]),
    ("set", ["SREM", "k", "a"]), ("set", ["SREM", "k", "zz"]), ("set", ["SMEMBERS", "k"]),
    ("set", ["SISMEMBER", "k", "a"]), ("set", ["SCARD", "k"]), ("set", ["SINTER", "k"]),
    ("set", ["SUNION", "k"]), ("set", ["SDIFF", "k"]),
    # The key is looked up before the type or argument check fails:
    ("hash", ["GET", "k"]), ("str", ["HGET", "k", "a"]), ("str", ["LINDEX", "k", "x"]),
    ("list", ["LINDEX", "k", "x"]),
]

NOT_TOUCHING = [
    ("str", ["EXISTS", "k"]), ("str", ["TYPE", "k"]), ("ttl", ["TTL", "k"]), ("ttl", ["PTTL", "k"]),
    ("ttl", ["EXPIRETIME", "k"]), ("ttl", ["PEXPIRETIME", "k"]), ("str", ["KEYS", "*"]),
    ("str", ["DBSIZE"]), ("str", ["OBJECT", "FREQ", "k"]),
    # Arguments are checked before the key is looked up:
    ("num", ["INCRBY", "k", "x"]), ("hash", ["HINCRBY", "k", "a", "x"]),
    ("str", ["SET", "k", "v", "NX", "XX"]), ("str", ["EXPIRE", "k", "x"]),
]

ACCESS_CASES = [(*case, 6) for case in TOUCHING] + [(*case, 5) for case in NOT_TOUCHING]
"""``(setup, command, OBJECT FREQ afterwards)``: a new key has counter 5 and its first
access raises it to 6 with certainty, so the counter shows whether a command touched it."""


def run_access_case(execute: Callable[..., Any], setup: str, command: Sequence[str]) -> list[Any]:
    """Run one access case and return the replies, with errors as strings."""
    replies: list[Any] = []
    for step in [*SETUP[setup], list(command), ["OBJECT", "FREQ", "k"]]:
        try:
            replies.append(execute(*step))
        except (CommandError, ReplyError) as exc:
            replies.append(str(exc))
    return replies


@pytest.mark.parametrize(("setup", "command", "frequency"), ACCESS_CASES)
def test_access_semantics_match_redis(
    clock: ManualClock, setup: str, command: list[str], frequency: int
) -> None:
    db = make_db(clock, 0, "allkeys-lfu")
    assert run_access_case(db.execute, setup, command)[-1] == frequency


@pytest.mark.parametrize(
    "command",
    [["SET", "n", "v"], ["INCR", "n"], ["HSET", "n", "a", "1"], ["LPUSH", "n", "a"],
     ["SADD", "n", "a"], ["HINCRBY", "n", "a", "1"], ["SET", "n", "v", "PX", "100000"]],
)
def test_new_keys_start_with_initial_counter(clock: ManualClock, command: list[str]) -> None:
    db = make_db(clock, 0, "allkeys-lfu")
    db.execute(*command)
    assert db.execute("OBJECT", "FREQ", "n") == 5


# --- server and CLI ----------------------------------------------------------------------


def test_cli_memory_defaults_keep_the_old_behaviour() -> None:
    args = build_parser().parse_args(["serve"])
    assert (args.maxmemory, args.maxmemory_policy, args.maxmemory_samples) == (0, "noeviction", 5)
    assert (args.lfu_log_factor, args.lfu_decay_time) == (10, 1)


def test_cli_memory_options() -> None:
    args = build_parser().parse_args([
        "serve", "--maxmemory", "100mb", "--maxmemory-policy", "volatile-ttl",
        "--maxmemory-samples", "10", "--lfu-log-factor", "0", "--lfu-decay-time", "0",
    ])
    assert args.maxmemory == 100 * 1024**2
    assert args.maxmemory_policy == "volatile-ttl"
    assert (args.maxmemory_samples, args.lfu_log_factor, args.lfu_decay_time) == (10, 0, 0)


@pytest.mark.parametrize(
    "argv",
    [
        ["--maxmemory", "1.5gb"], ["--maxmemory", "-1"], ["--maxmemory", "10xb"],
        ["--maxmemory-policy", "allkeys-mru"], ["--maxmemory-samples", "0"],
        ["--maxmemory-samples", "65"], ["--lfu-log-factor", "-1"], ["--lfu-decay-time", "x"],
    ],
)
def test_cli_rejects_invalid_memory_options(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["serve", *argv])


# --- server processes ---------------------------------------------------------------------------


@pytest.fixture
def serve(tmp_path: Path) -> Iterator[Callable[..., MiniKVClient]]:
    processes = []

    def start(*options: str) -> MiniKVClient:
        port = free_port()
        processes.append(
            spawn_minikv("serve", "--port", str(port), "--dir", str(tmp_path), "--save", "",
                         *options)
        )
        client = MiniKVClient(port=port, timeout=2)

        def ready() -> bool:
            try:
                client.execute("PING")
                return True
            except ConnectionError:
                return False

        assert wait_for(ready, timeout=15), "server did not start"
        return client

    yield start
    for process in processes:
        stop_process(process)


def test_server_evicts_with_cli_options(serve: Callable[..., MiniKVClient]) -> None:
    client = serve("--maxmemory", "100kb", "--maxmemory-policy", "allkeys-lru")
    replies = client.pipeline([["SET", f"key:{i}", "x" * 100] for i in range(3000)])
    assert all(getattr(reply, "value", None) == "OK" for reply in replies)
    size = client.execute("DBSIZE")
    assert isinstance(size, int) and 0 < size < 3000
    assert client.execute("OBJECT", "IDLETIME", "key:2999") == 0
    client.close()


def test_server_reports_oom(serve: Callable[..., MiniKVClient]) -> None:
    client = serve("--maxmemory", "20kb")
    replies = client.pipeline([["SET", f"key:{i}", "x" * 100] for i in range(500)])
    errors = [reply for reply in replies if isinstance(reply, ReplyError)]
    assert errors and str(errors[0]) == OOM_MESSAGE
    assert client.execute("GET", "key:0") == "x" * 100
    client.close()
