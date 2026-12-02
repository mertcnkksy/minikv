# CLAUDE.md

Persistent instructions for Claude (and other AI assistants) working on MiniKV.
This file holds the rules that rarely change; the current state lives elsewhere.

## Start of every session (mandatory)

1. **Read [`PROJECT_STATUS.md`](PROJECT_STATUS.md) first.** It records the current version,
   the last commit, test results, open work, known issues and the next milestone. Do not
   rely on memory of earlier sessions.
2. Read [`AGENTS.md`](AGENTS.md): the detailed, authoritative engineering rules (layers,
   persistence, data types, cross-platform, expiry, testing). This file summarises them;
   if the two ever disagree, AGENTS.md wins for code rules and this file wins for workflow.
3. Check the real state before acting: `git fetch`, then `git rev-parse HEAD` and
   `git rev-parse origin/main`, `git status`, `git log --oneline -5`,
   `git ls-remote --tags origin`, and `python -m pytest -q`. **If there is a commit, branch,
   tag or working-tree change you did not expect (one not made in this conversation or not
   recorded in PROJECT_STATUS.md), stop all write operations** — no commit, push, merge, tag
   or file edits that build on it — inspect it read-only and report it to the maintainer.
   Other contradictions with PROJECT_STATUS.md: trust the repository and fix
   PROJECT_STATUS.md.
4. At the end of a work session or milestone, update PROJECT_STATUS.md (and CHANGELOG.md for
   user-visible changes) so the next session can continue after `/clear`.

## Working with the maintainer

- Maintainer: **mertcnkksy** (GitHub), works on **Ubuntu** (since 2026-12-02; earlier on
  Windows) with the project in `~/minikv`. Give **Bash** commands when they must run on their
  machine.
- **Talk to the maintainer in Turkish.** Write code, comments, commit messages and all
  repository documentation in **English**.
- The project is a **GitHub portfolio project**: clarity, honest claims and verifiable
  numbers matter as much as features.
- **Never commit or push without the maintainer's explicit approval** in the current
  conversation. Approval for one push does not cover later ones.
- **Commit, push, merge, release and tag are separate permissions**; approving one never
  implies another, and the approval of an earlier task is not permission for new actions.
  Details in AGENTS.md, "Git Safety and Permissions".
- Propose new features or behaviour changes before implementing them; the agreed roadmap is
  in PROJECT_STATUS.md and the README.

## Project purpose

MiniKV is a lightweight, **Redis-inspired in-memory key-value database in pure Python**.
It speaks RESP2 so `redis-cli`, `redis-benchmark` and `redis-py` work against it unchanged,
persists data with snapshots and an append-only file, and is verified against a real
`redis-server` with differential tests. It is a learning-oriented but production-minded
project — explicitly **not intended for production use**.

Repository: <https://github.com/mertcnkksy/minikv> · License: MIT · Docker image:
`ghcr.io/mertcnkksy/minikv`.

**Current release: v1.0.0**, the stable release and the last planned milestone. No further
development phase is planned; start new work only on the maintainer's explicit decision. The
public API in `docs/API.md` follows Semantic Versioning.

## Technology

| Area | Choice |
|------|--------|
| Language | Python **3.12+** (CI: 3.12 and 3.13); modern syntax (`type` aliases, `match`, `X \| Y`) |
| Runtime dependencies | **None** — standard library only (hard rule) |
| Dev dependency | `pytest>=8.0` only; `redis` (redis-py) and `redis-server`/`redis-cli` are optional, used behind `importorskip`/`skipif` |
| Networking | `asyncio`, single-threaded event loop, RESP2 |
| Packaging | `pyproject.toml`, setuptools ≥ 77, src layout, console script `minikv` |
| Container | Multi-stage `Dockerfile` on `python:3.12-slim`, non-root `minikv` user, `/data` volume |
| CI | GitHub Actions (`.github/workflows/ci.yml`) |
| Optional linters | `actionlint`, `hadolint`, `shellcheck` (use when available) |

## Architecture and layout

Dependencies flow downward only: `cli/server → engine → commands → storage → clock`.

