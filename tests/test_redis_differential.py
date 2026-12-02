"""Differential tests: identical commands against a real Redis and MiniKV.

Every command is sent to both servers and the replies (including the exact
error messages) must match. Hand-written cases cover the edge cases of each
command; a seeded random workload mixes types, keys and commands to find
differences nobody thought of.

Requires ``redis-server`` on ``PATH`` and is skipped otherwise. CI installs it.
Verified against Redis 7.0 and 8.0.

The memory-limit tests compare what is deterministic in Redis: ``OOM``
errors, ``OBJECT`` replies and which commands count as an access for LFU
(the first access of a new key raises its counter from 5 to 6 with
certainty). Which key gets evicted is random in both, so eviction itself is
covered by MiniKV's own tests.
"""

from __future__ import annotations

import random
import shutil
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

import pytest

from minikv import Database
from minikv.auth import Secret
from minikv.client import MiniKVClient
from minikv.errors import ReplyError
from minikv.responses import Response, SimpleString
from minikv.storage import EvictionPolicy, MemoryConfig
from tests.helpers import ServerThread, free_port, wait_for
from tests.test_maxmemory import ACCESS_CASES, SETUP

pytestmark = pytest.mark.skipif(
    shutil.which("redis-server") is None, reason="redis-server is not installed"
)

UNORDERED = {"SMEMBERS", "SINTER", "SUNION", "SDIFF", "KEYS"}
"""Commands whose array replies have no defined order in Redis."""

Reply = Response | ReplyError


@contextmanager
def _redis_server(*options: str) -> Iterator[int]:
    """Run a throw-away ``redis-server`` and yield its port."""
    port = free_port()
    process = subprocess.Popen(
        ["redis-server", "--port", str(port), "--save", "", "--appendonly", "no",
         "--bind", "127.0.0.1", *options],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    client = MiniKVClient(port=port, timeout=2)

    def ready() -> bool:
        try:
            client.execute("PING")
            return True
        except ReplyError:  # e.g. NOAUTH with --requirepass: it is up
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


@pytest.fixture(scope="module")
def redis_port() -> Iterator[int]:
    with _redis_server() as port:
        yield port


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
    # OBJECT under the default noeviction policy (IDLETIME values are timing-dependent).
    ["OBJECT", "FREQ", "k"], ["OBJECT", "FREQ", "missing"], ["OBJECT", "IDLETIME", "missing"],
    ["OBJECT"], ["OBJECT", "FREQ"], ["OBJECT", "FREQ", "k", "x"], ["OBJECT", "IDLETIME"],
    ["OBJECT", "freq", "missing"], ["OBJECT", "foo"], ["OBJECT", "Foo", "k"],
    ["NOSUCH"], ["nosuch", "a", "bb"], ["NOSUCH", *[f"arg{i}" for i in range(10)]],
    ["NOSUCH", "x" * 50, "y" * 50, "z" * 50, "w"], ["N" * 200, "a"],
    # Many '*' (once a minutes-long KEYS in MiniKV; CVE-2022-36021 in Redis).
    ["SET", "a" * 40, "v"], ["SET", "a" * 39 + "b", "v"], ["KEYS", "*a" * 30 + "*b"],
    ["KEYS", "*a" * 30], ["KEYS", "[a-a]*" * 12 + "b"], ["KEYS", "*?" * 41],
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
        lambda: ["OBJECT", "FREQ", key()],
    ]
    return [rng.choice(makers)() for _ in range(count)]


@pytest.mark.parametrize("seed", range(5))
def test_random_workload_matches_redis(compare: Callable[..., None], seed: int) -> None:
    compare(*_random_commands(seed, 400))
    compare(["KEYS", "*"], *[["TYPE", key] for key in ("k1", "k2", "k3", "k4")])


# --- memory limit --------------------------------------------------------------------


@pytest.fixture(scope="module")
def lfu_redis_port() -> Iterator[int]:
    # A non-zero maxmemory stops Redis from sharing small integer objects, whose LFU
    # counters would otherwise be global; 1gb is never reached.
    with _redis_server("--maxmemory-policy", "allkeys-lfu", "--maxmemory", "1gb") as port:
        yield port


@pytest.mark.parametrize(("setup", "command", "frequency"), ACCESS_CASES)
def test_access_semantics_match_redis(
    lfu_redis_port: int,
    server_factory: Callable[..., ServerThread],
    setup: str,
    command: list[str],
    frequency: int,
) -> None:
    memory = MemoryConfig(maxmemory=1024**3, policy=EvictionPolicy.ALLKEYS_LFU)
    minikv = MiniKVClient(port=server_factory(Database(memory=memory)).port)
    redis = MiniKVClient(port=lfu_redis_port)
    redis.execute("FLUSHALL")
    for step in [*SETUP[setup], command, ["OBJECT", "FREQ", "k"]]:
        expected = _normalise(step, redis.pipeline([step])[0])
        actual = _normalise(step, minikv.pipeline([step])[0])
        if step[0] not in ("PTTL", "EXPIRETIME", "PEXPIRETIME"):  # depend on the clock
            assert actual == expected, f"{step}: Redis {expected!r}, MiniKV {actual!r}"
    assert actual == frequency
    redis.close()
    minikv.close()


