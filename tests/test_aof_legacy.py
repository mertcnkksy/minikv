"""Append-only files of MiniKV 0.4.0-0.7.0 (format version 1): replay, refusal, conversion.

Version 1 files are produced with the current engine and expiry recording off: the
logged command forms did not change, and this writer was checked byte for byte
against MiniKV 0.7.0 on random workloads.
"""

from __future__ import annotations

import logging
import random
from pathlib import Path

import pytest

from minikv import Database, MiniKVError
from minikv.clock import ManualClock
from minikv.errors import PersistenceError
from minikv.persistence import (
    AOF_HEADER,
    AOF_VERSION,
    LegacyReplay,
    PersistenceConfig,
    PersistenceManager,
    aof_version,
    load_aof,
)
from minikv.persistence.legacy import LegacyAofReplayer, LegacyReplayReport
from minikv.protocol import encode_command
from minikv.storage import InMemoryStorage


class V1Writer:
    """Write a version 1 file as MiniKV 0.7.0 did (no header, no DEL for expired keys)."""

    def __init__(self, path: Path, clock: ManualClock) -> None:
        self.path = path
        self.clock = clock
        self.db = Database(clock=clock)
        self.db.storage.record_expired = False
        self._data: list[bytes] = []
        self.db.add_write_listener(lambda cmds: self._data.extend(encode_command(c) for c in cmds))

    def run(self, *command: str) -> None:
        try:
            self.db.execute(*command)
        except MiniKVError:
            pass

    def advance(self, milliseconds: int) -> None:
        self.clock.advance(milliseconds=milliseconds)

    def save(self) -> bytes:
        data = b"".join(self._data)
        self.path.write_bytes(data)
        return data

    def truth(self) -> list[tuple[str, object, int | None]]:
        """The dataset the old server held at the current time."""
        return sorted(self.db.storage.items())


@pytest.fixture
def v1(tmp_path: Path, clock: ManualClock) -> V1Writer:
    return V1Writer(tmp_path / "appendonly.aof", clock)


def open_manager(
    tmp_path: Path, clock: ManualClock, mode: str = "strict"
) -> tuple[Database, PersistenceManager]:
    db = Database(clock=clock)
    config = PersistenceConfig(
        directory=tmp_path, aof_enabled=True, save_rules=(), aof_legacy_replay=LegacyReplay(mode)
    )
    return db, PersistenceManager(db, config)


def analyse(path: Path, clock: ManualClock) -> tuple[Database, LegacyReplayReport]:
    db = Database(clock=clock)
    replayer = LegacyAofReplayer(db, clock.time_ms())
    with db.loading():
        load_aof(path, replayer, repair=False)
        report = replayer.finish()
    return db, report


# --- exact restores and conversion --------------------------------------------------------


def test_exact_file_is_restored_and_converted(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    v1.run("SET", "plain", "1")
    v1.run("SET", "live", "x", "EX", "3600")
    v1.run("INCR", "live_counter")
    v1.run("SET", "gone", "x", "PX", "100")
    v1.run("HSET", "h", "a", "1")
    original = v1.save()
    clock.advance(seconds=10)
    truth = v1.truth()

    db, manager = open_manager(tmp_path, clock)
    assert manager.load() == "aof"
    assert sorted(db.storage.items()) == truth
    assert (tmp_path / "appendonly.aof").read_bytes() == original  # untouched until start()
    manager.start()
    backup = tmp_path / "appendonly.aof.v1.bak"
    assert backup.read_bytes() == original
    assert aof_version(tmp_path / "appendonly.aof") == AOF_VERSION
    db.execute("SET", "after", "upgrade")
    manager.close()

    for _ in range(2):  # later restarts read the converted file
        db, manager = open_manager(tmp_path, clock)
        manager.load()
        manager.start()
        assert sorted(db.storage.items()) == sorted([*truth, ("after", "upgrade", None)])
        manager.close()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "appendonly.aof", "appendonly.aof.v1.bak"
    ]


