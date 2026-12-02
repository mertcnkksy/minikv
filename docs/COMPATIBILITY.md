# Redis Compatibility

MiniKV aims to behave like Redis for the [55 commands it implements](COMMANDS.md): the same
replies, the same error texts, the same order of argument checks and the same type rules. It is
**not** a complete Redis: most of Redis' command set and features are missing on purpose (see
[What MiniKV does not have](#what-minikv-does-not-have)).

## How compatibility is verified

| Check | What it does | Where it runs |
|-------|--------------|---------------|
| Differential tests (`tests/test_redis_differential.py`) | Start a real `redis-server`, send every case to it and to MiniKV, and require identical replies: values, integers, nils, arrays and exact error messages | Locally against Redis 7.0.15; in CI against the runner's Redis (8.0.5 for v0.9.0 and v1.0.0) |
| Client compatibility (`tests/test_redis_compat.py`) | `redis-py` and `redis-cli` against MiniKV: data types, binary values, passwords, TLS | Locally (redis-py 8.2.0) and in CI |
| Manual and benchmark use | `redis-benchmark` drives the comparison in [BENCHMARKS.md](BENCHMARKS.md) | Benchmarks |

The CI compatibility job installs Redis and **fails if any of these tests is skipped**. For
v1.0.0 it ran 92 tests, all passed. The differential cases cover:

- hand-written edge cases for strings, hashes, lists, sets, expiry, `KEYS`, `TYPE`, `OBJECT`
  and unknown commands, including argument errors and `WRONGTYPE`;
- 5 seeded random workloads of 400 commands that mix all types on four keys;
- 63 key-access cases: whether each command counts as an access for LRU/LFU, checked with
  `OBJECT FREQ` against Redis under `allkeys-lfu`;
- `OOM` replies (which commands are refused at the memory limit) under `noeviction` and the four
  `volatile-*` policies when no key can be evicted;
- authentication: `AUTH`/`HELLO ... AUTH`, `NOAUTH` ordering, pipelined authentication, failed
  `AUTH` after success, `SETNAME` validation, and the no-password replies;
- protected mode: the outcome (`DENIED`, `NOAUTH` or a normal reply) for a client on a real
  non-loopback address.

During development of 0.7.0, 100,000 random commands gave identical replies against Redis 7.0.

## Deliberate differences

| Area | Redis | MiniKV | Why |
|------|-------|--------|-----|
| Order of `KEYS`, `SMEMBERS`, `SINTER`, `SUNION`, `SDIFF` | Undefined | Sorted | Deterministic output for tests and humans; the differential tests compare these replies as sets |
| Protocol | RESP2 and RESP3 | RESP2 only; `HELLO 3` gets `NOPROTO` | Scope |
| `FLUSHDB ASYNC` | Frees memory in the background | Accepted, flushes synchronously | No background freeing in a single Python process |
| `OBJECT` | `ENCODING`, `REFCOUNT`, `FREQ`, `IDLETIME`, `HELP` | `FREQ`, `IDLETIME`, `HELP` | MiniKV has no Redis encodings |
| Memory limit | Counts allocator usage | Counts an estimate of the dataset (see [ARCHITECTURE.md](ARCHITECTURE.md#what-used-memory-means)) | Pure Python cannot measure per-key memory cheaply |
| LFU decay clock | 16-bit minutes, wraps after ~45 days | Does not wrap | Simpler, never wrong |
| `DENIED` message (protected mode) | Suggests `CONFIG SET` | Names MiniKV's options | MiniKV has no `CONFIG`; the outcome is the same |
| TLS | Separate `tls-port` | `--tls` switches the one port to TLS | Scope |
| Persistence files | RDB and multi-part AOF | MiniKV's own snapshot (`dump.mkv`) and AOF with a `MINIKV-AOF 2` header | Not interchangeable with Redis files |
| Databases | 16, `SELECT` | One database | Scope |
| Configuration at runtime | `CONFIG GET/SET`, `INFO` | Command-line options only | Scope |

`redis-benchmark` and `redis-cli` send `CONFIG GET` at start-up; MiniKV answers with an
unknown-command error, which both tools tolerate.

## Differences between Redis versions

One reply differs between Redis 7.0 and Redis 8: the `NOAUTH` error of `HELLO` on an
unauthenticated connection. Redis 8 says `...the HELLO <proto> AUTH <user> <pass> option...`,
Redis 7.0 `...the HELLO AUTH <user> <pass> option...`. MiniKV returns the Redis 8 text; the
differential test accepts the 7.0 text only from a Redis 7 server. Everything else tested gives
identical replies on both versions.

## Glob matching

`KEYS` translates Redis glob patterns into Python regular expressions. The syntax and results match
Redis (`*`, `?`, character classes with ranges and negation, `\` escapes, an unterminated `[`
taken literally). Matching takes at most O(key length × pattern length): before 1.0, a pattern with
many `*` could take seconds to hours per key, the problem Redis fixed in 7.0.10 as
CVE-2022-36021. Differential tests compare such patterns with Redis.

## What MiniKV does not have

Replication, cluster, Pub/Sub, transactions (`MULTI`/`EXEC`/`WATCH`), Lua scripting and
functions, streams, sorted sets, bitmaps, HyperLogLog, geo commands, `SCAN` and its relatives,
`CLIENT`, `INFO`, `CONFIG`, `MEMORY`, `ACL` and multiple users, keyspace notifications, blocking
list commands, and RESP3. These are out of scope for the project; a client that sends one of
these commands gets Redis' unknown-command error.
