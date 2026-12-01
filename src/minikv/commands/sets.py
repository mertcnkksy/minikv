"""Set commands: SADD, SREM, SMEMBERS, SISMEMBER, SCARD, SINTER, SUNION, SDIFF.

Redis returns set members in no particular order. MiniKV sorts them, like
``KEYS``, so output is deterministic.
"""

from __future__ import annotations

from collections.abc import Sequence

from minikv.commands.base import CommandContext, CommandSpec, get_set
from minikv.responses import Response


def cmd_sadd(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SADD key member [member ...]`` - add members; return how many were new."""
    key, *members = args
    current = get_set(ctx, key)
    if current is None:
        current = set()
        ctx.storage.set(key, current)
    before = len(current)
    current.update(members)
    added = len(current) - before
    if added:
        ctx.storage.modified(key)
    return added


def cmd_srem(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SREM key member [member ...]`` - remove members; return how many existed."""
    key, *members = args
    current = get_set(ctx, key)
    if current is None:
        return 0
    before = len(current)
    current.difference_update(members)
    removed = before - len(current)
    if removed:
        ctx.storage.modified(key)  # deletes the key when the set became empty
    return removed


def cmd_smembers(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SMEMBERS key`` - all members, sorted."""
    return sorted(get_set(ctx, args[0]) or ())


def cmd_sismember(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SISMEMBER key member`` - 1 if ``member`` is in the set, else 0."""
    return int(args[1] in (get_set(ctx, args[0]) or ()))


def cmd_scard(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SCARD key`` - number of members."""
    return len(get_set(ctx, args[0]) or ())


def _sets(ctx: CommandContext, keys: Sequence[str]) -> list[set[str]]:
    """Look up every key (so a wrong type is always reported); missing keys are empty."""
    return [get_set(ctx, key) or set() for key in keys]


def cmd_sinter(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SINTER key [key ...]`` - members present in every set."""
    first, *rest = _sets(ctx, args)
    return sorted(first.intersection(*rest))


def cmd_sunion(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SUNION key [key ...]`` - members present in any set."""
    return sorted(set().union(*_sets(ctx, args)))


def cmd_sdiff(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``SDIFF key [key ...]`` - members of the first set that are in none of the others."""
    first, *rest = _sets(ctx, args)
    return sorted(first.difference(*rest))


SET_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "SADD", cmd_sadd, -3, "Add members to a set.", "SADD key member [member ...]", denyoom=True
    ),
    CommandSpec("SREM", cmd_srem, -3, "Remove members from a set.", "SREM key member [member ...]"),
    CommandSpec("SMEMBERS", cmd_smembers, 2, "Get all members of a set.", "SMEMBERS key"),
    CommandSpec(
        "SISMEMBER", cmd_sismember, 3, "Check whether a member is in a set.", "SISMEMBER key member"
    ),
    CommandSpec("SCARD", cmd_scard, 2, "Get the number of members in a set.", "SCARD key"),
    CommandSpec("SINTER", cmd_sinter, -2, "Intersect sets.", "SINTER key [key ...]"),
    CommandSpec("SUNION", cmd_sunion, -2, "Unite sets.", "SUNION key [key ...]"),
    CommandSpec("SDIFF", cmd_sdiff, -2, "Subtract sets.", "SDIFF key [key ...]"),
)
