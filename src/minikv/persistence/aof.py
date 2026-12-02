"""The append-only file (AOF): a log of every write, in RESP format.

Each command that modified the dataset is appended as a RESP array, exactly
as a client would send it, so the file is both human-inspectable and
replayable with the normal request parser. Commands are logged in a
time-independent form (absolute expiry times), so replaying the log at any
later moment reproduces the same dataset.

Durability is controlled by the fsync policy, mirroring Redis' ``appendfsync``:

* ``always`` - ``fsync`` after every write. Safest, slowest.
* ``everysec`` - ``fsync`` once at least a second has passed since the last
  one. A power failure or OS crash usually loses about the last second of
  writes, but that is a target, not a bound (see "Durability" in
  ``docs/ARCHITECTURE.md``). The default.
* ``no`` - leave flushing to the operating system.

In every mode data reaches the OS before the client gets its reply, so a
crash of the MiniKV process alone never loses acknowledged writes.

File format
-----------
Since 0.8.0 every file starts with the header command ``MINIKV-AOF 2``. A
version 2 log also contains a ``DEL`` for every key that expired, so it is
replayed with expiry paused and does not depend on when it is loaded (see
:mod:`minikv.engine`). Files without the header were written by MiniKV
0.4.0-0.7.0 (version 1): they lack those ``DEL`` entries and are replayed by
:mod:`minikv.persistence.legacy`, then converted. This module never appends
to a version 1 file.

Group commit
------------
By default every append is flushed to the OS immediately and, under
``always``, fsynced on its own. A server can instead enable *deferred*
mode: appends stay in the process buffer until :meth:`AppendOnlyFile.commit`
flushes them (and fsyncs once under ``always``). The server commits after
executing all commands that arrived in one event-loop pass and only then
sends their replies, so many writes share one fsync without weakening the
guarantee that an acknowledged write is on disk.
"""

from __future__ import annotations

import contextlib
import enum
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import BinaryIO

from minikv.errors import MiniKVError, PersistenceError, ProtocolError
from minikv.persistence.fileutil import fsync_directory
from minikv.protocol import RequestParser, encode_command

logger = logging.getLogger("minikv.persistence")

_READ_CHUNK = 1024 * 1024

AOF_VERSION = 2
"""Format version written by this MiniKV (see the module documentation)."""

LEGACY_AOF_VERSION = 1
"""Format of files written by MiniKV 0.4.0-0.7.0 (no header)."""

HEADER_COMMAND = "MINIKV-AOF"
"""Name of the header command; never a real command, so never logged by mistake."""

AOF_HEADER: tuple[str, str] = (HEADER_COMMAND, str(AOF_VERSION))

_HEADER_PREFIX = encode_command([HEADER_COMMAND, "0"])[: -len("$1\r\n0\r\n")]
"""Encoded header up to its version argument: ``*2\r\n$10\r\nMINIKV-AOF\r\n``."""


def aof_version(path: Path) -> int | None:
    """Return the format version of an append-only file without reading it all.

    Returns:
        :data:`AOF_VERSION` (or a newer version number) for a file with a
        header, :data:`LEGACY_AOF_VERSION` for a file without one, and ``None``
        for a missing or empty file, or one that ends inside its header (a crash
        while creating it), which hold no commands.

    Raises:
        PersistenceError: If the header is malformed.
    """
    try:
        with open(path, "rb") as handle:
            start = handle.read(len(_HEADER_PREFIX) + 64)
    except FileNotFoundError:
        return None
    if not start:
        return None
    if not start.startswith(_HEADER_PREFIX):
        if _HEADER_PREFIX.startswith(start):
            return None  # cut off inside the header
        return LEGACY_AOF_VERSION
    parser = RequestParser()
    parser.feed(start)
    try:
        command = parser.next_command()
    except ProtocolError as exc:
        raise PersistenceError(f"append-only file {path} has a malformed header") from exc
    if command is None:
        return None  # cut off inside the header
    version = command[1]
    if not version.isdigit() or int(version) < AOF_VERSION:
        raise PersistenceError(f"append-only file {path} has an invalid version: {version!r}")
    return int(version)


class FsyncPolicy(enum.StrEnum):
    """When the append-only file is flushed to disk with ``fsync``."""

    ALWAYS = "always"
    EVERYSEC = "everysec"
    NO = "no"


