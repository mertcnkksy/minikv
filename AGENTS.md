# AGENTS.md

Guidance for AI coding agents (and human contributors) working on MiniKV.

## Project Overview

MiniKV is a Redis-inspired, in-memory key-value database written in pure Python 3.12.
The current release is **v1.0.0**, the stable release and the last planned milestone
(stable public API, comparison with Redis, complete documentation).
The roadmap in `README.md` lists the next versions.

## Setup and Commands

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"     # install with test dependencies
pytest                      # run the full test suite (must pass before any commit)
pytest -q tests/test_engine.py
minikv                      # embedded interactive shell (or: python -m minikv)
minikv serve                # TCP server on 127.0.0.1:6380 (snapshots in the current dir)
minikv serve --dir data --appendonly --save ""   # AOF only, data in ./data
minikv connect              # shell connected to the server
minikv benchmark            # throughput and latency of a running server
docker build -t minikv . && bash scripts/docker_smoke_test.sh minikv
python benchmarks/run_benchmarks.py --requests 5000
```

## Hard Constraints

- **Standard library only** at runtime. `pytest` is the only allowed development dependency.
  Do not add new dependencies without explicit approval from the maintainer.
- **Python 3.12+.** Modern syntax (`type` aliases, `match`, `X | Y` unions) is welcome.
- **Scope:** follow the roadmap in `README.md` / `PROJECT_STATUS.md`. Propose new features or
  behaviour changes to the maintainer before implementing them.
- **Changelog:** every user-visible change gets an entry in `CHANGELOG.md`.
- **Version** lives in one place: `src/minikv/__init__.py` (`__version__`). `pyproject.toml`
  reads it dynamically.

## Architecture Rules

| Layer       | Location                | Responsibility                                          | Must not            |
|-------------|-------------------------|---------------------------------------------------------|---------------------|
| Engine      | `engine.py`             | Dispatch tokens to command handlers                     | Print, read input, format output |
| Commands    | `commands/`             | Validate arguments, implement behaviour                 | Access storage or time except via `CommandContext` |
| Storage     | `storage/`              | Hold data and expiry metadata, thread-safely            | Know about commands or replies |
| Persistence | `persistence/`          | Load, snapshot, log and compact data on disk            | Mutate storage after `start()` except through `Database.execute` |
| Clock       | `clock.py`              | The only place that reads system time                   | Be bypassed with direct `time` calls |
| Protocol    | `protocol/`             | Tokenise inline input; encode/decode RESP2              | Touch sockets or execute commands |
| Server      | `server/`               | Accept clients, run the read/execute/write loop          | Contain command logic or block the event loop |
| Client      | `client.py`             | Send commands, decode replies                           | Retry non-idempotent commands |
| Security    | `auth.py`, `tls.py`     | Password values and sources; SSL contexts               | Log, print or persist a password |
| CLI         | `cli/`                  | Read lines, render responses and errors                 | Contain command logic |

- Handlers return values from `responses.py` (`SimpleString`, `str`, `int`, `None`, `list`), never
  formatted text.
- All deliberate errors derive from `MiniKVError` (see `errors.py`). Raise the most specific subclass.
  Error messages follow Redis wording where a Redis equivalent exists.
- Dependencies flow downward: `cli/server → engine → commands → storage → clock`. Never import
  the CLI or server from lower layers.

## Persistence Rules

- A command is logged only if it changed `storage.dirty`. Every storage mutation that changes
  the dataset must increment `dirty`; removals caused by expiry must not. Expired keys are
  logged separately: the storage records them (`take_expired()`) and the engine logs them as
  `DEL` ahead of the command's own entry, even when the command fails. Purge expired keys through
  `Database.remove_expired()`, never `storage.remove_expired()` directly outside the engine.
- Replay never depends on the clock: `Database.loading()` pauses expiry and sets
  `ctx.loading`; a handler must not delete a key because an expiry time is in the past while
  `ctx.loading` is true (see the `EXPIRE` family). Test new time-dependent behaviour with a
  restart after the expiry (`tests/test_aof_expiry.py`).
- The AOF starts with the header `MINIKV-AOF <version>`. Changing what is logged in a way older
  files cannot replay requires a new version, and old versions must stay loadable (version 1 is
  handled by `persistence/legacy.py`, which must never report a key as exact unless it is).
  Never append to a file of another version.
- A handler whose effect depends on the current time **must** call `ctx.propagate_as(...)` with
  an equivalent absolute-time command (see `cmd_set` and the `EXPIRE` family). Forgetting this
  makes AOF replay produce different data — add a test in `tests/test_propagation.py`.
- Never write a data file in place: use `atomic_write()` or a temporary file plus `os.replace`.
- Snapshot format changes require bumping `FORMAT_VERSION` and keeping old versions readable.
- Background jobs take their copy of the data while holding `database.lock`.
- **Never send a reply before the writes it acknowledges are durable.** In the server, every
  reply goes through `ClientConnection._wait_durable()` (group commit). New reply paths must do
  the same, and a failed commit must close the connection rather than acknowledge.
- `AppendOnlyFile(deferred=True)` is only for callers that call `commit()` before acknowledging;
  the embedded default (`deferred=False`) must keep syncing every write under `always`.
- Tests that touch disk use `tmp_path`; nothing may be written to the working directory.

## Data Type Rules

- Values are `str`, `dict[str, str]`, `deque[str]` or `set[str]` (see `storage/values.py`).
  Read them in handlers only through `get_string`/`get_hash`/`get_list`/`get_set` from
  `commands/base.py`, which raise `WRONGTYPE`.
- A handler that changes a container in place **must** call `ctx.storage.modified(key)` once
  afterwards (only when something changed): it counts the change for AOF propagation and
  deletes the key if the container is empty. Never leave an empty container in storage.
- Check arguments in the same order as Redis (some commands parse arguments before looking up
  the key, some after); the differential tests compare error replies too.
- Every new data command needs cases in `tests/test_redis_differential.py` (and, if useful, in
  the random workload generator) besides its unit tests in `tests/test_data_types.py`.
- Persisting a new value type requires a new snapshot type code, an AOF rewrite form in
  `persistence/manager.py`, and a round-trip test in `tests/test_persistence_types.py`.

## Memory Limit Rules

- Look a key up the way Redis does: `storage.get()`/`touch()` count as an access (LRU/LFU),
  `peek()`, `exists()` and `get_expiry()` do not. A command that overwrites without reading
  first passes `set(..., touch=True)`. `tests/test_maxmemory.py::ACCESS_CASES` and its
  differential twin check this per command; add new commands there.
- Mark commands that may grow memory with `CommandSpec(..., denyoom=True)` exactly as Redis
  flags them (`COMMAND INFO <name>`); `tests/test_registry.py` lists them.
- The engine enforces the limit; handlers never evict. Evictions reach write listeners as `DEL`.
- Data loading runs inside `Database.loading()`, which suspends eviction and `OOM` errors.

## Server and Protocol Rules

- The server is single-threaded by design: handlers run on the event loop and must never block
  (no sleeping, no blocking I/O). Long-running work needs a design discussion first.
- Connection-level behaviour (`QUIT`, future per-client state) lives in `server/connection.py`;
  data commands live in `commands/`.
- Protocol errors reply with `ERR Protocol error: ...` and close the connection.
- Keep error messages identical to Redis wherever Redis has an equivalent; clients depend on them.
- Server tests use the `server` / `server_factory` fixtures (ephemeral ports) and helpers in
  `tests/helpers.py`. Never hard-code ports in tests; use `free_port()` when one is needed.

## Security Rules

- Passwords are `minikv.auth.Secret` values everywhere outside the moment of comparison. Never
  log, print, persist, put into an error message or `repr` a password; use `field(repr=False)`
  for dataclass fields that hold one. `AUTH` and `HELLO` are not writes, so they never reach the
  AOF; keep it that way.
- Compare credentials only through `check_credentials()` (`hmac.compare_digest`).
- Authentication is per connection: `ClientConnection` owns a `Session` and passes it to
  `Database.execute`, which raises `NoAuthError` after the arity check and before taking the
  lock. Commands that must work unauthenticated set `CommandSpec(..., no_auth=True)` (only
  `AUTH` and `HELLO`, as in Redis; `QUIT` is handled by the connection). The embedded path passes
  no session.
- Protected mode is decided on the socket's real peer address (`is_loopback_address`), never on
  anything the client sends.
- TLS: only `ssl` from the standard library; minimum TLS 1.2; clients verify certificate and host
  name by default and never fall back to plaintext. A bad certificate or key stops the server
  before data is loaded.
- Password sources (`resolve_password`): exactly one source; conflicts and empty values are
  errors. Clients have no option that takes a password on the command line.
- Tests use obviously fake passwords (`test-only-...`) and the test-only certificates in
  `tests/tls/`. Never commit a real key or password.

## Cross-Platform Rules (Linux, macOS, Windows)

- All shutdown signal handling lives in `server/shutdown.py`. Never call `signal.signal` or
  `loop.add_signal_handler` elsewhere, and never assume `SIGBREAK` or POSIX-only signals exist:
  use `shutdown_signals()`.
- Tests that start server processes must use `spawn_minikv()` / `spawn_python()` and stop them
  with `stop_process()` / `request_graceful_shutdown()` from `tests/helpers.py`. Never call
  `Popen.send_signal(signal.SIGINT/SIGTERM)` or `terminate()` directly: on Windows the first
  raises `ValueError` and the second kills the process without a graceful shutdown.
- Tests that raise signals in-process use `signal.raise_signal` together with the
  `safe_signals` fixture, so a regression fails the test instead of killing the test runner.
- Use `pathlib` and `os.replace`; close a file before replacing or deleting it (Windows
  refuses to replace open files). Never rely on directory `fsync` succeeding.

## Expiry Rules

- Expiry timestamps are absolute `int` milliseconds since the Unix epoch. Never use floats.
- Read the current time with `ctx.now_ms()` in handlers and `self._clock.time_ms()` in storage.
- Storage backends must hide expired keys from **every** read method (lazy expiration) and
  implement `remove_expired()` for active expiration.
- Integer arguments are parsed with `require_int()` so that error messages match Redis.
- Expiry tests use the `clock` fixture (`ManualClock`) and `clock.advance(...)`. Never use
  `time.sleep` in tests.

## Adding a New Command

1. Write a handler `cmd_<name>(ctx: CommandContext, args: Sequence[str]) -> Response` in the
   matching module: `commands/builtin.py` for core key-value commands, `commands/expiry.py` for
   expiry commands, `commands/hashes.py` / `lists.py` / `sets.py` for data types,
   `commands/server.py` for server utilities, or a new module under `commands/` for a new command family (then add its
   tuple to `BUILTIN_COMMANDS` in `commands/__init__.py`).
2. Add a `CommandSpec` with the correct Redis-style arity (count includes the command name;
   negative means "at least").
3. Add tests covering success, edge cases, invalid input, and wrong arity.
4. Update `docs/COMMANDS.md` (checked against the registry by `tests/test_docs.py`), the
   expected names in `tests/test_registry.py`, and `CHANGELOG.md`.

## Code Style

- Type hints on every function, method, and public attribute.
- Google-style docstrings for all public modules, classes, and functions.
- Prefer small, pure functions; avoid module-level mutable state.
- Keep lines at or under 100 characters.
- Code, comments, and documentation are written in English.

## Testing Expectations

- Every behaviour change ships with tests; bug fixes include a regression test.
- Tests must be deterministic and fast (the whole suite should finish in seconds).
- Use the `db`, `storage`, `clock`, `server`, and `server_factory` fixtures from `tests/conftest.py`.
- Optional third-party tools (`redis-py`, `redis-cli`) may be used in tests only behind
  `pytest.importorskip` / `skipif`, never as required dependencies.
- Test the CLI through `Repl` with injected input/output rather than real terminals.

## Docker, CI and Benchmark Rules

- The image must stay dependency-free, run as the unprivileged `minikv` user, keep data in
  `/data`, and shut down gracefully on `SIGTERM`. Run `scripts/docker_smoke_test.sh` after any
  change to the `Dockerfile`, the CLI options, logging messages it checks, or shutdown code.
- Keep `.github/workflows/ci.yml` green on every OS and Python version in the matrix; never
  remove a matrix entry or mark a job `continue-on-error` to hide a failure.
- Validate changes with `actionlint` (workflow), `hadolint` (Dockerfile) and `shellcheck`
  (scripts) when they are available.
- Version strings outside `src/minikv/__init__.py` (Dockerfile label, Compose image tag,
  CHANGELOG heading, README status) are checked by `tests/test_project_metadata.py`; update them
  together when releasing.
- Performance figures in the README and `docs/` must state how they were measured (tool,
  requests, clients, pipeline, environment) and be described as indicative.
- Benchmark code must not require Python packages beyond the standard library and MiniKV. The
  Redis comparison (`benchmarks/redis_comparison.py`) also needs the `redis-server` and
  `redis-benchmark` programs, like the differential tests; keep its raw results in
  `benchmarks/results/`.
- The stable public API is listed in `docs/API.md` and locked by `tests/test_public_api.py`;
  changing it is a deliberate decision recorded in the CHANGELOG, not a side effect.

## Git Safety and Permissions

These rules exist because a commit (`73b5815`) was once created and pushed to `main` before the
maintainer's written approval (see PROJECT_STATUS.md, "Incident log").

- **Check the repository before any write.** At the start of every session and before every
  commit or push, compare `git rev-parse HEAD`, `git rev-parse origin/main` (after
  `git fetch`) and `git status` with what PROJECT_STATUS.md and the conversation lead you to
  expect.
- **Stop on surprises.** If there is a commit, branch, tag or working-tree change you did not
  make in this conversation, or that does not match PROJECT_STATUS.md, do not commit, push,
  merge, tag or rewrite anything. Inspect it read-only and report it to the maintainer.
- **Each permission is separate.** Commit, push, merge, release (version bump and release
  commit) and tag are distinct actions; approval of one never implies another. Every one needs
  the maintainer's explicit approval in the current conversation, for that specific change.
- **Approvals do not carry over.** An approval covers the task it was given for. It does not
  authorise later commits, pushes or other actions, even in the same conversation or session,
  and a summary of an earlier session is not an approval.
- **Branches and Pull Requests.** Future development tasks run on a separate branch
  (e.g. `fix/...`, `feat/...`, `docs/...`) and reach `main` through a Pull Request that the
  maintainer reviews; merging is a separate approval. Commit directly to `main` only when the
  maintainer explicitly asks for it for that change.
- **Never rewrite published history**: no force push, no rebase or amend of pushed commits, no
  deleting branches or tags, unless the maintainer explicitly asks for that exact operation.
- Being technically able to push (the sandbox can) is not permission to push.

## Commit Conventions

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `test:`,
`docs:`, `refactor:`, `chore:`. Keep each commit focused on one logical change.
