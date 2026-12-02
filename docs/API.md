# Public API

This page defines what MiniKV promises to keep stable and what is internal. From 1.0.0 on,
MiniKV follows [Semantic Versioning](https://semver.org/) for the **stable** surface below: it
changes incompatibly only in a new major version. `tests/test_public_api.py` imports every stable
name and checks the constructor parameters, so an accidental rename or removal fails the build.

Three levels:

- **Stable** — documented here; names, parameters and behaviour are kept.
- **Provisional** — importable and documented in docstrings, but meant for advanced use and tests;
  it may change in a minor release, with a CHANGELOG entry.
- **Internal** — everything else, including any name starting with `_`. Do not depend on it.

## Stable

### Embedded database — `minikv`

| Name | Description |
|------|-------------|
| `Database(storage=None, registry=None, *, clock=None, memory=None)` | In-memory database. `execute(*command)` runs one command and returns its reply; `execute_line(line)` parses a command line first. Properties: `used_memory` (estimated bytes, maintained while a limit is set), `evicted_keys`, `memory_config` (settable), `clock`. |
| `MiniKVError` | Base class of every error MiniKV raises for a command, protocol or persistence problem. |
| `__version__` | The version string, e.g. `"1.0.0"`. |

Reply values (`minikv.responses`): `SimpleString` (status replies such as `OK`; `.value`), `str`
(bulk strings), `int`, `None` (nil) and `list`. The constants `OK` and `PONG` are
`SimpleString` instances.

### Errors — `minikv.errors`

`MiniKVError` → `ParseError`, `ProtocolError`, `ReplyError`, `PersistenceError`, and
`CommandError` → `UnknownCommandError`, `WrongArityError`, `CommandSyntaxError`,
`InvalidIntegerError`, `InvalidExpireTimeError`, `UnsupportedProtocolError`, `NoAuthError`,
`WrongPassError`, `WrongTypeError`, `IncrementOverflowError`, `OutOfMemoryError`.

`str(error)` is the Redis error text including its prefix (`ERR`, `WRONGTYPE`, `NOAUTH`, ...).
The exact class used for a given failure is stable; new subclasses may be added.

### Network client — `minikv.client`

| Name | Description |
|------|-------------|
| `MiniKVClient(host="127.0.0.1", port=6380, *, timeout=5.0, password=None, username=None, tls=False, tls_ca_file=None, tls_server_name=None)` | Blocking RESP2 client and context manager. `execute(*command)` returns the reply or raises `ReplyError`; `pipeline(commands)` returns a list in which error replies are `ReplyError` values; `connect()`, `close()`, `connected`. Connects lazily, authenticates every new connection, verifies TLS certificates by default. |
| `AuthenticationError` | Raised (a `ConnectionError`) when the server rejects the password. |

### Server — `minikv.server`

| Name | Description |
|------|-------------|
| `ServerConfig(host="127.0.0.1", port=6380, max_clients=10000, expiry_interval=0.1, read_size=65536, group_commit=True, password=None, protected_mode=True, tls=None)` | Frozen server settings. `password` is a `minikv.auth.Secret`; `tls` a `minikv.tls.TLSConfig`. |
| `MiniKVServer(database=None, config=None, persistence=None)` | asyncio server and async context manager: `start()`, `serve_forever()`, `stop()`, `address`, `is_serving`, `client_count`. |
| `run_server(config=None, database=None, persistence=None)` | Run in the foreground until `SIGINT`/`SIGTERM` (Windows: also `SIGBREAK`); returns the exit code. |

### Persistence — `minikv.persistence`

| Name | Description |
|------|-------------|
| `PersistenceConfig(directory=".", snapshot_filename="dump.mkv", save_rules=DEFAULT_SAVE_RULES, aof_enabled=False, aof_filename="appendonly.aof", aof_fsync=FsyncPolicy.EVERYSEC, aof_load_truncated=True, aof_rewrite_percentage=100, aof_rewrite_min_size=64 MiB, aof_legacy_replay=LegacyReplay.STRICT)` | Frozen persistence settings. |
| `PersistenceManager(database, config=None)` | `load()` → `"aof"`, `"snapshot"` or `"none"`; `start()`; `save()`; `background_save()`; `background_rewrite_aof()`; `wait()`; `close()`. |
| `FsyncPolicy` | `always`, `everysec`, `no`. |
| `LegacyReplay` | `strict`, `assume-alive`, `previous`. |
| `DEFAULT_SAVE_RULES` | `((3600, 1), (300, 100), (60, 10000))`, Redis' defaults. |

### Memory limit — `minikv.storage`

| Name | Description |
|------|-------------|
| `MemoryConfig(maxmemory=0, policy=EvictionPolicy.NOEVICTION, samples=5, lfu_log_factor=10, lfu_decay_time=1)` | Memory limit settings; `0` means no limit. |
| `EvictionPolicy` | `noeviction`, `allkeys-lru`, `allkeys-lfu`, `allkeys-random`, `volatile-lru`, `volatile-lfu`, `volatile-random`, `volatile-ttl`. |
| `parse_memory_size(text)` | `"100mb"`, `"1gb"`, `"512k"`, ... → bytes, with Redis' units. |

### Security and time

| Name | Description |
|------|-------------|
| `minikv.auth.Secret(value)` | Wraps a password: masked `repr`/`str`, `reveal()`, constant-time `matches()`. |
| `minikv.tls.TLSConfig(cert_file, key_file, handshake_timeout=10.0)` and `TLSConfigError` | Server TLS settings; invalid files raise `TLSConfigError` when the server starts. |
| `minikv.clock.Clock`, `SystemClock`, `ManualClock(start_ms=...)` | Time sources; `ManualClock.advance(...)`/`set(...)` make expiry testable without waiting. |

### Command-line interface

- Commands `minikv`, `minikv serve`, `minikv connect [command ...]`, `minikv benchmark`,
  `minikv --version`, and every option shown by `--help`.
- Environment variables `MINIKV_PASSWORD`, `MINIKV_PASSWORD_FILE`, `MINIKV_TLS`,
  `MINIKV_TLS_CERT_FILE`, `MINIKV_TLS_KEY_FILE`, `MINIKV_TLS_CA_FILE`, `MINIKV_TLS_SERVER_NAME`.
- Exit codes: `0` success; `1` runtime failure (server could not start or flush, a command in
  `minikv connect` failed, connection error); `2` invalid usage or configuration.
- Defaults: bind `127.0.0.1`, port `6380`, protected mode on, snapshots with Redis' save rules,
  AOF off (`everysec` when enabled).

`minikv serve` options:

| Option | Default | Description |
|--------|---------|-------------|
| `--host` | `127.0.0.1` | Interface to bind; `0.0.0.0` for all (protected mode still applies) |
| `-p`, `--port` | `6380` | TCP port |
| `--max-clients` | `10000` | Maximum simultaneous connections |
| `--log-level` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `--requirepass-file FILE` | none | Require the password in `FILE` (its only line) |
| `--requirepass PASSWORD` | none | The same on the command line (visible in the process list) |
| `--protected-mode` | `yes` | Without a password, accept only loopback clients |
| `--tls` | off | Accept only TLS connections (TLS 1.2 or later) |
| `--tls-cert-file`, `--tls-key-file` | none | PEM certificate chain and unencrypted key for `--tls` |
| `--dir` | current directory | Directory for data files (created if missing) |
| `--dbfilename` | `dump.mkv` | Snapshot file name |
| `--save RULES` | `"3600 1 300 100 60 10000"` | Snapshot rules as `<seconds> <changes>` pairs; `""` disables |
| `--appendonly` | off | Log every write to the append-only file |
| `--appendfilename` | `appendonly.aof` | Append-only file name |
| `--appendfsync` | `everysec` | `always`, `everysec` or `no` |
| `--aof-legacy-replay` | `strict` | For an AOF of MiniKV 0.7.0 or earlier: `strict`, `assume-alive` or `previous` |
| `--maxmemory SIZE` | `0` (no limit) | Memory limit, e.g. `100mb`, `1gb` |
| `--maxmemory-policy` | `noeviction` | Eviction policy at the limit |
| `--maxmemory-samples` | `5` | Keys sampled per eviction (1–64) |
| `--lfu-log-factor` | `10` | How slowly LFU counters grow |
| `--lfu-decay-time` | `1` | Minutes per LFU counter decrement; `0` disables decay |

`minikv connect [command ...]` and `minikv benchmark` take `--host`, `-p/--port` and the client
security options `--askpass`, `--password-file FILE`, `--tls`, `--tls-ca-file FILE` and
`--tls-server-name NAME`; `connect` also `--no-banner`, `benchmark` `-n`, `-c`, `-P`, `-d`, `-r`,
`-t` and `--json` (see `--help`). Options are never abbreviated.

### Network protocol and data

- RESP2 over TCP (optionally TLS) and inline commands, with the [55 commands](COMMANDS.md) and
  their documented replies and error texts.
- File formats: snapshot format version 2 and AOF format version 2 are read by every later 1.x
  release; older formats stay readable as they are today (snapshot v1, AOF v1 with its analysis).

## Provisional

- `minikv.persistence`: `AppendOnlyFile`, `load_aof`, `aof_version`, `read_snapshot`,
  `write_snapshot`, `AOF_HEADER`, `AOF_VERSION`, `LEGACY_AOF_VERSION`.
- `minikv.storage`: `StorageBackend` (the interface a custom backend implements), `InMemoryStorage`,
  `Value`, `type_name`.
- `minikv.commands`: `CommandRegistry`, `CommandSpec`, `CommandContext`, `default_registry()` and
  the command tuples, for building a custom registry for `Database(registry=...)`.
- `minikv.protocol`: `RequestParser`, `ReplyParser`, `encode_command`, `encode_response`,
  `encode_error`, `parse_command`.
- `minikv.auth`: `check_credentials`, `read_password_file`, `resolve_password`,
  `PasswordSourceError`; `minikv.tls`: `create_server_context`, `create_client_context`.
- `minikv.server`: `ShutdownSignals`, `shutdown_signals`.
- `Database`: `storage`, `commands`, `lock`, `loading()`, `persistence`, `add_write_listener()`,
  `remove_write_listener()`, `remove_expired()`, and the `session` parameter of `execute()` (used
  by the server for per-connection authentication).

## Internal

Everything not listed above, in particular `minikv.engine` internals, `minikv.persistence.legacy`,
`minikv.persistence.fileutil`, `minikv.storage.eviction` internals, `minikv.server.connection`,
`minikv.server.group_commit`, `minikv.cli`, `minikv.benchmark` and `minikv.utils`.

## Compatibility promises in practice

- Upgrading within 1.x keeps your data files loadable and your scripts' command lines valid.
- New commands, options and keyword parameters may be added in minor releases.
- Bug fixes that make a reply match Redis more closely are not considered breaking changes; they
  are listed in the CHANGELOG.
