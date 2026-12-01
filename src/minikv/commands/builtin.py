"""Core key and string commands: PING, SET, GET, DEL, EXISTS, KEYS, TYPE, INCR family."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from minikv.commands.base import CommandContext, CommandSpec, get_string, require_int
from minikv.errors import (
    CommandError,
    CommandSyntaxError,
    IncrementOverflowError,
    InvalidExpireTimeError,
    InvalidIntegerError,
    WrongArityError,
)
from minikv.responses import OK, PONG, Response, SimpleString
from minikv.storage.values import type_name
from minikv.utils import INT64_MIN, compile_glob, fits_int64, parse_int64

_EXPIRE_UNITS: dict[str, tuple[int, bool]] = {
    # option: (milliseconds per unit, is absolute timestamp)
    "EX": (1000, False),
    "PX": (1, False),
    "EXAT": (1000, True),
    "PXAT": (1, True),
}


@dataclass(slots=True)
class SetOptions:
    """Parsed options of the ``SET`` command.

    Attributes:
        condition: ``"NX"``, ``"XX"`` or ``None``.
        expire_at: Absolute expiry time in milliseconds, or ``None``.
        keep_ttl: Whether ``KEEPTTL`` was given.
    """

    condition: str | None = None
    expire_at: int | None = None
    keep_ttl: bool = False


def parse_set_options(options: Sequence[str], now_ms: int) -> SetOptions:
    """Parse the optional arguments of ``SET`` following Redis rules.

    Args:
        options: Tokens after ``SET key value``.
        now_ms: Current time, used to resolve relative expiry options.

    Returns:
        The parsed options.

    Raises:
        CommandSyntaxError: On unknown, duplicated or conflicting options.
        InvalidIntegerError: If an expiry amount is not an integer.
        InvalidExpireTimeError: If an expiry amount is non-positive or overflows.
    """
    parsed = SetOptions()
    has_expiry = False
    index = 0
    while index < len(options):
        option = options[index].upper()
        if option in ("NX", "XX"):
            if parsed.condition is not None:
                raise CommandSyntaxError()
            parsed.condition = option
        elif option == "KEEPTTL":
            if has_expiry or parsed.keep_ttl:
                raise CommandSyntaxError()
            parsed.keep_ttl = True
        elif option in _EXPIRE_UNITS:
            if has_expiry or parsed.keep_ttl or index + 1 >= len(options):
                raise CommandSyntaxError()
            index += 1
            amount = require_int(options[index])
            if amount <= 0:
                raise InvalidExpireTimeError("SET")
            unit_ms, absolute = _EXPIRE_UNITS[option]
            expire_at = amount * unit_ms + (0 if absolute else now_ms)
            if not fits_int64(amount * unit_ms) or not fits_int64(expire_at):
                raise InvalidExpireTimeError("SET")
            parsed.expire_at = expire_at
            has_expiry = True
        else:
            raise CommandSyntaxError()
        index += 1
    return parsed


def cmd_ping(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``PING [message]`` - return ``PONG`` or echo ``message``."""
    if not args:
        return PONG
    if len(args) == 1:
        return args[0]
    raise WrongArityError("PING")


