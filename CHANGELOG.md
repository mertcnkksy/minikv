# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project adheres to [Semantic Versioning](https://semver.org/).
Besides the standard sections, each release has an **Architecture** section summarising
structural changes (new layers, interfaces and data flows).

## [Unreleased]

## [1.0.0] - 2026-12-02

_Stable Release: final review, stable public API, comparison with Redis, complete documentation.
No new features. The public API listed in `docs/API.md` now follows Semantic Versioning, and
0.9.0 data directories, configurations and command lines work unchanged._

### Fixed

- `KEYS` with a pattern of many `*` could block the server for seconds to hours: patterns were
  translated into regular expressions such as `.*a.*a.*a...b`, whose backtracking grows
  polynomially (13 `*` on one 30-character key took 2 seconds, and every further `*` multiplied
  it), and `KEYS` runs on the event loop, so every client waited. The segments between `*` are now
  matched lazily inside atomic groups, which keeps matching at O(key length × pattern length)
  (the same case takes 0.1 ms) without changing which keys match: checked against the previous
  translation on 200,000 random cases and against a reference matcher in the test suite. Redis
  fixed the same class of problem as CVE-2022-36021.
- `MiniKVClient` (and so `minikv connect` and `minikv benchmark`) parsed an incomplete array
  reply again from the start after every received chunk, so a large reply cost quadratic time:
  `KEYS *` over 80,000 keys took 1.2 s, and a million keys would have taken minutes. Completed
  elements of a top-level array are now kept between chunks; the same reply takes 0.16 s and
  time grows linearly. The server was not affected.
- README: the `serve` options table was split in two by a blank line, so the security options were
  shown as plain text, and the architecture section repeated the hash, list and set tables.

### Added

- Documentation in `docs/`: `ARCHITECTURE.md` (request path, connection security, persistence
  and recovery, expiry and eviction, group commit — with Mermaid diagrams that name the real
  functions), `COMMANDS.md` (all 55 commands with arity, flags and replies), `COMPATIBILITY.md`,
  `SECURITY.md` (threat model, Docker secret permissions), `BENCHMARKS.md` and `API.md` (stable,
  provisional and internal API; CLI, exit codes and file formats), and draft release notes for
  1.0.0 in `docs/releases/v1.0.0.md`.
- `benchmarks/redis_comparison.py`: MiniKV against a real Redis on the same machine with
  `redis-benchmark` (`SET`, `GET`, `INCR`, `HSET`/`HGET`, `LPUSH`/`LPOP`, `SADD`/`SISMEMBER`;
  pipeline 1 and 16; persistence off, AOF `everysec`, AOF `always`; RSS and dataset memory;
  alternating rounds), with the raw results of 5 rounds in `benchmarks/results/`.
- Tests: acknowledged writes survive a killed server process (`SIGKILL`/`TerminateProcess`) under
  every fsync policy; the stable public API (names, constructor parameters, enumerations, CLI
  defaults); `docs/COMMANDS.md` against the command registry and every relative link and anchor in
  the documentation; glob matching against a reference matcher and with pathological patterns;
  differential `KEYS` cases with many `*` against Redis.

### Changed

- `README.md` rewritten as the project's front page (about a third of its former length); the
  details moved to `docs/`. Performance figures now come from the Redis comparison.
- Contributor rules (`AGENTS.md`, `CLAUDE.md`): new commands update `docs/COMMANDS.md`; the stable
  API is locked by `tests/test_public_api.py`; the Redis comparison may use the Redis programs.
- Durability is documented per failure: a killed MiniKV process loses no acknowledged write under
  any fsync policy, while a power loss or OS crash loses the writes not yet fsynced — under
  `everysec` usually about the last second, which is a target and not a guarantee (a busy event
  loop, a slow or failing `fsync`, or a disk that ignores flushes can make it longer). The README
  and the `minikv.persistence.aof` docstring no longer say "at most ~1 s".

