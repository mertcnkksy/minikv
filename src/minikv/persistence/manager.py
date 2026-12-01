"""Coordinate snapshots and the append-only file for one database.

Lifecycle::

    manager = PersistenceManager(db, PersistenceConfig(directory=Path("data")))
    manager.load()      # restore data from disk
    manager.start()     # begin logging writes and accept SAVE/BGSAVE/...
    ...                 # call manager.cron() periodically (the server does)
    manager.close()     # final fsync and, if save rules exist, a last snapshot

Background work runs in threads. A background job first takes a consistent
copy of the dataset while holding the database lock (cheap: references to
immutable strings), then writes it without blocking command execution.

Append-only files written by MiniKV 0.7.0 or earlier (format version 1) are
replayed by :mod:`minikv.persistence.legacy`. If they can be restored exactly,
or the operator chose how to resolve what cannot (``aof_legacy_replay``),
:meth:`PersistenceManager.start` keeps the original as a backup and converts
the log to the current format before anything is appended.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from minikv.engine import Database
from minikv.errors import CommandError, PersistenceError
from minikv.persistence.aof import (
    LEGACY_AOF_VERSION,
    AppendOnlyFile,
    FsyncPolicy,
    aof_version,
    load_aof,
    write_aof,
)
from minikv.persistence.fileutil import atomic_write, fsync_directory, temp_path_for
from minikv.persistence.legacy import LegacyAofReplayer, LegacyReplay
from minikv.persistence.snapshot import SnapshotItem, read_snapshot, write_snapshot
from minikv.storage.values import is_empty

logger = logging.getLogger("minikv.persistence")

DEFAULT_SAVE_RULES: tuple[tuple[int, int], ...] = ((3600, 1), (300, 100), (60, 10_000))
"""Redis' default ``save`` points: (seconds, minimum changes)."""

_SAVE_RETRY_DELAY_MS = 5_000
"""Pause before an automatic save retries after a failure."""


@dataclass(frozen=True, slots=True)
class PersistenceConfig:
    """Persistence settings.

    Attributes:
        directory: Folder holding the snapshot and the append-only file.
        snapshot_filename: Snapshot file name.
        save_rules: Automatic snapshot rules as ``(seconds, changes)`` pairs:
            save when at least ``changes`` writes happened and ``seconds``
            passed since the last save. Empty disables automatic and shutdown
            snapshots (``SAVE``/``BGSAVE`` still work).
        aof_enabled: Whether to log every write to the append-only file.
        aof_filename: Append-only file name.
        aof_fsync: Durability policy for the append-only file.
        aof_load_truncated: Accept (and repair) a log whose last command was
            cut off by a crash.
        aof_rewrite_percentage: Automatically rewrite the log when it grew by
            this percentage since the last rewrite; ``0`` disables.
        aof_rewrite_min_size: Never auto-rewrite logs smaller than this (bytes).
        aof_legacy_replay: What to do when an append-only file written by
            MiniKV 0.7.0 or earlier cannot be restored exactly (see
            :class:`~minikv.persistence.legacy.LegacyReplay`).
    """

    directory: Path = field(default_factory=lambda: Path("."))
    snapshot_filename: str = "dump.mkv"
    save_rules: tuple[tuple[int, int], ...] = DEFAULT_SAVE_RULES
    aof_enabled: bool = False
    aof_filename: str = "appendonly.aof"
    aof_fsync: FsyncPolicy = FsyncPolicy.EVERYSEC
    aof_load_truncated: bool = True
    aof_rewrite_percentage: int = 100
    aof_rewrite_min_size: int = 64 * 1024 * 1024
    aof_legacy_replay: LegacyReplay = LegacyReplay.STRICT

    def __post_init__(self) -> None:
        object.__setattr__(self, "directory", Path(self.directory))
        object.__setattr__(self, "aof_fsync", FsyncPolicy(self.aof_fsync))
        object.__setattr__(self, "aof_legacy_replay", LegacyReplay(self.aof_legacy_replay))
        for seconds, changes in self.save_rules:
            if seconds < 1 or changes < 1:
                raise ValueError("save rules need positive seconds and changes")
        for name in (self.snapshot_filename, self.aof_filename):
            if not name or Path(name).name != name:
                raise ValueError(f"invalid file name: {name!r}")
        if self.aof_rewrite_percentage < 0 or self.aof_rewrite_min_size < 0:
            raise ValueError("AOF rewrite thresholds must not be negative")

    @property
    def snapshot_path(self) -> Path:
        """Full path of the snapshot file."""
        return self.directory / self.snapshot_filename

    @property
    def aof_path(self) -> Path:
        """Full path of the append-only file."""
        return self.directory / self.aof_filename


