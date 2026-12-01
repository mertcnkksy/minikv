"""Expiry and the append-only file: expired keys are logged as DEL, loading never expires.

Regression tests for a bug present since the AOF was added (0.4.0): commands that keep
a key's TTL (``INCR``, ``SET ... KEEPTTL``, container writes) were replayed against the
current clock, so a key whose TTL had passed by the restart came back without a TTL, or
the log could no longer be loaded (``WRONGTYPE``). Every test uses a ``ManualClock``.
"""

from __future__ import annotations

import random
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from minikv import Database, MiniKVError
from minikv.clock import ManualClock
from minikv.errors import PersistenceError
from minikv.persistence import (
    AOF_HEADER,
    AOF_VERSION,
    LEGACY_AOF_VERSION,
    AppendOnlyFile,
    FsyncPolicy,
    PersistenceConfig,
    PersistenceManager,
    aof_version,
    load_aof,
)
from minikv.protocol import RequestParser, encode_command
from minikv.storage import InMemoryStorage, MemoryConfig
from tests.test_eviction import assert_consistent

Opener = Callable[..., tuple[Database, PersistenceManager]]
HEADER = encode_command(AOF_HEADER)


@pytest.fixture
def open_db(tmp_path: Path, clock: ManualClock) -> Iterator[Opener]:
    """Open a database on ``tmp_path`` with the AOF on, loading what earlier runs wrote."""
    managers: list[PersistenceManager] = []

    def opener(
        memory: MemoryConfig | None = None, group_commit: bool = False, **config: Any
    ) -> tuple[Database, PersistenceManager]:
        config.setdefault("directory", tmp_path)
        config.setdefault("save_rules", ())
        config.setdefault("aof_enabled", True)
        db = Database(InMemoryStorage(clock, memory=memory, rng=random.Random(7)))
        manager = PersistenceManager(db, PersistenceConfig(**config))
        manager.load()
        manager.start(group_commit=group_commit)
        managers.append(manager)
        return db, manager

    yield opener
    for manager in managers:
        manager.close(final_save=False)


def logged(path: Path) -> list[list[str]]:
    """Parse every command in an append-only file."""
    parser = RequestParser()
    parser.feed(path.read_bytes())
    commands = []
    while (command := parser.next_command()) is not None:
        commands.append(command)
    return commands


def restart(
    open_db: Opener, manager: PersistenceManager, **config: Any
) -> tuple[Database, PersistenceManager]:
    manager.close(final_save=False)
    return open_db(**config)


# --- the reported scenarios -----------------------------------------------------------


def test_incr_on_volatile_counter_then_expiry(open_db: Opener, clock: ManualClock) -> None:
    db, manager = open_db()
    db.execute("SET", "n", "5", "PX", "1000")
    clock.advance(milliseconds=100)
    db.execute("INCR", "n")
    manager.close()

    clock.advance(milliseconds=500)  # restart before the expiry: value and TTL kept
    db, manager = open_db()
    assert db.execute("GET", "n") == "6"
    assert db.execute("PTTL", "n") == 400
    clock.advance(seconds=5)  # restart after it: gone (was: "1" without a TTL)
    assert restart(open_db, manager)[0].execute("EXISTS", "n") == 0


def test_set_keepttl_then_expiry(open_db: Opener, clock: ManualClock) -> None:
    db, manager = open_db()
    db.execute("SET", "k", "a", "EX", "1")
    db.execute("SET", "k", "b", "KEEPTTL")
    manager.close()
    clock.advance(seconds=5)
    db, manager = open_db()
    assert db.execute("EXISTS", "k") == 0
    db.execute("SET", "k", "fresh")
    clock.advance(seconds=5)
    assert restart(open_db, manager)[0].execute("GET", "k") == "fresh"


@pytest.mark.parametrize(
    ("create", "add", "read", "expected"),
    [
        (["HSET", "c", "a", "1"], ["HSET", "c", "b", "2"], ["HGETALL", "c"], ["a", "1", "b", "2"]),
        (["RPUSH", "c", "a"], ["LPUSH", "c", "z"], ["LRANGE", "c", "0", "-1"], ["z", "a"]),
        (["RPUSH", "c", "a"], ["RPUSH", "c", "b"], ["LRANGE", "c", "0", "-1"], ["a", "b"]),
        (["SADD", "c", "a"], ["SADD", "c", "b"], ["SMEMBERS", "c"], ["a", "b"]),
    ],
)
def test_container_write_on_volatile_key(
    open_db: Opener,
    clock: ManualClock,
    create: list[str],
    add: list[str],
    read: list[str],
    expected: list[str],
) -> None:
    db, manager = open_db()
    db.execute(*create)
    db.execute("PEXPIRE", "c", "1000")
    db.execute(*add)
    clock.advance(milliseconds=500)
    db, manager = restart(open_db, manager)
    assert db.execute(*read) == expected
    assert db.execute("PTTL", "c") == 500
    clock.advance(seconds=5)
    db, manager = restart(open_db, manager)
    assert db.execute("EXISTS", "c") == 0


