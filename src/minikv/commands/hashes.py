"""Hash commands: HSET, HGET, HMGET, HDEL, HGETALL, HEXISTS, HLEN, HKEYS, HVALS, HINCRBY."""

from __future__ import annotations

from collections.abc import Sequence

from minikv.commands.base import CommandContext, CommandSpec, get_hash, require_int
from minikv.errors import CommandError, IncrementOverflowError, WrongArityError
from minikv.responses import Response
from minikv.utils import fits_int64, parse_int64


def cmd_hset(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HSET key field value [field value ...]`` - set fields; return how many were new."""
    key, *pairs = args
    if len(pairs) % 2:
        raise WrongArityError("HSET")
    fields = get_hash(ctx, key)
    if fields is None:
        fields = {}
        ctx.storage.set(key, fields)
    added = 0
    for field, value in zip(pairs[::2], pairs[1::2], strict=True):
        if field not in fields:
            added += 1
        fields[field] = value
    ctx.storage.modified(key)
    return added


def cmd_hget(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HGET key field`` - the field's value, or ``None``."""
    fields = get_hash(ctx, args[0])
    return None if fields is None else fields.get(args[1])


def cmd_hmget(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HMGET key field [field ...]`` - values of the fields, ``None`` for missing ones."""
    fields = get_hash(ctx, args[0]) or {}
    return [fields.get(field) for field in args[1:]]


def cmd_hdel(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HDEL key field [field ...]`` - remove fields; return how many existed."""
    key, *names = args
    fields = get_hash(ctx, key)
    if fields is None:
        return 0
    removed = sum(1 for name in names if fields.pop(name, None) is not None)
    if removed:
        ctx.storage.modified(key)  # deletes the key when the hash became empty
    return removed


def cmd_hgetall(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HGETALL key`` - fields and values, flattened: ``[f1, v1, f2, v2, ...]``."""
    fields = get_hash(ctx, args[0]) or {}
    return [item for pair in fields.items() for item in pair]


def cmd_hexists(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HEXISTS key field`` - 1 if the field exists, else 0."""
    fields = get_hash(ctx, args[0]) or {}
    return int(args[1] in fields)


def cmd_hlen(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HLEN key`` - number of fields."""
    return len(get_hash(ctx, args[0]) or {})


def cmd_hkeys(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HKEYS key`` - all field names."""
    return list(get_hash(ctx, args[0]) or {})


def cmd_hvals(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HVALS key`` - all values."""
    return list((get_hash(ctx, args[0]) or {}).values())


def cmd_hincrby(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``HINCRBY key field increment`` - add to an integer field (missing counts as 0)."""
    key, field, raw = args
    delta = require_int(raw)
    fields = get_hash(ctx, key)
    current = 0
    if fields is not None and field in fields:
        parsed = parse_int64(fields[field])
        if parsed is None:
            raise CommandError("hash value is not an integer")
        current = parsed
    result = current + delta
    if not fits_int64(result):
        raise IncrementOverflowError()
    if fields is None:
        fields = {}
        ctx.storage.set(key, fields)
    fields[field] = str(result)
    ctx.storage.modified(key)
    return result


HASH_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "HSET", cmd_hset, -4, "Set one or more hash fields.", "HSET key field value [field value ...]",
        denyoom=True,
    ),
    CommandSpec("HGET", cmd_hget, 3, "Get the value of a hash field.", "HGET key field"),
    CommandSpec(
        "HMGET", cmd_hmget, -3, "Get the values of several hash fields.", "HMGET key field [field ...]"
    ),
    CommandSpec("HDEL", cmd_hdel, -3, "Delete one or more hash fields.", "HDEL key field [field ...]"),
    CommandSpec("HGETALL", cmd_hgetall, 2, "Get all fields and values of a hash.", "HGETALL key"),
    CommandSpec("HEXISTS", cmd_hexists, 3, "Check whether a hash field exists.", "HEXISTS key field"),
    CommandSpec("HLEN", cmd_hlen, 2, "Get the number of fields in a hash.", "HLEN key"),
    CommandSpec("HKEYS", cmd_hkeys, 2, "Get all field names of a hash.", "HKEYS key"),
    CommandSpec("HVALS", cmd_hvals, 2, "Get all values of a hash.", "HVALS key"),
    CommandSpec(
        "HINCRBY",
        cmd_hincrby,
        4,
        "Increment the integer value of a hash field.",
        "HINCRBY key field increment",
        denyoom=True,
    ),
)