class AppendOnlyFile:
    """Append commands to a log file, honouring an fsync policy.

    Supports the hand-over needed by a background rewrite: while a compacted
    copy is being written elsewhere, new writes are both appended here and
    buffered, and :meth:`complete_rewrite` adds the buffer to the new file
    before atomically swapping it in.

    Args:
        path: The log file.
        fsync_policy: Durability policy.
        deferred: Group-commit mode: defer flushing (and the ``always`` fsync)
            until :meth:`commit`. The caller must commit before acknowledging
            the writes.
        monotonic: Time source for the ``everysec`` policy (injectable for tests).
    """

    def __init__(
        self,
        path: Path,
        fsync_policy: FsyncPolicy = FsyncPolicy.EVERYSEC,
        *,
        deferred: bool = False,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = path
        self.fsync_policy = FsyncPolicy(fsync_policy)
        self.deferred = deferred
        self._monotonic = monotonic
        self._file: BinaryIO | None = None
        self._lock = threading.Lock()
        self._rewrite_buffer: list[bytes] | None = None
        self._last_fsync = 0.0
        self._unsynced = False
        self._unflushed = False

    # -- lifecycle --------------------------------------------------------------

    def open(self) -> None:
        """Open the file for appending, creating it (and its directory) if needed.

        An empty file first gets the format header.

        Raises:
            PersistenceError: If the file has another format version; old
                files must be converted first (see :class:`PersistenceManager`).
        """
        with self._lock:
            if self._file is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                version = aof_version(self.path)
                if version not in (None, AOF_VERSION):
                    raise PersistenceError(
                        f"cannot append to {self.path}: it has format version {version}, "
                        f"this MiniKV writes version {AOF_VERSION}"
                    )
                handle = open(self.path, "ab")
                if handle.tell() == 0 or version is None:
                    handle.truncate(0)  # drop a header cut off by a crash
                    handle.write(encode_command(AOF_HEADER))
                    handle.flush()  # the first fsync of an append covers it
                self._file = handle
                self._last_fsync = self._monotonic()

    def close(self) -> None:
        """Flush, fsync and close the file (idempotent)."""
        with self._lock:
            if self._file is not None:
                self._fsync_locked()
                self._file.close()
                self._file = None

    @property
    def is_open(self) -> bool:
        """Whether the file is open for appending."""
        return self._file is not None

    @property
    def size(self) -> int:
        """Current size of the log in bytes."""
        with self._lock:
            if self._file is not None:
                return self._file.tell()
        return self.path.stat().st_size if self.path.exists() else 0

    # -- writing ----------------------------------------------------------------

    def append(self, commands: Sequence[Sequence[str]]) -> None:
        """Append commands and apply the fsync policy.

        Raises:
            PersistenceError: If the file is closed or the write fails.
        """
        data = b"".join(encode_command(command) for command in commands)
        with self._lock:
            if self._file is None:
                raise PersistenceError("append-only file is not open")
            try:
                self._file.write(data)
                self._unsynced = True
                if self._rewrite_buffer is not None:
                    self._rewrite_buffer.append(data)
                if self.deferred:
                    self._unflushed = True  # commit() flushes and, if needed, fsyncs
                    if self.fsync_policy is FsyncPolicy.EVERYSEC:
                        self._fsync_if_due_locked()
                    return
                self._file.flush()
                if self.fsync_policy is FsyncPolicy.ALWAYS:
                    self._fsync_locked()
                elif self.fsync_policy is FsyncPolicy.EVERYSEC:
                    self._fsync_if_due_locked()
            except OSError as exc:
                raise PersistenceError(f"cannot write append-only file: {exc}") from exc

    @property
    def needs_commit(self) -> bool:
        """Whether deferred writes are waiting for :meth:`commit`."""
        with self._lock:
            if self._file is None or not self.deferred:
                return False
            return self._unflushed or (
                self.fsync_policy is FsyncPolicy.ALWAYS and self._unsynced
            )

    def commit(self) -> None:
        """Make deferred writes as durable as the fsync policy promises.

        Flushes buffered appends to the OS and, under ``always``, fsyncs once
        for all of them. Cheap when nothing is pending.

        Raises:
            PersistenceError: If flushing or fsyncing fails.
        """
        with self._lock:
            if self._file is None:
                return
            try:
                if self._unflushed:
                    self._file.flush()
                    self._unflushed = False
                if self.fsync_policy is FsyncPolicy.ALWAYS:
                    self._fsync_locked()
            except OSError as exc:
                raise PersistenceError(f"cannot sync append-only file: {exc}") from exc

    def sync_if_due(self) -> None:
        """Apply the ``everysec`` policy; called periodically by the server."""
        if self.fsync_policy is not FsyncPolicy.EVERYSEC:
            return
        with self._lock:
            if self._file is not None:
                self._fsync_if_due_locked()

    def _fsync_if_due_locked(self) -> None:
        if self._unsynced and self._monotonic() - self._last_fsync >= 1.0:
            self._fsync_locked()

    def _fsync_locked(self) -> None:
        if self._file is None or not self._unsynced:
            return
        self._file.flush()
        self._unflushed = False
        os.fsync(self._file.fileno())
        self._last_fsync = self._monotonic()
        self._unsynced = False

    # -- rewrite hand-over ------------------------------------------------------

    def begin_rewrite(self) -> None:
        """Start buffering new writes for an in-progress rewrite."""
        with self._lock:
            self._rewrite_buffer = []

    def abort_rewrite(self) -> None:
        """Discard the rewrite buffer after a failed rewrite."""
        with self._lock:
            self._rewrite_buffer = None

    def complete_rewrite(self, new_file: Path) -> None:
        """Append buffered writes to ``new_file`` and atomically replace the log.

        Args:
            new_file: The compacted log, in the same directory as :attr:`path`.

        Raises:
            PersistenceError: If no rewrite is in progress.
            OSError: If the swap fails; the old log stays in place.
        """
        with self._lock:
            if self._rewrite_buffer is None:
                raise PersistenceError("no append-only file rewrite in progress")
            with open(new_file, "ab") as handle:
                handle.write(b"".join(self._rewrite_buffer))
                handle.flush()
                os.fsync(handle.fileno())
            was_open = self._file is not None
            if self._file is not None:
                self._file.close()
                self._file = None
            os.replace(new_file, self.path)
            fsync_directory(self.path.parent)
            self._rewrite_buffer = None
            if was_open:
                self._file = open(self.path, "ab")
                self._unsynced = False
                self._unflushed = False
                self._last_fsync = self._monotonic()


def write_commands(handle: BinaryIO, commands: Iterable[Sequence[str]]) -> None:
    """Write RESP-encoded commands to an open binary file."""
    for command in commands:
        handle.write(encode_command(command))


def write_aof(handle: BinaryIO, commands: Iterable[Sequence[str]]) -> None:
    """Write a complete version 2 append-only file: the header, then ``commands``."""
    handle.write(encode_command(AOF_HEADER))
    write_commands(handle, commands)


def load_aof(
    path: Path,
    execute: Callable[..., object],
    *,
    allow_truncated: bool = True,
    repair: bool = True,
) -> int:
    """Replay an append-only file.

    A leading format header is checked and skipped; choosing how to replay
    each format (see :func:`aof_version`) is up to the caller.

    Args:
        path: The log to replay.
        execute: Callable that executes one command, e.g. ``Database.execute``.
        allow_truncated: If the last command is incomplete (for example after
            a crash mid-write), drop it and truncate the file so later appends
            start on a clean boundary. If false, raise instead.
        repair: Truncate such a file in place. Pass ``False`` to leave the file
            untouched (the caller rewrites it, as when converting an old file).

    Returns:
        The number of commands replayed.

    Raises:
        PersistenceError: If the file is corrupted, truncated (when not
            allowed), contains a command that fails, or has a format version
            newer than this MiniKV understands.
    """
    parser = RequestParser()
    replayed = 0
    fed = 0
    valid_offset = 0
    first = True
    with open(path, "rb") as handle:
        while chunk := handle.read(_READ_CHUNK):
            parser.feed(chunk)
            fed += len(chunk)
            try:
                while (command := parser.next_command()) is not None:
                    if first and command and command[0] == HEADER_COMMAND:
                        first = False
                        if command[1:] != [str(AOF_VERSION)]:
                            raise PersistenceError(
                                f"append-only file {path} has format version "
                                f"{' '.join(command[1:])!r}; this MiniKV reads versions "
                                f"{LEGACY_AOF_VERSION} and {AOF_VERSION}"
                            )
                        valid_offset = fed - parser.buffered
                        continue
                    first = False
                    try:
                        execute(*command)
                    except MiniKVError as exc:
                        raise PersistenceError(
                            f"append-only file {path} has an invalid command at byte "
                            f"{valid_offset}: {exc}"
                        ) from exc
                    replayed += 1
                    valid_offset = fed - parser.buffered
            except ProtocolError as exc:
                raise PersistenceError(
                    f"append-only file {path} is corrupted at byte {valid_offset}: {exc.detail}"
                ) from exc

    if parser.has_partial:
        lost = fed - valid_offset
        if not allow_truncated:
            raise PersistenceError(
                f"append-only file {path} ends with an incomplete command ({lost} bytes)"
            )
        logger.warning(
            "append-only file %s ends with an incomplete command; %s %d byte(s)",
            path,
            "truncating" if repair else "ignoring",
            lost,
        )
        if not repair:
            return replayed
        with open(path, "r+b") as handle:
            handle.truncate(valid_offset)
            handle.flush()
            with contextlib.suppress(OSError):
                os.fsync(handle.fileno())
    return replayed