class PersistenceManager:
    """Persist a :class:`~minikv.Database` with snapshots and/or an append-only file.

    Args:
        database: The database to persist.
        config: Persistence settings.
    """

    def __init__(self, database: Database, config: PersistenceConfig | None = None) -> None:
        self.database = database
        self.config = config if config is not None else PersistenceConfig()
        self._aof: AppendOnlyFile | None = None
        self._state_lock = threading.Lock()
        self._save_thread: threading.Thread | None = None
        self._rewrite_thread: threading.Thread | None = None
        now_ms = self._now_ms()
        self._last_save_ms = now_ms
        self._last_save_attempt_ms = now_ms
        self._last_save_ok = True
        self._dirty_at_last_save = database.storage.dirty
        self._aof_base_size = 0
        self._started = False
        self._legacy_aof_loaded: tuple[int, str] | None = None  # (size, sha256) when loaded

    # -- lifecycle --------------------------------------------------------------

    def load(self) -> str:
        """Restore data from disk into the (empty) database.

        The append-only file wins when it is enabled and exists, because it
        is the more complete record. Otherwise the snapshot is loaded. Keys do
        not expire while loading; those past their expiry are removed at the
        end (and logged as ``DEL`` by :meth:`start`).

        Returns:
            ``"aof"``, ``"snapshot"`` or ``"none"``, describing the source used.

        Raises:
            PersistenceError: If a file is corrupted, or an append-only file
                written by MiniKV 0.7.0 or earlier cannot be restored exactly
                and ``aof_legacy_replay`` is ``strict``. Files on disk are not
                changed in that case.
        """
        version = aof_version(self.config.aof_path) if self.config.aof_enabled else None
        legacy = version == LEGACY_AOF_VERSION
        previous = legacy and self.config.aof_legacy_replay is LegacyReplay.PREVIOUS
        with self.database.loading(expire=previous):
            source = self._load_from_disk(legacy)
        with self._state_lock:
            self._dirty_at_last_save = self.database.storage.dirty
        return source

    def _load_from_disk(self, legacy: bool) -> str:
        """Load the AOF or the snapshot (see :meth:`load`) and return the source used."""
        source = "none"
        if self.config.aof_enabled and self.config.aof_path.exists():
            if legacy:
                count = self._load_legacy_aof()
            else:
                count = load_aof(
                    self.config.aof_path,
                    self.database.execute,
                    allow_truncated=self.config.aof_load_truncated,
                )
            logger.info("loaded %d command(s) from %s", count, self.config.aof_path)
            source = "aof"
        elif self.config.snapshot_path.exists():
            loaded, skipped = self._load_snapshot()
            logger.info(
                "loaded %d key(s) from %s (%d already expired)",
                loaded,
                self.config.snapshot_path,
                skipped,
            )
            source = "snapshot"
        return source

    def _load_legacy_aof(self) -> int:
        """Replay a version 1 append-only file (see :mod:`minikv.persistence.legacy`)."""
        path = self.config.aof_path
        mode = self.config.aof_legacy_replay
        logger.warning(
            "%s was written by MiniKV 0.7.0 or earlier (format version 1, no expiry "
            "records); replaying it with --aof-legacy-replay %s",
            path,
            mode,
        )
        allow_truncated = self.config.aof_load_truncated
        if mode is LegacyReplay.PREVIOUS:
            count = load_aof(path, self.database.execute, allow_truncated=allow_truncated,
                             repair=False)
            logger.warning("replayed %s against the current clock, as MiniKV 0.7.0 did", path)
            self._legacy_aof_loaded = _fingerprint(path)
            return count
        replayer = LegacyAofReplayer(self.database, self._now_ms())
        count = load_aof(path, replayer, allow_truncated=allow_truncated, repair=False)
        report = replayer.finish()
        summary = (
            f"{report.affected} command(s) changed a key after its expiry time could have "
            f"passed; {report.decided_alive} proven to run before it, "
            f"{report.decided_expired} after it"
        )
        if report.exact:
            logger.info("%s: restored exactly (%s)", path, summary)
        elif mode is LegacyReplay.STRICT:
            raise PersistenceError(
                f"append-only file {path} was written by MiniKV 0.7.0 or earlier, which did "
                f"not record key expirations, and cannot be restored exactly: the value of "
                f"{len(report.undetermined_keys)} key(s) ({report.describe_keys()}) depends on "
                f"whether a command ran before or after the key's expiry time ({summary}). "
                f"No file was changed. To load it anyway, restart with "
                f"--aof-legacy-replay assume-alive (apply those commands to the key as it "
                f"was; keys past their expiry are then removed) or --aof-legacy-replay "
                f"previous (replay as MiniKV 0.7.0 did), preferably on a copy of the data "
                f"directory first; see 'Upgrading from 0.7.0' in the README"
            )
        else:
            logger.warning(
                "%s: %d key(s) could not be restored exactly (%s); applied the commands to "
                "the key as it was (--aof-legacy-replay assume-alive): %s",
                path,
                len(report.undetermined_keys),
                report.describe_keys(),
                summary,
            )
        self._legacy_aof_loaded = _fingerprint(path)
        return count

    def start(self, *, group_commit: bool = False) -> None:
        """Begin logging writes and enable the persistence commands.

        When the append-only file is enabled but missing, it is first
        created from the current dataset, so data loaded from a snapshot is
        not lost on the next restart. A file of MiniKV 0.7.0 or earlier that
        :meth:`load` replayed is converted (see :meth:`_convert_legacy_aof`).
        Keys that expired while loading are then logged as ``DEL``, before any
        other write.

        Args:
            group_commit: Defer AOF flushing and the ``always`` fsync until
                :meth:`commit`. Only for callers that commit before
                acknowledging writes, such as the server.

        Raises:
            PersistenceError: If the append-only file has an old format but was
                not loaded by :meth:`load`, a newer format than this MiniKV
                writes, or converting an old file failed (it is then unchanged).
        """
        if self._started:
            raise RuntimeError("persistence is already started")
        self.config.directory.mkdir(parents=True, exist_ok=True)
        if self.config.aof_enabled:
            path = self.config.aof_path
            self._aof = AppendOnlyFile(path, self.config.aof_fsync, deferred=group_commit)
            if aof_version(path) == LEGACY_AOF_VERSION:
                self._convert_legacy_aof()
            elif not path.exists():
                self._write_base_aof()
            self._aof.open()
            self._aof_base_size = self._aof.size
            self.database.add_write_listener(self._aof.append)
        self.database.persistence = self
        self._started = True
        self.database.remove_expired()  # logs keys that expired while loading

    def close(self, *, final_save: bool = True) -> None:
        """Wait for background jobs, take a final snapshot if configured, close the log.

        Args:
            final_save: Take a final snapshot when save rules are configured.
                Pass ``False`` when shutting down a server that never started.
        """
        if not self._started:
            return
        self.wait()
        self.database.persistence = None
        if self._aof is not None:
            self.database.remove_write_listener(self._aof.append)
        if final_save and self.config.save_rules:
            try:
                self.save()
            except PersistenceError as exc:
                logger.error("final snapshot failed: %s", exc)
        if self._aof is not None:
            self._aof.close()
        self._started = False

    def wait(self, timeout: float | None = None) -> None:
        """Block until running background jobs have finished."""
        for thread in (self._save_thread, self._rewrite_thread):
            if thread is not None:
                thread.join(timeout)

    # -- status -----------------------------------------------------------------

    @property
    def aof(self) -> AppendOnlyFile | None:
        """The append-only file, when enabled and started."""
        return self._aof

    @property
    def needs_commit(self) -> bool:
        """Whether group-committed writes are waiting for :meth:`commit`."""
        return self._aof is not None and self._aof.needs_commit

    def commit(self) -> None:
        """Make group-committed writes durable (see :meth:`AppendOnlyFile.commit`).

        Raises:
            PersistenceError: If the append-only file cannot be synced.
        """
        if self._aof is not None:
            self._aof.commit()

    @property
    def save_in_progress(self) -> bool:
        """Whether a background snapshot is running."""
        return self._save_thread is not None and self._save_thread.is_alive()

    @property
    def rewrite_in_progress(self) -> bool:
        """Whether a background AOF rewrite is running."""
        return self._rewrite_thread is not None and self._rewrite_thread.is_alive()

    @property
    def changes_since_save(self) -> int:
        """Number of modifications since the last successful snapshot."""
        with self._state_lock:
            return self.database.storage.dirty - self._dirty_at_last_save

    def last_save_time(self) -> int:
        """Unix time (seconds) of the last successful snapshot, or of startup."""
        with self._state_lock:
            return self._last_save_ms // 1000

    # -- snapshots --------------------------------------------------------------

    def save(self) -> None:
        """Write a snapshot synchronously (``SAVE``).

        Raises:
            CommandError: If a background snapshot is running.
            PersistenceError: If writing fails.
        """
        if self.save_in_progress:
            raise CommandError("Background save already in progress")
        items, dirty, started_ms = self._capture()
        self._write_snapshot(items, dirty, started_ms)

    def background_save(self) -> None:
        """Start writing a snapshot in a background thread (``BGSAVE``).

        Raises:
            CommandError: If a background snapshot is already running.
        """
        if self.save_in_progress:
            raise CommandError("Background save already in progress")
        items, dirty, started_ms = self._capture()
        self._save_thread = threading.Thread(
            target=self._background_save_worker,
            args=(items, dirty, started_ms),
            name="minikv-bgsave",
            daemon=True,
        )
        self._save_thread.start()

    def _capture(self) -> tuple[list[SnapshotItem], int, int]:
        """Copy the dataset and the dirty counter atomically."""
        with self.database.lock:
            return self.database.storage.items(), self.database.storage.dirty, self._now_ms()

    def _write_snapshot(self, items: list[SnapshotItem], dirty: int, started_ms: int) -> None:
        with self._state_lock:
            self._last_save_attempt_ms = started_ms
        try:
            count = write_snapshot(self.config.snapshot_path, items)
        except OSError as exc:
            with self._state_lock:
                self._last_save_ok = False
            raise PersistenceError(f"cannot write snapshot: {exc}") from exc
        with self._state_lock:
            self._last_save_ms = started_ms
            self._dirty_at_last_save = dirty
            self._last_save_ok = True
        logger.info("snapshot saved: %d key(s) to %s", count, self.config.snapshot_path)

    def _background_save_worker(
        self, items: list[SnapshotItem], dirty: int, started_ms: int
    ) -> None:
        try:
            self._write_snapshot(items, dirty, started_ms)
        except PersistenceError as exc:
            logger.error("background save failed: %s", exc)

    def _load_snapshot(self) -> tuple[int, int]:
        storage = self.database.storage
        now = self._now_ms()
        loaded = skipped = 0
        for key, value, expire_at in read_snapshot(self.config.snapshot_path):
            if (expire_at is not None and expire_at <= now) or is_empty(value):
                skipped += 1  # expired, or an empty container Redis would never keep
                continue
            storage.set(key, value, expire_at)
            loaded += 1
        return loaded, skipped

    # -- append-only file rewrite -----------------------------------------------

    def background_rewrite_aof(self) -> None:
        """Compact the append-only file in a background thread (``BGREWRITEAOF``).

        The current dataset is written as a minimal set of commands to a
        temporary file. Writes arriving meanwhile are buffered and appended
        to the new file before it atomically replaces the old one.

        Raises:
            CommandError: If the AOF is disabled or a rewrite is already running.
        """
        if self._aof is None:
            raise CommandError("append only file is not enabled")
        if self.rewrite_in_progress:
            raise CommandError("Background append only file rewriting already in progress")
        with self.database.lock:
            items = self.database.storage.items()
            self._aof.begin_rewrite()
        self._rewrite_thread = threading.Thread(
            target=self._rewrite_worker, args=(items,), name="minikv-aofrw", daemon=True
        )
        self._rewrite_thread.start()

    def _rewrite_worker(self, items: list[SnapshotItem]) -> None:
        assert self._aof is not None
        temp = temp_path_for(self.config.aof_path)
        try:
            self._write_rewrite_file(temp, items)
            self._aof.complete_rewrite(temp)
        except Exception as exc:
            self._aof.abort_rewrite()
            temp.unlink(missing_ok=True)
            logger.error("append only file rewrite failed: %s", exc)
            return
        self._aof_base_size = self._aof.size
        logger.info("append only file rewritten: %d key(s), %d bytes", len(items), self._aof_base_size)

    def _write_rewrite_file(self, path: Path, items: Sequence[SnapshotItem]) -> None:
        """Write the compacted log (a separate method so tests can slow it down)."""
        with open(path, "wb") as handle:
            write_aof(handle, _items_to_commands(items))
            handle.flush()
            os.fsync(handle.fileno())

    def _write_base_aof(self) -> None:
        """Create the append-only file from the current dataset."""
        with self.database.lock:
            items = self.database.storage.items()
            # Keys that expired so far are simply absent from the new file.
            self.database.storage.take_expired()
        temp = temp_path_for(self.config.aof_path)
        try:
            self._write_rewrite_file(temp, items)
            temp.replace(self.config.aof_path)
            fsync_directory(self.config.aof_path.parent)
        finally:
            temp.unlink(missing_ok=True)

    def _convert_legacy_aof(self) -> None:
        """Replace the version 1 file that :meth:`load` replayed by a version 2 file.

        Steps, each of which must succeed before the next one starts:

        1. The file must be byte for byte the one :meth:`load` replayed.
        2. It is copied to a new ``<name>.v1.bak`` (``<name>.v1.N.bak`` if that
           exists; a backup is never overwritten), fsynced, and read back and
           compared with the original.
        3. The current dataset is written to a temporary file, fsynced, and moved
           over the original with :func:`os.replace`.

        A failure or a crash before step 3 completes leaves the original file in
        place, so the next start loads and converts it again (with a new backup).

        Raises:
            PersistenceError: If a step fails; the original file is unchanged.
        """
        path = self.config.aof_path
        if self._legacy_aof_loaded is None:
            raise PersistenceError(
                f"append-only file {path} was written by MiniKV 0.7.0 or earlier; "
                f"load() it before start() so it can be converted"
            )
        try:
            if _fingerprint(path) != self._legacy_aof_loaded:
                raise PersistenceError(
                    f"append-only file {path} changed after it was loaded; not converting it"
                )
            backup = self._backup_legacy_aof()
            self._write_base_aof()
        except (OSError, PersistenceError) as exc:
            raise PersistenceError(
                f"cannot convert append-only file {path} to the current format ({exc}); "
                f"the original file is unchanged"
            ) from exc
        logger.warning(
            "converted %s to the current format; the original is kept as %s", path, backup
        )

    def _backup_legacy_aof(self) -> Path:
        """Copy the version 1 file to a new backup and verify the copy (see above)."""
        path = self.config.aof_path
        backup = path.with_name(f"{path.name}.v1.bak")
        number = 1
        while backup.exists():
            backup = path.with_name(f"{path.name}.v1.{number}.bak")
            number += 1
        with atomic_write(backup) as target, open(path, "rb") as source:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)
        if _fingerprint(backup) != self._legacy_aof_loaded:
            backup.unlink(missing_ok=True)  # our own new file, and a wrong one
            raise PersistenceError(f"the backup copy does not match {path}")
        return backup

    # -- periodic work ----------------------------------------------------------

    def cron(self) -> None:
        """Run periodic duties: AOF fsync, automatic snapshots and rewrites."""
        if not self._started:
            return
        if self._aof is not None:
            try:
                self._aof.sync_if_due()
            except OSError as exc:
                logger.error("append only file fsync failed: %s", exc)
        if self._should_auto_save():
            logger.info("automatic save triggered (%d changes)", self.changes_since_save)
            self.background_save()
        if self._should_auto_rewrite():
            logger.info("automatic append only file rewrite triggered")
            self.background_rewrite_aof()

    def _should_auto_save(self) -> bool:
        if not self.config.save_rules or self.save_in_progress:
            return False
        now = self._now_ms()
        with self._state_lock:
            if not self._last_save_ok and now - self._last_save_attempt_ms < _SAVE_RETRY_DELAY_MS:
                return False
            changes = self.database.storage.dirty - self._dirty_at_last_save
            elapsed_ms = now - self._last_save_ms
        return any(
            changes >= min_changes and elapsed_ms >= seconds * 1000
            for seconds, min_changes in self.config.save_rules
        )

    def _should_auto_rewrite(self) -> bool:
        if self._aof is None or self.rewrite_in_progress or not self.config.aof_rewrite_percentage:
            return False
        size = self._aof.size
        if size < self.config.aof_rewrite_min_size:
            return False
        base = max(self._aof_base_size, 1)
        return (size - base) * 100 // base >= self.config.aof_rewrite_percentage

    def _now_ms(self) -> int:
        return self.database.clock.time_ms()