## [0.9.0] - 2026-12-02

_Authentication, Protected Mode and TLS._

### Added

- Password authentication in the style of Redis' `requirepass`: `AUTH password`,
  `AUTH default password` and `HELLO 2 AUTH default password`. Unauthenticated connections may run
  only `AUTH`, `HELLO` and `QUIT`; other commands get `NOAUTH Authentication required.` (after the
  unknown-command and arity checks, as in Redis) and have no side effects. Wrong credentials get
  `WRONGPASS invalid username-password pair or user is disabled.` Comparison with
  `hmac.compare_digest`.
- `minikv serve --requirepass-file FILE`, `--requirepass PASSWORD` (warned about: visible in the
  process list) and the environment variables `MINIKV_PASSWORD_FILE` / `MINIKV_PASSWORD`. Exactly
  one source may be given; two sources, an empty password or a password file with more than one
  line stop the server with exit code 2.
- Protected mode (`--protected-mode yes|no`, default `yes`): without a password, only clients on a
  loopback address (IPv4, IPv6, IPv4-mapped) are accepted; others get a `-DENIED` error and are
  disconnected. Warnings when the server accepts remote clients without a password.
- TLS with the standard `ssl` module: `minikv serve --tls --tls-cert-file --tls-key-file`
  (`MINIKV_TLS*` variables), TLS 1.2 minimum, 10-second handshake timeout; the server refuses to
  start, before loading data, on a missing, mismatched or encrypted key.
- Client side: `MiniKVClient(password=, username=, tls=, tls_ca_file=, tls_server_name=)` with
  automatic `AUTH` on every new connection and `AuthenticationError`; certificate and host name
  verification by default with no plaintext fallback. `minikv connect` and `minikv benchmark` take
  `--askpass`, `--password-file`, `--tls`, `--tls-ca-file`, `--tls-server-name` and the matching
  environment variables. The interactive shell keeps `AUTH` lines out of its history.
- `minikv.auth` (`Secret`, `check_credentials`, `resolve_password`) and `minikv.tls`
  (`TLSConfig`, context factories); `ServerConfig(password=, protected_mode=, tls=)`;
  `Database.execute(..., session=)` with `minikv.commands.base.Session`; `NoAuthError`,
  `WrongPassError`; `CommandSpec.no_auth`.
- Tests: authentication (every registered command is checked for `NOAUTH`), protected mode with a
  real non-loopback address, TLS (handshake, verification failures, timeouts, plaintext
  rejection, shutdown with TLS clients), secret leaks into the AOF, snapshots and logs, CLI
  password sources; differential tests against Redis for `AUTH`, `HELLO ... AUTH`, `NOAUTH`
  ordering and protected mode; `redis-py` and `redis-cli` with a password and TLS.
- `tests/tls/`: test-only certificates and keys with a script to regenerate them.

### Changed

- `HELLO` accepts `AUTH` and `SETNAME` options. `HELLO 2 AUTH` without its two arguments now
  fails with Redis' `ERR Syntax error in HELLO option 'AUTH'` instead of `ERR syntax error`.
- `minikv serve`, `connect` and `benchmark` no longer accept abbreviated options (for example
  `--password` used to be expanded to `--password-file`, which reads a file named after the
  password); a mistyped option is now an error.
- Docker Compose publishes the port on `127.0.0.1` only and reads the password from the Compose
  secret `minikv_password.txt` (kept out of Git by `.gitignore`). The image keeps protected
  mode on: without a password it is reachable only from inside the container. The health check
  reads the same password and TLS variables.
- Closing a client connection on shutdown is bounded (2 seconds, then aborted), so a TLS client
  that never answers the close does not delay the server's exit; connections close in parallel.
- `scripts/docker_smoke_test.sh` also checks protected mode, authentication, TLS and that the
  password never appears in the container logs.