def test_a_rewritten_old_file_is_exact(v1: V1Writer, tmp_path: Path, clock: ManualClock) -> None:
    # A BGREWRITEAOF on the old server writes only the current state: the recommended
    # way to upgrade.
    v1.run("SET", "n", "5", "PX", "1000")
    v1.run("INCR", "n")
    v1.run("RPUSH", "l", "a", "b")
    v1.run("PEXPIRE", "l", "1000")
    v1.run("LPUSH", "l", "z")
    items = v1.db.storage.items()
    from minikv.persistence.manager import _items_to_commands  # the 0.7.0 rewrite format

    v1.path.write_bytes(b"".join(encode_command(c) for c in _items_to_commands(items)))
    clock.advance(seconds=10)
    db, report = analyse(v1.path, clock)
    assert report.exact and report.affected == 0
    assert len(db.storage) == 0


def test_backup_names_never_collide(v1: V1Writer, tmp_path: Path, clock: ManualClock) -> None:
    (tmp_path / "appendonly.aof.v1.bak").write_bytes(b"older backup")
    v1.run("SET", "k", "v")
    original = v1.save()
    db, manager = open_manager(tmp_path, clock)
    manager.load()
    manager.start()
    manager.close()
    assert (tmp_path / "appendonly.aof.v1.bak").read_bytes() == b"older backup"
    assert (tmp_path / "appendonly.aof.v1.1.bak").read_bytes() == original