@pytest.fixture(scope="module")
def oom_redis_port() -> Iterator[int]:
    with _redis_server() as port:
        yield port


OOM_CASES = [
    ["SET", "x", "1"], ["GET", "seed"], ["INCR", "x"], ["DECRBY", "x", "3"],
    ["INCRBY", "x", "notint"], ["SET", "seed", "v", "NX", "XX"], ["HSET", "h", "a", "1"],
    ["HINCRBY", "h", "a", "1"], ["LPUSH", "l", "a"], ["RPUSH", "l", "a"], ["SADD", "s", "a"],
    ["LPOP", "nolist"], ["SREM", "s", "a"], ["SINTER", "seed"], ["SET", "x"], ["NOSUCH"],
    ["EXISTS", "seed"], ["TYPE", "seed"], ["DEL", "nokey"], ["PING"], ["ECHO", "a"],
]


@pytest.mark.parametrize(
    ("policy", "commands"),
    [
        ("noeviction", [*OOM_CASES, ["OBJECT", "FREQ", "seed"], ["EXPIRE", "seed", "100"],
                        ["TTL", "seed"], ["PERSIST", "seed"], ["SET", "y", "1"]]),
        # Without keys that have an expiry, volatile policies cannot evict anything.
        ("volatile-lru", OOM_CASES),
        ("volatile-lfu", OOM_CASES),
        ("volatile-random", OOM_CASES),
        ("volatile-ttl", OOM_CASES),
    ],
)
def test_oom_matches_redis(
    oom_redis_port: int,
    server_factory: Callable[..., ServerThread],
    policy: str,
    commands: list[list[str]],
) -> None:
    # A limit of 1 byte is always exceeded once a key exists. (Redis also counts its
    # own overhead, so it is exceeded even when empty: keep "seed" in place.)
    redis = MiniKVClient(port=oom_redis_port)
    redis.execute("CONFIG", "SET", "maxmemory", "0")
    redis.execute("CONFIG", "SET", "maxmemory-policy", policy)  # before any key exists
    redis.execute("FLUSHALL")
    redis.execute("SET", "seed", "abc")
    redis.execute("CONFIG", "SET", "maxmemory", "1")
    database = Database(memory=MemoryConfig(maxmemory=1, policy=EvictionPolicy(policy)))
    database.execute("SET", "seed", "abc")
    minikv = MiniKVClient(port=server_factory(database).port)
    try:
        for command in commands:
            expected = _normalise(command, redis.pipeline([command])[0])
            actual = _normalise(command, minikv.pipeline([command])[0])
            assert actual == expected, f"{command}: Redis {expected!r}, MiniKV {actual!r}"
    finally:
        redis.execute("CONFIG", "SET", "maxmemory", "0")
        redis.execute("CONFIG", "SET", "maxmemory-policy", "noeviction")
        redis.close()
        minikv.close()


# --- authentication and protected mode -------------------------------------------------------

AUTH_PASSWORD = "test-only-password"

AUTH_CASES = [
    # Before authenticating: unknown commands and wrong arity are reported before NOAUTH.
    ["GET", "k"], ["PING"], ["SET", "k", "v"], ["NOSUCH", "x"], ["GET"], ["FLUSHDB"],
    ["KEYS", "*"], ["DBSIZE"], ["SAVE"], ["OBJECT", "FREQ", "k"], ["ECHO", "x"],
    ["HELLO", "2", "AUTH", "default"], ["HELLO", "2", "FOO"], ["HELLO", "2", "auth"],
    ["HELLO", "1"], ["HELLO", "x"], ["HELLO", "2", "SETNAME", "bad name"],
    ["HELLO", "2", "AUTH", "default", "wrong"], ["HELLO", "2", "AUTH", "nouser", AUTH_PASSWORD],
    ["AUTH"], ["AUTH", "a", "b", "c"], ["AUTH", "wrong"], ["AUTH", "default", "wrong"],
    ["AUTH", "DEFAULT", AUTH_PASSWORD], ["AUTH", "nouser", AUTH_PASSWORD], ["GET", "k"],
    # Authenticated: a later failed AUTH keeps the connection authenticated.
    ["AUTH", AUTH_PASSWORD], ["GET", "k"], ["SET", "k", "v"], ["AUTH", "wrong"], ["GET", "k"],
    ["auth", "default", AUTH_PASSWORD], ["DEL", "k"],
]

NO_PASSWORD_AUTH_CASES = [
    ["AUTH", "x"], ["AUTH", ""], ["AUTH", "default", "x"], ["AUTH", "nouser", "x"],
    ["AUTH", "a", "b", "c"], ["HELLO", "2", "AUTH", "nouser", "x"], ["GET", "k"],
]