def _fingerprint(path: Path) -> tuple[int, str]:
    """Return the size and SHA-256 of a file, to detect changes and verify copies."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


REWRITE_BATCH = 64
"""Maximum elements per command in a rewritten AOF (keeps every command small)."""


def _items_to_commands(items: Sequence[SnapshotItem]) -> list[list[str]]:
    """Turn dataset entries into the minimal commands that recreate them.

    Large containers are split into several commands of at most
    :data:`REWRITE_BATCH` elements, like Redis' ``AOF_REWRITE_ITEMS_PER_CMD``.
    """
    commands: list[list[str]] = []
    for key, value, expire_at in items:
        if isinstance(value, str):
            command = ["SET", key, value]
            if expire_at is not None:
                command += ["PXAT", str(expire_at)]
            commands.append(command)
            continue
        if isinstance(value, dict):
            pairs = [item for pair in value.items() for item in pair]
            commands += [
                ["HSET", key, *pairs[i : i + 2 * REWRITE_BATCH]]
                for i in range(0, len(pairs), 2 * REWRITE_BATCH)
            ]
        else:
            name = "RPUSH" if isinstance(value, deque) else "SADD"
            elements = list(value) if isinstance(value, deque) else sorted(value)
            commands += [
                [name, key, *elements[i : i + REWRITE_BATCH]]
                for i in range(0, len(elements), REWRITE_BATCH)
            ]
        if expire_at is not None:
            commands.append(["PEXPIREAT", key, str(expire_at)])
    return commands