- `.dockerignore` excludes `minikv_password.txt`, so the Compose secret is never sent to the
  Docker daemon as part of the build context. The documentation explains how to restrict the
  file's permissions (Compose mounts it with its host owner and mode).

### Security

- Passwords are wrapped in `Secret` (masked `repr` and `str`, not picklable, `==` compares
  identity only) and are never written to the AOF, snapshots, logs or error messages.
- These features follow Redis' behaviour and are tested, but they have not been audited; MiniKV
  remains a learning project that is not meant for production data.

### Architecture

- Connections carry a `Session` that `Database.execute` checks before taking the lock; the embedded
  API passes none and is unchanged. New modules `minikv.auth` and `minikv.tls`; the TLS context is
  given to `asyncio.start_server`, so the event-loop design is unchanged.

## [0.8.0] - 2026-12-01

_Memory Management and AOF Reliability._

### Added

- Memory limit and eviction: `minikv serve --maxmemory SIZE` (Redis units such as `100mb`,
  `1gb`; `0` = no limit, the default) and `--maxmemory-policy` with all eight Redis policies:
  `noeviction` (default), `allkeys-lru`, `allkeys-lfu`, `allkeys-random`, `volatile-lru`,
  `volatile-lfu`, `volatile-random`, `volatile-ttl`. Tunables `--maxmemory-samples`,
  `--lfu-log-factor` and `--lfu-decay-time` with Redis' defaults (5, 10, 1).
- Redis' approximated algorithms: sampled candidates kept in a 16-entry eviction pool, and an
  8-bit logarithmic LFU counter with time decay.
- `OOM command not allowed when used memory > 'maxmemory'.` (`OutOfMemoryError`) for the
  commands Redis flags `denyoom` when nothing can be evicted; `CommandSpec.denyoom`.
- `OBJECT FREQ`, `OBJECT IDLETIME` and `OBJECT HELP`.
- `MemoryConfig`, `EvictionPolicy` and `parse_memory_size` in `minikv.storage`;
  `Database(memory=...)`, `Database.memory_config`, `Database.used_memory`,
  `Database.evicted_keys` and `Database.loading()`.
- Storage interface: `peek()`, `touch()`, `set(..., touch=)`, `memory_config`, `used_memory`,
  `memory_usage()`, `idle_time()`, `access_frequency()`, `eviction_candidate()`.
- Tests for eviction, accounting invariants and OOM, plus differential tests against Redis for
  `OBJECT`, `OOM` errors and, command by command, which commands count as a key access.
- `CLAUDE.md`: persistent working rules for AI assistants (purpose, stack, architecture,
  standards, testing, Git and release rules, decisions to respect).
- `PROJECT_STATUS.md`: verified current state (version, commits, test and CI results,
  decisions, known issues, next milestone and roadmap), read at the start of every session.
- `minikv serve --aof-legacy-replay strict|assume-alive|previous` (`PersistenceConfig.
  aof_legacy_replay`): what to do with an append-only file of 0.7.0 or earlier that cannot be
  restored exactly (see "Upgrading" below).
- `Database.remove_expired()` (purge and log expired keys), `Database.loading(expire=)`,
  `CommandContext.loading`; storage interface `expiry_paused`, `record_expired`,
  `take_expired()`; `aof_version()`, `AOF_VERSION`, `AOF_HEADER` and `LegacyReplay` in
  `minikv.persistence`.

### Changed

- `SET`, `EXPIRE`/`PEXPIRE`/`EXPIREAT`/`PEXPIREAT` and `PERSIST` count as an access of the key and
  `TYPE` does not, matching Redis (this only shows in LRU/LFU data).
- Evicted keys are written to the append-only file as `DEL`; loading data never evicts.
- **Append-only file format version 2.** New files start with the header command
  `MINIKV-AOF 2`, and every key that expires (lazily or actively) is logged as `DEL` before
  anything a later command logs, as in Redis. Loading pauses expiry: a replayed `EXPIRE` whose time
  has passed sets the expiry instead of deleting the key, and keys past their expiry are removed
  when loading ends, before clients are accepted, and logged as `DEL`. Files of a newer version
  are refused; MiniKV never appends to a file of another version. MiniKV 0.7.0 cannot read
  version 2 files.
