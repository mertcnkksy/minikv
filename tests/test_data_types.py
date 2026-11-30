"""Unit tests for hashes, lists, sets, TYPE and the INCR family.

These run everywhere. ``test_redis_differential.py`` additionally compares
every command against a real Redis when ``redis-server`` is installed.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

import pytest

from minikv import Database
from minikv.clock import ManualClock
from minikv.errors import (
    CommandError,
    IncrementOverflowError,
    InvalidIntegerError,
    WrongArityError,
    WrongTypeError,
)
from minikv.responses import OK, SimpleString
from minikv.storage import InMemoryStorage
from minikv.storage.values import copy_value, type_name, validate_value


@pytest.fixture
def logged(db: Database) -> list[list[str]]:
    records: list[list[str]] = []

    def listener(commands: Sequence[Sequence[str]]) -> None:
        records.extend(list(command) for command in commands)

    db.add_write_listener(listener)
    return records


# --- value model ---------------------------------------------------------------


def test_type_names() -> None:
    assert [type_name(v) for v in ("x", {}, deque(), set())] == ["string", "hash", "list", "set"]
    with pytest.raises(TypeError):
        type_name(1)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad", [1, None, b"x", [], ("a",), {"a": 1}, {1: "a"}, deque([1]), {1}, frozenset({"a"})]
)
def test_invalid_values_are_rejected(storage: InMemoryStorage, bad: object) -> None:
    with pytest.raises(TypeError):
        validate_value(bad)
    with pytest.raises(TypeError):
        storage.set("k", bad)  # type: ignore[arg-type]


def test_copy_value_is_independent() -> None:
    for original in ({"a": "1"}, deque(["a"]), {"a"}):
        copy = copy_value(original)  # type: ignore[arg-type]
        assert copy == original and copy is not original
    assert copy_value("s") == "s"


def test_items_are_point_in_time_copies(db: Database) -> None:
    db.execute("HSET", "h", "a", "1")
    db.execute("RPUSH", "l", "a")
    db.execute("SADD", "s", "a")
    snapshot = {key: value for key, value, _ in db.storage.items()}
    db.execute("HSET", "h", "b", "2")
    db.execute("RPUSH", "l", "b")
    db.execute("SADD", "s", "b")
    assert snapshot == {"h": {"a": "1"}, "l": deque(["a"]), "s": {"a"}}


def test_modified_counts_and_removes_empty_containers(storage: InMemoryStorage) -> None:
    storage.set("h", {"a": "1"})
    before = storage.dirty
    storage.modified("missing")  # no-op
    assert storage.dirty == before
    value = storage.get("h")
    assert isinstance(value, dict)
    value.clear()
    storage.modified("h")
    assert storage.dirty == before + 1
    assert not storage.exists("h")


# --- TYPE / WRONGTYPE ----------------------------------------------------------


def test_type_command(db: Database) -> None:
    db.execute("SET", "s", "v")
    db.execute("HSET", "h", "f", "v")
    db.execute("LPUSH", "l", "v")
    db.execute("SADD", "z", "v")
    for key, expected in [("s", "string"), ("h", "hash"), ("l", "list"), ("z", "set"), ("no", "none")]:
        assert db.execute("TYPE", key) == SimpleString(expected)


@pytest.mark.parametrize(
    ("setup", "command"),
    [
        (("SET", "k", "v"), ("HGET", "k", "f")),
        (("SET", "k", "v"), ("LPUSH", "k", "a")),
        (("SET", "k", "v"), ("SMEMBERS", "k")),
        (("HSET", "k", "f", "v"), ("GET", "k")),
        (("HSET", "k", "f", "v"), ("INCR", "k")),
        (("HSET", "k", "f", "v"), ("LLEN", "k")),
        (("RPUSH", "k", "a"), ("SADD", "k", "a")),
        (("RPUSH", "k", "a"), ("HSET", "k", "f", "v")),
        (("SADD", "k", "a"), ("RPOP", "k")),
        (("SET", "k", "v"), ("SINTER", "missing", "k")),  # every key is checked
    ],
)
def test_wrong_type(db: Database, setup: tuple[str, ...], command: tuple[str, ...]) -> None:
    db.execute(*setup)
    with pytest.raises(WrongTypeError) as info:
        db.execute(*command)
    assert str(info.value) == "WRONGTYPE Operation against a key holding the wrong kind of value"


def test_set_overwrites_any_type(db: Database) -> None:
    db.execute("SADD", "k", "a")
    assert db.execute("SET", "k", "v") == OK
    assert db.execute("TYPE", "k") == SimpleString("string")


def test_generic_commands_work_on_every_type(db: Database, clock: ManualClock) -> None:
    db.execute("HSET", "h", "f", "v")
    db.execute("RPUSH", "l", "a")
    db.execute("SADD", "s", "a")
    assert db.execute("KEYS", "*") == ["h", "l", "s"]
    assert db.execute("EXISTS", "h", "l", "s") == 3
    assert db.execute("EXPIRE", "l", "10") == 1
    clock.advance(seconds=10)
    assert db.execute("EXISTS", "l") == 0
    assert db.execute("DEL", "h", "s") == 2
    assert db.execute("DBSIZE") == 0


# --- INCR family ----------------------------------------------------------------


def test_incr_family(db: Database) -> None:
    assert db.execute("INCR", "n") == 1
    assert db.execute("INCRBY", "n", "10") == 11
    assert db.execute("DECR", "n") == 10
    assert db.execute("DECRBY", "n", "15") == -5
    assert db.execute("GET", "n") == "-5"


@pytest.mark.parametrize("value", ["abc", "1.5", " 1", "", "01"])
def test_incr_rejects_non_integers(db: Database, value: str) -> None:
    db.execute("SET", "n", value)
    with pytest.raises(InvalidIntegerError):
        db.execute("INCR", "n")


def test_incr_overflow(db: Database) -> None:
    db.execute("SET", "n", str(2**63 - 1))
    with pytest.raises(IncrementOverflowError):
        db.execute("INCR", "n")
    with pytest.raises(CommandError, match="decrement would overflow"):
        db.execute("DECRBY", "n", str(-(2**63)))
    assert db.execute("GET", "n") == str(2**63 - 1)


def test_incr_keeps_ttl(db: Database) -> None:
    db.execute("SET", "n", "1", "EX", "100")
    db.execute("INCR", "n")
    assert db.execute("TTL", "n") == 100


# --- hashes --------------------------------------------------------------------


def test_hash_commands(db: Database) -> None:
    assert db.execute("HSET", "h", "a", "1", "b", "2") == 2
    assert db.execute("HSET", "h", "a", "10", "c", "3") == 1
    assert db.execute("HGETALL", "h") == ["a", "10", "b", "2", "c", "3"]
    assert db.execute("HKEYS", "h") == ["a", "b", "c"]
    assert db.execute("HVALS", "h") == ["10", "2", "3"]
    assert db.execute("HMGET", "h", "a", "zz") == ["10", None]
    assert (db.execute("HGET", "h", "b"), db.execute("HGET", "h", "zz")) == ("2", None)
    assert (db.execute("HEXISTS", "h", "c"), db.execute("HLEN", "h")) == (1, 3)
    assert db.execute("HDEL", "h", "a", "b", "zz") == 2
    assert db.execute("HDEL", "h", "c") == 1
    assert db.execute("EXISTS", "h") == 0  # empty hashes disappear


def test_hash_on_missing_key(db: Database) -> None:
    assert db.execute("HGETALL", "no") == []
    assert db.execute("HMGET", "no", "a") == [None]
    assert (db.execute("HLEN", "no"), db.execute("HDEL", "no", "a")) == (0, 0)


def test_hset_requires_pairs(db: Database) -> None:
    with pytest.raises(WrongArityError, match="'hset' command"):
        db.execute("HSET", "h", "a", "1", "b")
    assert db.execute("EXISTS", "h") == 0


def test_hincrby(db: Database) -> None:
    assert db.execute("HINCRBY", "h", "n", "5") == 5
    assert db.execute("HINCRBY", "h", "n", "-7") == -2
    db.execute("HSET", "h", "word", "hi")
    with pytest.raises(CommandError, match="hash value is not an integer"):
        db.execute("HINCRBY", "h", "word", "1")
    with pytest.raises(InvalidIntegerError):
        db.execute("HINCRBY", "h", "n", "x")
    db.execute("HSET", "h", "max", str(2**63 - 1))
    with pytest.raises(IncrementOverflowError):
        db.execute("HINCRBY", "h", "max", "1")


# --- lists ------------------------------------------------------------------------


def test_list_push_and_range(db: Database) -> None:
    assert db.execute("RPUSH", "l", "a", "b", "c") == 3
    assert db.execute("LPUSH", "l", "x", "y") == 5
    assert db.execute("LRANGE", "l", "0", "-1") == ["y", "x", "a", "b", "c"]
    assert db.execute("LRANGE", "l", "-2", "-1") == ["b", "c"]
    assert db.execute("LRANGE", "l", "-100", "1") == ["y", "x"]
    assert db.execute("LRANGE", "l", "3", "100") == ["b", "c"]
    assert db.execute("LRANGE", "l", "4", "1") == []
    assert db.execute("LRANGE", "l", "10", "20") == []
    assert db.execute("LLEN", "l") == 5
    assert [db.execute("LINDEX", "l", i) for i in ("0", "-1", "9", "-9")] == ["y", "c", None, None]


def test_list_pop(db: Database) -> None:
    db.execute("RPUSH", "l", "a", "b", "c", "d")
    assert (db.execute("LPOP", "l"), db.execute("RPOP", "l")) == ("a", "d")
    assert db.execute("LPOP", "l", "0") == []
    assert db.execute("RPOP", "l", "10") == ["c", "b"]
    assert db.execute("EXISTS", "l") == 0  # empty lists disappear
    assert db.execute("LPOP", "l") is None
    assert db.execute("LPOP", "l", "2") is None


@pytest.mark.parametrize("count", ["-1", "abc"])
def test_pop_count_must_be_positive(db: Database, count: str) -> None:
    db.execute("RPUSH", "l", "a")
    with pytest.raises(CommandError, match="value is out of range, must be positive"):
        db.execute("LPOP", "l", count)


def test_pop_arity(db: Database) -> None:
    with pytest.raises(WrongArityError, match="'rpop' command"):
        db.execute("RPOP", "l", "1", "2")


def test_lindex_checks_key_before_index(db: Database) -> None:
    assert db.execute("LINDEX", "missing", "x") is None
    db.execute("SET", "s", "v")
    with pytest.raises(WrongTypeError):
        db.execute("LINDEX", "s", "x")
    db.execute("RPUSH", "l", "a")
    with pytest.raises(InvalidIntegerError):
        db.execute("LINDEX", "l", "x")


def test_container_changes_keep_ttl(db: Database) -> None:
    db.execute("RPUSH", "l", "a", "b")
    db.execute("EXPIRE", "l", "100")
    db.execute("RPUSH", "l", "c")
    db.execute("LPOP", "l")
    assert db.execute("TTL", "l") == 100


# --- sets ------------------------------------------------------------------------


def test_set_commands(db: Database) -> None:
    assert db.execute("SADD", "a", "x", "y", "z", "x") == 3
    assert db.execute("SADD", "a", "z", "w") == 1
    assert db.execute("SADD", "b", "y", "z", "q") == 3
    assert db.execute("SMEMBERS", "a") == ["w", "x", "y", "z"]
    assert (db.execute("SISMEMBER", "a", "x"), db.execute("SISMEMBER", "a", "q")) == (1, 0)
    assert db.execute("SCARD", "a") == 4
    assert db.execute("SINTER", "a", "b") == ["y", "z"]
    assert db.execute("SUNION", "a", "b") == ["q", "w", "x", "y", "z"]
    assert db.execute("SDIFF", "a", "b") == ["w", "x"]
    assert db.execute("SINTER", "a", "missing") == []
    assert db.execute("SDIFF", "missing", "a") == []
    assert db.execute("SREM", "b", "y", "z", "q", "nope") == 3
    assert db.execute("EXISTS", "b") == 0  # empty sets disappear


# --- propagation to the AOF --------------------------------------------------------


def test_container_writes_are_logged_and_no_ops_are_not(
    db: Database, logged: list[list[str]]
) -> None:
    db.execute("HSET", "h", "a", "1")
    db.execute("RPUSH", "l", "a")
    db.execute("SADD", "s", "a")
    db.execute("INCR", "n")
    assert logged == [["HSET", "h", "a", "1"], ["RPUSH", "l", "a"], ["SADD", "s", "a"], ["INCR", "n"]]
    logged.clear()
    for command in (
        ("SADD", "s", "a"), ("SREM", "s", "zz"), ("HDEL", "h", "zz"), ("LPOP", "l", "0"),
        ("LPOP", "missing"), ("HGETALL", "h"), ("SMEMBERS", "s"), ("LRANGE", "l", "0", "-1"),
        ("TYPE", "h"),
    ):
        db.execute(*command)
    assert logged == []
