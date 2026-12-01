# PROJECT_STATUS.md

Current state of MiniKV. Read this at the start of every session (see `CLAUDE.md`) and update
it at the end of every milestone. Everything below was verified against the source code, Git
history, test runs and GitHub Actions logs on the date shown; re-check anything that may have
changed since.

**Last updated:** 2026-12-01 (v0.8.0 features committed to `main`; not released yet)

## Snapshot

| Item | Value |
|------|-------|
| Current version | **0.7.0** (`src/minikv/__init__.py`) |
| Branch | `main` (only branch; local and `origin/main` in sync) |
| Latest commits | `feat: add maxmemory limits and Redis-compatible eviction policies`, after `665ca8e` fix: match Redis unknown command error formatting (both 2026-12-01) |
| Latest tag | `v0.7.0` → `1486fbb`, pushed by the maintainer on 2026-11-30 23:40 UTC |
| CI on `main` | `c469921`: ✅ run 46540156558. v0.8.0 commits: see `gh run list -R mertcnkksy/minikv` (record the result here) |
| CI on tag `v0.7.0` | ✅ run 46538725463 — all jobs green, including **Publish** |
| Docker image | `ghcr.io/mertcnkksy/minikv:0.7.0`, `:0.7`, `:latest` (first published image) |
| Commands | 54 (`OBJECT` added in v0.8.0) |
| Tests | **809** collected and passing locally (78 differential tests against Redis 7.0.15) |
| Release state | v0.8.0 implemented on `main`, CHANGELOG under `[Unreleased]`; release commit and tag pending |

## Completed milestones

| Version | Date | Commit | Scope |
|---------|------|--------|-------|
| 0.1.0 | 2026-11-24 | `e08df7e` | Core engine, command registry, CLI, tests |
| 0.2.0 | 2026-11-24 | `75faa16` | Key expiry (TTL), `SET` options, injectable clock |
| 0.3.0 | 2026-11-24 | `f613bd7` | asyncio TCP server, RESP2, client, `minikv connect` |
| 0.4.0 | 2026-11-24 | `a701444` | Snapshots + append-only file, background save/rewrite |
| 0.5.0 | 2026-11-24 | `7fdd7f6` | Docker image, CI pipeline, benchmark tooling |
| 0.6.0 | 2026-11-24 | `0f1dc6c` | Group commit for the AOF |
| — | 2026-12-01 | `ec3c4a7` | CI repaired (Docker smoke test TTL, Node 24 actions), MIT license |
| 0.7.0 | 2026-12-01 | `8546833`, `f763792`, `2c26656`, `1486fbb` | Hash, List, Set types; snapshot v2; differential tests vs. Redis |

Full Git history (14 commits): `a5ab82c` initial commit → `e08df7e` → `fad3c77` (merge of the
GitHub-created repository) → the commits above → `c469921` (CLAUDE.md, PROJECT_STATUS.md).
Tags `v0.1.0`–`v0.7.0` all exist on `origin`.

## Current features

- **Data types:** strings, hashes (`dict[str, str]`), lists (`deque[str]`), sets (`set[str]`).
- **Commands (53):**
  - Strings/keys: `PING SET GET DEL EXISTS KEYS TYPE INCR DECR INCRBY DECRBY`
  - Hashes: `HSET HGET HMGET HDEL HGETALL HEXISTS HLEN HKEYS HVALS HINCRBY`
  - Lists: `LPUSH RPUSH LPOP RPOP LRANGE LLEN LINDEX`
  - Sets: `SADD SREM SMEMBERS SISMEMBER SCARD SINTER SUNION SDIFF`
  - Expiry: `EXPIRE PEXPIRE EXPIREAT PEXPIREAT TTL PTTL EXPIRETIME PEXPIRETIME PERSIST`
  - Server: `ECHO DBSIZE FLUSHDB HELLO` (+ connection-level `QUIT`)
  - Persistence: `SAVE BGSAVE BGREWRITEAOF LASTSAVE`
