# PROJECT_STATUS.md

Current state of MiniKV. Read this at the start of every session (see `CLAUDE.md`) and update
it at the end of every milestone. Everything below was verified against the source code, Git
history, test runs and GitHub Actions logs on the date shown; re-check anything that may have
changed since.

**Last updated:** 2026-12-01 (after the v0.7.0 release)

## Snapshot

| Item | Value |
|------|-------|
| Current version | **0.7.0** (`src/minikv/__init__.py`) |
| Branch | `main` (only branch; local and `origin/main` in sync) |
| Latest commit | `1486fbb` chore: release v0.7.0 (2026-12-01) |
| Latest tag | `v0.7.0` → `1486fbb`, pushed by the maintainer on 2026-11-30 23:40 UTC |
| CI on `main` (`1486fbb`) | ✅ run 46537463644 — all jobs green |
| CI on tag `v0.7.0` | ✅ run 46538725463 — all jobs green, including **Publish** |
| Docker image | `ghcr.io/mertcnkksy/minikv:0.7.0`, `:0.7`, `:latest` (first published image) |
| Commands | 53 |
| Tests | 551 collected and passing locally |
| Source size | ~5,300 lines in `src/minikv`, ~4,850 lines in `tests` |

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

Full Git history (13 commits): `a5ab82c` initial commit → `e08df7e` → `fad3c77` (merge of the
GitHub-created repository) → the commits above. Tags `v0.1.0`–`v0.7.0` all exist on `origin`.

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

## Test and verification results

| Check | Result |
|-------|--------|
| Local suite (Python 3.13.18, Linux sandbox, 2026-12-01) | **551 passed** in ~10 s, 0 skipped (`redis-server` 7.0.15 and redis-py 8.2.0 installed) |
| Redis compatibility + differential tests, local | 14 passed against Redis 7.0.15 |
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
- **Documentation debt:**
  - `AGENTS.md` "Hard Constraints" still says "the roadmap is complete" (written before the
    v0.7.0–v1.0.0 roadmap).
  - README "Known Limitations" says background copies grow with the *number of keys*, and the
    "Point-in-time background jobs" bullet calls the copy "references to immutable strings";
    both predate container values (see above).
  - README performance tables were measured with 0.3.0 and 0.6.0; no 0.7.0 measurements.
  - CHANGELOG headings had no release dates until this update.
- **Unverified:** whether the GHCR package `minikv` is public (cannot be queried from the
  sandbox). Check *Packages → minikv → Package settings* on GitHub; README `docker pull`
  instructions need it to be public.
- CI runs for `v0.5.0` and `v0.6.0` failed, so their `publish` job never ran and no images exist
  for those versions. Causes: the Docker smoke test's exact `TTL 3600` check (both; fixed by
  `ec3c4a7`), a macOS runner that was never acquired (v0.5.0, GitHub capacity) and the Windows
  timeout above (v0.6.0).

## Unfinished work

- Commit (with the maintainer's approval) the documentation added on 2026-12-01:
  `CLAUDE.md`, `PROJECT_STATUS.md`, CHANGELOG dates/architecture notes.
- Verify GHCR package visibility (maintainer, on GitHub).
- Fix the documentation debt listed above (AGENTS.md scope sentence, README limitations).
- No source code work is in progress; the working tree had no uncommitted code changes.

## Next milestone: v0.8.0 — memory limit and eviction

Agreed scope (README roadmap): a memory limit (`maxmemory`) with LRU/LFU eviction.
Not started; no design written yet.

Proposals to confirm with the maintainer before coding (not yet agreed):

- Memory accounting that covers all four value types in pure Python (e.g. `sys.getsizeof`-based
  vs. a cheaper approximation).
- Which `maxmemory-policy` values to support (e.g. `noeviction` with Redis' `OOM` error,
  `allkeys-lru`, `allkeys-lfu`, `volatile-*`), configured through `minikv serve` options.
- AOF interaction: evicted keys must reach the log (as `DEL`) so replay matches memory.
- Tests: unit tests with `ManualClock`, plus differential tests only where Redis behaviour is
  deterministic.

## Roadmap

| Version | Scope | Status |
|---------|-------|--------|
| 0.1.0–0.6.0 | Core, expiry, server, persistence, Docker/CI, group commit | ✅ |
| 0.7.0 | Hash, List, Set types; differential tests vs. Redis | ✅ |
| 0.8.0 | Memory limit (`maxmemory`) with LRU/LFU eviction | Next |
| 0.9.0 | Authentication, protected mode, TLS | Planned |
| 1.0.0 | Stable API, performance report against Redis (with Mermaid charts), full documentation | Planned |
