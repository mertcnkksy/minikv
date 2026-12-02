# MiniKV

[![CI](https://github.com/mertcnkksy/minikv/actions/workflows/ci.yml/badge.svg)](https://github.com/mertcnkksy/minikv/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)
![Platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)
![Dependencies](https://img.shields.io/badge/runtime%20dependencies-none-brightgreen)

**MiniKV** is a lightweight, Redis-inspired key-value database written in pure Python 3.12.
It speaks the Redis protocol (RESP2), so `redis-cli`, `redis-benchmark`, and Redis client libraries
can talk to it directly, and it persists data to disk with snapshots and an append-only file. It is built as a learning-oriented yet production-minded project: a small
core with clean module boundaries, full type hints, and a thorough test suite.

> **Status:** `v0.9.0` — password authentication, protected mode and TLS, on top of the memory
> limit with LRU/LFU eviction and the versioned append-only file of 0.8.0. A learning project;
> its security features are tested but not audited, and it is not intended for production use.

## Features

- **Four data types** — strings, hashes, lists and sets — with 50+ Redis commands, `WRONGTYPE`
  errors, and Redis' rule that emptied hashes, lists and sets disappear
- **Verified against real Redis:** differential tests send the same commands (including 2,000
  random ones per run) to a real `redis-server` and MiniKV and require identical replies; they pass
  against Redis 7.0 and Redis 8.0
- **Redis-compatible TCP server** built on `asyncio`, speaking RESP2 with pipelining support
- **Durable storage:** checksummed binary snapshots and an append-only file (AOF) with
  `always` / `everysec` / `no` fsync policies, background saves, and background AOF compaction
- **Memory limit with eviction:** `--maxmemory` with all eight Redis policies (`noeviction`,
  `allkeys-`/`volatile-` × `lru`/`lfu`/`random`, `volatile-ttl`), Redis' sampled LRU/LFU
  algorithms, `OOM` errors, and evictions logged to the AOF
- **Group commit:** with `appendfsync always`, all writes executed in one event-loop pass share a
  single `fsync`, and replies are sent only after it — up to 11× faster with the same guarantee
- **Works with official Redis tooling:** `redis-cli`, `redis-benchmark`, `redis-py`, and plain `telnet`/`nc`
- **Binary-safe values** over the network
- **Key expiry (TTL)** with Redis 7 semantics, lazy + active expiration, and a background expiry cycle
- **Conditional writes** with `SET ... NX | XX` and `EXPIRE ... NX | XX | GT | LT`
- **Three ways to use it:** embedded shell, network server + client shell, or as a Python library
- **Crash safety:** atomic file replacement, CRC-32 checksums, and automatic repair of an AOF
  whose last command was cut off by a crash
- **Access control for a learning project:** password authentication (`AUTH`, `HELLO ... AUTH`)
  with constant-time comparison, Redis-style protected mode (no password → loopback clients
  only), and TLS 1.2+ with the standard `ssl` module
- **Graceful shutdown** on `SIGINT`/`SIGTERM`, connection limits, and protocol-level safety limits
- **Deterministic time** via an injectable clock, making expiry fully testable without `sleep`
- **Ready to ship:** multi-stage Docker image (non-root, health check, graceful `docker stop`),
  Docker Compose file, and a CI pipeline testing Linux, macOS and Windows on Python 3.12 and 3.13
- **Built-in benchmark tool** (`minikv benchmark`) and a script comparing persistence modes
- **Zero runtime dependencies** — standard library only

## Requirements

- Python **3.12** or newer

## Installation

```bash
git clone https://github.com/mertcnkksy/minikv.git
cd minikv
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Quick Start

### With Docker

```bash
docker build -t minikv .
python3 -c "import pathlib, secrets; pathlib.Path('minikv_password.txt').write_text(secrets.token_urlsafe(32) + '\n')"
# Linux: let the container's user read the file, but not other local users (see below)
uid=$(docker run --rm --entrypoint id minikv -u)
sudo chown "$uid:$(id -g)" minikv_password.txt && sudo chmod 440 minikv_password.txt
docker run -d --name minikv -p 127.0.0.1:6380:6380 -v minikv-data:/data \
    -e MINIKV_PASSWORD_FILE=/run/secrets/minikv_password \
    -v "$PWD/minikv_password.txt:/run/secrets/minikv_password:ro" minikv
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect   # from the host
docker exec -it minikv minikv connect          # interactive shell inside the container
docker stop minikv                             # graceful: AOF fsynced, final snapshot written
```

The container listens on all of its interfaces, but **protected mode** stays on: without a
password it answers only clients on its own loopback interface (such as the health check), and
a client coming through a published port gets a `DENIED` error. That is why the example sets a
password; see [Security](#security). `-p 127.0.0.1:6380:6380` publishes the port only on the
host's loopback interface. Publish it on other addresses only with a password and TLS.

Or with Docker Compose, which does the same (port on `127.0.0.1`, password from the Compose
secret `minikv_password.txt`, which `.gitignore` keeps out of Git):

```bash
python3 -c "import pathlib, secrets; pathlib.Path('minikv_password.txt').write_text(secrets.token_urlsafe(32) + '\n')"
docker compose build
uid=$(docker compose run --rm --no-deps --entrypoint id minikv -u)       # Linux only
sudo chown "$uid:$(id -g)" minikv_password.txt && sudo chmod 440 minikv_password.txt
docker compose up -d
docker compose down          # data stays in the minikv-data volume
```

**Password file.** Write it with the command above, which works in bash and PowerShell (use
`python` on Windows): one line, UTF-8 without a byte order mark. Shell redirection in Windows
PowerShell 5.1 (`> file`) writes UTF-16, which the server refuses, and some editors add a byte
order mark, which would become part of the password. `.gitignore` and `.dockerignore` keep the
file out of Git and out of the image's build context. A Compose file secret, like the `-v` mount,
is a bind mount: the file keeps its host owner and mode inside the container (Compose ignores
`uid`, `gid` and `mode` for file secrets outside Swarm). The server runs as the unprivileged
`minikv` user, whose numeric ID the `id -u` command prints, so on Linux the commands above make
that user the owner, give your group read access for `minikv connect`, and leave other local
users without access (`440`). Avoid `chmod 644`, which lets every local user read the password.
On Docker Desktop (Windows, macOS) files are shared without Unix owners; keep the file in your
own user folder, where your account's permissions protect it.

The image runs as an unprivileged `minikv` user, stores data in the `/data` volume, enables the
append-only file by default, and reports its health with `minikv connect PING`, which reads the
same `MINIKV_PASSWORD*` and `MINIKV_TLS*` variables as the server. Arguments after the image name
replace the default server options:

```bash
docker run -d -p 127.0.0.1:6380:6380 -e MINIKV_PASSWORD_FILE=... minikv --appendfsync always
docker run -d minikv --save ""     # purely in memory, reachable only with docker exec
```

Tagged releases are published to the GitHub Container Registry by CI:
`docker pull ghcr.io/mertcnkksy/minikv:latest`.

### From source

#### 1. Run the server

```bash
minikv serve --dir data --appendonly     # listens on 127.0.0.1:6380, data in ./data
```

```text
2026-11-24 10:00:00,000 INFO    minikv.server: MiniKV 0.4.0 ready to accept connections on 127.0.0.1:6380
```

MiniKV uses port **6380** by default so it can run next to a real Redis on 6379. Stop it with
`Ctrl+C`; on the next start your data is loaded back (see [Persistence](#persistence)).

#### Stopping the server safely

On shutdown MiniKV stops accepting clients, closes connections, fsyncs the append-only file and,
when save rules are configured, writes a final snapshot. It then exits with code `0` (or `1` if data
could not be flushed). These requests trigger a graceful shutdown:

| Platform      | Graceful shutdown                                                              |
|---------------|--------------------------------------------------------------------------------|
| Linux / macOS | `Ctrl+C` (`SIGINT`), `kill <pid>` / systemd / Docker (`SIGTERM`)               |
| Windows       | `Ctrl+C` (`SIGINT`), `Ctrl+Break` or closing the console window (`SIGBREAK`), `CTRL_BREAK_EVENT` sent to the server's process group |

On Windows, *forceful* termination — Task Manager, `taskkill /F`, `Stop-Process`, or
`Popen.terminate()` / `send_signal(SIGTERM)` from Python — calls `TerminateProcess`, which no program
can intercept. To stop a MiniKV process started from Python on Windows, start it with
`creationflags=subprocess.CREATE_NEW_PROCESS_GROUP` and send `signal.CTRL_BREAK_EVENT`. With the
append-only file enabled, even a forceful kill loses at most the writes not yet fsynced
(about one second with `everysec`).

#### 2. Connect with the built-in client

```bash
minikv connect
```

```text
Connected to MiniKV at 127.0.0.1:6380. Type HELP for commands, QUIT to exit.
127.0.0.1:6380> SET user:1 "Ada Lovelace"
OK
127.0.0.1:6380> SET session:42 "logged-in" EX 60
OK
127.0.0.1:6380> TTL session:42
(integer) 60
127.0.0.1:6380> KEYS *
1) "session:42"
2) "user:1"
127.0.0.1:6380> QUIT
Bye!
```

Run a single command and exit (useful in scripts; the exit code is `1` on errors):

```bash
minikv connect GET user:1
```

#### 3. …or use any Redis tool

```bash
redis-cli -p 6380 SET greeting "hello world"
redis-cli -p 6380 GET greeting
printf 'PING\r\n' | nc 127.0.0.1 6380        # inline commands work too
```

```python
import redis

r = redis.Redis(port=6380, protocol=2, decode_responses=True)
r.set("token", "abc123", ex=60)
print(r.get("token"), r.ttl("token"))        # abc123 60
```

> MiniKV speaks RESP2. Recent `redis-py` versions try RESP3 first and fall back automatically,
> printing a notice; pass `protocol=2` to skip the negotiation.

#### Embedded mode

Without a server, `minikv` starts a shell on an in-process database (data lives only in that process):

```bash
minikv
```

### CLI reference

| Command                         | Description                                         |
|---------------------------------|-----------------------------------------------------|
| `minikv`                        | Interactive shell on an embedded database           |
| `minikv serve [options]`        | Run the TCP server                                  |
| `minikv connect [options] [cmd]`| Shell connected to a server, or run one command     |
| `minikv benchmark [options]`    | Measure throughput and latency of a server          |
| `minikv --version`              | Print the version                                   |

`serve` options:

| Option               | Default                    | Description                                         |
|----------------------|----------------------------|-----------------------------------------------------|
| `--host`             | `127.0.0.1`                | Interface to bind; `0.0.0.0` accepts remote clients |
| `-p`, `--port`       | `6380`                     | TCP port                                            |
| `--max-clients`      | `10000`                    | Maximum simultaneous connections                    |
| `--log-level`        | `INFO`                     | `DEBUG`, `INFO`, `WARNING` or `ERROR`               |
| `--dir`              | current directory          | Directory for data files (created if missing)       |
| `--save RULES`       | `"3600 1 300 100 60 10000"`| Snapshot rules as `<seconds> <changes>` pairs; `""` disables |
| `--dbfilename`       | `dump.mkv`                 | Snapshot file name                                  |
| `--appendonly`       | off                        | Log every write to the append-only file             |
| `--appendfilename`   | `appendonly.aof`           | Append-only file name                               |
| `--appendfsync`      | `everysec`                 | `always`, `everysec` or `no`                        |
| `--aof-legacy-replay`| `strict`                   | For an AOF of MiniKV 0.7.0 or earlier: `strict`, `assume-alive` or `previous` (see [Upgrading from 0.7.0](#upgrading-from-070)) |
| `--maxmemory SIZE`   | `0` (no limit)             | Memory limit, e.g. `100mb`, `1gb` (see [Memory Limit](#memory-limit-and-eviction)) |
| `--maxmemory-policy` | `noeviction`               | Eviction policy at the limit                        |
| `--maxmemory-samples`| `5`                        | Keys sampled per eviction (1–64)                    |
| `--lfu-log-factor`   | `10`                       | How slowly LFU counters grow                        |
| `--lfu-decay-time`   | `1`                        | Minutes per LFU counter decrement; `0` disables decay |

| `--requirepass-file FILE` | none                  | Require clients to authenticate with the password in `FILE` (its only line) |
| `--requirepass PASSWORD` | none                   | The same, on the command line (visible in the process list; prefer the file) |
| `--protected-mode`   | `yes`                      | `yes`: without a password, only loopback clients are accepted |
| `--tls`              | off                        | Accept only TLS connections (TLS 1.2 or later)      |
| `--tls-cert-file`, `--tls-key-file` | none        | PEM certificate chain and unencrypted private key for `--tls` |

`connect` options: `--host`, `-p/--port`, `--no-banner`, and the client security options
`--askpass`, `--password-file FILE`, `--tls`, `--tls-ca-file FILE`, `--tls-server-name NAME`.
`benchmark` takes the same security options; see [Performance](#performance).
Environment variables (one password source only; see [Security](#security)): `MINIKV_PASSWORD`,
`MINIKV_PASSWORD_FILE`, `MINIKV_TLS=yes`, `MINIKV_TLS_CERT_FILE`, `MINIKV_TLS_KEY_FILE` (server),
`MINIKV_TLS_CA_FILE`, `MINIKV_TLS_SERVER_NAME` (clients). Options are not abbreviated: a mistyped
option is an error rather than a guess.

## Commands

### Strings and keys

| Command                   | Description                                                | Reply                    |
|---------------------------|------------------------------------------------------------|--------------------------|
| `SET key value [options]` | Store a string value (see options below)                   | `OK`, or `(nil)` if an `NX`/`XX` condition fails |
| `GET key`                 | Retrieve the value of a key                                | The value or `(nil)`     |
| `DEL key [key ...]`       | Delete one or more keys                                    | Number of keys removed   |
| `EXISTS key [key ...]`    | Count existing keys (repeated keys are counted repeatedly) | Number of existing keys  |
| `KEYS pattern`            | List keys matching a glob pattern                          | Sorted list of keys      |
| `TYPE key`                | Type of the value: `string`, `hash`, `list`, `set`, `none`  | Status reply             |
| `INCR key` / `DECR key`   | Add / subtract one to an integer string (missing = 0)      | New value                |
| `INCRBY key n` / `DECRBY key n` | Add / subtract `n`                                   | New value                |

`SET` options: `EX seconds`, `PX milliseconds`, `EXAT unix-seconds`, `PXAT unix-ms`, `KEEPTTL`,
`NX` (only if the key does not exist), `XX` (only if it exists). A plain `SET` removes any existing
expiry, exactly like Redis.

`INCR` and friends keep the key's expiry, and fail with `ERR value is not an integer or out of range`
or `ERR increment or decrement would overflow` like Redis.

### Hashes

| Command                               | Description                                  | Reply |
|---------------------------------------|----------------------------------------------|-------|
| `HSET key field value [field value ...]` | Set fields                                | Number of new fields |
| `HGET key field`                      | Value of a field                             | Value or `(nil)` |
| `HMGET key field [field ...]`         | Values of several fields                     | List, `(nil)` for missing |
| `HDEL key field [field ...]`          | Delete fields                                | Number removed |
| `HGETALL key`                         | All fields and values, flattened             | `[f1, v1, f2, v2, ...]` |
| `HKEYS key` / `HVALS key`             | All fields / all values                      | List |
| `HEXISTS key field` / `HLEN key`      | Field exists / number of fields              | Integer |
| `HINCRBY key field increment`         | Add to an integer field                      | New value |

### Lists

| Command                               | Description                                  | Reply |
|---------------------------------------|----------------------------------------------|-------|
| `LPUSH key element [element ...]`     | Insert at the head (`LPUSH k a b` → `b a`)   | New length |
| `RPUSH key element [element ...]`     | Insert at the tail                           | New length |
| `LPOP key [count]` / `RPOP key [count]` | Remove from the head / tail                | Element, list, or `(nil)` |
| `LRANGE key start stop`               | Inclusive range; negative indexes count from the end | List |
| `LINDEX key index`                    | Element at an index                          | Element or `(nil)` |
| `LLEN key`                            | Length                                       | Integer |

### Sets

| Command                               | Description                                  | Reply |
|---------------------------------------|----------------------------------------------|-------|
| `SADD key member [member ...]`        | Add members                                  | Number added |
| `SREM key member [member ...]`        | Remove members                               | Number removed |
| `SMEMBERS key`                        | All members                                  | Sorted list |
| `SISMEMBER key member` / `SCARD key`  | Membership / size                            | Integer |
| `SINTER` / `SUNION` / `SDIFF key [key ...]` | Intersection / union / difference (missing keys are empty sets) | Sorted list |

Rules shared by all types, all matching Redis:

- A command on a key of another type fails with
  `WRONGTYPE Operation against a key holding the wrong kind of value`. `SET` overwrites any type.
- A hash, list or set is created by its first write and **deleted when it becomes empty**.
- `DEL`, `EXISTS`, `KEYS`, `TYPE`, `EXPIRE`, `TTL` and `PERSIST` work on every type, and changing a
  container keeps its expiry.
- Redis returns set members in no particular order; MiniKV sorts them, like `KEYS`.

### Expiry

| Command                               | Description                                    | Reply |
|---------------------------------------|------------------------------------------------|-------|
| `EXPIRE key seconds [NX\|XX\|GT\|LT]`  | Set a time to live in seconds                  | `1` if set, `0` otherwise |
| `PEXPIRE key ms [NX\|XX\|GT\|LT]`      | Set a time to live in milliseconds             | `1` / `0` |
| `EXPIREAT key unix-seconds [flags]`   | Expire at an absolute Unix time (seconds)      | `1` / `0` |
| `PEXPIREAT key unix-ms [flags]`       | Expire at an absolute Unix time (milliseconds) | `1` / `0` |
| `TTL key` / `PTTL key`                | Remaining lifetime in seconds / milliseconds   | Value, `-1`, or `-2` |
| `EXPIRETIME key` / `PEXPIRETIME key`  | Absolute expiry as a Unix time                 | Timestamp, `-1`, or `-2` |
| `PERSIST key`                         | Remove the key's expiry                        | `1` if removed, `0` otherwise |

`-2` means the key does not exist; `-1` means it exists without an expiry. Flags: `NX` (only if no
expiry), `XX` (only if an expiry exists), `GT`/`LT` (only if the new expiry is later/earlier; a key
without expiry counts as infinite). A zero or negative `EXPIRE` deletes the key.

### Key introspection

| Command               | Description                                                   | Reply                 |
|-----------------------|---------------------------------------------------------------|-----------------------|
| `OBJECT FREQ key`     | LFU access counter (only under an `*-lfu` policy)              | Integer or `(nil)`    |
| `OBJECT IDLETIME key` | Seconds since the key was last accessed (not under `*-lfu`)    | Integer or `(nil)`    |
| `OBJECT HELP`         | List the supported subcommands                                | Array of lines        |

`OBJECT ENCODING` and `OBJECT REFCOUNT` are not implemented (MiniKV has no Redis encodings).

### Server and connection

| Command                 | Description                                              | Reply             |
|-------------------------|----------------------------------------------------------|-------------------|
| `PING [message]`        | Health check; echoes `message` if given                  | `PONG` or message |
| `ECHO message`          | Return the message                                       | The message       |
| `DBSIZE`                | Number of live keys                                      | Integer           |
| `FLUSHDB [ASYNC\|SYNC]`  | Delete every key                                         | `OK`              |
| `HELLO [protover [AUTH username password] [SETNAME name]]` | Protocol handshake, optionally authenticating; only version `2` is supported | Server info, or `NOPROTO` error |
| `AUTH [username] password` | Authenticate the connection (username: `default`)     | `OK`, or `WRONGPASS` error |
| `QUIT`                  | Close the connection                                     | `OK`              |

### Persistence

| Command        | Description                                              | Reply                     |
|----------------|----------------------------------------------------------|---------------------------|
| `SAVE`         | Write a snapshot synchronously                           | `OK`                      |
| `BGSAVE`       | Write a snapshot in the background                       | `Background saving started` |
| `BGREWRITEAOF` | Compact the append-only file in the background           | `Background append only file rewriting started` |
| `LASTSAVE`     | Unix time of the last successful snapshot                | Integer                   |

These commands return `ERR persistence is not configured` on a pure in-memory database
(for example the embedded shell).

Shell-only: `HELP [command]`, `EXIT`. Command names and options are case-insensitive; keys and
values are case-sensitive. Unlike Redis, `KEYS` returns results sorted.

## Persistence

MiniKV offers the same two durability mechanisms as Redis, and they can be combined.

**Snapshots** store the whole dataset in `dump.mkv` at a point in time. They are written
automatically according to the `--save` rules (for example, `"300 100"` means "if at least 100 keys
changed and 300 seconds passed"), on `SAVE`/`BGSAVE`, and on shutdown. They are compact and fast to
load, but writes since the last snapshot are lost if the process crashes.

**The append-only file** (`--appendonly`) records every write in `appendonly.aof`, in the same RESP
format clients use, so you can read it with any text editor. With the default `everysec` policy at
most about one second of writes can be lost on a power failure; a crash of the MiniKV process alone
never loses an acknowledged write.

| `--appendfsync` | Durability                                  | `SET`, no pipeline* | `SET`, pipeline 16* |
|-----------------|---------------------------------------------|--------------------:|--------------------:|
| (AOF off)       | Snapshots only                              | ~34,000 req/s       | ~81,000 req/s       |
| `no`            | The OS decides when to flush                | —                   | —                   |
| `everysec`      | At most ~1 s of writes lost on power loss   | ~25,000 req/s       | ~63,000 req/s       |
| `always`        | Every write is on disk before the reply     | ~17,000 req/s       | ~55,000 req/s       |

\* MiniKV 0.6.0, `redis-benchmark -t set -n 20000 -c 20`, best of three runs, in a small container
whose `fsync` takes ~0.15 ms; indicative only. See [Group commit](#group-commit) for the effect of
batching on `always`.

On startup the AOF is loaded when it is enabled and exists, because it is the more complete
record; otherwise the snapshot is used. Turning AOF on for an existing snapshot-only dataset is
safe: the log is first created from the loaded data.

### How it works

- **Only real changes are logged.** The storage keeps a *dirty counter* of modifications; a command
  is logged only if it changed the counter. Reads, failed `SET ... NX`, or `DEL` of a missing key
  never touch the log.
- **Time-independent log entries.** Relative expiry is rewritten to absolute time before logging:
  `SET k v EX 60` becomes `SET k v PXAT <unix-ms>` and `EXPIRE k 60` becomes `PEXPIREAT k <unix-ms>`.
- **Expired keys are logged, and loading never expires anything** (since 0.8.0, as in Redis). When a
  key expires, whether a command finds it (lazy expiry) or the periodic purge removes it (active
  expiry), a `DEL` is logged before anything a later command logs. While the AOF is replayed,
  keys do not expire and an `EXPIRE` whose time has passed sets the expiry instead of deleting the
  key, so every replayed command sees the key exactly as it did when it first ran. Keys past their
  expiry are removed when loading ends, before clients are accepted, and logged as `DEL` too.
  Replaying the log a week later therefore reproduces exactly the dataset of the last run.
- **Ordered logging.** Executing a command and logging it happen under one lock, so the log order
  always matches the execution order.
- **Group commit.** The server shares one flush (and, under `always`, one `fsync`) among all writes
  executed in an event-loop pass and holds every reply until it completes. See below.
- **Point-in-time background jobs.** `BGSAVE` and `BGREWRITEAOF` copy the dataset under the lock
  (strings are shared because they are immutable; hashes, lists and sets are copied element by
  element) and write it from a background thread, so clients keep being served.
- **Rewrite hand-over.** While the compacted AOF is written, new writes go to both the old log and
  an in-memory buffer. When the copy is complete, the buffer is appended and the new file atomically
  replaces the old one — no write is lost.
- **Atomic, verified files.** Files are written to a temporary file, `fsync`-ed and moved into place
  with `os.replace`. Snapshots end with a record count and a CRC-32 checksum and are rejected if
  corrupted. If the last AOF command was cut off by a crash, it is dropped and the file is truncated
  to the last complete command (like Redis' `aof-load-truncated yes`); corruption elsewhere stops the
  server instead of silently losing data.
- **Versioned AOF.** Since 0.8.0 the log starts with the header command `MINIKV-AOF 2`. A file
  with a newer version is refused, MiniKV never appends to a file of another version, and a file
  without the header was written by MiniKV 0.7.0 or earlier (see below). MiniKV 0.7.0 cannot read
  the new format (it stops with `unknown command 'MINIKV-AOF'`), so downgrading needs a snapshot
  or a backup.

### Upgrading from 0.7.0

MiniKV 0.4.0–0.7.0 did not log a `DEL` when a key expired and replayed the AOF against the current
clock. After a restart, a key whose TTL had passed could come back **without a TTL** (`SET n 5 PX
1000`, `INCR n`, restart later: `n` was `"1"` instead of gone), and a later write of another type
could make the file impossible to load (`WRONGTYPE`). The data in memory was always right; only the
restart was wrong.

**Recommended:** while the old server is still running, run `BGREWRITEAOF`, wait until the log says
the rewrite finished, then stop it and start 0.8.0. A rewritten log holds only the current dataset,
so it always converts exactly. (Restarting the *old* version first would not help: its replay is
the bug.)

Otherwise 0.8.0 analyses the old file when it loads it. Only commands that create a key if it is
missing (`INCR`/`DECR`/`INCRBY`/`DECRBY`, `HSET`, `HINCRBY`, `LPUSH`, `RPUSH`, `SADD`,
`SET ... KEEPTTL`) on a key whose expiry has passed by the time of the upgrade are affected, because
the old file does not say whether they ran before or after that expiry. MiniKV decides them from
what the file does guarantee — a later `PEXPIREAT` to a time before that expiry, a later
`LPOP`/`HDEL`/... on another such key, a command that would fail unless the key had expired — and
a key needs no decision when a later `SET`, `DEL` or `FLUSHDB` replaced it, or a later,
already-passed expiry removed it anyway. Then:

- **The file can be restored exactly** (no affected command, or all decided): it is loaded, kept as
  `appendonly.aof.v1.bak` (`.v1.1.bak`, … if that exists) and replaced by a log in the new format
  before the first write. Nothing else changes.
- **It cannot** — some key's value depends on a command that could have run on either side of its
  expiry. With the default `--aof-legacy-replay strict` the server **refuses to start**, names the
  keys and changes no file. Choose explicitly, preferably on a copy of the data directory first:
  - `--aof-legacy-replay assume-alive`: apply those commands to the key as it was (what Redis would
    have logged if they ran before the expiry); keys past their expiry are then removed. Right for
    keys written shortly after their TTL was set, wrong for a key re-created after it expired.
  - `--aof-legacy-replay previous`: replay the whole file against the current clock, as 0.7.0 did
    (affected keys come back without a TTL; can still fail with `WRONGTYPE`).

  The original file is kept as the `.v1.bak` backup in both cases.

How the conversion protects the old file: it is converted only if it is byte for byte the file
that was loaded; it is first copied to a new backup (an existing backup is never overwritten),
which is fsynced and read back and compared with the original; only then is the new file written
to a temporary file, fsynced and moved over the original with an atomic rename. If any step fails,
or the process stops before the rename, the original stays in place and the next start converts it
again with a further backup (`.v1.1.bak`, ...). On Windows a directory cannot be fsynced, so the
rename itself relies on NTFS journaling.

Limits of what can be recovered: the old format lost the time at which each command ran, so for a
key that is reported as undetermined, no loader can know its true value. MiniKV aims to restore
every other key with exactly the value the old server had. This was **checked by fuzzing, not
proven formally**: 15,000 random old-format files (byte-identical to what 0.7.0 writes) never had a
key restored with a wrong value without a warning; an unforeseen command pattern could still
defeat the analysis, which is why the original is always kept. With Docker, add the option after
the image name, e.g. `docker run ... minikv --appendonly --aof-legacy-replay assume-alive`. With
Docker Compose, add it to `command:` in `docker-compose.yml`; because the service uses
`restart: unless-stopped`, a refused start shows up as a restarting container, so check
`docker compose logs minikv` after upgrading.

### Group commit

With `appendfsync always` an acknowledged write must already be on disk. Syncing after each command
costs one `fsync` per write, so neither pipelining nor concurrent clients help. Since v0.6.0 the
server works like Redis instead:

1. Each connection executes all commands that arrived in one read; the AOF only buffers them.
2. The first connection with pending writes schedules a single commit with `loop.call_soon`. Every
   connection served before that callback runs joins it — including other clients.
3. The commit flushes the buffer and fsyncs once; only then are all held replies sent.

```text
client A ── SET ─┐                                  ┌─▶ +OK
client B ── SET ─┼─▶ execute ─▶ buffer ─▶ 1 fsync ─┼─▶ +OK
client C ── GET ─┘                                  └─▶ "v"   (reads wait too: no one sees
                                                                  a write before it is durable)
```

If the commit fails, affected connections are closed without a reply, so no client ever receives an
acknowledgement for data that may not be on disk. The embedded library (no server) keeps syncing
after every write, because there is no reply to hold back. Measured with `redis-benchmark`
(20 clients, best of three runs, `appendfsync always`):

| Workload             | v0.5.0 (fsync per write) | v0.6.0 (group commit) | Speed-up |
|----------------------|-------------------------:|----------------------:|---------:|
| `SET`, no pipelining | 5,563 req/s              | 16,992 req/s          | **3.1×** |
| `SET`, pipeline 16   | 4,699 req/s              | 54,645 req/s          | **11.6×** |

Even without pipelining, concurrent clients share fsyncs: in the test suite, 20 clients writing 400
keys trigger about 40–60 fsyncs instead of 400. The `fsync` in the measurement environment is fast
(~0.15 ms); on a typical SSD (0.5–5 ms) or hard disk (~10 ms) the gain is larger.

Snapshot file format, version 2 (big-endian; strings are a u32 length + UTF-8 bytes):

```text
"MINIKV" | version u16 | records... | 0xFF | count u64 | crc32 u32
record:  0x01 key type value  |  0x02 expire_at_ms(i64) key type value
type:    0 string: string            1 hash: u32 n + (field value)*
         2 list:   u32 n + element*  3 set:  u32 n + member* (sorted)
```

Version 1 files from MiniKV 0.4–0.6 (strings only, no type byte) are still read, so upgrading keeps
existing data. When the AOF is compacted, containers are written as `HSET`/`RPUSH`/`SADD` commands of
at most 64 elements each, followed by `PEXPIREAT` if the key expires.

## Memory Limit and Eviction

By default MiniKV, like Redis, has no memory limit. `--maxmemory` sets one, and
`--maxmemory-policy` decides what happens when it is reached:

```bash
minikv serve --maxmemory 100mb --maxmemory-policy allkeys-lru   # a cache: forget old keys
minikv serve --maxmemory 1gb                                    # refuse writes at the limit
```

| Policy            | Evicts                                                    |
|-------------------|-----------------------------------------------------------|
| `noeviction`      | Nothing: writes that may grow memory get an `OOM` error (default) |
| `allkeys-lru`     | The least recently used key                               |
| `allkeys-lfu`     | The least frequently used key                             |
| `allkeys-random`  | A random key                                              |
| `volatile-lru`    | The least recently used key **with an expiry**            |
| `volatile-lfu`    | The least frequently used key with an expiry              |
| `volatile-random` | A random key with an expiry                               |
| `volatile-ttl`    | The key with an expiry that expires soonest               |

### How it works

- **Checked before every command, as in Redis.** If memory is over the limit, keys are evicted
  until it is not. If nothing can be evicted (`noeviction`, or a `volatile-*` policy with no keys
  that have an expiry), the commands Redis flags `denyoom` — `SET`, `INCR`/`DECR` and friends,
  `HSET`, `HINCRBY`, `LPUSH`, `RPUSH`, `SADD` — fail with
  `OOM command not allowed when used memory > 'maxmemory'.`; reads, deletes, `EXPIRE` and the
  like keep working. Because the check runs before a command, one write may overshoot the limit.
- **Approximated LRU and LFU, like Redis.** Instead of keeping all keys ordered, each eviction
  samples `--maxmemory-samples` random keys (5 by default) into a pool of the 16 best candidates
  that survives between evictions, and evicts the best one. LFU uses Redis' 8-bit logarithmic
  counter: new keys start at 5, an access increments it with probability
  `1 / ((counter - 5) × lfu-log-factor + 1)`, and it decays by one per `lfu-decay-time` minutes
  without access.
- **The same accesses as Redis.** A key counts as accessed when a command looks it up (`GET`,
  `SET`, `HSET`, `EXPIRE`, `LPOP`, ...) but not for `EXISTS`, `TYPE`, `TTL`/`PTTL`,
  `EXPIRETIME`, `KEYS` or `OBJECT`. A differential test checks this command by command against a
  real Redis, using `OBJECT FREQ`.
- **Evictions are logged.** Every evicted key is written to the AOF as `DEL`, so replaying the log
  gives the same dataset. Loading the AOF or a snapshot never evicts; the first command after
  start-up enforces the limit.

### What "used memory" means

Pure Python cannot cheaply ask how much memory one key takes, and the process size does not shrink
when keys are deleted (CPython keeps freed memory for reuse). So MiniKV limits an **estimate of
the dataset**: for each key, `sys.getsizeof` of the key and value plus a fixed allowance for
MiniKV's bookkeeping (dict entries, expiry heap, eviction metadata). A hash, list or set is
measured as its own structure plus its length times the average size of its first 16 elements,
so every write stays O(1) — the same sampling idea as Redis' `MEMORY USAGE`. A container whose
first elements are much smaller than the rest is underestimated.

Compared with `tracemalloc` (Python 3.13, Linux, unique values), the estimate came out at 92–100 %
of the memory actually allocated for the data: 92 % for 50,000 10-byte strings, 98 % for 1,000-byte
strings, 99–100 % for hashes, lists and sets of 50–100 elements. The process itself uses more (the
interpreter, client buffers, background copies), so leave headroom.

Sizes are only maintained while a limit is set; without one, keeping them up to date would only
slow writes down. Tracking access times is always on, so `OBJECT IDLETIME` works without a limit.

Indicative cost, measured on a 2-core cloud VM with Python 3.13 against 0.7.0:

| Measurement                                                            | No limit         | `--maxmemory 1gb` (no evictions) |
|------------------------------------------------------------------------|------------------|----------------------------------|
| `Database.execute`, 10,000 keys, best of 7 runs: `SET`                 | +0.2–0.3 µs (≈ 8 %) | +0.7–0.8 µs (≈ 23 %)         |
| `Database.execute`, same setup: `GET`                                  | +0.0–0.4 µs      | +0.2–0.6 µs                      |
| `minikv benchmark -n 60000 -c 10 -P 16`, 3 alternating runs: `SET`/`GET` | 3–7 % lower    | about 10 % lower                 |

Run-to-run variation of the network benchmark on that machine was of the same order as these
differences.

**Differences from Redis:** no `CONFIG SET`, `INFO` or `MEMORY` commands (the limit is set at
start-up); Redis counts its whole allocator usage, MiniKV only the estimate above; the LFU decay
clock does not wrap around after 45 days as Redis' 16-bit one does.

## Security

MiniKV implements the access control of a single-user Redis — a password, protected mode and TLS
— so that it can be run more safely outside a single machine. It is a learning project: these
features have tests (including differential tests against Redis), but **no security audit**, and
MiniKV is not meant to guard production data.

### Authentication

```bash
python3 -c "import pathlib, secrets; pathlib.Path('minikv_password.txt').write_text(secrets.token_urlsafe(32) + '\n')"
chmod 600 minikv_password.txt                # only you (the server runs as you here)
minikv serve --requirepass-file minikv_password.txt
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect
minikv connect --askpass                     # prompts without echoing
redis-cli -p 6380 --askpass                  # or REDISCLI_AUTH=... redis-cli -p 6380
```

- Like Redis' `requirepass`: one password for the `default` user. A new connection can run only
  `AUTH`, `HELLO` (with `AUTH`) and `QUIT`; everything else gets
  `NOAUTH Authentication required.`, with no side effects. Unknown commands and wrong argument
  counts are reported first, as in Redis.
- `AUTH password`, `AUTH default password` and `HELLO 2 AUTH default password` authenticate the
  connection; a wrong pair gets `WRONGPASS invalid username-password pair or user is disabled.`
  A failed `AUTH` on an already authenticated connection leaves it authenticated (as in Redis).
  Authentication belongs to one connection; reconnecting means authenticating again.
- Without a password, `AUTH default <anything>` succeeds and `AUTH <password>` gets Redis' error
  `AUTH <password> called without any password configured for the default user...`.
- Passwords are compared in constant time (`hmac.compare_digest`). They are never written to the
  append-only file or snapshots (`AUTH` is not a write), never logged, never included in error
  messages or `repr()`, and the interactive shell keeps `AUTH` lines out of its history.
- **Password sources, exactly one:** `--requirepass-file FILE`, `MINIKV_PASSWORD_FILE`,
  `MINIKV_PASSWORD`, or `--requirepass PASSWORD`. Giving two is an error, so a forgotten variable
  can never silently replace the password you meant; an empty password is also an error. A password
  file holds one line (a final newline is ignored). Prefer the file: options are visible to other
  local users in the process list, and the server logs a warning when `--requirepass` is used.
  The clients (`connect`, `benchmark`) read the password from `--password-file`, `--askpass`,
  `MINIKV_PASSWORD_FILE` or `MINIKV_PASSWORD`; they deliberately have no option that takes the
  password itself.
- `MiniKVClient(password=..., username=...)` authenticates every new connection before sending
  anything else. If authentication fails it raises `AuthenticationError`, closes the connection and
  sends no command; a failed write is never resent automatically.
- The embedded `Database` has no notion of connections and is unaffected.

### Protected mode

With `--protected-mode yes` (the default) and **no password**, the server accepts clients only
from the loopback interface (`127.0.0.0/8`, `::1`, and IPv4-mapped `::ffff:127.0.0.1`), judged by
the socket's real peer address. Any other client gets one `-DENIED ...` error and is disconnected,
even if `--host 0.0.0.0` was given explicitly, as Redis does. Set a password to accept remote
clients — they must then authenticate — or, only on a network you trust,
`--protected-mode no`; the server logs a warning when it accepts remote clients without a
password. The default bind address stays `127.0.0.1`.

### TLS

```bash
minikv serve --tls --tls-cert-file server.pem --tls-key-file server.key \
    --requirepass-file minikv_password.txt
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect --tls --tls-ca-file ca.pem
redis-cli -p 6380 --tls --cacert ca.pem --askpass
```

- Built on the standard `ssl` module and asyncio's TLS support: TLS 1.2 minimum, TLS 1.3 when the
  platform offers it, the platform's default cipher configuration.
- A TLS listener speaks only TLS; plaintext clients fail the handshake and are disconnected. A
  handshake that does not finish within 10 seconds is aborted.
- The server refuses to start, before loading any data, if the certificate or key is missing,
  unreadable, mismatched or encrypted (encrypted keys are not supported).
- Clients verify the certificate chain and the host name by default (`--tls-ca-file` for a private
  CA, `--tls-server-name` when connecting by another name); a failed verification is an error,
  never a fallback to plaintext.
- TLS and passwords combine; with TLS, the password does not cross the network in clear text.
- Not supported: client certificates (mutual TLS), certificate reloading, choosing ciphers.
- The certificates in `tests/tls/` are **test-only**: their private keys are public. Never use
  them outside the test suite.

The Docker health check connects to `127.0.0.1`; with your own certificate, either include
`127.0.0.1` in its subject alternative names or set `MINIKV_TLS_SERVER_NAME` to a name it has.

### Differences from Redis

- No ACL: one `default` user, no `ACL` command, no `CONFIG SET requirepass`, no password rotation
  without a restart.
- The `DENIED` message has MiniKV's own wording (it names MiniKV's options instead of Redis'
  `CONFIG SET`); the outcome — one error, then the connection closes — is the same.
- `HELLO` without authentication returns Redis 8's text for the `NOAUTH` error
  (`...the HELLO <proto> AUTH <user> <pass> option...`); Redis 7.0 omits `<proto>`. `HELLO 3`
  still returns `NOPROTO`, since MiniKV speaks only RESP2.
- TLS uses a separate option set (`--tls` on the same port) rather than Redis' `tls-port`; there
  is no plaintext and TLS listener side by side.

## Using MiniKV as a Library

Embedded:

```python
from minikv import Database, MiniKVError

db = Database()
db.execute("SET", "token", "abc123", "EX", "60")
print(db.execute("TTL", "token"))                  # 60

try:
    db.execute("EXPIRE", "token", "soon")
except MiniKVError as exc:
    print(exc)                                      # ERR value is not an integer or out of range
```

With a memory limit:

```python
from minikv import Database
from minikv.storage import EvictionPolicy, MemoryConfig, parse_memory_size

db = Database(memory=MemoryConfig(maxmemory=parse_memory_size("50mb"),
                                  policy=EvictionPolicy.ALLKEYS_LRU))
print(db.used_memory, db.evicted_keys)             # estimated bytes, evictions so far
```

Network client, with pipelining:

```python
from minikv.client import MiniKVClient

with MiniKVClient(port=6380) as client:
    client.execute("SET", "greeting", "hello")
    print(client.execute("GET", "greeting"))       # hello
    print(client.pipeline([["SET", "a", "1"], ["GET", "a"], ["BOGUS"]]))
    # [SimpleString(value='OK'), '1', ReplyError("unknown command 'BOGUS', ...")]

# With a password and TLS (the certificate and host name are verified):
with MiniKVClient(port=6380, password="...", tls=True, tls_ca_file="ca.pem") as client:
    print(client.execute("PING"))                  # PONG
```

Server inside your own asyncio application:

```python
import asyncio
from minikv.server import MiniKVServer, ServerConfig

async def main() -> None:
    async with MiniKVServer(config=ServerConfig(port=6380)) as server:
        print("listening on", server.address)
        await server.serve_forever()

asyncio.run(main())
```

Persistence for an embedded database:

```python
from pathlib import Path
from minikv import Database
from minikv.persistence import PersistenceConfig, PersistenceManager

db = Database()
manager = PersistenceManager(db, PersistenceConfig(directory=Path("data"), aof_enabled=True))
manager.load()          # restore previous data
manager.start()         # start logging writes
db.execute("SET", "k", "v")
manager.close()         # flush and close (also takes a final snapshot if save rules exist)
```

Time is injectable, so expiry can be tested instantly:

```python
from minikv import Database
from minikv.clock import ManualClock

clock = ManualClock()
db = Database(clock=clock)
db.execute("SET", "k", "v", "PX", "500")
clock.advance(milliseconds=500)
assert db.execute("GET", "k") is None
```

## Architecture

```text
src/minikv/
├── __init__.py          # Public API and version
├── __main__.py          # `python -m minikv`
├── constants.py         # Default host and port
├── engine.py            # Database: dispatches commands, active expiry, memory limit
├── clock.py             # Clock protocol, SystemClock, ManualClock
├── client.py            # Blocking RESP client with pipelining, AUTH and TLS
├── auth.py              # Secret, credential checks, password sources
├── tls.py               # TLSConfig, server and client SSL contexts
├── benchmark.py         # Load generator behind `minikv benchmark`
├── errors.py            # Exception hierarchy (MiniKVError and subclasses)
├── responses.py         # Wire-format-agnostic reply types
├── commands/
│   ├── base.py          # CommandSpec, CommandContext, argument helpers
│   ├── registry.py      # Case-insensitive command registry
│   ├── builtin.py       # PING, SET, GET, DEL, EXISTS, KEYS, TYPE, INCR family
│   ├── hashes.py        # HSET, HGET, HMGET, HDEL, HGETALL, HINCRBY, ...
│   ├── lists.py         # LPUSH, RPUSH, LPOP, RPOP, LRANGE, LINDEX, LLEN
│   ├── sets.py          # SADD, SREM, SMEMBERS, SINTER, SUNION, SDIFF, ...
│   ├── expiry.py        # EXPIRE family, TTL family, PERSIST
│   ├── introspection.py # OBJECT FREQ, OBJECT IDLETIME
│   ├── server.py        # ECHO, DBSIZE, FLUSHDB, HELLO, AUTH
│   └── persistence.py   # SAVE, BGSAVE, BGREWRITEAOF, LASTSAVE
├── storage/
│   ├── base.py          # StorageBackend abstract interface
│   ├── memory.py        # Thread-safe dict + expiry heap backend, memory accounting
│   ├── eviction.py      # MemoryConfig, eviction policies, LFU counter, eviction pool
│   └── values.py        # Value types (str, dict, deque, set), size estimates
├── persistence/
│   ├── manager.py       # PersistenceManager: load, save, rewrite, automatic duties
│   ├── snapshot.py      # Checksummed binary snapshot format
│   ├── aof.py           # Append-only file, format header, fsync, replay and repair
│   ├── legacy.py        # Replay and analysis of AOF files of MiniKV 0.7.0 and earlier
│   └── fileutil.py      # Atomic writes and directory fsync
├── protocol/
│   ├── parser.py        # Inline command tokenizer
│   └── resp.py          # RESP2 encoder, request parser, reply parser
├── server/
│   ├── server.py        # MiniKVServer, ServerConfig, protected mode, TLS listener
│   ├── connection.py    # Per-client read/execute/write loop and session
│   ├── group_commit.py  # One shared AOF commit per event-loop pass
│   └── shutdown.py      # Cross-platform graceful shutdown signals
├── cli/
│   ├── app.py           # `minikv`, `minikv serve`, `minikv connect`
│   ├── repl.py          # Interactive shell (embedded or remote)
│   └── formatting.py    # redis-cli-style rendering
└── utils/
    ├── glob.py          # Redis-style glob matching
    └── numbers.py       # Strict 64-bit integer parsing
```

Request flow over the network:

```text
socket ─▶ RequestParser ─▶ ClientConnection ─▶ Database.execute ─▶ handler ─▶ StorageBackend
                                  │                  │               │
socket ◀─ encode_response ◀───────┴─── Response ◀────┼───────────────┘
                                                     └─▶ write listeners ─▶ AppendOnlyFile
```

The embedded shell uses the same `Database.execute` path; only parsing and rendering differ.
Each network connection passes its `Session` (authenticated or not) to `Database.execute`, which
refuses commands other than `AUTH`, `HELLO` and `QUIT` with `NOAUTH` before taking the lock;
the embedded path passes no session and is never asked to authenticate.

### Server design

- **Single-threaded event loop, like Redis.** All clients share one `asyncio` loop and commands
  run one at a time on it, so every command is atomic without locks in the command layer, while
  thousands of idle connections cost almost nothing.
- **Pipelining.** Each read may contain many commands; all of them are executed and their replies
  are written back in a single `write` call.
- **Incremental, linear-time parsing.** The request parser keeps state between reads, so a large
  value arriving in many small packets is copied only once.
- **Pure protocol layer.** `protocol/resp.py` never touches sockets, which keeps it exhaustively
  testable and shared between the server and the client.
- **Safety limits.** Inline requests are capped at 64 KB, bulk strings at 512 MB, and requests at
  1M arguments. Malformed input gets a `Protocol error` reply and the connection is closed, because
  the byte stream can no longer be trusted.
- **Binary safety.** Values are decoded with UTF-8 `surrogateescape`, so arbitrary bytes round-trip
  unchanged while ordinary text stays ordinary `str`.
- **Cross-platform graceful shutdown.** `minikv.server.shutdown` installs event-loop signal
  handlers on Unix and Python signal handlers (including `SIGBREAK`) on Windows, where the Proactor
  event loop does not support `add_signal_handler`. Handlers are installed before data is loaded,
  so a stop request during startup is not lost, and previous handlers are restored afterwards.
- **Background maintenance cycle.** Every 100 ms the server purges expired keys, fsyncs the AOF
  under the `everysec` policy, and checks the automatic snapshot and AOF rewrite rules, mirroring
  Redis' `serverCron`.

`INCR` and friends keep the key's expiry, and fail with `ERR value is not an integer or out of range`
or `ERR increment or decrement would overflow` like Redis.

### Hashes

| Command                               | Description                                  | Reply |
|---------------------------------------|----------------------------------------------|-------|
| `HSET key field value [field value ...]` | Set fields                                | Number of new fields |
| `HGET key field`                      | Value of a field                             | Value or `(nil)` |
| `HMGET key field [field ...]`         | Values of several fields                     | List, `(nil)` for missing |
| `HDEL key field [field ...]`          | Delete fields                                | Number removed |
| `HGETALL key`                         | All fields and values, flattened             | `[f1, v1, f2, v2, ...]` |
| `HKEYS key` / `HVALS key`             | All fields / all values                      | List |
| `HEXISTS key field` / `HLEN key`      | Field exists / number of fields              | Integer |
| `HINCRBY key field increment`         | Add to an integer field                      | New value |

### Lists

| Command                               | Description                                  | Reply |
|---------------------------------------|----------------------------------------------|-------|
| `LPUSH key element [element ...]`     | Insert at the head (`LPUSH k a b` → `b a`)   | New length |
| `RPUSH key element [element ...]`     | Insert at the tail                           | New length |
| `LPOP key [count]` / `RPOP key [count]` | Remove from the head / tail                | Element, list, or `(nil)` |
| `LRANGE key start stop`               | Inclusive range; negative indexes count from the end | List |
| `LINDEX key index`                    | Element at an index                          | Element or `(nil)` |
| `LLEN key`                            | Length                                       | Integer |

### Sets

| Command                               | Description                                  | Reply |
|---------------------------------------|----------------------------------------------|-------|
| `SADD key member [member ...]`        | Add members                                  | Number added |
| `SREM key member [member ...]`        | Remove members                               | Number removed |
| `SMEMBERS key`                        | All members                                  | Sorted list |
| `SISMEMBER key member` / `SCARD key`  | Membership / size                            | Integer |
| `SINTER` / `SUNION` / `SDIFF key [key ...]` | Intersection / union / difference (missing keys are empty sets) | Sorted list |

Rules shared by all types, all matching Redis:

- A command on a key of another type fails with
  `WRONGTYPE Operation against a key holding the wrong kind of value`. `SET` overwrites any type.
- A hash, list or set is created by its first write and **deleted when it becomes empty**.
- `DEL`, `EXISTS`, `KEYS`, `TYPE`, `EXPIRE`, `TTL` and `PERSIST` work on every type, and changing a
  container keeps its expiry.
- Redis returns set members in no particular order; MiniKV sorts them, like `KEYS`.

### Expiry

Expiry timestamps are absolute integer milliseconds since the Unix epoch. Reads check the requested
key and delete it if it is due (lazy expiration), and the engine plus the server's background cycle
purge due keys from a min-heap in `O(k log n)` (active expiration). Stale heap entries left behind by
TTL changes are skipped and periodically compacted. The storage records which keys expired; the
engine logs them as `DEL` before the command that found them, and expiry can be paused while data is
loaded (see [How it works](#how-it-works)).

## Performance

All numbers below are indicative: they were measured on CPython 3.12 inside a small container,
and real Redis is far faster. Use them to compare MiniKV configurations, not as absolute figures.

**Server capacity**, measured with `redis-benchmark` (a C client), persistence disabled, 20 clients
(MiniKV 0.3.0):

| Test | No pipelining | Pipeline of 16 |
|------|---------------|----------------|
| SET  | ~45,000 req/s | ~100,000 req/s |
| GET  | ~59,000 req/s | ~110,000 req/s |
| PING | ~55,000 req/s | —              |

**Built-in benchmark.** `minikv benchmark` needs nothing but MiniKV, so it also works on Windows
and inside the container. Its clients are Python threads, so it reports lower numbers than
`redis-benchmark` for the same server.

```bash
minikv benchmark -n 100000 -c 10                # PING, SET and GET
minikv benchmark -n 100000 -P 16 -t set,get     # pipelined
minikv benchmark --json                         # machine-readable output
```

```text
Test  Requests  Clients  Pipeline   Req/s  p50 ms  p95 ms  p99 ms  max ms  Errors
----  --------  -------  --------  ------  ------  ------  ------  ------  ------
PING    20,000       10         1  23,175   0.384   0.596   1.932   4.820       0
SET     20,000       10         1  25,699   0.379   0.539   0.633   1.340       0
GET     20,000       10         1  29,299   0.338   0.472   0.530   1.248       0
```

**Persistence modes**, compared by `benchmarks/run_benchmarks.py` (10,000 requests, 10 clients):

| Mode           | SET, no pipeline | SET, pipeline 16 | GET, no pipeline |
|----------------|-----------------:|-----------------:|-----------------:|
| In memory      | ~23,000 req/s    | ~50,000 req/s    | ~24,000 req/s    |
| AOF `everysec` | ~17,000 req/s    | ~48,000 req/s    | ~23,000 req/s    |
| AOF `always`   | ~9,000 req/s     | ~43,000 req/s    | ~23,000 req/s    |

MiniKV 0.6.0. Reads cost the same in every mode because they are never logged. Thanks to group
commit, pipelined writes under `always` are now within reach of the other modes (in 0.5.0 the same
row read ~4,000 and ~5,000 req/s).

```bash
python benchmarks/run_benchmarks.py --requests 20000 --pipelines 1,16 --output results.md
```

CI runs this comparison on every push and attaches the table to the workflow summary.

**Cost of authentication and TLS.** Medians of 7 alternating rounds of `redis-benchmark`
(50,000 requests, 20 clients, persistence off) against MiniKV 0.8.0 and 0.9.0 (measured on
the code that became 0.9.0, before the version bump), on one 2-vCPU Linux container with CPython 3.12; p99 in milliseconds in brackets:

| Server                | SET, no pipeline  | GET, no pipeline  | SET, pipeline 16 | GET, pipeline 16  |
|-----------------------|------------------:|------------------:|-----------------:|------------------:|
| 0.8.0                 | 21,300 (1.8)      | 24,900 (1.6)      | 83,800 (5.9)     | 106,800 (4.1)     |
| 0.9.0, no password    | 22,600 (1.8)      | 23,800 (1.5)      | 80,800 (6.8)     | 104,800 (4.1)     |
| 0.9.0, password       | 21,700 (2.0)      | 23,300 (1.3)      | 82,000 (7.1)     | 100,600 (4.4)     |
| 0.9.0, TLS            | 17,400 (3.1)      | 19,200 (2.3)      | 67,900 (8.1)     | 91,400 (6.6)      |
| 0.9.0, TLS + password | 19,000 (2.5)      | 19,300 (1.9)      | 76,300 (8.2)     | 94,200 (4.9)      |

Single runs of the same configuration varied by up to ±25 % (for example 0.8.0 SET with a
pipeline of 16: 66,600–105,300 req/s), so differences of a few percent are noise. Within that
noise, 0.9.0 without a password is as fast as 0.8.0 and a password costs nothing measurable (it
is compared once per connection, then each command checks a flag); TLS costs roughly 10–20 % of
the throughput and raises tail latency. `minikv benchmark` (10 clients, 9 rounds) showed the same picture.

## Development

```bash
pytest                                   # full suite
pytest tests/test_server.py -v           # one module
```

`pytest` covers the library, the server and the CLI. The repository also contains:

| Path                           | Purpose                                                        |
|--------------------------------|----------------------------------------------------------------|
| `.github/workflows/ci.yml`     | CI: tests on Linux/macOS/Windows × Python 3.12/3.13, Redis compatibility, Docker smoke test, benchmarks, image publishing on tags |
| `scripts/docker_smoke_test.sh` | Builds nothing; tests an image end to end (`bash scripts/docker_smoke_test.sh minikv`) |
| `benchmarks/run_benchmarks.py` | Compares persistence modes                                     |
| `tests/tls/`                   | **Test-only** certificates and keys (public; see its README)   |
| `Dockerfile`, `docker-compose.yml` | Container image and local deployment                        |

The suite includes real-socket integration tests, end-to-end tests that start real server
processes, stop them gracefully and restart them to verify that data survives, and crash-recovery
tests for truncated and corrupted files. Process tests are cross-platform: on Unix they send
`SIGINT`/`SIGTERM`; on Windows the server runs in its own process group and receives
`CTRL_BREAK_EVENT` (see `tests/helpers.py`). Shutdown handlers are also tested in-process with
`signal.raise_signal`, which exercises the real handler path of the platform running the tests.

**Differential tests** (`tests/test_redis_differential.py`) start a real `redis-server`, send every
command to it and to MiniKV, and require identical replies — values, integers, nils and exact error
messages. Besides hand-written edge cases they generate seeded random workloads that mix types on a
small keyspace. They caught, for example, that `LINDEX` must check the key's type before parsing the
index. Locally (Redis 7.0), 100,000 random commands produced identical replies; CI runs them
against the `redis-server` of the GitHub runner (Redis 8.0 at the time of writing). These tests, and the
`redis-py`/`redis-cli` compatibility tests, run when those tools are installed and are skipped
otherwise; CI installs them and treats a skip as a failure. See [`CHANGELOG.md`](CHANGELOG.md)
for release history.

## Roadmap

| Phase | Version | Scope                                                          |
|-------|---------|----------------------------------------------------------------|
| 1     | 0.1.0   | ✅ Core engine, CLI, tests                                      |
| 2     | 0.2.0   | ✅ Key expiry: `EXPIRE`, `TTL`, `SET ... EX`, active expiration |
| 3     | 0.3.0   | ✅ TCP server speaking RESP2, compatible with `redis-cli`       |
| 4     | 0.4.0   | ✅ Persistence: snapshots and append-only file                  |
| 5     | 0.5.0   | ✅ Docker image, CI pipeline, benchmarks                        |
| 6     | 0.6.0   | ✅ Group commit for the append-only file                        |
| 7     | 0.7.0   | ✅ Hash, List and Set data types, differential tests vs. Redis  |
| 8     | 0.8.0   | ✅ Memory limit (`maxmemory`) with LRU/LFU eviction; AOF v2     |
| 9     | 0.9.0   | ✅ Authentication, protected mode and TLS                       |
| 10    | 1.0.0   | Stable API, performance report against Redis, full documentation |

## Known Limitations

- If a disk write fails after a command was applied in memory, the client never receives a success
  reply (it gets an error, or its connection is closed under group commit), but the in-memory change
  stays; the log and memory can diverge until the next successful rewrite.
- Background jobs copy the dataset, briefly holding the lock and temporarily using extra memory
  proportional to the number of keys and container elements. Redis avoids this with `fork()` and
  copy-on-write.
- `maxmemory` limits an *estimate* of the dataset size, not the process size: the Python
  interpreter, client buffers, background copies and memory the allocator keeps after deletions are
  not counted (see [Memory Limit and Eviction](#memory-limit-and-eviction)).
- Snapshots are read fully into memory when loading, and `KEYS` scans the whole keyspace.
- **One data directory per MiniKV process.** Running two processes on the same `--dir` at the
  same time is not supported: there is no lock file, and they would overwrite each other's
  snapshots and append-only file.
- If the process is killed hard (`SIGKILL`, power loss) while writing a file, a temporary file
  named `.<file>.<random>.tmp` can stay in the data directory. It is never loaded; delete it
  while MiniKV is stopped.
- Every expired key adds a `DEL` to the AOF, as in Redis; a workload of many short-lived keys makes
  the log grow faster (automatic rewrites compact it).
- Append-only files of MiniKV 0.7.0 and earlier cannot always be restored exactly (see
  [Upgrading from 0.7.0](#upgrading-from-070)).
- Python's GIL means background threads share the CPU with the event loop.
- Security: a single password, no ACL, no rate limiting of `AUTH` attempts (use a long random
  password), no client certificates; the password is held in memory as a normal Python string.
  The security features have not been audited.
- The group-commit `fsync` runs on the event-loop thread, so all clients pause while it runs, as in
  Redis. With a very slow disk, `everysec` remains the better trade-off.

## License

MiniKV is released under the [MIT License](LICENSE).

## Contributing

Contributions are welcome. Please read [`AGENTS.md`](AGENTS.md) for the project's conventions
(they apply to humans as well as AI coding assistants), add tests for every change, and make sure
`pytest` passes before opening a pull request.