- `SET` options `EX PX EXAT PXAT KEEPTTL NX XX`; `EXPIRE` flags `NX XX GT LT`.
- Redis type rules: `WRONGTYPE` errors, emptied containers deleted, TTL kept on container
  changes and `INCR`, `SET` overwrites any type.
- Lazy + heap-based active expiration; 100 ms server maintenance cycle.
- asyncio RESP2 server (default `127.0.0.1:6380`), pipelining, inline commands, binary-safe
  values, connection limit (default 10,000), protocol safety limits, graceful shutdown on
  Linux, macOS and Windows.
- Persistence: checksummed snapshot `dump.mkv` (format v2; v1 still readable), AOF with
  `always`/`everysec`/`no`, truncated-tail repair, `BGSAVE`, `BGREWRITEAOF` with rewrite
  buffer, automatic save rules (`3600 1 300 100 60 10000`) and automatic rewrite.
- Group commit: one flush/fsync per event-loop pass; replies only after durability.
- Interfaces: embedded shell (`minikv`), server (`minikv serve`), client shell
  (`minikv connect`), `minikv benchmark`, Python library (`Database`, `MiniKVClient`).
- Docker image (non-root, health check, `/data` volume, AOF on by default), Compose file,
  smoke test script; CI with tests, Redis compatibility, Docker, benchmark and GHCR publish.

## v0.8.0 on `main` (memory limit and eviction, unreleased)

Design agreed with the maintainer on 2026-12-01: `sys.getsizeof`-based estimate with sampling for
containers; all eight Redis policies; Redis' approximated algorithms (sampling + 16-entry pool,
logarithmic LFU counter with decay); only `OBJECT FREQ`/`IDLETIME` as new commands (no `CONFIG`,
`INFO`, `MEMORY`); configuration through `minikv serve` options.

- `storage/eviction.py`: `EvictionPolicy`, `MemoryConfig`, `parse_memory_size`, LFU functions,
  `EvictionPool`. `storage/values.py`: `estimate_size()` (first 16 elements sampled).
- `InMemoryStorage`: per-key `_KeyMeta` (size, access ms, LFU counter, positions in `_keys` and
  `_volatile` for O(1) sampling); sizes maintained only while a limit is set (`_sizing`), measured
  once when a limit is enabled; new interface methods `peek`, `touch`, `set(touch=)`,
  `memory_config`, `used_memory`, `memory_usage`, `idle_time`, `access_frequency`,
  `eviction_candidate`.
- Engine: limit enforced before every command, evictions sent to write listeners as `DEL`,
  `OutOfMemoryError` for `denyoom` commands, `Database.loading()` used by
  `PersistenceManager.load()`.
- Touch semantics changed to match Redis: `SET`, `EXPIRE` family and `PERSIST` touch, `TYPE`
  does not (verified per command against Redis 7.0 with `OBJECT FREQ`).
- Separate bug fix found by the new differential tests: unknown-command error text now matches
  Redis (trailing space, 128-character preview).
- Docs: README section "Memory Limit and Eviction", CLI table, `OBJECT` table, library example,
  limitations; CHANGELOG `[Unreleased]`; AGENTS.md "Memory Limit Rules" and scope sentence fixed;
  CLAUDE.md layout/decisions.

Measurements (2-core sandbox VM, Python 3.13, indicative):

| Check | Result |
|-------|--------|
| Estimate vs. `tracemalloc` | 92 % (50k × 10-byte strings), 94 % (same with `EX`), 98 % (1,000-byte strings), 99–100 % (hashes/lists/sets of 50–100 elements), 96 % (lists built one push at a time) |
| `Database.execute` overhead vs. 0.7.0 | `SET` +0.2–0.3 µs without limit, +0.7–0.8 µs with a 1 GB limit; `GET` +0.0–0.6 µs |
| `minikv benchmark -P 16` vs. 0.7.0 | 3–7 % lower without limit, ~10 % lower with a limit; noise of the same order |
| Eviction smoke (50k `SET` with `EX`, 2 MB limit) | every policy settles at ≤ 2 MB with ~4,000 keys kept |