- An eviction candidate that had already expired is logged once, as an expired key, and no
  longer counts as evicted.
- README: "Memory Limit and Eviction" section, corrected notes on background-job memory.
- CHANGELOG: release dates, an Architecture section per release, version comparison links,
  and the post-0.6.0 fixes folded into the 0.7.0 entry they were released with.
- AGENTS.md ("Git Safety and Permissions") and CLAUDE.md: check `HEAD`, `origin/main` and the
  working tree before any write and stop on unexpected changes; commit, push, merge, release
  and tag need separate approvals that do not carry over; future work goes through branches
  and pull requests. PROJECT_STATUS.md records why (an incident log).
- README: one data directory per MiniKV process; temporary files that a hard kill can leave.

### Fixed

- The unknown-command error now matches Redis exactly: every argument is followed by a space
  and the argument preview is limited to 128 characters instead of five arguments.
- **AOF replay no longer resurrects expired keys** (bug present since the AOF was added in 0.4.0).
  Commands that keep a key's TTL (`INCR`, `SET ... KEEPTTL`, `HSET`/`LPUSH`/`RPUSH`/`SADD` into a
  key with a TTL) were replayed against the current clock: if the TTL had passed by the restart,
  the key came back without a TTL (`SET n 5 PX 1000`, `INCR n`, restart later: `n = "1"`), and a
  later write of another type made the file unloadable (`WRONGTYPE`, server would not start). The
  in-memory data was always correct; only restarts were affected. Verified against Redis 7.0.15
  with restarts after lazy and active expiry.

### Upgrading from 0.7.0

- Append-only files without the header (format version 1) are analysed on load. If the dataset
  can be restored exactly, the file is kept as `appendonly.aof.v1.bak` and converted before the
  first write. If some key's value depends on whether a command ran before or after the key's
  expiry, which version 1 files do not record, the server refuses to start and changes no file
  (`--aof-legacy-replay strict`, the default); `assume-alive` and `previous` load it anyway with
  a documented guess. Best: run `BGREWRITEAOF` on the old server before upgrading. See the README
  section "Upgrading from 0.7.0".
- The conversion only runs on the exact file that was loaded; the backup is fsynced and verified
  against the original (SHA-256) before the new file replaces it atomically; any failure leaves
  the original unchanged, and backups are never overwritten.
- The analysis was verified by fuzzing (15,000 random version 1 files), not proven formally.

### Known limitations

- Running two MiniKV processes on the same data directory at the same time is not supported
  (there is no lock file).
- A hard kill (`SIGKILL`, power loss) while a file is written can leave a `.<file>.<random>.tmp`
  file in the data directory; it is never loaded and is not removed automatically.
- Every expired key adds a `DEL` to the AOF, as in Redis.

### Architecture

- New module `storage/eviction.py` (policy, configuration, LFU counter, eviction pool) and
  `commands/introspection.py` (`OBJECT`). `InMemoryStorage` keeps per-key metadata (size, last
  access, LFU counter, positions in an all-keys and a volatile-keys list for O(1) random
  sampling). The engine enforces the limit before each command and passes evictions to the write
  listeners as `DEL`. Sizes are only maintained while a limit is set.
- `InMemoryStorage` records keys removed by expiry (only while an engine asks for it) and can
  pause expiry; `Database.execute()` logs those keys as `DEL` ahead of the command's own entry,
  also when the command fails. New module `persistence/legacy.py` replays version 1 files with
  an evidence-based analysis; `PersistenceManager.start()` backs up and converts them.

## [0.7.0] - 2026-12-01

_Hash, List and Set Data Types._

### Added

