"""List commands: LPUSH, RPUSH, LPOP, RPOP, LRANGE, LLEN, LINDEX."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from itertools import islice

from minikv.commands.base import CommandContext, CommandSpec, get_list, require_int
from minikv.errors import CommandError, WrongArityError
from minikv.responses import Response
from minikv.utils import parse_int64


def _push(ctx: CommandContext, args: Sequence[str], *, left: bool) -> int:
    key, *elements = args
    items = get_list(ctx, key)
    if items is None:
        items = deque()
        ctx.storage.set(key, items)
    if left:
        items.extendleft(elements)  # LPUSH k a b c -> c b a
    else:
        items.extend(elements)
    ctx.storage.modified(key)
    return len(items)


def cmd_lpush(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``LPUSH key element [element ...]`` - prepend elements; return the new length."""
    return _push(ctx, args, left=True)


def cmd_rpush(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``RPUSH key element [element ...]`` - append elements; return the new length."""
    return _push(ctx, args, left=False)


def _pop(ctx: CommandContext, args: Sequence[str], *, left: bool, name: str) -> Response:
    if len(args) > 2:
        raise WrongArityError(name)
    key = args[0]
    count: int | None = None
    if len(args) == 2:
        count = parse_int64(args[1])
        if count is None or count < 0:
            raise CommandError("value is out of range, must be positive")

    items = get_list(ctx, key)
    if items is None:
        return None
    pop = items.popleft if left else items.pop
    if count is None:
        element = pop()
        ctx.storage.modified(key)  # deletes the key when the list became empty
        return element
    popped = [pop() for _ in range(min(count, len(items)))]
    if popped:
        ctx.storage.modified(key)
    return popped


def cmd_lpop(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``LPOP key [count]`` - remove and return elements from the head."""
    return _pop(ctx, args, left=True, name="LPOP")


def cmd_rpop(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``RPOP key [count]`` - remove and return elements from the tail."""
    return _pop(ctx, args, left=False, name="RPOP")


def cmd_lrange(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``LRANGE key start stop`` - elements between two inclusive indexes (negative from the end)."""
    start, stop = require_int(args[1]), require_int(args[2])
    items = get_list(ctx, args[0])
    if items is None:
        return []
    length = len(items)
    if start < 0:
        start = max(start + length, 0)
    if stop < 0:
        stop += length
    stop = min(stop, length - 1)
    if start > stop:
        return []
    return list(islice(items, start, stop + 1))


def cmd_llen(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``LLEN key`` - length of the list."""
    return len(get_list(ctx, args[0]) or ())


def cmd_lindex(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``LINDEX key index`` - element at ``index`` (negative from the end), or ``None``.

    As in Redis, the key is checked before the index: a missing key returns
    ``None`` and a wrong type raises ``WRONGTYPE`` even when the index is invalid.
    """
    items = get_list(ctx, args[0])
    if items is None:
        return None
    index = require_int(args[1])
    if index < 0:
        index += len(items)
    return items[index] if 0 <= index < len(items) else None


LIST_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "LPUSH", cmd_lpush, -3, "Prepend elements to a list.", "LPUSH key element [element ...]",
        denyoom=True,
    ),
    CommandSpec(
        "RPUSH", cmd_rpush, -3, "Append elements to a list.", "RPUSH key element [element ...]",
        denyoom=True,
    ),
    CommandSpec("LPOP", cmd_lpop, -2, "Remove and get elements from the head.", "LPOP key [count]"),
    CommandSpec("RPOP", cmd_rpop, -2, "Remove and get elements from the tail.", "RPOP key [count]"),
    CommandSpec(
        "LRANGE", cmd_lrange, 4, "Get a range of elements from a list.", "LRANGE key start stop"
    ),
    CommandSpec("LLEN", cmd_llen, 2, "Get the length of a list.", "LLEN key"),
    CommandSpec("LINDEX", cmd_lindex, 3, "Get an element by its index.", "LINDEX key index"),
)