@pytest.mark.parametrize("expire_by", ["lazy", "active", "next-command"])
def test_expired_key_recreated_with_another_type(
    open_db: Opener, clock: ManualClock, tmp_path: Path, expire_by: str
) -> None:
    db, manager = open_db()
    db.execute("SET", "x", "string", "PX", "1000")
    db.execute("SET", "x", "kept", "KEEPTTL")
    clock.advance(seconds=2)
    if expire_by == "lazy":
        assert db.storage.get("x") is None  # a read path that is not a command
    elif expire_by == "active":
        assert db.remove_expired() == 1  # the server's periodic purge
    db.execute("HSET", "x", "field", "value")
    manager.close()
    commands = logged(tmp_path / "appendonly.aof")
    assert commands[-2:] == [["DEL", "x"], ["HSET", "x", "field", "value"]]

    clock.advance(seconds=10)
    for _ in range(3):  # several restarts keep it
        db, manager = open_db()
        assert db.execute("HGETALL", "x") == ["field", "value"]
        assert db.execute("TTL", "x") == -1
        manager.close()


# --- how expirations are logged ---------------------------------------------------------


def test_expired_keys_are_logged_before_the_command(clock: ManualClock) -> None:
    db = Database(clock=clock)
    log: list[list[str]] = []
    db.add_write_listener(lambda commands: log.extend(list(c) for c in commands))
    db.execute("SET", "a", "1", "PX", "100")
    db.execute("SET", "b", "2", "PX", "200")
    clock.advance(milliseconds=500)
    log.clear()
    db.execute("SET", "a", "new")
    assert log == [["DEL", "a"], ["DEL", "b"], ["SET", "a", "new"]]


def test_read_command_logs_expired_key(clock: ManualClock) -> None:
    db = Database(clock=clock)
    log: list[list[str]] = []
    db.add_write_listener(lambda commands: log.extend(list(c) for c in commands))
    db.execute("SET", "a", "1", "PX", "100")
    clock.advance(milliseconds=100)
    log.clear()
    assert db.execute("GET", "a") is None
    assert log == [["DEL", "a"]]
    assert db.execute("GET", "a") is None
    assert log == [["DEL", "a"]]  # logged once


def test_failed_command_still_logs_expired_keys(clock: ManualClock) -> None:
    db = Database(clock=clock)
    log: list[list[str]] = []
    db.add_write_listener(lambda commands: log.extend(list(c) for c in commands))
    db.execute("SET", "s", "string")
    db.execute("SADD", "gone", "m")
    db.execute("PEXPIRE", "gone", "10")
    clock.advance(milliseconds=10)
    log.clear()
    with pytest.raises(MiniKVError, match="WRONGTYPE"):
        db.execute("SINTER", "gone", "s")
    assert log == [["DEL", "gone"]]


def test_active_expiry_logs_dels(clock: ManualClock) -> None:
    db = Database(clock=clock)
    log: list[list[str]] = []
    db.add_write_listener(lambda commands: log.extend(list(c) for c in commands))
    for key in ("a", "b", "c"):
        db.execute("SET", key, "v", "PX", "50")
    clock.advance(milliseconds=50)
    log.clear()
    assert db.remove_expired() == 3
    assert sorted(command[1] for command in log) == ["a", "b", "c"]
    assert all(command[0] == "DEL" for command in log)


def test_expired_eviction_candidate_is_logged_once(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock, memory=MemoryConfig(1, "volatile-ttl"))
    db = Database(storage)
    log: list[list[str]] = []
    db.add_write_listener(lambda commands: log.extend(list(c) for c in commands))
    with db.loading():  # over the limit without evicting
        db.execute("SET", "k", "v", "PX", "10")
    storage.expiry_paused = True  # keep it until the eviction picks it
    clock.advance(milliseconds=10)
    storage.expiry_paused = False
    log.clear()
    db.execute("PING")
    assert log.count(["DEL", "k"]) == 1
    assert db.evicted_keys == 0  # it expired; it was not evicted


