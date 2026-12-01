"""Differential tests: identical commands against a real Redis and MiniKV.

Every command is sent to both servers and the replies (including the exact
error messages) must match. Hand-written cases cover the edge cases of each
command; a seeded random workload mixes types, keys and commands to find
differences nobody thought of.

Requires ``redis-server`` on ``PATH`` and is skipped otherwise. CI installs it.
Verified against Redis 7.0 and 8.0.
"""

from __future__ import annotations

import random
import shutil
import subprocess
from collections.abc import Callable, Iterator, Sequence

import pytest

from minikv.client import MiniKVClient
from minikv.errors import ReplyError
from minikv.responses import Response, SimpleString
from tests.helpers import ServerThread, free_port, wait_for

pytestmark = pytest.mark.skipif(
    shutil.which("redis-server") is None, reason="redis-server is not installed"
)

UNORDERED = {"SMEMBERS", "SINTER", "SUNION", "SDIFF", "KEYS"}
"""Commands whose array replies have no defined order in Redis."""

Reply = Response | ReplyError


@pytest.fixture(scope="module")
def redis_port() -> Iterator[int]:
    port = free_port()
    process = subprocess.Popen(
        ["redis-server", "--port", str(port), "--save", "", "--appendonly", "no",
         "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    client = MiniKVClient(port=port, timeout=2)

    def ready() -> bool:
        try:
            client.execute("PING")
            return True
        except ConnectionError:
            return False

    try:
        assert wait_for(ready, timeout=10), "redis-server did not start"
        client.close()
        yield port
    finally:
        process.terminate()
        process.wait(10)


@pytest.fixture
def compare(redis_port: int, server: ServerThread) -> Iterator[Callable[..., None]]:
    """Return ``compare(*commands)``: run them on both servers and assert equal replies."""
    redis = MiniKVClient(port=redis_port)
    minikv = MiniKVClient(port=server.port)
    redis.execute("FLUSHALL")

    def run(*commands: Sequence[str]) -> None:
        for command in commands:
            expected = _normalise(command, redis.pipeline([command])[0])
            actual = _normalise(command, minikv.pipeline([command])[0])
            assert actual == expected, f"{list(command)}: Redis {expected!r}, MiniKV {actual!r}"

    yield run
    redis.close()
    minikv.close()


def _normalise(command: Sequence[str], reply: Reply) -> object:
    if isinstance(reply, ReplyError):
        return ("error", str(reply))
    if isinstance(reply, SimpleString):
        return ("status", reply.value)
    if isinstance(reply, list) and command[0].upper() in UNORDERED:
        return sorted(reply)  # type: ignore[type-var]
    return reply


# --- hand-written cases ---------------------------------------------------------

STRINGS = [
    ["SET", "s", "10"], ["INCR", "s"], ["INCRBY", "s", "-25"], ["DECR", "s"], ["DECRBY", "s", "5"],
    ["GET", "s"], ["INCR", "fresh"], ["SET", "t", "abc"], ["INCR", "t"], ["INCRBY", "s", "x"],
    ["SET", "big", "9223372036854775807"], ["INCR", "big"],
    ["SET", "small", "-9223372036854775808"], ["DECR", "small"],
    ["DECRBY", "s", "-9223372036854775808"], ["INCR", "s", "extra"],
    ["SET", "ttl", "5", "EX", "100"], ["INCR", "ttl"], ["TTL", "ttl"],
    ["TYPE", "s"], ["TYPE", "missing"],
]

HASHES = [
    ["HSET", "h", "a", "1", "b", "2"], ["HSET", "h", "a", "10", "c", "3"], ["HGET", "h", "a"],
    ["HGET", "h", "zz"], ["HGET", "nohash", "a"], ["HMGET", "h", "a", "zz", "c"],
    ["HMGET", "nohash", "a", "b"], ["HGETALL", "h"], ["HKEYS", "h"], ["HVALS", "h"],
    ["HLEN", "h"], ["HLEN", "nohash"], ["HEXISTS", "h", "b"], ["HEXISTS", "h", "zz"],
    ["HINCRBY", "h", "a", "5"], ["HINCRBY", "h", "new", "-3"], ["HINCRBY", "h", "a", "x"],
    ["HSET", "h", "word", "hello"], ["HINCRBY", "h", "word", "1"],
    ["HSET", "h", "max", "9223372036854775807"], ["HINCRBY", "h", "max", "1"],
    ["HINCRBY", "newhash", "f", "7"], ["HGETALL", "newhash"],
    ["HSET", "h", "odd"], ["HSET", "h", "a", "1", "b"],
    ["HDEL", "h", "a", "zz"], ["HDEL", "nohash", "a"], ["TYPE", "h"],
    ["HDEL", "newhash", "f"], ["EXISTS", "newhash"], ["HGETALL", "missing"],
    ["SET", "str", "x"], ["HSET", "str", "a", "1"], ["HGET", "str", "a"], ["GET", "h"],
]

LISTS = [
    ["RPUSH", "l", "a", "b", "c"], ["LPUSH", "l", "x", "y"], ["LRANGE", "l", "0", "-1"],
    ["LLEN", "l"], ["LLEN", "nolist"], ["LINDEX", "l", "0"], ["LINDEX", "l", "-1"],
    ["LINDEX", "l", "99"], ["LINDEX", "l", "-99"], ["LINDEX", "l", "x"], ["LINDEX", "nolist", "x"],
    ["LRANGE", "l", "1", "2"], ["LRANGE", "l", "-2", "-1"], ["LRANGE", "l", "-100", "100"],
    ["LRANGE", "l", "3", "1"], ["LRANGE", "l", "10", "20"], ["LRANGE", "nolist", "0", "-1"],
    ["LRANGE", "l", "a", "1"],
    ["LPOP", "l"], ["RPOP", "l"], ["LPOP", "l", "0"], ["LPOP", "l", "2"], ["RPOP", "l", "10"],
    ["EXISTS", "l"], ["LPOP", "l"], ["LPOP", "nolist"], ["LPOP", "nolist", "3"],
    ["RPUSH", "l2", "a"], ["LPOP", "l2", "-1"], ["LPOP", "l2", "abc"], ["LPOP", "l2", "1", "2"],
    ["TYPE", "l2"], ["SET", "str", "x"], ["LPUSH", "str", "a"], ["LRANGE", "str", "0", "1"],
    ["LINDEX", "str", "x"], ["LRANGE", "str", "x", "1"], ["LPOP", "str", "x"],
    ["INCRBY", "l2", "x"], ["HINCRBY", "str", "f", "x"],
    ["GET", "l2"],
]

SETS = [
    ["SADD", "s1", "a", "b", "c", "a"], ["SADD", "s1", "c", "d"], ["SADD", "s2", "c", "d", "e"],
    ["SMEMBERS", "s1"], ["SMEMBERS", "noset"], ["SISMEMBER", "s1", "a"], ["SISMEMBER", "s1", "z"],
    ["SCARD", "s1"], ["SCARD", "noset"], ["SINTER", "s1", "s2"], ["SUNION", "s1", "s2"],
    ["SDIFF", "s1", "s2"], ["SDIFF", "s2", "s1"], ["SINTER", "s1", "noset"],
    ["SUNION", "s1", "noset"], ["SDIFF", "noset", "s1"], ["SINTER", "s1"],
    ["SREM", "s1", "a", "zz"], ["SREM", "noset", "a"], ["SREM", "s2", "c", "d", "e"],
    ["EXISTS", "s2"], ["TYPE", "s1"],
    ["SET", "str", "x"], ["SADD", "str", "a"], ["SINTER", "s1", "str"], ["SUNION", "noset", "str"],
    ["SMEMBERS", "str"], ["GET", "s1"],
]

GENERIC = [
    ["HSET", "h", "f", "v"], ["RPUSH", "l", "a"], ["SADD", "s", "m"], ["SET", "k", "v"],
    ["KEYS", "*"], ["DEL", "h", "l"], ["EXISTS", "h", "s", "k"], ["EXPIRE", "s", "100"],
    ["TTL", "s"], ["PERSIST", "s"], ["SET", "s", "now a string"], ["TYPE", "s"],
    ["SADD", "s", "x"], ["DBSIZE"],
    ["NOSUCH"], ["nosuch", "a", "bb"], ["NOSUCH", *[f"arg{i}" for i in range(10)]],
    ["NOSUCH", "x" * 50, "y" * 50, "z" * 50, "w"], ["N" * 200, "a"],
]


@pytest.mark.parametrize(
    "commands", [STRINGS, HASHES, LISTS, SETS, GENERIC], ids=["strings", "hashes", "lists", "sets", "generic"]
)
def test_matches_redis(compare: Callable[..., None], commands: list[list[str]]) -> None:
    compare(*commands)


# --- random workload -------------------------------------------------------------


def _random_commands(seed: int, count: int) -> list[list[str]]:
    rng = random.Random(seed)
    keys = ["k1", "k2", "k3", "k4"]
    words = ["a", "b", "c", "d", "1", "-2", "x y", "é", ""]
    numbers = ["0", "1", "-1", "2", "-3", "5", "abc"]

    def key() -> str:
        return rng.choice(keys)

    def some(pool: list[str], low: int = 1, high: int = 3) -> list[str]:
        return [rng.choice(pool) for _ in range(rng.randint(low, high))]

    makers: list[Callable[[], list[str]]] = [
        lambda: ["SET", key(), rng.choice(numbers + words)],
        lambda: ["GET", key()],
        lambda: ["INCR", key()],
        lambda: ["INCRBY", key(), rng.choice(numbers)],
        lambda: ["TYPE", key()],
        lambda: ["DEL", key()],
        lambda: ["HSET", key(), *[item for _ in range(rng.randint(1, 2)) for item in some(words, 2, 2)]],
        lambda: ["HGET", key(), rng.choice(words)],
        lambda: ["HDEL", key(), *some(words)],
        lambda: ["HGETALL", key()],
        lambda: ["HLEN", key()],
        lambda: ["HINCRBY", key(), rng.choice(words), rng.choice(numbers)],
        lambda: ["HMGET", key(), *some(words)],
        lambda: ["LPUSH", key(), *some(words)],
        lambda: ["RPUSH", key(), *some(words)],
        lambda: ["LPOP", key()],
        lambda: ["RPOP", key(), rng.choice(["0", "1", "2", "5"])],
        lambda: ["LRANGE", key(), rng.choice(numbers[:-1]), rng.choice(numbers[:-1])],
        lambda: ["LINDEX", key(), rng.choice(numbers)],
        lambda: ["LLEN", key()],
        lambda: ["SADD", key(), *some(words)],
        lambda: ["SREM", key(), *some(words)],
        lambda: ["SMEMBERS", key()],
        lambda: ["SISMEMBER", key(), rng.choice(words)],
        lambda: ["SCARD", key()],
        lambda: [rng.choice(["SINTER", "SUNION", "SDIFF"]), *some(keys, 1, 3)],
        lambda: ["EXISTS", *some(keys)],
    ]
    return [rng.choice(makers)() for _ in range(count)]


@pytest.mark.parametrize("seed", range(5))
def test_random_workload_matches_redis(compare: Callable[..., None], seed: int) -> None:
    compare(*_random_commands(seed, 400))
    compare(["KEYS", "*"], *[["TYPE", key] for key in ("k1", "k2", "k3", "k4")])