- Hashes: `HSET`, `HGET`, `HMGET`, `HDEL`, `HGETALL`, `HEXISTS`, `HLEN`, `HKEYS`, `HVALS`,
  `HINCRBY`.
- Lists: `LPUSH`, `RPUSH`, `LPOP`, `RPOP` (with `count`), `LRANGE`, `LLEN`, `LINDEX`.
- Sets: `SADD`, `SREM`, `SMEMBERS`, `SISMEMBER`, `SCARD`, `SINTER`, `SUNION`, `SDIFF`.
- `TYPE`, `INCR`, `DECR`, `INCRBY`, `DECRBY`.
- `WRONGTYPE` errors (`WrongTypeError`) and `IncrementOverflowError`.
- `minikv.storage.values`: the value model (`str`, `dict`, `deque`, `set`) and helpers.
- `StorageBackend.modified()`: records in-place container changes and removes emptied
  containers.
- Snapshot format version 2 with a type byte per record; version 1 files are still read.
- Differential tests that compare every command's reply with a real `redis-server`
  (verified against Redis 7.0 and 8.0),
  including seeded random workloads; CI installs `redis-server` and runs them.
- MIT `LICENSE`, author and license metadata in `pyproject.toml`, and real repository
  links in the README (CI badge, clone and `docker pull` commands).

### Changed

- `StorageBackend.get`/`set`/`items` work with any value type; `items()` copies containers so
  background snapshots stay point-in-time. Custom backends must implement `modified()`.
- `GET` on a non-string key now raises `WRONGTYPE` instead of returning the value.
- AOF rewrite writes containers as `HSET`/`RPUSH`/`SADD` batches of at most 64 elements.
- CI: the compatibility job installs `redis-server` instead of `redis-tools`, prints the
  Redis version and also runs the differential tests (a skip still fails the job).

### Fixed

- CI: the Docker smoke test expected `TTL` to return exactly `3600` right after
  `SET ... EX 3600`. On slower GitHub runners more than half a second passed between the
  two `docker exec` calls, so `TTL` correctly rounded to `3599` and the job failed. The
  check now accepts 3590–3600.
- CI: updated actions to their Node 24 majors (`checkout@v7`, `setup-python@v7`,
  `upload-artifact@v7`, `setup-buildx-action@v4`, `login-action@v4`,
  `metadata-action@v6`, `build-push-action@v7`), removing the Node 20 deprecation warnings.
- The Docker image build copies `LICENSE`, which `pyproject.toml` now references.

### Architecture

- New value model (`storage/values.py`): `Value = str | dict[str, str] | deque[str] |
  set[str]`. Handlers mutate containers in place and report the change once through
  `StorageBackend.modified()`, which feeds the dirty counter (AOF propagation) and removes
  emptied containers.
- Typed access helpers in `commands/base.py` (`get_string`, `get_hash`, `get_list`,
  `get_set`) centralise `WRONGTYPE` checks; each type family has its own command module
  (`hashes.py`, `lists.py`, `sets.py`) aggregated into `BUILTIN_COMMANDS`.
- Persistence is type-aware: snapshot records carry a type byte (format v2) and the AOF
  rewrite emits one command family per type plus `PEXPIREAT`.
- Tests gained a differential layer that treats a real `redis-server` as the oracle.

### Release

- First release whose CI run is fully green on every platform and the first one published to
  `ghcr.io/mertcnkksy/minikv` (`0.7.0`, `0.7`, `latest`). The `v0.5.0` and `v0.6.0` tag
  runs failed (see Fixed above), so no images exist for those versions.

## [0.6.0] - 2026-11-24

_Group Commit._

### Added

- Group commit in the server: all writes executed in one event-loop pass share a single
  AOF flush and, under `appendfsync always`, a single `fsync`; replies are sent only after
  it completes. Measured with `redis-benchmark` (20 clients, `always`): `SET` without
  pipelining 5,563 → 16,992 req/s (3.1×), with a pipeline of 16 4,699 → 54,645 req/s (11.6×).
