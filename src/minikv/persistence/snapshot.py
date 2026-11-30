"""Point-in-time snapshots in a compact, checksummed binary format.

File layout, format version 2 (all integers big-endian)::

    magic        6 bytes   b"MINIKV"
    version      u16       FORMAT_VERSION
    records      repeated:
        opcode   u8        0x01 = key without expiry, 0x02 = key with expiry
        expiry   i64       absolute ms since the epoch (opcode 0x02 only)
        key      string
        type     u8        0 = string, 1 = hash, 2 = list, 3 = set
        value    string                          (string)
                 u32 count + (field, value)*     (hash, insertion order)
                 u32 count + element*            (list, head to tail)
                 u32 count + member*             (set, sorted)
    end          u8        0xFF
    count        u64       number of records
    checksum     u32       CRC-32 of every preceding byte

    string = u32 length + UTF-8 bytes

Version 1 files (MiniKV 0.4-0.6) have no type byte and hold only strings;
they are still read. Strings are stored as UTF-8 with ``surrogateescape``,
so binary values written over the network survive a save/load cycle
unchanged. The checksum detects truncated or corrupted files before any
data is used.
"""

from __future__ import annotations

import struct
import zlib
from collections import deque
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

from minikv.errors import PersistenceError
from minikv.persistence.fileutil import atomic_write
from minikv.storage.values import Value

MAGIC = b"MINIKV"
FORMAT_VERSION = 2
SUPPORTED_VERSIONS = frozenset({1, 2})

OP_KEY = 0x01
OP_KEY_WITH_EXPIRY = 0x02
OP_EOF = 0xFF

TYPE_STRING = 0
TYPE_HASH = 1
TYPE_LIST = 2
TYPE_SET = 3

_ENCODING = "utf-8"
_ERRORS = "surrogateescape"

type SnapshotItem = tuple[str, Value, int | None]
"""``(key, value, expire_at_ms)`` as stored in a snapshot."""


class _ChecksumWriter:
    """Write to a file while maintaining a running CRC-32."""

    def __init__(self, handle: BinaryIO) -> None:
        self._handle = handle
        self.crc = 0

    def write(self, data: bytes) -> None:
        self.crc = zlib.crc32(data, self.crc)
        self._handle.write(data)


def _encode_string(text: str) -> bytes:
    data = text.encode(_ENCODING, _ERRORS)
    return struct.pack(">I", len(data)) + data


def _encode_value(value: Value) -> bytes:
    if isinstance(value, str):
        return bytes([TYPE_STRING]) + _encode_string(value)
    if isinstance(value, dict):
        parts = [bytes([TYPE_HASH]), struct.pack(">I", len(value))]
        for field, item in value.items():
            parts += [_encode_string(field), _encode_string(item)]
        return b"".join(parts)
    if isinstance(value, deque):
        kind, elements = TYPE_LIST, list(value)
    elif isinstance(value, set):
        kind, elements = TYPE_SET, sorted(value)  # deterministic files
    else:
        raise TypeError(f"cannot snapshot value of type {type(value).__name__}")
    return b"".join(
        [bytes([kind]), struct.pack(">I", len(elements)), *map(_encode_string, elements)]
    )


def write_snapshot(path: Path, items: Iterable[SnapshotItem]) -> int:
    """Atomically write ``items`` to a snapshot file.

    Args:
        path: Destination file; replaced only once the new file is complete.
        items: Entries to store.

    Returns:
        The number of entries written.
    """
    count = 0
    with atomic_write(path) as handle:
        out = _ChecksumWriter(handle)
        out.write(MAGIC + struct.pack(">H", FORMAT_VERSION))
        for key, value, expire_at in items:
            if expire_at is None:
                out.write(bytes([OP_KEY]))
            else:
                out.write(bytes([OP_KEY_WITH_EXPIRY]) + struct.pack(">q", expire_at))
            out.write(_encode_string(key))
            out.write(_encode_value(value))
            count += 1
        out.write(bytes([OP_EOF]) + struct.pack(">Q", count))
        handle.write(struct.pack(">I", out.crc))
    return count


class _Reader:
    """Sequential reader over an in-memory snapshot with bounds checking."""

    def __init__(self, data: bytes, path: Path) -> None:
        self._data = data
        self._pos = 0
        self._path = path

    def take(self, size: int) -> bytes:
        end = self._pos + size
        if end > len(self._data):
            raise PersistenceError(f"snapshot {self._path} is truncated")
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk

    def unpack(self, fmt: str) -> int:
        (value,) = struct.unpack(fmt, self.take(struct.calcsize(fmt)))
        return int(value)

    def string(self) -> str:
        return self.take(self.unpack(">I")).decode(_ENCODING, _ERRORS)

    def value(self) -> Value:
        kind = self.unpack(">B")
        if kind == TYPE_STRING:
            return self.string()
        size = self.unpack(">I")
        if kind == TYPE_HASH:
            fields: dict[str, str] = {}
            for _ in range(size):
                field = self.string()
                fields[field] = self.string()
            return fields
        if kind == TYPE_LIST:
            return deque(self.string() for _ in range(size))
        if kind == TYPE_SET:
            return {self.string() for _ in range(size)}
        raise PersistenceError(f"snapshot {self._path} has unknown value type {kind}")

    @property
    def position(self) -> int:
        return self._pos


def read_snapshot(path: Path) -> Iterator[SnapshotItem]:
    """Read and validate a snapshot file.

    The whole file is verified (magic, version, checksum, record count)
    before any entry is yielded, so a corrupted file never yields partial data.

    Args:
        path: The snapshot to read.

    Yields:
        ``(key, value, expire_at_ms)`` tuples, including keys that may have
        expired since the snapshot was taken.

    Raises:
        PersistenceError: If the file is not a valid snapshot.
    """
    data = path.read_bytes()
    if len(data) < len(MAGIC) + 2 + 1 + 8 + 4:
        raise PersistenceError(f"snapshot {path} is truncated")
    if data[: len(MAGIC)] != MAGIC:
        raise PersistenceError(f"{path} is not a MiniKV snapshot")
    body, (stored_crc,) = data[:-4], struct.unpack(">I", data[-4:])
    if zlib.crc32(body) != stored_crc:
        raise PersistenceError(f"snapshot {path} is corrupted (checksum mismatch)")

    reader = _Reader(body, path)
    reader.take(len(MAGIC))
    version = reader.unpack(">H")
    if version not in SUPPORTED_VERSIONS:
        raise PersistenceError(f"snapshot {path} uses unsupported format version {version}")

    items: list[SnapshotItem] = []
    while True:
        opcode = reader.unpack(">B")
        if opcode == OP_EOF:
            break
        if opcode == OP_KEY:
            expire_at = None
        elif opcode == OP_KEY_WITH_EXPIRY:
            expire_at = reader.unpack(">q")
        else:
            raise PersistenceError(f"snapshot {path} has unknown opcode 0x{opcode:02x}")
        key = reader.string()
        value: Value = reader.string() if version == 1 else reader.value()
        items.append((key, value, expire_at))

    count = reader.unpack(">Q")
    if count != len(items) or reader.position != len(body):
        raise PersistenceError(f"snapshot {path} is corrupted (record count mismatch)")
    yield from items
