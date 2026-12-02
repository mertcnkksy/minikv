# MiniKV

[![CI](https://github.com/mertcnkksy/minikv/actions/workflows/ci.yml/badge.svg)](https://github.com/mertcnkksy/minikv/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)
![Platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)
![Dependencies](https://img.shields.io/badge/runtime%20dependencies-none-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)

**MiniKV** is a Redis-inspired, in-memory key-value database written in pure Python, with no
runtime dependencies. It speaks the Redis protocol (RESP2), so `redis-cli`, `redis-benchmark` and
`redis-py` work with it unchanged; it persists data with snapshots and an append-only file; and its
replies are checked against a real `redis-server` by differential tests.

It is a **learning and portfolio project**: the goal is to show how a database like Redis works —
event loop, protocol, expiry, eviction, durability, security — in readable, fully typed and
thoroughly tested Python. It is not a drop-in Redis replacement, it is far slower than Redis (see
[benchmarks](docs/BENCHMARKS.md)), and it is not intended for production use.

> **Status:** `v1.0.0` — the stable release and the last planned milestone: a stable public
> API, a measured comparison with Redis and complete documentation, on top of four data types,
> persistence, a memory limit with LRU/LFU eviction, group commit, authentication and TLS. Its
> security features are tested but have not been audited.

## Highlights

- **55 Redis commands** for strings, hashes, lists and sets, expiry, persistence and connections,
  with Redis' replies, error texts, argument-check order and type rules
  ([command reference](docs/COMMANDS.md))
- **Verified against Redis:** differential tests send the same commands, including seeded random
  workloads, to MiniKV and a real `redis-server` and require identical replies — against Redis 7.0
  locally and Redis 8.0 in CI ([compatibility](docs/COMPATIBILITY.md))
- **asyncio server** with pipelining, inline commands, binary-safe values, connection limits,
  protocol safety limits and graceful shutdown on Linux, macOS and Windows
- **Durability:** checksummed snapshots and an append-only file with `always`/`everysec`/`no`
  fsync, background saves and rewrites, crash repair, and **group commit** (one `fsync` shared by
  every write of an event-loop pass)
- **Memory limit** with all eight Redis eviction policies and Redis' sampled LRU/LFU algorithms
- **Security:** `requirepass`-style authentication, protected mode, TLS 1.2+ with the standard
  `ssl` module ([security](docs/SECURITY.md))
- **Deterministic time:** an injectable clock makes expiry testable without `sleep`
- **Ready to run:** non-root Docker image, Compose file, CI on 3 operating systems × 2 Python
  versions, images published to the GitHub Container Registry

## Documentation

| Document | Contents |
|----------|----------|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Layers, request path, persistence, expiry and eviction, group commit — with diagrams |
| [docs/COMMANDS.md](docs/COMMANDS.md) | All 55 commands with arity, flags and replies |
| [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) | How Redis compatibility is tested, deliberate differences, what is missing |
| [docs/SECURITY.md](docs/SECURITY.md) | Authentication, protected mode, TLS, Docker secrets, threat model |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | MiniKV vs. Redis on the same machine: method, results, raw data |
| [docs/API.md](docs/API.md) | Stable public API, CLI and file formats |
| [CHANGELOG.md](CHANGELOG.md) | Release history |

## Quick start

Requires Python 3.12 or newer.

```bash
git clone https://github.com/mertcnkksy/minikv.git
cd minikv
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"            # or: pip install .  (no dependencies at runtime)
```

Start a server (port **6380** by default, so it can run next to a real Redis on 6379) and
connect to it:

```bash
minikv serve --dir data --appendonly           # 127.0.0.1:6380, data in ./data
minikv connect                                 # interactive shell, in another terminal
```

```text
127.0.0.1:6380> SET user:1 "Ada Lovelace"
OK
127.0.0.1:6380> SET session:42 "logged-in" EX 60
OK
127.0.0.1:6380> HSET user:1:profile lang python since 1843
(integer) 2
127.0.0.1:6380> TTL session:42
(integer) 60
127.0.0.1:6380> KEYS *
1) "session:42"
2) "user:1"
3) "user:1:profile"
```

More ways to use the CLI:

```bash
minikv connect GET user:1                      # one command, exit code 1 on error
minikv                                         # shell on an embedded, in-process database
minikv benchmark -n 100000 -c 10 -t set,get    # throughput and latency percentiles
minikv serve --help                            # every option
```

Stop the server with `Ctrl+C` (or `SIGTERM`; on Windows also `Ctrl+Break`): it stops accepting
clients, fsyncs the append-only file, writes a final snapshot when save rules are set, and exits
with code `0` (`1` if data could not be flushed). The next start loads the data back.

### With Redis tools

```bash
redis-cli -p 6380 SET greeting "hello world"
redis-cli -p 6380 GET greeting
printf 'PING\r\n' | nc 127.0.0.1 6380          # inline commands work too
redis-benchmark -p 6380 -t set,get -n 100000
```

```python
import redis

r = redis.Redis(port=6380, protocol=2, decode_responses=True)
r.set("token", "abc123", ex=60)
print(r.get("token"), r.ttl("token"))          # abc123 60
```

MiniKV speaks RESP2; pass `protocol=2` so that recent `redis-py` versions skip the RESP3 handshake.

### As a Python library

```python
from minikv import Database, MiniKVError

db = Database()                                 # embedded: no server, no network
db.execute("SET", "token", "abc123", "EX", "60")
db.execute("LPUSH", "queue", "job-1", "job-2")
print(db.execute("TTL", "token"), db.execute("LRANGE", "queue", "0", "-1"))
# 60 ['job-2', 'job-1']

try:
    db.execute("INCR", "token")
except MiniKVError as exc:
    print(exc)                                  # ERR value is not an integer or out of range
```

```python
from minikv.client import MiniKVClient

with MiniKVClient(port=6380) as client:         # blocking client with pipelining
    client.execute("SET", "a", "1")
    print(client.pipeline([["INCR", "a"], ["GET", "a"], ["BOGUS"]]))
    # [2, '2', ReplyError("unknown command 'BOGUS', ...")]
```

Persistence, a memory limit, an embedded asyncio server and a manual clock are available too; the
[public API](docs/API.md) lists what is stable.

## Docker and Compose

```bash
docker build -t minikv .
python3 -c "import pathlib, secrets; pathlib.Path('minikv_password.txt').write_text(secrets.token_urlsafe(32) + '\n')"
uid=$(docker run --rm --entrypoint id minikv -u)                        # Linux only:
sudo chown "$uid:$(id -g)" minikv_password.txt && sudo chmod 440 minikv_password.txt
docker run -d --name minikv -p 127.0.0.1:6380:6380 -v minikv-data:/data \
    -e MINIKV_PASSWORD_FILE=/run/secrets/minikv_password \
    -v "$PWD/minikv_password.txt:/run/secrets/minikv_password:ro" minikv
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect   # from the host
docker stop minikv                             # graceful: AOF fsynced, final snapshot written
```

Or with Compose, which publishes the port on `127.0.0.1` and reads the password from the Compose
secret `minikv_password.txt` (create it as above, then `docker compose up -d`). Released images are
on the GitHub Container Registry: `docker pull ghcr.io/mertcnkksy/minikv:latest`.

The image runs as an unprivileged user, stores data in the `/data` volume, enables the append-only
file, and has a health check. **Protected mode stays on:** without a password, the container
answers only its own loopback interface, so clients through a published port get a `DENIED`
error — that is why the example sets a password. The password file must be readable by the
container user but by no one else; [SECURITY.md](docs/SECURITY.md#docker-and-compose) explains the
permissions on Linux and Docker Desktop.

## Authentication and TLS

```bash
minikv serve --requirepass-file minikv_password.txt \
    --tls --tls-cert-file server.pem --tls-key-file server.key
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect --tls --tls-ca-file ca.pem
redis-cli -p 6380 --tls --cacert ca.pem --askpass
```

- One password for the `default` user, as with Redis' `requirepass`: `AUTH`, `HELLO ... AUTH`,
  `NOAUTH` and `WRONGPASS` behave as in Redis. Exactly one password source (file, environment or
  option); the password is never logged or persisted.
- Protected mode (default): without a password, only loopback clients are accepted.
- TLS 1.2+ with certificate and host name verification by default and no plaintext fallback.
- No ACL, no client certificates, no rate limiting of `AUTH`. Details:
  [SECURITY.md](docs/SECURITY.md).

## Persistence

| Mechanism | Option | Guarantee |
|-----------|--------|-----------|
| Snapshots (`dump.mkv`) | `--save "3600 1 300 100 60 10000"` (default), `SAVE`, `BGSAVE` | Point in time; writes since the last snapshot are lost in a crash |
| Append-only file | `--appendonly --appendfsync everysec` | If only the MiniKV process dies (crash, `kill -9`): no acknowledged write lost. On power loss or an OS crash: usually about the last second of writes — a target, not a guarantee |
| | `--appendfsync always` | Every acknowledged write is fsynced before the reply (group commit keeps it fast); survives power loss if the disk honours `fsync` |

The append-only file wins at start-up when it exists. Relative expiry is logged as absolute time,
expired keys are logged as `DEL`, and loading never expires anything, so a replay always
reproduces the last state. Files are written atomically and checksummed; a log whose last command
was cut off by a crash is repaired, and corruption elsewhere stops the server instead of losing
data silently. Files of MiniKV 0.7.0 and earlier are analysed and converted with a backup.
What each policy keeps after a killed process versus a power loss, and why `everysec`'s second
is not a hard bound, is spelled out in
[ARCHITECTURE.md](docs/ARCHITECTURE.md#durability-killed-process-versus-power-loss).
[ARCHITECTURE.md](docs/ARCHITECTURE.md#3-persistence-snapshots-append-only-file-and-recovery)
has the details and the file formats.

## Memory management

```bash
minikv serve --maxmemory 100mb --maxmemory-policy allkeys-lru     # a cache: forget old keys
minikv serve --maxmemory 1gb                                      # refuse writes at the limit
```

The limit is checked before every command, as in Redis. Keys are evicted with Redis' sampled
LRU/LFU algorithms (`allkeys-` or `volatile-` × `lru`/`lfu`/`random`, `volatile-ttl`), evictions
are logged to the AOF, and with nothing left to evict, writes get Redis' `OOM` error. Because pure
Python cannot measure one key's memory, the limit applies to an **estimate** of the dataset
(92–100 % of the memory actually allocated for it in tests), not to the process size; see
[ARCHITECTURE.md](docs/ARCHITECTURE.md#what-used-memory-means).

## Architecture

```mermaid
flowchart LR
    C[Clients: redis-cli, redis-py, MiniKVClient] -- RESP2 / TLS --> S["MiniKVServer + ClientConnection (asyncio)"]
    S --> E["Database.execute: auth gate, expiry, memory limit"]
    E --> H["55 command handlers"]
    H --> ST["InMemoryStorage: dict, expiry heap, eviction metadata"]
    E -- writes --> A["AppendOnlyFile (group commit)"]
    P["PersistenceManager: snapshots, rewrites, recovery"] --> A
```

A single asyncio event loop executes one command at a time, as Redis does, so commands are atomic
without locks in the command layer. The protocol layer is pure (no sockets), the clock is
injectable, and dependencies point only downwards: CLI and server → engine → commands → storage →
clock. The [architecture guide](docs/ARCHITECTURE.md) walks through each flow with diagrams.

## Performance

MiniKV (the 0.9.0 server, unchanged in 1.0.0 for these workloads) and Redis 7.0.15 measured on
the same 2-vCPU machine with the same `redis-benchmark` load (50 clients, 32-byte values),
persistence off; medians of 5 alternating rounds:

| Workload | MiniKV | Redis 7.0.15 | MiniKV / Redis |
|----------|-------------:|-------------:|---------------:|
| `SET`, no pipelining | 22,300 req/s (p99 4.4 ms) | 138,900 req/s (p99 0.6 ms) | 16 % |
| `GET`, no pipelining | 24,900 req/s (p99 4.0 ms) | 133,300 req/s (p99 0.7 ms) | 19 % |
| `SET`, pipeline 16 | 71,200 req/s | 854,700 req/s | 8 % |
| `GET`, pipeline 16 | 87,000 req/s | 877,200 req/s | 10 % |
| RSS growth for 103,000 keys / 400,000 values | 83 MiB | 32 MiB | 2.6× |

Across `SET`, `GET`, `INCR`, `HSET`/`HGET`, `LPUSH`/`LPOP` and `SADD`/`SISMEMBER`, with
persistence off, AOF `everysec` and AOF `always`, MiniKV reaches 15–26 % of Redis' throughput
without pipelining and 6–15 % with a pipeline of 16. The numbers are indicative (one shared cloud
VM, run-to-run spread up to ±25 %); [BENCHMARKS.md](docs/BENCHMARKS.md) has the method, all
results, the raw data and the script to reproduce them.

## Testing and CI

```bash
python -m pytest -q                                   # full suite (about 30 s)
python -m pytest -q tests/test_redis_differential.py  # needs redis-server on PATH
bash scripts/docker_smoke_test.sh minikv              # end-to-end test of a built image
```

The suite has **1,164 tests** (1,163 pass locally; one IPv6 test is skipped where the machine has
no IPv6). It includes real-socket and real-process tests (restarts, graceful shutdown, a killed
process that must keep every acknowledged write), crash-recovery tests for truncated and corrupted
files, tests that the password never reaches logs or data files, a check that the documented
public API and command list match the code, and the Redis differential tests (92 tests with Redis
8.0.5 in CI, none skipped).

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs on every pull request and push to
`main`: the test suite on Ubuntu and Windows × Python 3.12 and 3.13 and on macOS 15 (ARM64) with
both Python versions; a Redis compatibility job that installs Redis and fails on any skipped test;
a Docker job that builds the image and runs the smoke test (protected mode, authentication, TLS,
persistence across containers); and a benchmark job. Tags publish the image to the GitHub
Container Registry.

## Known limitations

- **Performance:** a fraction of Redis' throughput, with higher latency ([BENCHMARKS.md](docs/BENCHMARKS.md)).
  Python's GIL means background threads share the CPU with the event loop.
- **Scope:** no replication, cluster, transactions, Pub/Sub, scripting, RESP3, sorted sets,
  `SCAN`, `INFO` or `CONFIG`; one database ([COMPATIBILITY.md](docs/COMPATIBILITY.md)).
- **Memory:** `maxmemory` limits an estimate of the dataset, not the process size. Background
  saves and rewrites copy the dataset (Redis uses `fork()` and copy-on-write), temporarily using
  extra memory; snapshots are read fully into memory when loading; `KEYS` scans every key.
- **Disk failures:** if writing the AOF fails after a command was applied in memory, the client
  gets no success reply (its connection is closed), but the change stays in memory; log and
  memory can differ until the next successful rewrite.
- **Event-loop pauses:** the group-commit `fsync` and the `everysec` fsync run on the event loop,
  so all clients wait while they run (Redis does the `everysec` fsync in a background thread).
- **One process per data directory:** there is no lock file; two processes on one `--dir` would
  overwrite each other's files. A hard kill while writing can leave a `.<file>.<random>.tmp` file,
  which is never loaded and can be deleted while MiniKV is stopped.
- Every expired key adds a `DEL` to the AOF, as in Redis; automatic rewrites compact it.
- Append-only files of MiniKV 0.7.0 and earlier cannot always be restored exactly
  ([details](docs/ARCHITECTURE.md#upgrading-an-append-only-file-of-minikv-070-or-earlier)).
- **Security:** one password, no ACL, no `AUTH` rate limiting, no client certificates; not audited
  ([SECURITY.md](docs/SECURITY.md#known-limitations)).

## Roadmap

| Version | Scope |
|---------|-------|
| 0.1.0 | ✅ Core engine, CLI, tests |
| 0.2.0 | ✅ Key expiry: `EXPIRE`, `TTL`, `SET ... EX`, active expiration |
| 0.3.0 | ✅ TCP server speaking RESP2, compatible with `redis-cli` |
| 0.4.0 | ✅ Persistence: snapshots and append-only file |
| 0.5.0 | ✅ Docker image, CI pipeline, benchmarks |
| 0.6.0 | ✅ Group commit for the append-only file |
| 0.7.0 | ✅ Hash, List and Set data types, differential tests vs. Redis |
| 0.8.0 | ✅ Memory limit (`maxmemory`) with LRU/LFU eviction; AOF v2 |
| 0.9.0 | ✅ Authentication, protected mode and TLS |
| 1.0.0 | ✅ Stable API, performance report against Redis, full documentation |

## Contributing

Read [`AGENTS.md`](AGENTS.md) for the project's conventions (they apply to people and AI
assistants alike), add tests for every change, and make sure `python -m pytest -q` passes before
opening a pull request.

## License

MiniKV is released under the [MIT License](LICENSE).