- `minikv.server.group_commit.GroupCommitter`.
- Deferred mode for `AppendOnlyFile` (`deferred=True`, `needs_commit`, `commit()`) and
  `PersistenceManager.start(group_commit=...)`, `needs_commit` and `commit()`.
- `ServerConfig.group_commit` (default `True`) and `MiniKVServer.group_commits`.
- Tests proving that no reply is sent before its write is fsynced, that a failed commit
  closes the connection without acknowledging, and that concurrent clients share fsyncs.
- Tests keeping the Dockerfile label, Compose image tag, CHANGELOG and README in sync with
  the package version.

### Changed

- If the server cannot make writes durable, it now closes the affected connections without
  replying instead of acknowledging them.
- The embedded library (`PersistenceManager.start()` without `group_commit`) keeps its
  previous behaviour of flushing every write and fsyncing each one under `always`.

### Architecture

- Durability moved from "per write" to "per event-loop pass": the AOF only buffers writes,
  `GroupCommitter` (`server/group_commit.py`) performs one shared commit, and every reply path
  in `ClientConnection` waits for it before answering.

## [0.5.0] - 2026-11-24

_Phase 5: Docker, CI and Benchmarks._

### Added

- Multi-stage `Dockerfile`: virtual environment built in a separate stage, unprivileged
  `minikv` user, `/data` volume, health check using `minikv connect PING`, AOF enabled by
  default, and graceful `docker stop` through `SIGTERM`. The base image is configurable
  with the `PYTHON_IMAGE` build argument.
- `docker-compose.yml` with a named volume and a 30 s stop grace period, and `.dockerignore`.
- `scripts/docker_smoke_test.sh`: end-to-end image test (non-root user, health check,
  reads and writes, graceful stop with exit code 0, data surviving a new container).
- GitHub Actions workflow: tests on Linux, macOS and Windows with Python 3.12 and 3.13;
  mandatory `redis-cli`/`redis-py` compatibility tests; Docker build and smoke test;
  benchmark comparison in the job summary; image publishing to GHCR on `v*` tags.
- `minikv benchmark`: standard-library load generator reporting throughput and
  p50/p95/p99/max latency, with pipelining and JSON output.
- `minikv.benchmark` module (`BenchmarkConfig`, `BenchmarkResult`, `run_benchmark`).
- `MiniKVClient.pipeline()` to send many commands in one round trip; error replies are
  returned as values.
- `benchmarks/run_benchmarks.py` comparing in-memory, AOF `everysec` and AOF `always`.
- Python 3.13 and OS-independence classifiers.

### Architecture

- Delivery pipeline around the unchanged core: multi-stage container image, CI matrix
  (Linux, macOS, Windows × Python 3.12, 3.13), Redis compatibility job, Docker smoke test,
  benchmark job and tag-triggered image publishing.
- `minikv.benchmark` as a library module behind the `minikv benchmark` sub-command.

## [0.4.0] - 2026-11-24

_Phase 4: Persistence._

### Added

- Snapshots: compact, versioned binary format (`dump.mkv`) with record count and CRC-32
  checksum, written atomically; automatic save rules (Redis defaults), save on shutdown,
  and expired keys skipped on load.
- Append-only file (`appendonly.aof`) in RESP format with `always`, `everysec` and `no`
  fsync policies, repair of a truncated last command, and detection of corruption.
- Background snapshots (`BGSAVE`) and background AOF compaction (`BGREWRITEAOF`) with a
  rewrite buffer so no concurrent write is lost; automatic rewrite when the log doubles.
- Commands: `SAVE`, `BGSAVE`, `BGREWRITEAOF`, `LASTSAVE`.
- `minikv.persistence` package: `PersistenceManager`, `PersistenceConfig`,
  `AppendOnlyFile`, `FsyncPolicy`, snapshot reader/writer and atomic file helpers.