## Test and verification results

| Check | Result |
|-------|--------|
| Local suite, committed code (Python 3.13.18, 2026-12-01) | **551 passed** in ~10 s, 0 skipped (`redis-server` 7.0.15 and redis-py 8.2.0 installed) |
| Local suite, v0.8.0 | **809 passed** in ~12 s, 0 skipped |
| Differential tests, local, v0.8.0 | 78 passed against Redis 7.0.15 (63 access-semantics cases, 5 OOM policies, unknown-command and `OBJECT` cases) |
| New differential tests vs. Redis 8.0 | **not yet verified** — building Redis 8 in the sandbox was not permitted; CI runs them against 8.0.5 |
| Differential stress run, local (during v0.7.0 work) | 100,000 random commands: replies identical to Redis 7.0 |
| CI tag run 46538725463 — Linux/macOS | 537 passed, 14 skipped (Redis tools not installed in that job, by design) |
| CI tag run 46538725463 — Windows | 541 passed, 14 skipped (4 extra `SIGBREAK` parametrisations in `test_shutdown.py`) |
| CI compatibility job | 14 passed against **Redis 8.0.5**; skips would fail the job |
| CI Docker job | Image builds; `scripts/docker_smoke_test.sh` passes |
| CI publish job | Pushed `ghcr.io/mertcnkksy/minikv:0.7.0`, `:0.7`, `:latest` (revision `1486fbb`) |

Test files with most tests: `test_resp.py` (50), `test_data_types.py` (48), `test_engine.py`
(33), `test_cli.py` (33), `test_benchmark.py` (29). Differential suite: 5 hand-written groups
+ 5 seeded random workloads of 400 commands each.

How to re-verify:

```bash
python -m pytest -q                                   # full suite
python -m pytest -q tests/test_redis_differential.py  # needs redis-server on PATH
gh run list -R mertcnkksy/minikv -L 5                 # CI status
git ls-remote --tags origin                           # pushed tags
```

## Technical decisions and rationale

| Decision | Rationale |
|----------|-----------|
| Standard library only | Maintainer's hard constraint (AGENTS.md); the README advertises zero runtime dependencies |
| Single-threaded asyncio server | Same model as Redis: commands are atomic without locks; idle connections are cheap |
| Default port 6380 | Runs next to a real Redis on 6379 (needed for differential tests and comparisons) |
| Values as `str` / `dict` / `deque` / `set`, mutated in place + `storage.modified(key)` | O(1) container updates; one hook counts the change for AOF and deletes emptied containers |
| `items()` copies containers | Background snapshots stay point-in-time while handlers mutate containers in place |
| Snapshot format v2 with a type byte per record; v1 still read | New value types without breaking existing `dump.mkv` files |
| Sets written sorted in snapshots; set replies and `KEYS` sorted | Deterministic files and output (Redis order is undefined) |
| AOF rewrite in batches of 64 elements + `PEXPIREAT` | Bounded command size for large containers; absolute expiry survives replay |
| Relative expiry logged as absolute time (`PXAT`, `PEXPIREAT`) | Replaying the AOF later reproduces the same expiry |
| Group commit, reply only after durable | `appendfsync always` guarantee with batching: 3.1× (no pipeline) and 11.6× (pipeline 16) `SET` throughput in 0.6.0 measurements |
| Error text and argument-check order identical to Redis | Clients depend on messages; enforced by differential tests (e.g. `LINDEX` checks the key type before the index) |
| Differential tests against real `redis-server`, CI fails on skip | Turns "Redis-compatible" into a verified claim |
| Docker smoke test accepts `TTL` 3590–3600 | Slow runners legitimately round 3600 down to 3599 |
| Tags pushed by the maintainer | Claude's sandbox proxy blocks tag pushes (HTTP 403); not to be bypassed |
| `maxmemory` limits a dataset *estimate* | RSS is not portable in the stdlib and never shrinks after deletions in CPython |
| Container sizes sampled (first 16 elements) | Keeps every write O(1); same idea as Redis' `MEMORY USAGE` |
| Sizes maintained only while a limit is set | Measured overhead; access times always tracked so `OBJECT IDLETIME` works like Redis |
| Redis' approximated LRU/LFU (sampling + pool) | Same behaviour and tunables as Redis; deterministic in tests via seeded `rng` + `ManualClock` |
| Evictions logged as `DEL`; no eviction while loading | AOF replay reproduces memory; matches Redis |
| Access = key lookup, per Redis | `SET`/`EXPIRE`/`PERSIST` touch, `EXISTS`/`TYPE`/`TTL`/`OBJECT` do not; checked per command against Redis |