def test_storage_alone_does_not_record_expirations(clock: ManualClock) -> None:
    storage = InMemoryStorage(clock)
    storage.set("k", "v", clock.time_ms() + 10)
    clock.advance(milliseconds=10)
    assert storage.get("k") is None
    assert storage.take_expired() == []  # nothing accumulates without an engine
    storage.record_expired = True
    storage.set("k", "v", clock.time_ms() + 10)
    clock.advance(milliseconds=10)
    assert storage.remove_expired() == 1
    assert storage.take_expired() == ["k"]
    assert storage.take_expired() == []


# --- loading ------------------------------------------------------------------------------


def test_loading_pauses_expiry_and_purges_at_the_end(clock: ManualClock) -> None:
    db = Database(clock=clock)
    log: list[list[str]] = []
    past = str(clock.time_ms() - 1)
    with db.loading():
        db.execute("SET", "k", "1", "PXAT", past)
        assert db.storage.expiry_paused
        db.execute("INCR", "k")  # the key is still there, with its TTL
        db.execute("SET", "h", "x")
        db.execute("PEXPIREAT", "h", past)  # sets the expiry, does not delete
        assert db.storage.peek("k") == "2" and db.storage.peek("h") == "x"
        assert db.storage.get_expiry("k") == int(past)
        assert db.storage.remove_expired() == 0
    assert not db.storage.expiry_paused
    assert len(db.storage) == 0  # purged when loading ended
    db.add_write_listener(lambda commands: log.extend(list(c) for c in commands))
    db.remove_expired()
    assert sorted(log) == [["DEL", "h"], ["DEL", "k"]]  # logged once a listener exists


def test_loading_with_expiry_replays_like_0_7(clock: ManualClock) -> None:
    db = Database(clock=clock)
    past = str(clock.time_ms() - 1)
    with db.loading(expire=True):
        db.execute("SET", "k", "1", "PXAT", past)
        db.execute("INCR", "k")
    assert db.execute("GET", "k") == "1"
    assert db.execute("TTL", "k") == -1


def test_expired_keys_are_purged_and_logged_before_clients(
    open_db: Opener, clock: ManualClock, tmp_path: Path
) -> None:
    db, manager = open_db()
    db.execute("SET", "k", "v", "PX", "1000")
    manager.close()
    clock.advance(seconds=2)
    db, manager = open_db()
    assert db.storage.peek("k") is None
    assert logged(tmp_path / "appendonly.aof")[-1] == ["DEL", "k"]  # before any client
    db.execute("HSET", "k", "f", "v")
    db, manager = restart(open_db, manager)
    assert db.execute("HGETALL", "k") == ["f", "v"]


# --- rewrites, snapshots, eviction, group commit ----------------------------------------