```text
src/minikv/
├── __init__.py        # public API, __version__ (the single source of the version)
├── __main__.py        # python -m minikv
├── constants.py       # DEFAULT_HOST 127.0.0.1, DEFAULT_PORT 6380 (not 6379, to run next to Redis)
├── engine.py          # Database: dispatch, lock, write listeners, active expiry, maxmemory
├── clock.py           # Clock protocol, SystemClock, ManualClock (only place reading time)
├── client.py          # blocking RESP client with pipeline(), AUTH and TLS
├── auth.py            # Secret, check_credentials, resolve_password (password sources)
├── tls.py             # TLSConfig, server/client SSL contexts (stdlib ssl)
├── benchmark.py       # load generator behind `minikv benchmark`
├── errors.py          # MiniKVError hierarchy (Redis wording)
├── responses.py       # SimpleString, str, int, None, list — never formatted text
├── commands/          # base.py (CommandSpec, CommandContext, get_* helpers), registry.py,
│                      # builtin.py, hashes.py, lists.py, sets.py, expiry.py, server.py,
│                      # persistence.py, introspection.py (OBJECT); __init__.py builds
│                      # BUILTIN_COMMANDS (55 commands)
├── storage/           # base.py (StorageBackend), memory.py (dict + expiry heap + eviction
│                      # metadata), eviction.py (MemoryConfig, policies, LFU, pool),
│                      # values.py (Value = str | dict | deque | set, size estimates)
├── persistence/       # manager.py, snapshot.py (format v2), aof.py (format v2 header),
│                      # legacy.py (replay of 0.4-0.7 AOFs), fileutil.py
├── protocol/          # parser.py (inline), resp.py (RESP2 encode/parse) — no sockets
├── server/            # server.py, connection.py, group_commit.py, shutdown.py
├── cli/               # app.py (minikv / serve / connect / benchmark), repl.py, formatting.py
└── utils/             # glob.py (Redis glob), numbers.py (strict int64)
tests/                 # pytest suite; conftest.py fixtures, helpers.py (servers, processes)
benchmarks/            # run_benchmarks.py (persistence modes), redis_comparison.py (vs. Redis),
                       # results/ (raw JSON of published comparisons)
scripts/               # docker_smoke_test.sh (end-to-end image test)
docs/                  # ARCHITECTURE, COMMANDS, COMPATIBILITY, SECURITY, BENCHMARKS, API;
                       # releases/ (GitHub Release texts)
.github/workflows/     # ci.yml
```

Request path: socket → `RequestParser` → `ClientConnection` → `Database.execute` → handler →
`StorageBackend`; modifying commands also go to write listeners → `AppendOnlyFile`. The
embedded shell uses the same `Database.execute` path.

## Coding standards (summary — details in AGENTS.md)

- Type hints everywhere; Google-style docstrings for public modules, classes and functions;
  lines ≤ 100 characters; small pure functions; no module-level mutable state.
- Handlers: `cmd_<name>(ctx: CommandContext, args: Sequence[str]) -> Response`, registered
  with a `CommandSpec` (Redis arity: count includes the name, negative = "at least").
- Errors derive from `MiniKVError`; use the most specific subclass; **messages match Redis
  word for word** where Redis has an equivalent.
- Read time only through the clock (`ctx.now_ms()`); expiry times are `int` milliseconds.
- Read typed values only via `get_string` / `get_hash` / `get_list` / `get_set` (they raise
  `WRONGTYPE` and count as a key access). Use `storage.peek()` where Redis does not touch the
  key (e.g. `TYPE`); mark Redis `denyoom` commands with `CommandSpec(..., denyoom=True)`.
  After an in-place container change call `ctx.storage.modified(key)` once, and only if
  something changed. Never leave an empty container in storage.
- Validate arguments in the **same order as Redis** (differential tests compare errors).
- Time-dependent writes must call `ctx.propagate_as(...)` with an absolute-time equivalent.
- Never write data files in place (`atomic_write()` or temp file + `os.replace`).
- Snapshot format changes bump `FORMAT_VERSION` and keep older versions readable.
- Never reply before the write it acknowledges is durable (`ClientConnection._wait_durable()`).
- Never block the event loop. Signal handling only in `server/shutdown.py`.
- Cross-platform: `pathlib`, close files before replacing them, no POSIX-only signals.

## Testing and verification rules

- `python -m pytest -q` must pass before every commit. Every behaviour change ships with
  tests; every bug fix with a regression test. No `time.sleep` in tests (use `ManualClock`).
- Disk tests use `tmp_path`; server tests use `server` / `server_factory` fixtures and
  `free_port()`; process tests use `spawn_minikv()` / `stop_process()` from `tests/helpers.py`.
- **Differential tests** (`tests/test_redis_differential.py`) run every case against a real
  `redis-server` and MiniKV and require identical replies, including error text. Every new
  data command needs cases there (and in `_random_commands` when useful). They skip locally
  without `redis-server`; CI installs it and **fails on any skip**.
- `tests/test_project_metadata.py` keeps the version in sync across the Dockerfile label,
  the Compose image tag, the `## [x.y.z]` CHANGELOG heading and the README status
  (`` `vx.y.z` ``). Update them together.