HELLO_NOAUTH_REDIS_7 = (
    "NOAUTH HELLO must be called with the client already authenticated, otherwise the HELLO "
    "AUTH <user> <pass> option can be used to authenticate the client and select the RESP "
    "protocol version at the same time"
)
"""Redis 7.0's wording; Redis 8 (and MiniKV) say ``HELLO <proto> AUTH <user> <pass>``."""


def _compare(redis: MiniKVClient, minikv: MiniKVClient, commands: Sequence[Sequence[str]]) -> None:
    for command in commands:
        expected = _normalise(command, redis.pipeline([command])[0])
        actual = _normalise(command, minikv.pipeline([command])[0])
        assert actual == expected, f"{command}: Redis {expected!r}, MiniKV {actual!r}"


def _redis_major(client: MiniKVClient) -> int:
    info = client.execute("INFO", "server")
    assert isinstance(info, str)
    version = next(line for line in info.splitlines() if line.startswith("redis_version:"))
    return int(version.split(":", 1)[1].split(".")[0])


def test_authentication_matches_redis(server_factory: Callable[..., ServerThread]) -> None:
    with _redis_server("--requirepass", AUTH_PASSWORD) as port:
        redis = MiniKVClient(port=port)
        minikv = MiniKVClient(port=server_factory(password=Secret(AUTH_PASSWORD)).port)
        _compare(redis, minikv, AUTH_CASES)
        # Pipelined on fresh connections: refused, authenticated, then accepted.
        redis.close()
        minikv.close()
        batch = [["GET", "k"], ["AUTH", AUTH_PASSWORD], ["SET", "k", "1"], ["INCR", "k"]]
        expected = [_normalise(c, r) for c, r in zip(batch, redis.pipeline(batch), strict=True)]
        actual = [_normalise(c, r) for c, r in zip(batch, minikv.pipeline(batch), strict=True)]
        assert actual == expected
        redis.close()
        minikv.close()


def test_hello_without_authentication_matches_redis(
    server_factory: Callable[..., ServerThread],
) -> None:
    from minikv.commands.server import HELLO_NOAUTH

    with _redis_server("--requirepass", AUTH_PASSWORD) as port:
        redis = MiniKVClient(port=port)
        minikv = MiniKVClient(port=server_factory(password=Secret(AUTH_PASSWORD)).port)
        for command in (["HELLO"], ["HELLO", "2"], ["HELLO", "2", "SETNAME", "app"]):
            redis_reply = redis.pipeline([command])[0]
            minikv_reply = minikv.pipeline([command])[0]
            assert str(minikv_reply) == f"NOAUTH {HELLO_NOAUTH}"
            redis.close()
            with MiniKVClient(port=port, password=AUTH_PASSWORD) as admin:
                major = _redis_major(admin)
            # A documented wording difference between Redis versions, not a MiniKV choice.
            expected = f"NOAUTH {HELLO_NOAUTH}" if major >= 8 else HELLO_NOAUTH_REDIS_7
            assert str(redis_reply) == expected
        redis.close()
        minikv.close()


def test_authentication_without_password_matches_redis(
    redis_port: int, server: ServerThread
) -> None:
    redis = MiniKVClient(port=redis_port)
    minikv = MiniKVClient(port=server.port)
    _compare(redis, minikv, NO_PASSWORD_AUTH_CASES)
    redis.close()
    minikv.close()


def _non_loopback_ipv4() -> str:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # sends nothing
        address = probe.getsockname()[0]
    assert not address.startswith("127."), "differential tests need a non-loopback interface"
    return address


def _first_reply(host: str, port: int, data: bytes) -> bytes:
    import socket

    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(data)
        reply = b""
        while not reply.endswith(b"\r\n"):
            chunk = sock.recv(4096)
            if not chunk:
                break
            reply += chunk
        return reply


@pytest.mark.parametrize(
    ("redis_options", "minikv_config", "kind"),
    [
        ([], {}, "-DENIED "),  # no password: refused, whatever the bind address
        (["--requirepass", AUTH_PASSWORD], {"password": Secret(AUTH_PASSWORD)}, "-NOAUTH "),
        (["--protected-mode", "no"], {"protected_mode": False}, "+PONG"),
    ],
)
def test_protected_mode_matches_redis(
    server_factory: Callable[..., ServerThread],
    redis_options: list[str],
    minikv_config: dict[str, object],
    kind: str,
) -> None:
    remote = _non_loopback_ipv4()
    with _redis_server("--bind", "0.0.0.0", *redis_options) as port:
        redis_reply = _first_reply(remote, port, b"PING\r\n")
    minikv = server_factory(host="0.0.0.0", **minikv_config)
    minikv_reply = _first_reply(remote, minikv.port, b"PING\r\n")
    # The DENIED texts differ on purpose (Redis suggests CONFIG SET, which MiniKV lacks);
    # what is compared is the outcome.
    assert redis_reply.startswith(kind.encode()), redis_reply
    assert minikv_reply.startswith(kind.encode()), minikv_reply
    if kind != "-DENIED ":
        assert minikv_reply == redis_reply
