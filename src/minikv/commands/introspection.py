"""Key introspection: ``OBJECT FREQ`` and ``OBJECT IDLETIME``.

These expose the data the eviction policies use. As in Redis, the access
frequency is only tracked under an LFU policy and the idle time only under
the other policies; asking for the untracked one is an error.
"""

from __future__ import annotations

from collections.abc import Sequence

from minikv.commands.base import CommandContext, CommandSpec
from minikv.errors import CommandError, WrongArityError
from minikv.responses import Response

_POLICY_SWITCH_NOTE = (
    "Please note that when switching between policies at runtime LRU and LFU data "
    "will take some time to adjust."
)

LFU_NOT_SELECTED = (
    f"An LFU maxmemory policy is not selected, access frequency not tracked. {_POLICY_SWITCH_NOTE}"
)
LFU_SELECTED = f"An LFU maxmemory policy is selected, idle time not tracked. {_POLICY_SWITCH_NOTE}"

OBJECT_HELP = [
    "OBJECT <subcommand> [<arg> [value] [opt] ...]. Subcommands are:",
    "FREQ <key>",
    "    Return the access frequency index of the <key>. The returned integer is",
    "    proportional to the logarithm of the recent access frequency of the key.",
    "IDLETIME <key>",
    "    Return the idle time of the <key>, that is the approximated number of",
    "    seconds elapsed since the last access to the key.",
    "HELP",
    "    Prints this help.",
]

_SUBCOMMAND_ARITY = {"FREQ": 3, "IDLETIME": 3, "HELP": 2}
"""Token counts (including ``OBJECT``) of the supported subcommands."""


def cmd_object(ctx: CommandContext, args: Sequence[str]) -> Response:
    """``OBJECT FREQ|IDLETIME key`` or ``OBJECT HELP``.

    Neither subcommand counts as an access of the key. A missing key gives
    ``None`` before the policy is checked, as in Redis.
    """
    subcommand = args[0].upper()
    arity = _SUBCOMMAND_ARITY.get(subcommand)
    if arity is None:
        raise CommandError(f"unknown subcommand '{args[0][:128]}'. Try OBJECT HELP.")
    if len(args) + 1 != arity:
        raise WrongArityError(f"OBJECT|{subcommand}")
    if subcommand == "HELP":
        return list(OBJECT_HELP)

    key = args[1]
    lfu = ctx.storage.memory_config.policy.is_lfu
    if subcommand == "FREQ":
        frequency = ctx.storage.access_frequency(key)
        if frequency is not None and not lfu:
            raise CommandError(LFU_NOT_SELECTED)
        return frequency
    idle_ms = ctx.storage.idle_time(key)
    if idle_ms is not None and lfu:
        raise CommandError(LFU_SELECTED)
    return None if idle_ms is None else idle_ms // 1000


INTROSPECTION_COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "OBJECT",
        cmd_object,
        -2,
        "Inspect a key's LFU access frequency or idle time.",
        "OBJECT FREQ|IDLETIME key",
    ),
)
