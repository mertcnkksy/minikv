"""The stable public API listed in docs/API.md: names and constructor parameters.

These tests fail when a stable name disappears or a parameter is renamed, removed or reordered,
so that such a change is a deliberate, documented decision rather than an accident.
"""

from __future__ import annotations

import importlib
import inspect

import pytest

STABLE_NAMES: dict[str, tuple[str, ...]] = {
    "minikv": ("Database", "MiniKVError", "__version__"),
    "minikv.errors": (
        "MiniKVError", "ParseError", "CommandError", "UnknownCommandError", "WrongArityError",
        "CommandSyntaxError", "InvalidIntegerError", "InvalidExpireTimeError", "ProtocolError",
        "ReplyError", "UnsupportedProtocolError", "NoAuthError", "WrongPassError",
        "PersistenceError", "WrongTypeError", "IncrementOverflowError", "OutOfMemoryError",
    ),
    "minikv.responses": ("SimpleString", "OK", "PONG"),
    "minikv.client": ("MiniKVClient", "AuthenticationError"),
    "minikv.server": ("MiniKVServer", "ServerConfig", "run_server"),
    "minikv.persistence": (
        "PersistenceConfig", "PersistenceManager", "FsyncPolicy", "LegacyReplay",
        "DEFAULT_SAVE_RULES",
    ),
    "minikv.storage": ("MemoryConfig", "EvictionPolicy", "parse_memory_size"),
    "minikv.auth": ("Secret",),
    "minikv.tls": ("TLSConfig", "TLSConfigError"),
    "minikv.clock": ("Clock", "SystemClock", "ManualClock"),
}

SIGNATURES: dict[str, list[str]] = {
    "minikv:Database": ["storage", "registry", "clock", "memory"],
    "minikv.client:MiniKVClient": [
        "host", "port", "timeout", "password", "username", "tls", "tls_ca_file", "tls_server_name",
    ],
    "minikv.server:MiniKVServer": ["database", "config", "persistence"],
    "minikv.server:ServerConfig": [
        "host", "port", "max_clients", "expiry_interval", "read_size", "group_commit", "password",
        "protected_mode", "tls",
    ],
    "minikv.server:run_server": ["config", "database", "persistence"],
    "minikv.persistence:PersistenceConfig": [
        "directory", "snapshot_filename", "save_rules", "aof_enabled", "aof_filename",
        "aof_fsync", "aof_load_truncated", "aof_rewrite_percentage", "aof_rewrite_min_size",
        "aof_legacy_replay",
    ],
    "minikv.persistence:PersistenceManager": ["database", "config"],
    "minikv.storage:MemoryConfig": [
        "maxmemory", "policy", "samples", "lfu_log_factor", "lfu_decay_time",
    ],
    "minikv.tls:TLSConfig": ["cert_file", "key_file", "handshake_timeout"],
    "minikv.clock:ManualClock": ["start_ms"],
}

STABLE_MEMBERS: dict[str, tuple[str, ...]] = {
    "minikv:Database": (
        "execute", "execute_line", "used_memory", "evicted_keys", "memory_config", "clock",
    ),
    "minikv.client:MiniKVClient": ("execute", "pipeline", "connect", "close", "connected"),
    "minikv.server:MiniKVServer": (
        "start", "serve_forever", "stop", "address", "is_serving", "client_count",
    ),
    "minikv.persistence:PersistenceManager": (
        "load", "start", "save", "background_save", "background_rewrite_aof", "wait", "close",
    ),
    "minikv.auth:Secret": ("reveal", "matches"),
    "minikv.clock:ManualClock": ("advance", "set", "time_ms"),
}


def _resolve(target: str) -> object:
    module, _, name = target.partition(":")
    return getattr(importlib.import_module(module), name)


@pytest.mark.parametrize("module", sorted(STABLE_NAMES))
def test_stable_names_exist(module: str) -> None:
    imported = importlib.import_module(module)
    missing = [name for name in STABLE_NAMES[module] if not hasattr(imported, name)]
    assert missing == []


@pytest.mark.parametrize("target", sorted(SIGNATURES))
def test_stable_parameters_keep_their_names_and_order(target: str) -> None:
    parameters = list(inspect.signature(_resolve(target)).parameters)  # type: ignore[arg-type]
    assert parameters == SIGNATURES[target]


@pytest.mark.parametrize("target", sorted(STABLE_MEMBERS))
def test_stable_members_exist(target: str) -> None:
    owner = _resolve(target)
    assert [name for name in STABLE_MEMBERS[target] if not hasattr(owner, name)] == []


def test_error_hierarchy() -> None:
    from minikv import errors

    for name in STABLE_NAMES["minikv.errors"]:
        assert issubclass(getattr(errors, name), errors.MiniKVError), name
    command_errors = (
        "UnknownCommandError", "WrongArityError", "CommandSyntaxError", "InvalidIntegerError",
        "InvalidExpireTimeError", "UnsupportedProtocolError", "NoAuthError", "WrongPassError",
        "WrongTypeError", "IncrementOverflowError", "OutOfMemoryError",
    )
    for name in command_errors:
        assert issubclass(getattr(errors, name), errors.CommandError), name


def test_enumerations_keep_their_values() -> None:
    from minikv.persistence import FsyncPolicy, LegacyReplay
    from minikv.storage import EvictionPolicy

    assert [p.value for p in FsyncPolicy] == ["always", "everysec", "no"]
    assert [p.value for p in LegacyReplay] == ["strict", "assume-alive", "previous"]
    assert [p.value for p in EvictionPolicy] == [
        "noeviction", "allkeys-lru", "allkeys-lfu", "allkeys-random",
        "volatile-lru", "volatile-lfu", "volatile-random", "volatile-ttl",
    ]


def test_cli_defaults() -> None:
    from minikv.cli.app import build_parser

    args = build_parser().parse_args(["serve"])
    assert (args.host, args.port, args.protected_mode) == ("127.0.0.1", 6380, "yes")
    assert (args.appendonly, args.appendfsync, args.dbfilename) == (False, "everysec", "dump.mkv")
