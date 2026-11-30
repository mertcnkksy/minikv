"""Persistence of hashes, lists and sets: snapshot format v2, AOF replay and rewrite."""

from __future__ import annotations

import struct
import threading
import zlib
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import minikv.persistence.manager as manager_module
from minikv import Database
from minikv.client import MiniKVClient
from minikv.clock import ManualClock
from minikv.errors import PersistenceError
from minikv.persistence import PersistenceConfig, PersistenceManager, read_snapshot, write_snapshot
from minikv.persistence.manager import REWRITE_BATCH, _items_to_commands
from minikv.persistence.snapshot import FORMAT_VERSION, MAGIC
from tests.helpers import ServerThread

BINARY = bytes(range(256)).decode("utf-8", "surrogateescape")

ITEMS = [
    ("str", "value", None),
    ("hash", {"name": "Ada", "lang": "çay ☕", "bin": BINARY, "": "empty field"}, 1_800_000_000_000),
    ("list", deque(["c", "b", "a", "a", "", BINARY]), None),
    ("set", {"x", "y", "İ", BINARY}, None),
]

Opener = Callable[..., tuple[Database, PersistenceManager]]


@pytest.fixture
def open_db(tmp_path: Path, clock: ManualClock) -> Iterator[Opener]:
    managers: list[PersistenceManager] = []

    def opener(**config: Any) -> tuple[Database, PersistenceManager]:
        config.setdefault("directory", tmp_path)
        config.setdefault("save_rules", ())
        db = Database(clock=clock)
        manager = PersistenceManager(db, PersistenceConfig(**config))
        manager.load()
        manager.start()
        managers.append(manager)
        return db, manager

    yield opener
    for manager in managers:
        manager.close(final_save=False)


def _populate(db: Database) -> None:
    db.execute("SET", "s", "plain")
    db.execute("HSET", "h", "a", "1", "b", "2")
    db.execute("HINCRBY", "h", "a", "41")
    db.execute("RPUSH", "l", "a", "b", "c")
    db.execute("LPUSH", "l", "z")
    db.execute("RPOP", "l")
    db.execute("SADD", "set", "m1", "m2", "m3")
    db.execute("SREM", "set", "m2")
    db.execute("SADD", "gone", "x")
    db.execute("SREM", "gone", "x")  # emptied: must not come back
    db.execute("INCRBY", "n", "7")
    db.execute("EXPIRE", "h", "3600")


def _assert_populated(db: Database) -> None:
    assert db.execute("KEYS", "*") == ["h", "l", "n", "s", "set"]
    assert db.execute("HGETALL", "h") == ["a", "42", "b", "2"]
    assert db.execute("LRANGE", "l", "0", "-1") == ["z", "a", "b"]
    assert db.execute("SMEMBERS", "set") == ["m1", "m3"]
    assert db.execute("GET", "n") == "7"
    assert 0 < db.execute("TTL", "h") <= 3600  # type: ignore[operator]


# --- snapshot format ---------------------------------------------------------------


def test_snapshot_round_trip_all_types(tmp_path: Path) -> None:
    path = tmp_path / "dump.mkv"
    assert write_snapshot(path, ITEMS) == len(ITEMS)
    assert list(read_snapshot(path)) == ITEMS
    assert path.read_bytes()[len(MAGIC) : len(MAGIC) + 2] == struct.pack(">H", FORMAT_VERSION)


def test_snapshot_files_are_deterministic(tmp_path: Path) -> None:
    write_snapshot(tmp_path / "a", [("s", {"b", "a", "c"}, None)])
    write_snapshot(tmp_path / "b", [("s", {"c", "a", "b"}, None)])
    assert (tmp_path / "a").read_bytes() == (tmp_path / "b").read_bytes()


def _v1_snapshot(items: list[tuple[str, str, int | None]]) -> bytes:
    """Build a version 1 file exactly as MiniKV 0.4-0.6 wrote it."""
    def string(text: str) -> bytes:
        data = text.encode("utf-8", "surrogateescape")
        return struct.pack(">I", len(data)) + data

    body = MAGIC + struct.pack(">H", 1)
    for key, value, expire_at in items:
        body += b"\x01" if expire_at is None else b"\x02" + struct.pack(">q", expire_at)
        body += string(key) + string(value)
    body += b"\xff" + struct.pack(">Q", len(items))
    return body + struct.pack(">I", zlib.crc32(body))


def test_version_1_snapshots_are_still_readable(tmp_path: Path) -> None:
    items = [("a", "1", None), ("b", BINARY, 1_900_000_000_000)]
    path = tmp_path / "dump.mkv"
    path.write_bytes(_v1_snapshot(items))
    assert list(read_snapshot(path)) == items


def test_upgrading_from_a_version_1_snapshot(open_db: Opener, tmp_path: Path) -> None:
    (tmp_path / "dump.mkv").write_bytes(_v1_snapshot([("old", "data", None)]))
    db, manager = open_db()
    assert db.execute("GET", "old") == "data"
    db.execute("SADD", "new", "member")
    manager.save()  # rewritten as version 2
    manager.close()
    db2, _ = open_db()
    assert (db2.execute("GET", "old"), db2.execute("SMEMBERS", "new")) == ("data", ["member"])