- `minikv serve` options: `--dir`, `--save`, `--dbfilename`, `--appendonly`,
  `--appendfilename`, `--appendfsync`.
- Write listeners on `Database` (`add_write_listener` / `remove_write_listener`).
- `PersistenceError` exception.
- `minikv.server.ShutdownSignals` and `shutdown_signals()` for cross-platform graceful shutdown.
- Tests for crash recovery, restarts of real server processes, fsync policies, and
  shutdown signal handling on every platform's handler path.

### Changed

- `StorageBackend` gained the `dirty` counter and `items()`; custom backends must
  implement them.
- `Database.execute` now runs each command under a lock and notifies write listeners
  with a time-independent form of modifying commands (`SET ... EX` is logged as
  `SET ... PXAT`, the `EXPIRE` family as `PEXPIREAT` or `DEL`).
- `CommandContext` gained `persistence` and `propagate_as()`.
- `MiniKVServer` and `run_server` accept a `PersistenceManager`; the server loads data
  before accepting clients and runs persistence duties in its maintenance cycle.
- By default `minikv serve` now writes snapshots to the current directory using Redis'
  default save rules; pass `--save ""` for a purely in-memory server.

### Fixed

- A server that fails to start (e.g. port in use) no longer writes a snapshot on exit.
- Graceful shutdown on Windows. The server previously installed no shutdown handler there
  (asyncio's Proactor loop does not support `add_signal_handler`), so Ctrl+Break or a
  `CTRL_BREAK_EVENT` killed it without flushing the AOF or writing the final snapshot.
  The new `minikv.server.shutdown.ShutdownSignals` handles `SIGINT` and `SIGTERM` on all
  platforms and `SIGBREAK` on Windows, using event-loop handlers on Unix and Python
  signal handlers (with periodic wake-ups) on Windows.
- Shutdown handlers are now installed before the server starts, closing a race where a
  stop request arriving right after startup bypassed the graceful path.
- Handlers that existed before the server started (e.g. in an embedding application) are
  restored afterwards; asyncio's `remove_signal_handler` previously reset them to defaults.
- `run_server` exits with code `1` instead of `0` when flushing data during shutdown fails.
- Process tests are cross-platform: on Windows the server is started with
  `CREATE_NEW_PROCESS_GROUP` and stopped with `CTRL_BREAK_EVENT` instead of the POSIX
  signals Windows cannot deliver gracefully (`SIGINT` raised `ValueError`; `SIGTERM`
  called `TerminateProcess`, exiting with code 1).

### Architecture

- New `persistence` layer (`manager.py`, `snapshot.py`, `aof.py`, `fileutil.py`), fed by
  write listeners on `Database`; commands are executed and logged under one lock, and
  time-dependent commands are propagated in an absolute-time form (`propagate_as`).
- Storage exposes a `dirty` counter and `items()` so persistence can detect changes and take
  point-in-time copies.
- Cross-platform shutdown handling isolated in `server/shutdown.py`.

## [0.3.0] - 2026-11-24

_Phase 3: TCP Server and RESP Protocol._

### Added

- Asyncio TCP server (`minikv serve`) speaking RESP2, with pipelining, inline commands,
  binary-safe values, a connection limit, graceful shutdown on `SIGINT`/`SIGTERM`, and a
  background active-expiry cycle.
- `minikv.protocol.resp`: RESP2 encoder, incremental request parser and reply parser,
  with Redis' protocol safety limits.
- `minikv.client.MiniKVClient`: blocking RESP client with lazy connect and reconnect.
- `minikv connect`: interactive shell or one-shot command against a running server.
- Commands: `ECHO`, `DBSIZE`, `FLUSHDB`, `HELLO` (RESP2 only; RESP3 gets `NOPROTO`), and
  connection-level `QUIT`.
- `ProtocolError`, `ReplyError` and `UnsupportedProtocolError` exceptions.
- `minikv.constants` with the default host and port (6380).
- Real-socket integration tests, an end-to-end signal test, and optional compatibility
  tests against `redis-py` and `redis-cli`.

### Changed

- `Repl` accepts any command executor (embedded `Database` or `MiniKVClient`) and gained
  `help_registry` and `banner` parameters.
- The `minikv` command gained the `serve` and `connect` sub-commands; running it without a
  sub-command still opens the embedded shell.

### Architecture

- Pure `protocol` layer (RESP2 encoder and incremental parsers, no sockets) shared by the
  server and the client.
- `server` package: single-threaded asyncio server with a per-client read/execute/write loop
  (`ClientConnection`) on top of the same `Database.execute` path as the embedded shell.
- The REPL depends on a command executor, so the same shell drives either an embedded
  `Database` or a remote `MiniKVClient`.

## [0.2.0] - 2026-11-24

_Phase 2: Key Expiry._

### Added

- Key expiry commands: `EXPIRE`, `PEXPIRE`, `EXPIREAT`, `PEXPIREAT`, `TTL`, `PTTL`,
  `EXPIRETIME`, `PEXPIRETIME` and `PERSIST`, with `NX`, `XX`, `GT` and `LT` flags.
- `SET` options: `EX`, `PX`, `EXAT`, `PXAT`, `KEEPTTL`, `NX` and `XX`.
- Lazy expiration on every read and heap-based active expiration before every command.
- `minikv.clock` module with the `Clock` protocol, `SystemClock` and `ManualClock`.
- Strict Redis-compatible 64-bit integer parsing (`minikv.utils.numbers`).
- `InvalidIntegerError` and `InvalidExpireTimeError` exceptions.
- `CHANGELOG.md`.

### Changed

- `StorageBackend` gained a `clock` property and expiry methods (`get_expiry`, `set_expiry`,
  `clear_expiry`, `remove_expired`); `set()` accepts `expire_at` and `keep_ttl`.
  Custom backends written for 0.1.0 must implement these.
- `CommandContext` now carries a `clock`.
- `Database` accepts an optional `clock` keyword argument and exposes a `clock` property.
- A plain `SET` now clears any existing expiry, matching Redis.
- `SET` with unexpected extra arguments raises a syntax error instead of an arity error.
- `HELP` lists command names with summaries; `HELP <command>` shows the full usage.

### Architecture

- Time became an injected dependency (`Clock` protocol): storage and `CommandContext` read
  time only through it, which makes expiry deterministic in tests (`ManualClock`).
- Storage tracks expiry in a dictionary plus a min-heap for active expiration.

## [0.1.0] - 2026-11-24

_Phase 1: Core Database Engine._

### Added

- In-memory, thread-safe storage behind a `StorageBackend` interface.
- Commands: `PING`, `SET`, `GET`, `DEL`, `EXISTS`, `KEYS` (Redis-style glob patterns).
- Command registry with Redis-style arity validation.
- Interactive CLI with `redis-cli`-like output, quoting and `HELP`.
- Pytest suite, `pyproject.toml`, README and AGENTS.md.

### Architecture

- Layered design: CLI → `Database` engine → command handlers (registered through
  `CommandSpec` in a case-insensitive registry) → `StorageBackend` interface with an
  in-memory implementation. Handlers return wire-format-agnostic responses.

[Unreleased]: https://github.com/mertcnkksy/minikv/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/mertcnkksy/minikv/compare/v0.9.0...v1.0.0
[0.9.0]: https://github.com/mertcnkksy/minikv/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/mertcnkksy/minikv/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/mertcnkksy/minikv/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/mertcnkksy/minikv/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/mertcnkksy/minikv/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/mertcnkksy/minikv/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/mertcnkksy/minikv/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/mertcnkksy/minikv/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/mertcnkksy/minikv/releases/tag/v0.1.0