def cmd_set(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SET key value [NX | XX] [EX s | PX ms | EXAT ts | PXAT ms-ts | KEEPTTL]``.

    Without ``KEEPTTL``, any existing expiry is replaced (or removed when no
    expiry option is given). Returns ``OK``, or ``None`` when an ``NX``/``XX``
    condition prevents the write.
    """
    key, value, *rest = args
    options = parse_set_options(rest, ctx.now_ms())
    # Like Redis, SET looks the key up first, which counts as an access for LRU/LFU.
    if options.condition is not None:
        exists = ctx.storage.touch(key)
        if (options.condition == "NX") == exists:
            return None
        touch = False
    else:
        touch = True
    ctx.storage.set(key, value, options.expire_at, keep_ttl=options.keep_ttl, touch=touch)
    # Log a time-independent form: absolute expiry, and no NX/XX (already applied).
    canonical = ["SET", key, value]
    if options.expire_at is not None:
        canonical += ["PXAT", str(options.expire_at)]
    elif options.keep_ttl:
        canonical.append("KEEPTTL")
    ctx.propagate_as(canonical)
    return OK


def cmd_get(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``GET key`` - return the string at ``key`` or ``None`` if missing."""
    return get_string(ctx, args[0])


def cmd_type(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``TYPE key`` - ``string``, ``hash``, ``list``, ``set``, or ``none`` if missing."""
    value = ctx.storage.peek(args[0])  # TYPE does not count as an access, as in Redis
    return SimpleString("none" if value is None else type_name(value))


def increment(ctx: CommandContext, key: str, delta: int) -> int:
    """Add ``delta`` to the integer string at ``key`` (missing counts as 0).

    The key keeps its expiry, as in Redis.

    Raises:
        WrongTypeError: If the key holds a non-string value.
        InvalidIntegerError: If the string is not a 64-bit integer.
        IncrementOverflowError: If the result does not fit in 64 bits.
    """
    current = get_string(ctx, key)
    number = 0 if current is None else parse_int64(current)
    if number is None:
        raise InvalidIntegerError()
    result = number + delta
    if not fits_int64(result):
        raise IncrementOverflowError()
    ctx.storage.set(key, str(result), keep_ttl=True)
    return result


def cmd_incr(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``INCR key`` - increment the integer at ``key`` by one."""
    return increment(ctx, args[0], 1)


def cmd_decr(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``DECR key`` - decrement the integer at ``key`` by one."""
    return increment(ctx, args[0], -1)


def cmd_incrby(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``INCRBY key increment`` - add ``increment`` to the integer at ``key``."""
    return increment(ctx, args[0], require_int(args[1]))


def cmd_decrby(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``DECRBY key decrement`` - subtract ``decrement`` from the integer at ``key``."""
    amount = require_int(args[1])
    if amount == INT64_MIN:
        raise CommandError("decrement would overflow")
    return increment(ctx, args[0], -amount)


def cmd_del(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``DEL key [key ...]`` - delete keys and return how many were removed."""
    return sum(1 for key in args if ctx.storage.delete(key))


def cmd_exists(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``EXISTS key [key ...]`` - count how many of the given keys exist.

    As in Redis, a key mentioned several times is counted several times.
    """
    return sum(1 for key in args if ctx.storage.exists(key))


def cmd_keys(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``KEYS pattern`` - return keys matching a glob pattern, sorted.

    Unlike Redis, results are sorted to make output deterministic.
    """
    matcher = compile_glob(args[0])
    return sorted(key for key in ctx.storage.keys() if matcher.fullmatch(key))


CORE_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec("PING", cmd_ping, -1, "Test the connection or echo a message.", "PING [message]"),
    CommandSpec(
        "SET",
        cmd_set,
        -3,
        "Set a key's value, optionally with a condition or expiry.",
        "SET key value [NX|XX] [EX s|PX ms|EXAT ts|PXAT ms-ts|KEEPTTL]",
        denyoom=True,
    ),
    CommandSpec("GET", cmd_get, 2, "Get the value of a key.", "GET key"),
    CommandSpec("DEL", cmd_del, -2, "Delete one or more keys.", "DEL key [key ...]"),
    CommandSpec("EXISTS", cmd_exists, -2, "Count how many of the keys exist.", "EXISTS key [key ...]"),
    CommandSpec("KEYS", cmd_keys, 2, "Find all keys matching a glob pattern.", "KEYS pattern"),
    CommandSpec("TYPE", cmd_type, 2, "Get the type of the value stored at a key.", "TYPE key"),
    CommandSpec(
        "INCR",
        cmd_incr,
        2,
        "Increment the integer value of a key by one.",
        "INCR key",
        denyoom=True,
    ),
    CommandSpec(
        "DECR",
        cmd_decr,
        2,
        "Decrement the integer value of a key by one.",
        "DECR key",
        denyoom=True,
    ),
    CommandSpec(
        "INCRBY", cmd_incrby, 3, "Increment the integer value of a key.", "INCRBY key increment",
        denyoom=True,
    ),
    CommandSpec(
        "DECRBY", cmd_decrby, 3, "Decrement the integer value of a key.", "DECRBY key decrement",
        denyoom=True,
    ),
)
