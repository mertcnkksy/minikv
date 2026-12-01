"""The value types MiniKV can store.

==========  =====================  ==========================================
Redis type  Python representation  Notes
==========  =====================  ==========================================
string      ``str``                Immutable.
hash        ``dict[str, str]``     Field order is insertion order.
list        ``deque[str]``         O(1) push and pop at both ends.
set         ``set[str]``
==========  =====================  ==========================================

Container values are mutated in place by command handlers, which then call
:meth:`~minikv.storage.StorageBackend.modified` so the storage can count the
change and delete the key if the container became empty (Redis never keeps
empty hashes, lists or sets).

Arbitrary bytes are stored as ``str`` with ``surrogateescape`` (see
:mod:`minikv.protocol.resp`), so every element is a ``str``.
"""

from __future__ import annotations

import sys
from collections import deque
from itertools import islice
from typing import Final

type Value = str | dict[str, str] | deque[str] | set[str]
"""Any value MiniKV can store."""

STRING: Final = "string"
HASH: Final = "hash"
LIST: Final = "list"
SET: Final = "set"

TYPE_NAMES: Final[tuple[str, ...]] = (STRING, HASH, LIST, SET)
"""Type names as reported by the ``TYPE`` command."""


def type_name(value: Value) -> str:
    """Return the Redis type name of ``value`` (``"string"``, ``"hash"``...).

    Raises:
        TypeError: If ``value`` is not a supported value type.
    """
    if isinstance(value, str):
        return STRING
    if isinstance(value, dict):
        return HASH
    if isinstance(value, deque):
        return LIST
    if isinstance(value, set):
        return SET
    raise TypeError(f"unsupported value type: {type(value).__name__}")


def validate_value(value: object) -> None:
    """Raise :class:`TypeError` unless ``value`` is a supported value with ``str`` elements."""
    if isinstance(value, str):
        return
    if isinstance(value, dict):
        for field, item in value.items():
            if not isinstance(field, str) or not isinstance(item, str):
                raise TypeError("hash fields and values must be str")
        return
    if isinstance(value, deque | set):
        if not all(isinstance(item, str) for item in value):
            raise TypeError("list and set elements must be str")
        return
    raise TypeError(f"value must be str, dict, deque or set, got {type(value).__name__}")


def copy_value(value: Value) -> Value:
    """Return a copy that later in-place changes to ``value`` cannot affect.

    Strings are immutable and returned as is; containers are copied shallowly,
    which is enough because their elements are immutable strings.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, deque):
        return deque(value)
    return set(value)


def is_empty(value: Value) -> bool:
    """Whether ``value`` is an empty container (an empty string is not empty)."""
    return not isinstance(value, str) and len(value) == 0


SIZE_SAMPLES: Final = 16
"""Container elements measured to estimate the size of a larger container."""


def estimate_size(value: Value) -> int:
    """Estimate the memory used by ``value`` in bytes, in constant time.

    Strings are measured exactly with :func:`sys.getsizeof`. A container is
    measured as its own structure (``sys.getsizeof`` includes the hash table
    or deque blocks) plus its length times the average size of its first
    :data:`SIZE_SAMPLES` elements, the same idea as Redis' ``MEMORY USAGE``
    sampling. Containers with up to that many elements are measured exactly.

    This is an estimate of the data, not of the process: it ignores
    allocator overhead and objects shared between values.
    """
    if isinstance(value, str):
        return sys.getsizeof(value)
    total = sys.getsizeof(value)
    count = len(value)
    if count == 0:
        return total
    measured = 0
    sampled = 0
    if isinstance(value, dict):
        for field, item in islice(value.items(), SIZE_SAMPLES):
            measured += sys.getsizeof(field) + sys.getsizeof(item)
            sampled += 1
    else:
        for item in islice(value, SIZE_SAMPLES):
            measured += sys.getsizeof(item)
            sampled += 1
    if sampled == count:
        return total + measured
    return total + measured * count // sampled
