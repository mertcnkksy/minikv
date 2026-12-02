# PROJECT_STATUS.md

Current state of MiniKV. Read this at the start of every session (see `CLAUDE.md`) and update
it at the end of every milestone. Everything below was verified against the source code, Git
history, test runs and GitHub Actions logs on the date shown; re-check anything that may have
changed since.

**Last updated:** 2026-12-02 (v1.0.0 published).

**Project status: COMPLETED.** All ten planned milestones are complete. The annotated tag
`v1.0.0` points to release merge commit `b2675acfb9f8479fb81587f3917aebb37de5de5e`
(PR #5). GitHub Release was published on 2026-12-02 at 13:32 TRT (10:32 UTC) and is marked
as the latest stable release. Tag CI and GHCR publication passed. No further development
phase is planned; maintenance requires an explicit decision by the maintainer.

- Release: https://github.com/mertcnkksy/minikv/releases/tag/v1.0.0
- Tag CI: https://github.com/mertcnkksy/minikv/actions/runs/46860515040
- Release PR: https://github.com/mertcnkksy/minikv/pull/5

## Snapshot

| Item | Value |
|------|-------|
| Current version | **1.0.0** (`src/minikv/__init__.py`), published stable release |
| Branches | `main` includes release merge `b2675ac`; merged and kept on GitHub: `release/v1.0.0` (`00b82a2`, PR #5), `feat/v1.0.0-stable` (`60657eb`, PR #4), `release/v0.9.0` (`f554211`, PR #3), `feat/v0.9.0-security` (`553174e`, PR #2), `release/v0.8.0` (`bcf98ca`, PR #1) |
| v1.0.0 release | PR #5: `00b82a2` chore: release v1.0.0, merge `b2675ac`; PR CI 46846045863, main CI 46846415590 and tag CI 46860515040 all green. GitHub Release published 2026-12-02; latest stable release. |
| v1.0.0 stabilisation | PR #4 (https://github.com/mertcnkksy/minikv/pull/4): `f65bbc5` fix KEYS glob, `6b3e03b` fix client reply parser, `65e5f44` tests (public API, killed process), `30c7449` Redis benchmark, `661dbe2` docs, `60657eb` status and rules, merge `0d48b1e`. CI: PR run 46844325583, `main` run 46844693517 — green on the first attempt; Ubuntu and macOS 1,072 passed / 92 skipped, Windows 1,076 / 92, Redis 8.0.5 compatibility 92 / 0, Docker smoke test and benchmark green |
| v0.9.0 release | PR #3 (https://github.com/mertcnkksy/minikv/pull/3): `0fc411b` chore: release v0.9.0, `f554211` docs fix, merge `22860ed`. CI: PR runs 46836741078 and 46837075345, `main` run 46837363037, tag run 46838260464 — all green on the first attempt; Ubuntu and macOS 1,028 passed / 92 skipped, Windows 1,032 / 92, Redis 8.0.5 compatibility 92 / 0 |
| v0.9.0 commits | `7295400` merge of PR #2 (https://github.com/mertcnkksy/minikv/pull/2): `aab5849` docs (v0.8.0 state), `43f2a65` auth in the command layer, `f585fdd` TLS config + test-only certs, `4384159` server (sessions, protected mode, TLS listener), `909c74c` client/CLI, `3a7da21` tests, `74bebd9` Docker, `553174e` docs |
| CI for v0.9.0 | ✅ PR #2 run 46755378063 (macOS job not acquired by a runner on the first attempt — GitHub capacity — green on the single allowed re-run), ✅ `main` run 46758462098 (all jobs green on the first attempt; Publish skipped: no tag). Test counts per job: Ubuntu and macOS (both Python environments) 1,027 passed / 92 skipped, Windows 1,031 / 92 (4 extra `SIGBREAK` cases); skips: Redis tools absent in those jobs, by design; the IPv6 loopback test runs there. Release PR #3 run 46836741078 (release commit `0fc411b`): Ubuntu and macOS 1,028 / 92, Windows 1,032 / 92, compatibility 92 / 0, Docker smoke test and benchmark green, all on the first attempt; Redis 8.0.5 compatibility 92 passed, 0 skipped; Docker smoke test incl. protected mode, AUTH and TLS passed; benchmark green |
| Latest commits (0.8.0) | `6885a20` Release v0.8.0 — Memory Management and AOF Reliability (#1) (merge of `ecde24c` chore: release v0.8.0, `b798e55` and `bcf98ca` fix(ci) macOS job), `73b5815` fix: log expired keys and pause expiry while loading the AOF (pushed before written approval; see *Incident log*), `143e30c`, `665ca8e` |
| Latest tag | `v1.0.0` (annotated, object `fa16d99cefb184a65861ae3a5955aa36c937587e`) → `b2675acfb9f8479fb81587f3917aebb37de5de5e`; pushed by the maintainer on 2026-12-02. Tagger email no longer uses the earlier placeholder. `v0.9.0` → `22860ed`; `v0.8.0` → `6885a20`. |
| CI for v0.8.0 | ✅ PR #1 run 46741780135, ✅ `main` run 46744364629, ✅ tag run 46746461763 — all jobs green, tag run incl. **Publish**. Test counts per job: Ubuntu and macOS 864 passed / 82 skipped, Windows 868 / 82 (skips: Redis tools absent in those jobs, by design); Redis 8.0.5 compatibility 82 passed, 0 skipped |
| Earlier CI | `143e30c` ✅ run 46546673749; `73b5815` run 46674794527 (macOS / Python 3.13 never got a runner in 5 attempts; fixed by the single macOS job) |
| CI on tag `v0.7.0` | ✅ run 46538725463 — all jobs green, including **Publish** |
| Docker image | `ghcr.io/mertcnkksy/minikv:1.0.0`, `:1.0`, `:latest` — published by tag run 46860515040; manifest digest `sha256:2bb11821624219f8d91d27f14d053dd8db6c66c66a12951116d55fc2a87ae1b1`. Earlier `0.9.0`, `0.9` and `0.8.0`, `0.8` published by their tag runs. Anonymous pull access remains unverified. |
| Commands | **55** (`AUTH` added in v0.9.0; 54 in v0.8.0) |
| Tests | v1.0.0: **1,164 tests — 1,163 passed, 1 skipped** locally (IPv6), unchanged by the release commit. v0.9.0: **1,120 tests — 1,119 passed, 1 skipped** locally (Python 3.13, Redis 7.0.15; skip: IPv6 loopback absent in the sandbox): PR #2's 1,119 tests (1,118 passed, 1 skipped) plus one metadata test from the release commit. v0.8.0: 946 |
| Release state | **COMPLETED** — v1.0.0 published (2026-12-02); GitHub Release, tag CI and GHCR successful. No further planned milestone. |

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
| 0.8.0 | 2026-12-02 (tag) | `665ca8e`, `143e30c`, `73b5815`, `6885a20` | Memory limit with LRU/LFU eviction, `OBJECT`, AOF format v2 with logged expirations, legacy AOF migration |
| 0.9.0 | 2026-12-02 (tag) | `7295400` (PR #2), `22860ed` (PR #3) | Password authentication (`AUTH`, `HELLO ... AUTH`), protected mode, TLS, client/CLI/Docker integration |
| 1.0.0 | 2026-12-02 (tag and GitHub Release) | `0d48b1e` (PR #4), `b2675ac` (PR #5) | Stable API, bug fixes, Redis comparison, complete documentation |

Git history through v0.8.0: `a5ab82c` initial commit → `e08df7e` → `fad3c77`
(merge of the GitHub-created repository) → the commits above → `c469921` (CLAUDE.md,
PROJECT_STATUS.md) → `665ca8e`, `143e30c`, `73b5815` → `6885a20` (merge of PR #1: `ecde24c`,
`b798e55`, `bcf98ca`). Tags `v0.1.0`–`v0.8.0` were recorded at that milestone; v0.9.0 and v1.0.0 are recorded above.

## Current features

- **Data types:** strings, hashes (`dict[str, str]`), lists (`deque[str]`), sets (`set[str]`).
- **Commands (55):**
  - Strings/keys: `PING SET GET DEL EXISTS KEYS TYPE INCR DECR INCRBY DECRBY`
  - Hashes: `HSET HGET HMGET HDEL HGETALL HEXISTS HLEN HKEYS HVALS HINCRBY`
  - Lists: `LPUSH RPUSH LPOP RPOP LRANGE LLEN LINDEX`
  - Sets: `SADD SREM SMEMBERS SISMEMBER SCARD SINTER SUNION SDIFF`
  - Expiry: `EXPIRE PEXPIRE EXPIREAT PEXPIREAT TTL PTTL EXPIRETIME PEXPIRETIME PERSIST`
  - Server: `ECHO DBSIZE FLUSHDB HELLO AUTH` (+ connection-level `QUIT`)
  - Persistence: `SAVE BGSAVE BGREWRITEAOF LASTSAVE`
  - Introspection: `OBJECT FREQ|IDLETIME|HELP` (v0.8.0)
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
- Security (v0.9.0): one `requirepass`-style password (`AUTH`, `HELLO ... AUTH`, `NOAUTH`,
  `WRONGPASS`), exactly one password source (file, environment or option), protected mode on by
  default, TLS 1.2+ with stdlib `ssl` and verifying clients; `tests/tls/` keys are test-only.
- Docker image (non-root, health check, `/data` volume, AOF on by default, protected mode kept
  on), Compose file (port on `127.0.0.1`, password as a Compose secret), smoke test script; CI
  with tests, Redis compatibility, Docker, benchmark and GHCR publish.

## v0.8.0 (memory limit and eviction, released)

Design agreed with the maintainer on 2026-12-01: `sys.getsizeof`-based estimate with sampling for
containers; all eight Redis policies; Redis' approximated algorithms (sampling + 16-entry pool,
logarithmic LFU counter with decay); only `OBJECT FREQ`/`IDLETIME` as new commands (no `CONFIG`,
`INFO`, `MEMORY`); configuration through `minikv serve` options. The maintainer re-examined this
scope on 2026-12-01; the cost estimate for adding `MEMORY USAGE`, `INFO` and `CONFIG GET/SET`
later is in the session report (summary under *Unfinished work*).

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

## AOF expiry fix (`73b5815`, released in v0.8.0)

Agreed with the maintainer on 2026-12-01: fix before v0.8.0 as a separate `fix:` commit,
independent of `143e30c`; no `CONFIG`/`INFO`/`MEMORY` commands, no other features.

- Engine: keys removed by expiry (lazy, active, pre-command purge) are recorded by the storage
  (`record_expired`, `take_expired()`) and logged as `DEL` ahead of the command's entry, also when
  the command fails; `Database.remove_expired()` for the server cron. `Database.loading()` pauses
  expiry (`expiry_paused`) and sets `ctx.loading` (replayed `EXPIRE` with a past time sets the TTL
  instead of deleting); the outermost `loading()` purges expired keys, `PersistenceManager.start()`
  logs them after attaching the AOF, before clients are accepted. An already-expired eviction
  candidate is logged once and not counted as evicted.
- AOF format version 2: header `MINIKV-AOF 2` (`aof_version()`), newer versions refused, never
  appending to another version, header written on open of an empty file (no extra fsync).
- Version 1 files (0.4.0–0.7.0): `persistence/legacy.py` replays with expiry paused and an
  evidence-based analysis (PEXPIREAT bounds, existence proofs on clean keys, failure proofs,
  resets, clean/tainted keys). Exact → backup `appendonly.aof.v1.bak` (`.v1.N.bak`) + conversion
  in `start()`; not exact → `--aof-legacy-replay strict` (default) refuses and changes no file,
  `assume-alive` / `previous` load with a warning. Legacy files are never truncated in place.
  Conversion (`_convert_legacy_aof`): only if the file is byte-identical (size + SHA-256) to the
  one loaded; backup fsynced, read back and compared; then temp file + fsync + `os.replace`; any
  failure → `PersistenceError` "the original file is unchanged"; backups never overwritten.
- The analysis is verified by fuzzing, **not proven formally** (stated in README and CHANGELOG).
- Docs: README (How it works, "Upgrading from 0.7.0", CLI table, limitations), CHANGELOG
  (Fixed, Changed, Added, Upgrading), AGENTS.md persistence rules, CLAUDE.md decisions/layout.
- Tests: `tests/test_aof_expiry.py` (39) and `tests/test_aof_legacy.py` (98, incl. migration
  safety: backup fsync failure, lossy backup, fsync/replace failure of the new file, crash before
  and after the rename, repeated conversion, file changed after load, every cut-off header
  length, strict refusal byte- and mtime-identical); 6 existing tests updated only for the
  header bytes.

Verification of the fix (2-core sandbox VM, Python 3.13):

| Check | Result |
|-------|--------|
| Local suite | 946 passed, 0 skipped (incl. 78 differential vs. Redis 7.0.15) |
| Restart fuzz (ad hoc) | 400 seeds, 9,861 restarts with TTLs, all types, 8 eviction policies, 9,688 BGREWRITEAOF (some with expiry during the rewrite), snapshots, group commit: dataset after every restart = dataset at shutdown. The same fuzz fails on `143e30c` |
| Accounting fuzz (ad hoc) | 240 seeds × 1,500 commands: invariants and `used_memory` recount hold; replay equivalent |
| Legacy analysis fuzz (ad hoc) | 15,000 random version 1 files: no key ever reported exact with a wrong value; 63 % of these adversarial files restored exactly. Generated files byte-identical to real 0.7.0 output (12 seeds checked) |
| Real Redis 7.0.15 (ad hoc, real time) | 8 restart scenarios (lazy/active expiry, KEEPTTL, containers, 2 restarts): identical results |
| Upgrade end to end (ad hoc) | Data dir written by a real 0.7.0 server: exact file converted with backup; ambiguous file refused (exit 1, files unchanged); `assume-alive` loads; BGREWRITEAOF-before-upgrade converts exactly |
| Performance | `Database.execute` minima within ±0.05 µs of `143e30c` (noise); `minikv benchmark -P 16` with AOF: medians within noise (±15 % run to run); +0.8–1.5 µs per expired key logged; 200k-command replay unchanged (~2.0–2.6 s), version 1 analysis +15–30 % once |

## Test and verification results

| Check | Result |
|-------|--------|
| Local suite, v0.9.0 release commit (Python 3.13, 2026-12-02) | **1,119 passed, 1 skipped** in ~30 s (skip: IPv6 loopback absent in the sandbox); every commit of PR #2 passed the suite on its own |
| Differential and compatibility tests, v0.9.0 | Locally vs. Redis 7.0.15 and in CI vs. Redis 8.0.5: 92 passed, 0 skipped, incl. `AUTH`/`HELLO ... AUTH`/`NOAUTH` ordering, protected mode, redis-py and redis-cli with password ± TLS |
| CI, v0.9.0 (PR #2 run 46755378063, `main` run 46758462098) | Ubuntu and macOS × 3.12/3.13: 1,027 passed / 92 skipped, Windows 1,031 / 92; compatibility 92/0; Docker smoke test (protected mode, AUTH, TLS, no password in logs) passed; benchmark green |
| Local suite, `c469921` (Python 3.13.18, 2026-12-01) | **551 passed** in ~10 s, 0 skipped (`redis-server` 7.0.15 and redis-py 8.2.0 installed) |
| Local suite, `665ca8e` alone | 552 passed |
| Local suite, `143e30c` | **809 passed** in ~11 s, 0 skipped (re-run 2026-12-01) |
| Differential tests, local, v0.8.0 | 78 passed against Redis 7.0.15 (63 access-semantics cases, 5 OOM policies, unknown-command and `OBJECT` cases) |
| Differential tests vs. Redis 8.0.5 (CI run 46546673749) | **82 passed, 0 skipped**, including all 63 access-semantics and 5 OOM cases (not run locally: building Redis 8 in the sandbox was not permitted) |
| Ad-hoc fuzz (not in the suite), `143e30c` | 240 seeds × 1,500 random commands, all 8 policies, `ManualClock`: storage invariants and `used_memory` = full recount after every command; the logged write stream replayed at the original times gives the same dataset (28,033 evictions, 58,226 OOM replies) |
| Scaling check, `143e30c` | `SET` with a limit 3.5 µs at 10k and 3.6 µs at 200k keys; `HSET` 6.8 µs into a 100-field and 7.4 µs into a 100k-field hash; ~15 µs per evicted key at 10k and 200k keys (accounting is O(1) per write, eviction O(samples)) |
| CI run 46546673749 (`143e30c`) — Linux/macOS | 727 passed, 82 skipped (Redis tools not installed in that job, by design) |
| CI run 46546673749 — Windows | 731 passed, 82 skipped |
| CI run 46546673749 — Docker, benchmark | Image builds (196 MB), smoke test passes; benchmark job green |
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
| Expired keys logged as `DEL`; no expiry while loading | Replay independent of the clock, as in Redis; verified with restarts against Redis 7.0.15 |
| AOF header `MINIKV-AOF 2`; version 1 analysed, strict by default | Old files cannot always be restored exactly; never guess silently, keep a backup, let the operator choose |
| Access = key lookup, per Redis | `SET`/`EXPIRE`/`PERSIST` touch, `EXISTS`/`TYPE`/`TTL`/`OBJECT` do not; checked per command against Redis |

## Incident log

**2026-12-01 — commit pushed to `main` before written approval (`73b5815`).** Times are
Europe/Istanbul (UTC+03:00), from Git metadata, GitHub Actions and the conversation.

| Time | Event |
|------|-------|
| ~17:56 | Claude reported the AOF expiry fix (uncommitted, 100 new tests) and asked for approval to commit it as one `fix:` commit |
| 18:04 | Commit `73b5815` (`fix: log expired keys and pause expiry while loading the AOF`, author "Claude", same session ID) was created and pushed to `main`. It also contained migration-safety work and 37 more tests that had not been reported. **No written approval existed at that time**; CLAUDE.md required one. Which run of the session made it is not recorded |
| 18:04 | CI run 46674794527 started: Linux, Windows, Docker green; Redis job failed installing `redis-tools` (apt download error); both macOS jobs got no runner |
| 19:00 | The maintainer approved the fix as a separate commit, with a list of pre-commit safety checks |
| 19:00–19:40 | Claude found `HEAD` already at `73b5815`, did not create another commit or rewrite history, reported the commit as made before approval, and verified the checklist against the pushed code: migration-safety tests, 946 local tests, fuzzing, Redis 7.0.15 restart comparison, CI logs. Re-runs made the Redis 8.0.5 job and macOS 3.12 green; macOS 3.13 got no runner (3 attempts) |
| 20:31 | The maintainer accepted the report, kept `73b5815` (no revert, no history change) and asked for this record and stricter rules |

Outcome: the commit was **not approved in advance**; its content was technically verified
afterwards and accepted. Follow-up: AGENTS.md "Git Safety and Permissions" and CLAUDE.md now
require checking `HEAD`, `origin/main` and the working tree at every session start and before
every write, stopping on unexpected changes, separate approvals for commit, push, merge,
release and tag, no carry-over of approvals, and branches with Pull Requests for future work.

**2026-12-02 — tag instructions ran in another repository.** The PowerShell/bash snippet Claude
gave for tagging `v0.8.0` had no fail-fast: `cd ~/minikv` failed on the maintainer's machine and
the remaining commands ran in another local repository (`kivanc`): its local `main` was
fast-forwarded to its `origin/main`, the checked-out branch changed and `user.name`/`user.email`
were written to its local config. No commit, tag or push happened there, nothing was lost, and
MiniKV was untouched. The corrected script stops on the first failed check (`set -euo pipefail`,
repository URL, clean tree, expected `HEAD`, tag absent). Follow-up: commands given to the
maintainer must verify the repository and stop on the first failure.

## Known bugs, risks and technical debt

- **Security limits (v0.9.0 work):** no rate limiting of `AUTH` attempts (brute force is bounded
  only by round trips; use a long random password), one password and no rotation without a
  restart, the password is an ordinary Python `str` in memory, no client certificates. Not audited.
- **AOF replay resurrects expired keys — fixed in v0.8.0 (`73b5815`)** (see
  *AOF expiry fix*). Pre-existing since 0.4.0, reproduced on `v0.7.0`: commands that keep a key's
  TTL (`INCR`, `SET ... KEEPTTL`, container writes) were replayed against the current clock, so
  `SET n 5 PX 1000`, `INCR n`, restart 5 s later gave a persistent `n = "1"`, and a later write of
  another type could make the AOF unloadable (`WRONGTYPE`). Snapshots and `BGREWRITEAOF` output
  were not affected.
- **Possible flaky Windows test:**
  `tests/test_group_commit.py::test_without_group_commit_every_write_fsyncs` timed out once on
  Windows / Python 3.12 (CI run 45453043077, v0.6.0: `TimeoutError` in `tests/helpers.py`, 1
  failed / 478 passed). It sends 100 writes that each fsync and reads the replies with a 3 s
  socket timeout. It passed in every later run and was never changed; if it fails again, raise the
  timeout for that test or reduce the write count.
- **One data directory, one MiniKV process (not supported otherwise).** There is no
  inter-process lock on the data directory. Two processes using the same `--dir` would interleave
  appends to one AOF, overwrite each other's snapshots, replace the AOF under each other during a
  rewrite (on POSIX the other process keeps writing to the replaced file, so its writes are lost)
  and could race when choosing a backup name while converting an old AOF (the name is checked,
  then written with `os.replace`). Documented in the README; a lock file would be a later
  feature, not part of v0.8.0.
- **Orphan temporary files after a hard kill.** Files are written as
  `.<name>.<random>.tmp` next to the target and moved into place (`.dump.mkv.*.tmp`,
  `.appendonly.aof.*.tmp` from rewrites and conversions, `.appendonly.aof.v1.bak.*.tmp` from
  backups). A normal error removes them; `SIGKILL`, a power loss or a crash of the interpreter
  can leave one behind. They are never loaded and do not affect data, but they are not cleaned up
  automatically and use disk space until removed by hand (safe while MiniKV is stopped).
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
- **Unverified:** anonymous pull access to the GHCR package `minikv`. Publication of all three
  v1.0.0 image tags was verified in the Actions logs. The available GitHub connection does not
  permit querying package visibility. Check *Packages → minikv → Package settings* or perform
  an unauthenticated pull; publication alone does not prove public access.
- CI runs for `v0.5.0` and `v0.6.0` failed, so their `publish` job never ran and no images exist
  for those versions. Causes: the Docker smoke test's exact `TTL 3600` check (both; fixed by
  `ec3c4a7`), a macOS runner that was never acquired (v0.5.0, GitHub capacity) and the Windows
  timeout above (v0.6.0).

## Unfinished work

No planned development or release tasks remain. Optional maintenance checks are not a new
milestone:

1. Confirm anonymous GHCR pull access (not verified by the available connection).
2. CI benchmark results are indicative single runs on shared runners; compare versions only
   with repeated runs on one machine. The v1.0.0 Redis comparison already uses five rounds.
3. Possible additions such as `MEMORY USAGE`, `INFO`, `CONFIG GET/SET` or a data-directory lock
   are explicitly outside the completed roadmap; no implementation is planned.


## Current milestone: v1.0.0 — stable release

Task of 2026-12-02 (maintainer): stabilise, review, compare with Redis, document and publish
the final planned milestone.

**State: COMPLETED.** Stabilisation merged by PR #4 (`0d48b1e`); release commit
`00b82a2` (`chore: release v1.0.0`) merged by PR #5 as `b2675ac`. Version metadata,
CHANGELOG, README, and final release notes were updated. Durability is documented per
failure (killed process vs. power loss; `everysec`'s second is a target, not a bound).
The maintainer pushed the annotated tag and published the stable GitHub Release.
PR, main and tag CI succeeded, including Redis compatibility, Docker, benchmark and
GHCR publication (tag only). No further development phase is planned.


- **Review** (protocol and binary safety, pipelining, connection lifecycle, shutdown, TTL and
  active expiry, memory accounting and eviction, snapshots, AOF replay and rewrite, group commit,
  legacy AOF migration, authentication bypass, TLS verification, protected mode, secret leaks,
  Docker, resource cleanup). Read-only review plus targeted experiments; two real bugs found and
  fixed with regression tests:
  1. `KEYS` glob matching was a backtracking regex: 13 `*` on a 30-character key took 2 s and
     grew polynomially, blocking the event loop (Redis' CVE-2022-36021 class). Now atomic groups,
     O(len × pattern); equivalent to the old translation on 200,000 random cases.
  2. `ReplyParser` re-parsed incomplete arrays from the start after each chunk (client side):
     80,000-key `KEYS *` 1.2 s → 0.16 s, linear now.
  Also verified without finding problems: no password in DEBUG logs on any error path; every
  fsync policy keeps acknowledged writes when the process is killed (new test); wheel installs
  with no dependencies and without test keys; all 10 Mermaid diagrams render (mermaid-cli 11; a
  participant named `Loop` clashed with the `loop` keyword and was renamed).
- **Coverage gaps closed:** killed-process durability (3 tests), public API lock
  (`tests/test_public_api.py`), docs consistency (`tests/test_docs.py`), glob reference and
  pathological patterns, reply-parser chunking, differential `KEYS` cases with many `*`.
- **Observations, documented, not changed:** a UTF-8 BOM in a password file becomes part of the
  password; the `everysec` fsync runs on the event loop (Redis uses a background thread); no lock
  file per data directory; MiniKV's writes without pipelining were faster with AOF `everysec` than
  with persistence off in 4 of 5 benchmark rounds (not profiled; likely reply batching by group
  commit).
- **Benchmark vs. Redis 7.0.15** (`benchmarks/redis_comparison.py`, raw data in
  `benchmarks/results/redis-comparison-2026-12-02.json`; 2-vCPU VM, CPython 3.13, 5 alternating
  rounds, 50 clients, 100,000 requests, 32-byte values): MiniKV reaches 15–26 % of Redis'
  throughput without pipelining and 6–15 % with pipeline 16; p50 ~2 ms vs ~0.2 ms; dataset RSS
  growth 83 vs 32 MiB. Report: `docs/BENCHMARKS.md`.
- **Documentation:** README rewritten (1,094 → about 330 lines); new `docs/ARCHITECTURE.md`,
  `COMMANDS.md`, `COMPATIBILITY.md`, `SECURITY.md`, `BENCHMARKS.md`, `API.md`, and the final
  release notes `docs/releases/v1.0.0.md` (published on GitHub).
- **Tests:** **1,164** (1,163 passed, 1 skipped locally: IPv6) = the 1,120 of v0.9.0 + 44 new.
  Byte-compile, `git diff --check`, version checks and the wheel install pass. The Docker smoke
  test runs only in CI (no Docker daemon in the sandbox; Dockerfile and CLI unchanged).
- **Closure:** tag, GitHub Release and GHCR publication verified. No development phase after
  1.0.0 is planned; new work needs the maintainer's explicit decision.

## v0.9.0 (authentication, protected mode, TLS — released)

Scope agreed with the maintainer on 2026-12-02: `requirepass`-style authentication (`AUTH`,
`HELLO ... AUTH`), protected mode on by default, TLS with the standard `ssl` module, client /
`connect` / `benchmark` / Docker integration. No ACL, multiple users, mTLS or certificate
management.

**State (2026-12-02):** merged to `main` by PR #2 (`7295400`), release PR #3 merged as
`22860ed`; v0.9.0 tag and GHCR published successfully. Details in the CHANGELOG `[0.9.0]`
section and the security documentation.

- **Release preparation:** `.dockerignore` excludes `minikv_password.txt` (a metadata test checks
  both ignore files); the README and the Compose file explain the password file's permissions:
  Compose file secrets are bind mounts that keep the host owner and mode (`uid`/`gid`/`mode` are
  ignored outside Swarm), so on Linux the file is given to the container user's UID with mode
  `440` and the owner's group instead of the earlier `chmod 644` advice, which let every local
  user read it. A file written with a UTF-8 byte order mark keeps the BOM in the password
  (observed; documented, not changed); Windows PowerShell 5.1 `>` writes UTF-16, which the
  server refuses, so the docs use a Python one-liner that works in bash and PowerShell.

- **Redis semantics measured** against Redis 7.0.15 locally (differential tests) and Redis 8.0.5
  in CI: unknown command and arity errors come before `NOAUTH`; a failed `AUTH` keeps an
  authenticated connection authenticated; usernames are case-sensitive; without a password
  `AUTH default x` is `OK`. **Version difference:** `HELLO` without authentication returns
  `...the HELLO <proto> AUTH <user> <pass> option...` in Redis 8 and `...the HELLO AUTH <user>
  <pass> option...` in Redis 7.0; MiniKV uses the Redis 8 text and the differential test accepts
  the 7.0 text only from a Redis 7 server.
- **Deviations (documented in the README):** own `DENIED` wording; no ACL / `CONFIG SET`; TLS on
  the same `--port` instead of `tls-port`; `HELLO 3` still `NOPROTO`.
- **Behaviour changes:** subcommand options are no longer abbreviated (`--password X` used to
  become `--password-file X`); `HELLO 2 AUTH` gives Redis' exact HELLO syntax error; Compose
  binds `127.0.0.1` and needs `minikv_password.txt`; a plain `docker run -p 6380:6380` without a
  password now answers host clients with `DENIED` (protected mode).
- **Bug found and fixed during the work:** server shutdown hung with idle TLS clients (asyncio
  waits for the peer's `close_notify`); connection close is now bounded (2 s, then abort).
- **Performance** (same 2-vCPU sandbox, CPython 3.12, 7 alternating `redis-benchmark` rounds and
  9 `minikv benchmark` rounds; table in the README): 0.9.0 without a password = 0.8.0 within
  noise; password: no measurable cost; TLS: about 10–20 % less throughput, higher p99.
- **Not verified locally:** the Docker smoke test (no Docker daemon in the sandbox; CI runs it),
  the IPv6 loopback test (no IPv6 in the sandbox; runs on CI runners where `::1` exists), and
  Redis 8 differential results (CI only).

## Roadmap

| Version | Scope | Status |
|---------|-------|--------|
| 0.1.0–0.6.0 | Core, expiry, server, persistence, Docker/CI, group commit | ✅ |
| 0.7.0 | Hash, List, Set types; differential tests vs. Redis | ✅ |
| 0.8.0 | Memory limit (`maxmemory`) with LRU/LFU eviction; AOF format v2 | ✅ |
| 0.9.0 | Authentication, protected mode, TLS | ✅ |
| 1.0.0 | Stable API, performance report against Redis (with Mermaid charts), full documentation | ✅ COMPLETED — released 2026-12-02 |
| after 1.0.0 | — | Nothing planned |