## Known bugs, risks and technical debt

- **Possible flaky Windows test:** `tests/test_group_commit.py::test_without_group_commit_every_write_fsyncs`
  timed out once on Windows / Python 3.12 (CI run 45453043077, v0.6.0: `TimeoutError` in
  `tests/helpers.py`, 1 failed / 478 passed). It sends 100 writes that each fsync and reads the
  replies with a 3 s socket timeout. It passed in every later run and was never changed; if it
  fails again, raise the timeout for that test or reduce the write count.
- **Write-failure divergence:** if a disk write fails after a command ran in memory, the client
  gets no success reply but the in-memory change stays until the next successful rewrite
  (documented in the README).
- **Background job memory:** snapshot/rewrite copy keys and values under the lock. Since 0.7.0
  containers are copied element by element, so the cost is proportional to the number of
  elements, not keys.
- Snapshots are loaded fully into memory; `KEYS` scans the whole keyspace.
- Group-commit `fsync` runs on the event-loop thread (all clients pause, as in Redis).
- GIL: background threads share the CPU with the event loop.
- **Documentation debt:** README performance tables were measured with 0.3.0 and 0.6.0 (no
  0.7.0/0.8.0 table; the 0.8.0 overhead is documented in the memory section). The AGENTS.md
  scope sentence and the README background-copy notes were fixed in v0.8.0.
- **Memory estimate limits:** containers whose first 16 elements are much smaller than the rest
  are underestimated; the process uses more than `maxmemory` (interpreter, buffers, background
  copies). Documented in the README.
- **Unverified:** whether the GHCR package `minikv` is public (cannot be queried from the
  sandbox). Check *Packages → minikv → Package settings* on GitHub; README `docker pull`
  instructions need it to be public.
- CI runs for `v0.5.0` and `v0.6.0` failed, so their `publish` job never ran and no images exist
  for those versions. Causes: the Docker smoke test's exact `TTL 3600` check (both; fixed by
  `ec3c4a7`), a macOS runner that was never acquired (v0.5.0, GitHub capacity) and the Windows
  timeout above (v0.6.0).

## Unfinished work

1. v0.8.0 code is committed and pushed (`fix:` unknown-command error text, `feat:` memory
   limit). Record the CI result of those commits in the snapshot above.
2. **Watch CI**, especially the new differential tests against Redis 8.0.5 and the Docker job
   (the Docker smoke test could not run locally: no Docker daemon in the sandbox).
3. **Release v0.8.0** (checklist in CLAUDE.md): version bump, CHANGELOG heading/date, README
   status and roadmap ✅, AGENTS.md current release; the maintainer creates and pushes the tag.
4. Verify GHCR package visibility (maintainer, on GitHub).

## Next milestone after v0.8.0: v0.9.0 — authentication, protected mode, TLS

Not started; propose a design to the maintainer first.

## Roadmap

| Version | Scope | Status |
|---------|-------|--------|
| 0.1.0–0.6.0 | Core, expiry, server, persistence, Docker/CI, group commit | ✅ |
| 0.7.0 | Hash, List, Set types; differential tests vs. Redis | ✅ |
| 0.8.0 | Memory limit (`maxmemory`) with LRU/LFU eviction | On `main`, release pending |
| 0.9.0 | Authentication, protected mode, TLS | Planned |
| 1.0.0 | Stable API, performance report against Redis (with Mermaid charts), full documentation | Planned |