@pytest.fixture
def blocked_rewrite(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Make BGREWRITEAOF wait for the returned event before writing its file."""
    release = threading.Event()
    original = PersistenceManager._write_rewrite_file

    def slow(self: PersistenceManager, path: Path, items: Any) -> None:
        if threading.current_thread().name == "minikv-aofrw":  # not the base file in start()
            release.wait(5)
        original(self, path, items)

    monkeypatch.setattr(PersistenceManager, "_write_rewrite_file", slow)
    return release


@pytest.mark.parametrize("when", ["before", "during", "after"])
def test_rewrite_and_expiry(
    open_db: Opener, clock: ManualClock, tmp_path: Path, blocked_rewrite: threading.Event,
    when: str,
) -> None:
    db, manager = open_db()
    db.execute("SET", "x", "1", "PX", "1000")
    db.execute("INCR", "x")
    db.execute("SET", "keep", "v")
    if when == "before":
        clock.advance(seconds=2)
        db.remove_expired()
    manager.background_rewrite_aof()
    if when == "during":
        clock.advance(seconds=2)
        db.remove_expired()  # the DEL goes to the old file and the rewrite buffer
    blocked_rewrite.set()
    manager.wait()
    if when == "after":
        clock.advance(seconds=2)
    db.execute("HSET", "x", "f", "v")
    assert logged(tmp_path / "appendonly.aof")[0] == list(AOF_HEADER)
    clock.advance(seconds=5)
    db, manager = restart(open_db, manager)
    assert db.execute("HGETALL", "x") == ["f", "v"]
    assert db.execute("GET", "keep") == "v"


def test_snapshot_and_aof_together(open_db: Opener, clock: ManualClock, tmp_path: Path) -> None:
    db, manager = open_db(save_rules=((3600, 1),))
    db.execute("SET", "n", "5", "PX", "1000")
    db.execute("INCR", "n")
    db.execute("SET", "s", "kept")
    manager.save()
    clock.advance(seconds=2)
    db.execute("LPUSH", "n", "new")  # recreated as a list after the expiry
    manager.close()  # also writes a final snapshot
    clock.advance(seconds=2)
    db, manager = open_db(save_rules=((3600, 1),))  # the AOF wins
    assert db.execute("LRANGE", "n", "0", "-1") == ["new"]
    assert db.execute("GET", "s") == "kept"
    manager.close(final_save=False)
    db, manager = open_db(aof_enabled=False)  # the snapshot alone agrees
    assert db.execute("LRANGE", "n", "0", "-1") == ["new"]
    assert db.execute("GET", "s") == "kept"


@pytest.mark.parametrize("group_commit", [False, True])
def test_group_commit_always_logs_expiry_in_order(
    open_db: Opener, clock: ManualClock, tmp_path: Path, group_commit: bool
) -> None:
    db, manager = open_db(group_commit=group_commit, aof_fsync=FsyncPolicy.ALWAYS)
    db.execute("SET", "x", "1", "PX", "100")
    manager.commit()
    clock.advance(milliseconds=100)
    db.execute("SADD", "x", "m")  # expires x lazily, then recreates it
    assert manager.needs_commit == group_commit
    manager.commit()  # what the server does before replying
    # What is on disk now (a crash here would keep exactly this):
    assert logged(tmp_path / "appendonly.aof")[-2:] == [["DEL", "x"], ["SADD", "x", "m"]]
    clock.advance(seconds=1)
    db.remove_expired()
    assert not manager.needs_commit  # nothing expired: nothing to commit
    replay = Database(clock=clock)
    with replay.loading():
        load_aof(tmp_path / "appendonly.aof", replay.execute)
    assert replay.execute("SMEMBERS", "x") == ["m"]


def test_eviction_and_expiry_in_one_workload(open_db: Opener, clock: ManualClock) -> None:
    rng = random.Random(3)
    memory = MemoryConfig(4_000, "allkeys-lru")
    db, manager = open_db(memory=memory)
    evicted = 0
    for step in range(1_500):
        key = f"k{rng.randrange(30)}"
        command = rng.choice([
            ["SET", key, "v" * 40, "PX", str(rng.randrange(1, 3000))], ["INCR", key],
            ["HSET", key, f"f{rng.randrange(5)}", "v" * 20], ["RPUSH", key, "x" * 30],
            ["SADD", key, f"m{rng.randrange(9)}"], ["PEXPIRE", key, "500"], ["GET", key],
            ["SET", key, "v", "KEEPTTL"],
        ])
        try:
            db.execute(*command)
        except MiniKVError:
            pass
        clock.advance(milliseconds=rng.randrange(0, 200))
        if step % 300 == 299:
            manager.close(final_save=False)
            clock.advance(milliseconds=rng.randrange(0, 2000))
            expected = sorted(db.storage.items())
            evicted += db.evicted_keys
            db, manager = open_db(memory=memory)
            assert sorted(db.storage.items()) == expected
            assert_consistent(db.storage)  # type: ignore[arg-type]
    assert evicted > 0


@pytest.mark.parametrize("seed", range(6))
def test_random_workload_survives_restarts(
    open_db: Opener, clock: ManualClock, seed: int
) -> None:
    rng = random.Random(seed)
    db, manager = open_db(aof_fsync=rng.choice(["always", "everysec", "no"]))
    for step in range(400):
        key = f"k{rng.randrange(12)}"
        command = rng.choice([
            ["SET", key, "v", "PX", str(rng.randrange(1, 2000))], ["SET", key, "w", "KEEPTTL"],
            ["INCRBY", key, "2"], ["HINCRBY", key, "f", "1"], ["LPUSH", key, "a"],
            ["RPOP", key], ["SADD", key, "m"], ["SREM", key, "m"], ["EXPIRE", key, "1"],
            ["PERSIST", key], ["DEL", key], ["GET", key], ["EXPIRE", key, "-5"],
        ])
        try:
            db.execute(*command)
        except MiniKVError:
            pass
        roll = rng.random()
        if roll < 0.3:
            clock.advance(milliseconds=rng.randrange(1, 900))
        elif roll < 0.35:
            db.remove_expired()
        elif roll < 0.37:
            manager.background_rewrite_aof()
            manager.wait()
        if rng.random() < 0.04:
            manager.close(final_save=False)
            clock.advance(milliseconds=rng.randrange(0, 3000))
            expected = sorted(db.storage.items())
            db, manager = open_db()
            assert sorted(db.storage.items()) == expected


# --- file format ------------------------------------------------------------------------


def test_new_files_start_with_the_header(open_db: Opener, tmp_path: Path) -> None:
    db, manager = open_db()
    db.execute("SET", "k", "v")
    manager.close()
    path = tmp_path / "appendonly.aof"
    assert path.read_bytes().startswith(HEADER)
    assert aof_version(path) == AOF_VERSION


def test_aof_version_detection(tmp_path: Path) -> None:
    path = tmp_path / "a.aof"
    assert aof_version(path) is None  # missing
    path.write_bytes(b"")
    assert aof_version(path) is None
    path.write_bytes(HEADER[:7])  # a crash while creating the file
    assert aof_version(path) is None
    path.write_bytes(encode_command(["SET", "k", "v"]))
    assert aof_version(path) == LEGACY_AOF_VERSION
    path.write_bytes(b"*2\r\n$")  # an old file cut off in its first command
    assert aof_version(path) is None
    path.write_bytes(HEADER + encode_command(["SET", "k", "v"]))
    assert aof_version(path) == AOF_VERSION
    path.write_bytes(encode_command(["MINIKV-AOF", "3"]))
    assert aof_version(path) == 3
    path.write_bytes(encode_command(["MINIKV-AOF", "x"]))
    with pytest.raises(PersistenceError, match="invalid version"):
        aof_version(path)


def test_newer_format_is_refused(tmp_path: Path, clock: ManualClock) -> None:
    path = tmp_path / "appendonly.aof"
    original = encode_command(["MINIKV-AOF", "3"]) + encode_command(["SET", "k", "v"])
    path.write_bytes(original)
    manager = PersistenceManager(
        Database(clock=clock), PersistenceConfig(directory=tmp_path, aof_enabled=True)
    )
    with pytest.raises(PersistenceError, match="format version '3'"):
        manager.load()
    with pytest.raises(PersistenceError, match="format version 3"):
        AppendOnlyFile(path).open()
    assert path.read_bytes() == original


def test_header_only_at_the_start(tmp_path: Path) -> None:
    path = tmp_path / "a.aof"
    path.write_bytes(HEADER + encode_command(["SET", "k", "v"]) + HEADER)
    with pytest.raises(PersistenceError, match="invalid command .*unknown command 'MINIKV-AOF'"):
        load_aof(path, Database().execute)


def test_cannot_append_to_an_old_file(tmp_path: Path) -> None:
    path = tmp_path / "a.aof"
    original = encode_command(["SET", "k", "v"])
    path.write_bytes(original)
    with pytest.raises(PersistenceError, match="format version 1"):
        AppendOnlyFile(path).open()
    assert path.read_bytes() == original


# --- damaged files ------------------------------------------------------------------------


def test_truncated_tail_of_new_file_is_repaired(
    open_db: Opener, clock: ManualClock, tmp_path: Path
) -> None:
    db, manager = open_db()
    db.execute("SET", "a", "1", "PX", "1000")
    db.execute("INCR", "a")
    manager.close()
    path = tmp_path / "appendonly.aof"
    path.write_bytes(path.read_bytes() + encode_command(["SET", "b", "2"])[:-3])
    clock.advance(milliseconds=500)
    db, manager = open_db()
    assert db.execute("GET", "a") == "2" and db.execute("EXISTS", "b") == 0
    db.execute("SET", "c", "3")
    db, manager = restart(open_db, manager)
    assert sorted(db.execute("KEYS", "*")) == ["a", "c"]  # type: ignore[type-var]


def test_file_cut_inside_the_header(open_db: Opener, tmp_path: Path) -> None:
    (tmp_path / "appendonly.aof").write_bytes(HEADER[:9])
    db, manager = open_db()
    db.execute("SET", "k", "v")
    db, manager = restart(open_db, manager)
    assert db.execute("GET", "k") == "v"
    assert (tmp_path / "appendonly.aof").read_bytes().startswith(HEADER)


def test_corrupted_new_file_is_refused(tmp_path: Path, clock: ManualClock) -> None:
    path = tmp_path / "appendonly.aof"
    path.write_bytes(HEADER + encode_command(["SET", "k", "v"]) + b"garbage\r\n*x\r\n")
    manager = PersistenceManager(
        Database(clock=clock), PersistenceConfig(directory=tmp_path, aof_enabled=True)
    )
    with pytest.raises(PersistenceError):
        manager.load()
