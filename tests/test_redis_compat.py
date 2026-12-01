"""Compatibility tests against official Redis tooling.

These tests are skipped automatically when ``redis-py`` or ``redis-cli`` is
not installed, so they never become a hard dependency.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from minikv.auth import Secret
from minikv.tls import TLSConfig
from tests.helpers import ServerThread


def test_redis_py_client(server: ServerThread) -> None:
    redis = pytest.importorskip("redis")
    client = redis.Redis(port=server.port, protocol=2, decode_responses=True)
    try:
        assert client.ping() is True
        assert client.set("user:1", "Ada", ex=60) is True
        assert client.get("user:1") == "Ada"
        assert client.ttl("user:1") == 60
        assert client.set("user:1", "Grace", nx=True) is None
        assert client.exists("user:1", "missing") == 1
        assert client.keys("user:*") == ["user:1"]
        assert client.expire("user:1", 10, gt=True) is False
        assert client.persist("user:1") is True
        assert client.delete("user:1") == 1

        pipe = client.pipeline(transaction=False)
        for i in range(500):
            pipe.set(f"k{i}", i)
        assert all(pipe.execute())
        assert client.dbsize() == 500

        with pytest.raises(redis.ResponseError, match="unknown command"):
            client.execute_command("BOGUS")
    finally:
        client.close()


def test_redis_py_data_types(server: ServerThread) -> None:
    redis = pytest.importorskip("redis")
    client = redis.Redis(port=server.port, protocol=2, decode_responses=True)
    try:
        assert client.hset("user:1", mapping={"name": "Ada", "lang": "python"}) == 2
        assert client.hgetall("user:1") == {"name": "Ada", "lang": "python"}
        assert client.hincrby("user:1", "visits", 3) == 3
        assert client.hmget("user:1", ["name", "missing"]) == ["Ada", None]
        assert client.rpush("queue", "a", "b", "c") == 3
        assert client.lpop("queue") == "a"
        assert client.rpop("queue", 5) == ["c", "b"]
        assert client.lrange("queue", 0, -1) == []
        assert client.sadd("tags", "x", "y") == 2
        assert client.smembers("tags") == {"x", "y"}
        assert client.sinter("tags", "missing") == set()
        assert client.incr("counter", 5) == 5
        assert client.type("user:1") == "hash"
        assert client.type("queue") == "none"
        with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
            client.lpush("user:1", "x")
    finally:
        client.close()


def test_redis_py_binary_values(server: ServerThread) -> None:
    redis = pytest.importorskip("redis")
    client = redis.Redis(port=server.port, protocol=2)
    try:
        payload = bytes(range(256)) * 10
        client.set(b"\x00bin\xff", payload)
        assert client.get(b"\x00bin\xff") == payload
    finally:
        client.close()


@pytest.mark.skipif(shutil.which("redis-cli") is None, reason="redis-cli is not installed")
def test_redis_cli(server: ServerThread) -> None:
    def cli(*args: str) -> str:
        result = subprocess.run(
            ["redis-cli", "-p", str(server.port), *args],
            capture_output=True, text=True, timeout=10, check=True,
        )
        return result.stdout.strip()

    assert cli("PING") == "PONG"
    assert cli("SET", "greeting", "hello world", "EX", "100") == "OK"
    assert cli("GET", "greeting") == "hello world"
    assert cli("TTL", "greeting") == "100"
    assert cli("BOGUS").startswith("ERR unknown command")


# --- authentication and TLS ----------------------------------------------------------------

PASSWORD = "test-only-password"
CERTS = Path(__file__).parent / "tls"


def _secured(server_factory: Callable[..., ServerThread], tls: bool = False) -> ServerThread:
    config: dict[str, object] = {"password": Secret(PASSWORD)}
    if tls:
        config["tls"] = TLSConfig(CERTS / "server.pem", CERTS / "server.key")
    return server_factory(**config)


@pytest.mark.parametrize("tls", [False, True])
def test_redis_py_password_and_tls(server_factory: Callable[..., ServerThread], tls: bool) -> None:
    redis = pytest.importorskip("redis")
    running = _secured(server_factory, tls)
    options: dict[str, object] = {"port": running.port, "protocol": 2, "decode_responses": True}
    if tls:
        options.update(ssl=True, ssl_ca_certs=str(CERTS / "ca.pem"), ssl_cert_reqs="required")
    anonymous = redis.Redis(**options)
    with pytest.raises(redis.AuthenticationError):
        anonymous.get("k")
    wrong = redis.Redis(password="wrong-test-only", **options)
    with pytest.raises(redis.AuthenticationError):
        wrong.ping()
    client = redis.Redis(password=PASSWORD, **options)
    try:
        assert client.set("k", "v") is True
        assert client.get("k") == "v"
        named = redis.Redis(username="default", password=PASSWORD, **options)
        assert named.get("k") == "v"
        named.close()
    finally:
        client.close()
        anonymous.close()
        wrong.close()


@pytest.mark.skipif(shutil.which("redis-cli") is None, reason="redis-cli is not installed")
@pytest.mark.parametrize("tls", [False, True])
def test_redis_cli_password_and_tls(server_factory: Callable[..., ServerThread], tls: bool) -> None:
    running = _secured(server_factory, tls)
    base = ["redis-cli", "-p", str(running.port)]
    if tls:
        base += ["--tls", "--cacert", str(CERTS / "ca.pem")]

    def cli(*args: str, password: str | None = PASSWORD) -> str:
        env = {**os.environ, **({"REDISCLI_AUTH": password} if password else {})}
        result = subprocess.run([*base, *args], capture_output=True, text=True, timeout=10,
                                env=env, check=False)
        return (result.stdout + result.stderr).strip()

    assert "NOAUTH" in cli("PING", password=None)
    assert cli("SET", "greeting", "hello") == "OK"
    assert cli("GET", "greeting") == "hello"
    assert "WRONGPASS" in cli("PING", password="wrong-test-only")