def test_unknown_value_type_is_rejected(tmp_path: Path) -> None:
    body = MAGIC + struct.pack(">H", 2) + b"\x01" + struct.pack(">I", 1) + b"k" + b"\x09"
    body += b"\xff" + struct.pack(">Q", 1)
    path = tmp_path / "dump.mkv"
    path.write_bytes(body + struct.pack(">I", zlib.crc32(body)))
    with pytest.raises(PersistenceError, match="unknown value type 9"):
        list(read_snapshot(path))


def test_write_rejects_unknown_values(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        write_snapshot(tmp_path / "x", [("k", 42, None)])  # type: ignore[list-item]


def test_empty_containers_in_a_snapshot_are_skipped(open_db: Opener, tmp_path: Path) -> None:
    write_snapshot(tmp_path / "dump.mkv", [("empty", set(), None), ("ok", "v", None)])
    db, _ = open_db()
    assert db.execute("KEYS", "*") == ["ok"]


# --- restart round trips -----------------------------------------------------------


@pytest.mark.parametrize("mode", ["snapshot", "aof"])
def test_all_types_survive_restart(open_db: Opener, mode: str) -> None:
    options = {"aof_enabled": True} if mode == "aof" else {"save_rules": ((3600, 1),)}
    db, manager = open_db(**options)
    _populate(db)
    manager.close()
    db2, _ = open_db(**options)
    _assert_populated(db2)


def test_aof_rewrite_preserves_all_types(open_db: Opener, tmp_path: Path) -> None:
    db, manager = open_db(aof_enabled=True)
    _populate(db)
    for i in range(500):
        db.execute("RPUSH", "big", str(i))
    manager.background_rewrite_aof()
    manager.wait()
    manager.close()
    db2, _ = open_db(aof_enabled=True)
    _assert_populated_plus_big(db2)


def _assert_populated_plus_big(db: Database) -> None:
    assert db.execute("LLEN", "big") == 500
    assert db.execute("LINDEX", "big", "-1") == "499"
    db.execute("DEL", "big")
    _assert_populated(db)


def test_rewrite_splits_large_containers() -> None:
    items = [
        ("h", {f"f{i}": str(i) for i in range(150)}, None),
        ("l", deque(str(i) for i in range(150)), 1_900_000_000_000),
        ("s", {str(i) for i in range(150)}, None),
    ]
    commands = _items_to_commands(items)
    assert all(len(command) <= 2 + 2 * REWRITE_BATCH for command in commands)
    assert [command[0] for command in commands] == (
        ["HSET"] * 3 + ["RPUSH"] * 3 + ["PEXPIREAT"] + ["SADD"] * 3
    )
    db = Database()
    for command in commands:
        db.execute(*command)
    assert db.execute("HLEN", "h") == db.execute("LLEN", "l") == db.execute("SCARD", "s") == 150
    assert db.execute("LRANGE", "l", "0", "2") == ["0", "1", "2"]
    assert db.execute("PEXPIRETIME", "l") == 1_900_000_000_000


def test_expired_container_in_rewrite_is_deleted_on_replay(clock: ManualClock) -> None:
    commands = _items_to_commands([("s", {"a"}, clock.time_ms() - 1)])
    db = Database(clock=clock)
    for command in commands:
        db.execute(*command)
    assert db.execute("EXISTS", "s") == 0


def test_background_save_copies_containers(
    open_db: Opener, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    real = manager_module.write_snapshot

    def slow(path: Path, items: Any) -> int:
        release.wait(5)
        return real(path, items)

    monkeypatch.setattr(manager_module, "write_snapshot", slow)
    db, manager = open_db()
    db.execute("RPUSH", "l", "before")
    manager.background_save()
    db.execute("RPUSH", "l", "after")  # in-place change while the snapshot is pending
    release.set()
    manager.wait()
    assert list(read_snapshot(tmp_path / "dump.mkv")) == [("l", deque(["before"]), None)]


def test_types_survive_server_restart(server_factory: Callable[..., ServerThread], tmp_path: Path) -> None:
    def start() -> ServerThread:
        manager = PersistenceManager(
            Database(), PersistenceConfig(directory=tmp_path, save_rules=(), aof_enabled=True,
                                          aof_fsync="always"),
        )
        return server_factory(persistence=manager)

    first = start()
    with MiniKVClient(port=first.port) as client:
        client.pipeline([["HSET", "user:1", "name", "Ada", "age", "36"], ["RPUSH", "queue", "j1", "j2"],
                         ["SADD", "tags", "python", "redis"], ["LPOP", "queue"]])
    first.stop()
    second = start()
    with MiniKVClient(port=second.port) as client:
        assert client.execute("HGETALL", "user:1") == ["name", "Ada", "age", "36"]
        assert client.execute("LRANGE", "queue", "0", "-1") == ["j2"]
        assert client.execute("SMEMBERS", "tags") == ["python", "redis"]