- New commands: also update `docs/COMMANDS.md` and `tests/test_registry.py`; `tests/test_docs.py`
  checks the command list and the documentation links, `tests/test_public_api.py` the stable API.
- After changes to the Dockerfile, CLI options, checked log messages or shutdown code, build
  the image and run `bash scripts/docker_smoke_test.sh <image>`.
- CI must stay green on Linux, macOS and Windows × Python 3.12 and 3.13. Never drop a matrix
  entry or add `continue-on-error` to hide a failure. Check results with
  `gh run list -R mertcnkksy/minikv` and `gh run view <id>`.
- Performance numbers in docs must state how they were measured and be called indicative.
- Before reporting a result, verify it (run the tests, read the CI log); do not estimate.

## Git, commit, branch and release rules

- **Branch:** work up to `73b5815` was committed directly to `main`. **Future development
  tasks run on a separate branch and reach `main` through a Pull Request** reviewed by the
  maintainer; opening the PR and merging it need their own approvals. Commit directly to
  `main` only when the maintainer explicitly asks for it for that change.
- **Commits:** [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`,
  `perf:`, `test:`, `docs:`, `refactor:`, `ci:`, `chore:`), one logical change each, with a
  body explaining *why*. Commits written by Claude end with the attribution trailers given
  by the session (so far `Co-Authored-By: Claude …` and `Claude-Session: …`).
- **Never commit** data files (`*.mkv`, `*.aof`, `data/`), `build/`, virtualenvs or secrets.
- **Release checklist** (version `X.Y.Z`):
  1. `src/minikv/__init__.py` `__version__`; Dockerfile `org.opencontainers.image.version`;
     `docker-compose.yml` `image: minikv:X.Y.Z`.
  2. CHANGELOG `## [X.Y.Z] - YYYY-MM-DD` section; README status line and roadmap ✅;
     AGENTS.md "current release" line; PROJECT_STATUS.md.
  3. `pytest`, Docker smoke test, commit `chore: release vX.Y.Z`, push `main`, wait for green CI.
  4. Annotated tag `git tag -a vX.Y.Z -m "MiniKV X.Y.Z: <summary>"` and `git push origin vX.Y.Z`.
     The tag triggers the `publish` job (GHCR tags `X.Y.Z`, `X.Y`, `latest`).
- **Tag pushes are blocked for Claude's cloud sessions** (proxy returns HTTP 403). Do not try
  to work around it: ask the maintainer to create and push the tag from their machine.

## Decisions that must be respected

- Standard library only at runtime; no new dependencies without approval.
- Single-threaded asyncio server, like Redis; commands are atomic without locks in handlers.
- Redis compatibility is the yardstick: same replies, same error text, same argument-check
  order, same type rules (emptied containers disappear, `SET` overwrites any type,
  container changes and `INCR` keep the TTL).
- Deliberate deviation: set replies (`SMEMBERS`, `SINTER`, `SUNION`, `SDIFF`) and `KEYS` are
  **sorted** for deterministic output (Redis order is undefined).
- Memory limit: checked before every command like Redis; Redis' sampled LRU/LFU with a 16-entry
  pool; evictions logged as `DEL`; no eviction while loading; `maxmemory` limits an estimate of
  the dataset (`sys.getsizeof` + bookkeeping allowance), maintained only while a limit is set.
- Persistence: only commands that changed the dirty counter are logged; relative expiry is
  logged as absolute time; expired keys are logged as `DEL` and loading pauses expiry (as in
  Redis), so AOF replay never depends on the clock; AOF format version 2 (header
  `MINIKV-AOF 2`), version 1 files are analysed, refused when not exactly restorable
  (`--aof-legacy-replay strict`), backed up and converted; replies wait for group commit; AOF
  rewrite emits containers in batches of 64 elements plus `PEXPIREAT`.
- Default port 6380 so MiniKV can run beside a real Redis.
- Security (since 0.9.0): one `requirepass`-style password, no ACL; passwords are
  `Secret` values and never logged or persisted; exactly one password source; protected mode
  on by default (no password → loopback clients only); TLS via stdlib `ssl`, TLS 1.2+, clients
  verify by default; `tests/tls/` keys are test-only. Rules in AGENTS.md, "Security Rules".

## Environment notes for Claude sessions

- The cloud sandbox can push commits to `main` (Claude GitHub App installed) but not tags.
  Being able to push is not permission to push.
- Docker Hub is not reachable from the sandbox; earlier sessions built test images from a
  locally bootstrapped `python:3.12` base and a copy of the Dockerfile without the
  `# syntax=` line. CI builds the real image.
- `gh` works only with repository-scoped endpoints (`repos/mertcnkksy/minikv/...`); the
  GHCR package visibility cannot be checked from the sandbox.