def test_start_without_load_refuses_an_old_file(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    v1.run("SET", "k", "v")
    original = v1.save()
    _, manager = open_manager(tmp_path, clock)
    with pytest.raises(PersistenceError, match="load\\(\\) it before start\\(\\)"):
        manager.start()
    assert v1.path.read_bytes() == original


# --- files that cannot be restored exactly --------------------------------------------------


def ambiguous_counter(v1: V1Writer) -> bytes:
    """``SET n 5 PX 1000`` then ``INCR n``: before or after the expiry?"""
    v1.run("SET", "n", "5", "PX", "1000")
    v1.advance(100)
    v1.run("INCR", "n")
    v1.run("SET", "other", "kept")
    return v1.save()


def test_strict_refuses_and_changes_nothing(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    original = ambiguous_counter(v1)
    clock.advance(seconds=10)
    _, manager = open_manager(tmp_path, clock)
    with pytest.raises(PersistenceError) as error:
        manager.load()
    message = str(error.value)
    assert "cannot be restored exactly" in message and "'n'" in message
    assert "--aof-legacy-replay assume-alive" in message and "No file was changed" in message
    assert v1.path.read_bytes() == original
    assert [path.name for path in tmp_path.iterdir()] == ["appendonly.aof"]


def test_assume_alive_applies_commands_to_the_key_as_it_was(
    v1: V1Writer, tmp_path: Path, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    original = ambiguous_counter(v1)
    clock.advance(seconds=10)
    db, manager = open_manager(tmp_path, clock, "assume-alive")
    with caplog.at_level(logging.WARNING):
        manager.load()
    assert "could not be restored exactly" in caplog.text and "'n'" in caplog.text
    assert sorted(db.storage.items()) == [("other", "kept", None)]  # n ran out at T+1000
    manager.start()
    assert (tmp_path / "appendonly.aof.v1.bak").read_bytes() == original
    manager.close()


def test_previous_replays_like_0_7(v1: V1Writer, tmp_path: Path, clock: ManualClock) -> None:
    ambiguous_counter(v1)
    clock.advance(seconds=10)
    db, manager = open_manager(tmp_path, clock, "previous")
    manager.load()
    assert db.execute("GET", "n") == "1"  # what 0.7.0 showed after a restart
    assert db.execute("TTL", "n") == -1


def test_previous_can_still_fail(v1: V1Writer, tmp_path: Path, clock: ManualClock) -> None:
    v1.run("SET", "x", "s", "PX", "1000")
    v1.run("SET", "x", "t", "KEEPTTL")
    v1.advance(2000)
    v1.run("HSET", "x", "f", "v")
    v1.save()
    clock.advance(seconds=1)
    _, manager = open_manager(tmp_path, clock, "previous")
    with pytest.raises(PersistenceError, match="WRONGTYPE"):
        manager.load()
    db, manager = open_manager(tmp_path, clock)  # the analysis restores it exactly
    manager.load()
    assert db.execute("HGETALL", "x") == ["f", "v"]


# --- evidence that decides -----------------------------------------------------------------


def test_later_pexpireat_proves_an_earlier_command_ran_in_time(
    v1: V1Writer, clock: ManualClock
) -> None:
    v1.run("SET", "n", "5", "PX", "1000")
    v1.advance(100)
    v1.run("INCR", "n")
    v1.run("SET", "other", "x")
    v1.run("PEXPIRE", "other", "500")  # logged as PEXPIREAT other T+600: INCR ran before T+600
    v1.save()
    clock.advance(seconds=10)
    db, report = analyse(v1.path, clock)
    assert report.exact and report.decided_alive == 1
    assert len(db.storage) == 0


def test_existence_proof_on_another_key(v1: V1Writer, clock: ManualClock) -> None:
    v1.run("RPUSH", "queue", "a", "b")
    v1.run("PEXPIRE", "queue", "300")
    v1.run("SET", "n", "1", "PX", "1000")
    v1.advance(100)
    v1.run("INCR", "n")
    v1.run("LPOP", "queue")  # logged only because queue existed: before T+300 < T+1000
    v1.save()
    clock.advance(seconds=10)
    _, report = analyse(v1.path, clock)
    assert report.exact and report.decided_alive == 1


def test_failing_command_proves_the_key_had_expired(v1: V1Writer, clock: ManualClock) -> None:
    v1.run("SET", "x", "string", "PX", "1000")
    v1.advance(2000)
    v1.run("SADD", "x", "m")  # WRONGTYPE unless x had expired
    v1.run("SET", "y", "1", "PX", "500")
    v1.advance(100)
    v1.run("INCR", "y")  # after the first expiry, but before its own: undecided by that
    v1.save()
    clock.advance(seconds=10)
    truth = v1.truth()
    db, report = analyse(v1.path, clock)
    assert report.decided_expired == 1
    assert sorted(db.storage.items()) == truth == [("x", {"m"}, None)]
    assert report.undetermined_keys == ("y",)


def test_lower_bound_decides_a_later_command(v1: V1Writer, clock: ManualClock) -> None:
    v1.run("SET", "y", "1", "PX", "500")
    v1.run("SET", "x", "string", "PX", "1000")
    v1.advance(2000)
    v1.run("SADD", "x", "m")  # proves the time is past T+1000 > T+500
    v1.run("INCR", "y")  # so y had expired too: a new counter without TTL
    v1.save()
    clock.advance(seconds=10)
    truth = v1.truth()
    db, report = analyse(v1.path, clock)
    assert report.exact and report.decided_expired == 2
    assert sorted(db.storage.items()) == truth == [("x", {"m"}, None), ("y", "1", None)]


def test_later_reset_makes_the_result_exact(v1: V1Writer, clock: ManualClock) -> None:
    v1.run("SET", "n", "5", "PX", "1000")
    v1.advance(100)
    v1.run("INCR", "n")
    v1.advance(5000)
    v1.run("SET", "n", "fresh")  # whatever INCR did, n is "fresh" now
    v1.save()
    clock.advance(seconds=10)
    db, report = analyse(v1.path, clock)
    assert report.exact and report.affected == 1 and report.decided_alive == 0
    assert db.execute("GET", "n") == "fresh"


def test_later_passed_expiry_makes_the_result_exact(v1: V1Writer, clock: ManualClock) -> None:
    v1.run("RPUSH", "l", "a")
    v1.run("PEXPIRE", "l", "1000")
    v1.advance(100)
    v1.run("RPUSH", "l", "b")
    v1.run("PEXPIRE", "l", "300")  # whatever RPUSH did, l ends at T+400 in every story
    v1.save()
    clock.advance(seconds=10)
    db, report = analyse(v1.path, clock)
    assert report.exact
    assert len(db.storage) == 0


def test_keys_not_yet_expired_are_never_ambiguous(v1: V1Writer, clock: ManualClock) -> None:
    v1.run("SET", "n", "5", "EX", "3600")
    for _ in range(3):
        v1.run("INCR", "n")
    v1.run("HSET", "h", "a", "1")
    v1.run("EXPIRE", "h", "3600")
    v1.run("HSET", "h", "b", "2")
    v1.save()
    clock.advance(seconds=10)
    truth = v1.truth()
    db, report = analyse(v1.path, clock)
    assert report.exact and report.affected == 0
    assert sorted(db.storage.items()) == truth


def test_failure_on_a_key_that_is_not_clean_is_undetermined(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    # Found by fuzzing: an undecided LPUSH leaves the replayed list one element longer,
    # so LPOP does not empty it and a later INCR fails on a key that was missing.
    v1.run("RPUSH", "k", "a")
    v1.run("PEXPIRE", "k", "100")
    v1.advance(200)
    v1.run("LPUSH", "k", "b")  # k had expired: a new list ["b"] without TTL
    v1.run("PEXPIRE", "k", "600000")
    v1.run("LPOP", "k")  # empties and deletes it
    v1.run("INCR", "k")
    v1.save()
    clock.advance(seconds=1)
    assert v1.truth() == [("k", "1", None)]
    _, report = analyse(v1.path, clock)
    assert report.undetermined_keys == ("k",)
    with pytest.raises(PersistenceError, match="cannot be restored exactly"):
        open_manager(tmp_path, clock)[1].load()
    db, manager = open_manager(tmp_path, clock, "assume-alive")
    manager.load()
    assert db.execute("GET", "k") == "1"


def test_wrongtype_on_a_key_with_unchanged_type_is_still_a_proof(
    v1: V1Writer, clock: ManualClock
) -> None:
    v1.run("SET", "x", "s", "PX", "1000")
    v1.run("SET", "x", "t", "KEEPTTL")  # undecided on its own
    v1.advance(2000)
    v1.run("HSET", "x", "f", "v")  # so x had expired with its TTL: SET KEEPTTL ran in time
    v1.save()
    clock.advance(seconds=1)
    db, report = analyse(v1.path, clock)
    assert report.exact and report.decided_expired == 1
    assert db.execute("HGETALL", "x") == ["f", "v"]


# --- migration safety ------------------------------------------------------------------------


def files(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.iterdir())}


def legacy_dataset(v1: V1Writer, clock: ManualClock) -> tuple[bytes, list[object]]:
    v1.run("SET", "a", "1")
    v1.run("HSET", "h", "f", "v")
    v1.run("SET", "t", "x", "EX", "3600")
    original = v1.save()
    clock.advance(seconds=1)
    return original, v1.truth()


def start_after_load(tmp_path: Path, clock: ManualClock) -> tuple[Database, PersistenceManager]:
    db, manager = open_manager(tmp_path, clock)
    manager.load()
    manager.start()
    return db, manager


def assert_converts_on_restart(tmp_path: Path, clock: ManualClock, truth: list[object]) -> None:
    db, manager = start_after_load(tmp_path, clock)
    assert sorted(db.storage.items()) == truth
    manager.close()
    assert aof_version(tmp_path / "appendonly.aof") == AOF_VERSION
    db, manager = start_after_load(tmp_path, clock)
    assert sorted(db.storage.items()) == truth
    manager.close()


def test_backup_write_failure_leaves_everything_unchanged(
    v1: V1Writer, tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    original, truth = legacy_dataset(v1, clock)
    db, manager = open_manager(tmp_path, clock)
    manager.load()
    real_fsync = os.fsync

    def failing_fsync(fd: int) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "fsync", failing_fsync)  # the backup's fsync fails
    with pytest.raises(PersistenceError, match="original file is unchanged"):
        manager.start()
    monkeypatch.setattr(os, "fsync", real_fsync)
    assert files(tmp_path) == {"appendonly.aof": original}  # no backup, no temporary file
    assert_converts_on_restart(tmp_path, clock, truth)


def test_backup_is_verified_before_the_original_is_replaced(
    v1: V1Writer, tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    import minikv.persistence.manager as manager_module

    original, truth = legacy_dataset(v1, clock)
    real_atomic_write = manager_module.atomic_write

    @contextlib.contextmanager
    def lossy_atomic_write(path: Path):  # type: ignore[no-untyped-def]
        with real_atomic_write(path) as handle:
            class Lossy:
                def write(self, data: bytes) -> int:
                    return handle.write(data[:-1])  # silently drops a byte

            yield Lossy()

    monkeypatch.setattr(manager_module, "atomic_write", lossy_atomic_write)
    _, manager = open_manager(tmp_path, clock)
    manager.load()
    with pytest.raises(PersistenceError, match="backup copy does not match"):
        manager.start()
    assert files(tmp_path) == {"appendonly.aof": original}  # the bad copy was removed
    monkeypatch.setattr(manager_module, "atomic_write", real_atomic_write)
    assert_converts_on_restart(tmp_path, clock, truth)


@pytest.mark.parametrize("failure", ["fsync", "replace"])
def test_conversion_failure_keeps_the_original_and_the_backup(
    v1: V1Writer, tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    original, truth = legacy_dataset(v1, clock)
    if failure == "fsync":  # the new file cannot be made durable
        def broken(self: PersistenceManager, path: Path, items: object) -> None:
            path.write_bytes(b"partial")
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(PersistenceManager, "_write_rewrite_file", broken)
    else:  # the atomic replace itself fails
        def refuse(self: Path, target: object) -> Path:
            raise PermissionError(13, "Access is denied")

        monkeypatch.setattr(Path, "replace", refuse)
    _, manager = open_manager(tmp_path, clock)
    manager.load()
    with pytest.raises(PersistenceError, match="original file is unchanged"):
        manager.start()
    monkeypatch.undo()
    assert files(tmp_path) == {"appendonly.aof": original, "appendonly.aof.v1.bak": original}

    assert_converts_on_restart(tmp_path, clock, truth)  # the retry makes a second backup
    assert files(tmp_path)["appendonly.aof.v1.bak"] == original
    assert files(tmp_path)["appendonly.aof.v1.1.bak"] == original


def test_crash_between_backup_and_replace(
    v1: V1Writer, tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, truth = legacy_dataset(v1, clock)

    class Crash(BaseException):
        pass

    def crash(self: PersistenceManager) -> None:
        raise Crash  # the process dies after the backup

    monkeypatch.setattr(PersistenceManager, "_write_base_aof", crash)
    _, manager = open_manager(tmp_path, clock)
    manager.load()
    with pytest.raises(Crash):
        manager.start()
    monkeypatch.undo()
    assert files(tmp_path)["appendonly.aof"] == original
    assert_converts_on_restart(tmp_path, clock, truth)


def test_crash_after_replace(v1: V1Writer, tmp_path: Path, clock: ManualClock) -> None:
    original, truth = legacy_dataset(v1, clock)
    _, manager = open_manager(tmp_path, clock)
    manager.load()
    manager._convert_legacy_aof()  # converted, then the process dies before opening the log
    assert aof_version(tmp_path / "appendonly.aof") == AOF_VERSION
    assert_converts_on_restart(tmp_path, clock, truth)
    assert sorted(files(tmp_path)) == ["appendonly.aof", "appendonly.aof.v1.bak"]
    assert files(tmp_path)["appendonly.aof.v1.bak"] == original


def test_repeated_conversion_never_overwrites_backups(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    original, truth = legacy_dataset(v1, clock)
    for _ in range(3):  # e.g. an operator copies the old file back each time
        (tmp_path / "appendonly.aof").write_bytes(original)
        _, manager = start_after_load(tmp_path, clock)
        manager.close()
    backups = {name: data for name, data in files(tmp_path).items() if name.endswith(".bak")}
    assert backups == {
        "appendonly.aof.v1.bak": original,
        "appendonly.aof.v1.1.bak": original,
        "appendonly.aof.v1.2.bak": original,
    }


def test_file_changed_after_load_is_not_converted(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    original, _ = legacy_dataset(v1, clock)
    _, manager = open_manager(tmp_path, clock)
    manager.load()
    changed = original + encode_command(["SET", "late", "write"])
    v1.path.write_bytes(changed)
    with pytest.raises(PersistenceError, match="changed after it was loaded"):
        manager.start()
    assert files(tmp_path) == {"appendonly.aof": changed}


@pytest.mark.parametrize("length", range(1, len(encode_command(AOF_HEADER))))
def test_cut_off_header_is_never_read_as_an_old_file(
    tmp_path: Path, clock: ManualClock, length: int
) -> None:
    path = tmp_path / "appendonly.aof"
    path.write_bytes(encode_command(AOF_HEADER)[:length])
    assert aof_version(path) is None
    db, manager = start_after_load(tmp_path, clock)
    db.execute("SET", "k", "v")
    manager.close()
    assert sorted(files(tmp_path)) == ["appendonly.aof"]  # no conversion, no backup
    assert path.read_bytes().startswith(encode_command(AOF_HEADER))
    db, manager = start_after_load(tmp_path, clock)
    assert db.execute("GET", "k") == "v"
    manager.close()


@pytest.mark.parametrize("tail", [b"", b"*3\r\n$3\r\nSET\r\n$1"])
def test_strict_refusal_keeps_every_byte(
    v1: V1Writer, tmp_path: Path, clock: ManualClock, tail: bytes
) -> None:
    v1.run("RPUSH", "l", "a")
    v1.run("PEXPIRE", "l", "100")
    v1.advance(50)
    v1.run("RPUSH", "l", "b")
    data = v1.save() + tail
    v1.path.write_bytes(data)
    stat = v1.path.stat()
    clock.advance(seconds=10)
    for _ in range(2):  # refusing again changes nothing either
        with pytest.raises(PersistenceError, match="cannot be restored exactly"):
            open_manager(tmp_path, clock)[1].load()
    assert files(tmp_path) == {"appendonly.aof": data}
    assert v1.path.stat().st_mtime_ns == stat.st_mtime_ns


# --- damaged old files ------------------------------------------------------------------------


def test_truncated_old_file_is_kept_whole_in_the_backup(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    v1.run("SET", "a", "1")
    data = v1.save() + encode_command(["SET", "b", "2"])[:-4]
    v1.path.write_bytes(data)
    db, manager = open_manager(tmp_path, clock)
    manager.load()
    assert v1.path.read_bytes() == data  # not repaired in place
    manager.start()
    assert (tmp_path / "appendonly.aof.v1.bak").read_bytes() == data
    assert v1.path.read_bytes().startswith(encode_command(AOF_HEADER))
    assert db.execute("KEYS", "*") == ["a"]
    manager.close()


def test_truncated_old_file_without_permission(
    v1: V1Writer, tmp_path: Path, clock: ManualClock
) -> None:
    v1.run("SET", "a", "1")
    v1.path.write_bytes(v1.save() + b"*3\r\n$3\r\nSET")
    db = Database(clock=clock)
    config = PersistenceConfig(directory=tmp_path, aof_enabled=True, aof_load_truncated=False)
    with pytest.raises(PersistenceError, match="incomplete command"):
        PersistenceManager(db, config).load()


def test_corrupted_old_file_is_refused(v1: V1Writer, tmp_path: Path, clock: ManualClock) -> None:
    v1.run("SET", "a", "1")
    v1.path.write_bytes(v1.save() + b"*1\r\n$x\r\n")
    with pytest.raises(PersistenceError, match="corrupted"):
        open_manager(tmp_path, clock)[1].load()


# --- soundness on random workloads -------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_analysis_never_misreports_a_key(tmp_path: Path, seed: int) -> None:
    """Every key the analysis calls determined has its true value; exact means all do."""
    rng = random.Random(seed)
    clock = ManualClock()
    writer = V1Writer(tmp_path / "appendonly.aof", clock)
    keys = rng.choice([4, 15, 60])
    for _ in range(rng.choice([60, 400])):
        key = f"k{rng.randrange(keys)}"
        ms = str(rng.choice([50, 500, 3000, 60_000]))
        writer.run(*rng.choice([
            ["SET", key, "v"], ["SET", key, "v", "PX", ms], ["SET", key, "w", "KEEPTTL"],
            ["SET", key, "x", "XX", "KEEPTTL"], ["SET", key, "v", "NX", "PX", ms],
            ["DEL", key], ["GET", key], ["INCR", key], ["PEXPIRE", key, ms], ["EXPIRE", key, "-1"],
            ["PERSIST", key], ["HSET", key, "f", "v"], ["HDEL", key, "f"],
            ["HINCRBY", key, "c", "1"], ["LPUSH", key, "a"], ["RPOP", key],
            ["SADD", key, f"m{rng.randrange(3)}"], ["SREM", key, "m0"],
        ]))
        if rng.random() < 0.3:
            writer.advance(rng.randrange(1, 1200))
    writer.save()
    clock.advance(milliseconds=rng.choice([0, 1000, 120_000]))
    truth = {key: (value, expiry) for key, value, expiry in writer.truth()}
    db, report = analyse(writer.path, clock)
    loaded = {key: (value, expiry) for key, value, expiry in db.storage.items()}
    for key in set(truth) | set(loaded):
        if key not in report.undetermined_keys:
            assert loaded.get(key) == truth.get(key), key
    assert report.exact == (not report.undetermined_keys)
    if report.exact:
        assert loaded == truth


def test_cli_option(tmp_path: Path) -> None:
    from minikv.cli.app import build_parser

    assert build_parser().parse_args(["serve"]).aof_legacy_replay == "strict"
    args = build_parser().parse_args(["serve", "--aof-legacy-replay", "assume-alive"])
    assert args.aof_legacy_replay == "assume-alive"
    with pytest.raises(SystemExit):
        build_parser().parse_args(["serve", "--aof-legacy-replay", "guess"])
