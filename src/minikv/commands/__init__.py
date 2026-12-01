"""Command definitions, registry and built-in commands."""

from minikv.commands.base import (
    CommandContext,
    CommandHandler,
    CommandSpec,
    PersistenceControl,
    require_int,
)
from minikv.commands.builtin import CORE_COMMANDS
from minikv.commands.expiry import EXPIRY_COMMANDS
from minikv.commands.hashes import HASH_COMMANDS
from minikv.commands.introspection import INTROSPECTION_COMMANDS
from minikv.commands.lists import LIST_COMMANDS
from minikv.commands.persistence import PERSISTENCE_COMMANDS
from minikv.commands.registry import CommandRegistry
from minikv.commands.server import SERVER_COMMANDS
from minikv.commands.sets import SET_COMMANDS

BUILTIN_COMMANDS = (
    CORE_COMMANDS
    + HASH_COMMANDS
    + LIST_COMMANDS
    + SET_COMMANDS
    + EXPIRY_COMMANDS
    + INTROSPECTION_COMMANDS
    + SERVER_COMMANDS
    + PERSISTENCE_COMMANDS
)
"""Every command shipped with MiniKV."""


def default_registry() -> CommandRegistry:
    """Return a new registry populated with all built-in commands."""
    return CommandRegistry(BUILTIN_COMMANDS)


__all__ = [
    "BUILTIN_COMMANDS",
    "CORE_COMMANDS",
    "EXPIRY_COMMANDS",
    "HASH_COMMANDS",
    "INTROSPECTION_COMMANDS",
    "LIST_COMMANDS",
    "PERSISTENCE_COMMANDS",
    "SERVER_COMMANDS",
    "SET_COMMANDS",
    "CommandContext",
    "CommandHandler",
    "CommandRegistry",
    "CommandSpec",
    "PersistenceControl",
    "default_registry",
    "require_int",
]
