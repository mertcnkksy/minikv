# Architecture

This page explains how MiniKV is built: the layers, the request path, security, persistence,
expiry and eviction, and group commit. Every diagram names the real functions in `src/minikv/`
(as of 1.0.0). For the public, stable part of the code see [API.md](API.md).

## Layers and source layout

Dependencies only point downwards; lower layers never import higher ones.

```mermaid
flowchart TD
    CLI["cli/ — minikv, serve, connect, benchmark"] --> SERVER
    CLI --> ENGINE
    SERVER["server/ — MiniKVServer, ClientConnection, GroupCommitter, shutdown"] --> ENGINE
    SERVER --> PROTOCOL["protocol/ — RESP2 encoder and parsers (no sockets)"]
    SERVER --> PERSIST
    PERSIST["persistence/ — PersistenceManager, AOF, snapshots, legacy replay"] --> ENGINE
    ENGINE["engine.py — Database.execute: auth gate, lock, expiry, eviction, write listeners"] --> COMMANDS
    COMMANDS["commands/ — CommandSpec registry, 55 handlers"] --> STORAGE
    STORAGE["storage/ — InMemoryStorage: dict, expiry heap, eviction metadata"] --> CLOCK["clock.py — SystemClock, ManualClock"]
    CLIENT["client.py — MiniKVClient"] --> PROTOCOL
```

```text
src/minikv/
├── __init__.py          # Public API (Database, MiniKVError) and __version__
├── engine.py            # Database: dispatch, auth gate, lock, active expiry, memory limit
├── clock.py             # Clock protocol, SystemClock, ManualClock (the only place reading time)
├── client.py            # Blocking RESP client: pipelining, AUTH, TLS
├── auth.py              # Secret, check_credentials, password sources
├── tls.py               # TLSConfig, server and client SSL contexts
├── errors.py            # MiniKVError hierarchy (messages match Redis)
├── responses.py         # Reply values: SimpleString, str, int, None, list
├── benchmark.py         # Load generator behind `minikv benchmark`
├── commands/            # CommandSpec, CommandContext, registry and the 55 handlers
├── storage/             # StorageBackend, InMemoryStorage, eviction, value size estimates
├── persistence/         # PersistenceManager, snapshot v2, AOF v2, legacy AOF replay
├── protocol/            # RESP2 encoding, request and reply parsers, inline tokenizer
├── server/              # MiniKVServer, ClientConnection, GroupCommitter, ShutdownSignals
├── cli/                 # Argument parsing, interactive shell, redis-cli-style output
└── utils/               # Redis glob matching, strict 64-bit integers
```

## 1. Request path: client → RESP2 → server → engine → storage

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (redis-cli, redis-py, MiniKVClient)
    participant CC as ClientConnection.run
    participant P as RequestParser
    participant DB as Database.execute
    participant H as Command handler
    participant S as InMemoryStorage
    participant L as Write listeners (AppendOnlyFile.append)
    participant G as GroupCommitter
    C->>CC: bytes (one read of up to 64 KiB, may hold many commands)
    CC->>P: feed(data)
    loop every complete command in the buffer
        P-->>CC: ["SET", "k", "v"]
        alt QUIT
            CC-->>CC: reply OK, close after writing
        else any other command
            CC->>DB: execute(*command, session=session)
            DB->>DB: registry lookup, arity check, NOAUTH check (before the lock)
            DB->>DB: take lock, purge expired keys, enforce maxmemory (evict or OOM)
            DB->>H: handler(ctx, args)
            H->>S: get / set / modified ...
            DB->>L: expired keys as DEL, then the command if the dirty counter changed
            DB-->>CC: Response (or MiniKVError, encoded as an error reply)
        end
    end
    CC->>G: wait_durable()
    G-->>CC: writes of this loop pass are flushed (and fsynced under always)
    CC->>C: all replies in one write(), then drain()
```

- **One event loop, like Redis.** All connections share one asyncio loop, and a command runs to
  completion before the next one starts, so handlers need no locks of their own. The
  `threading.RLock` in `Database` only orders command execution against the background snapshot and
  rewrite threads, which copy the dataset under it.
- **Pipelining.** Every complete command in a read is executed, and the replies are written back
  together.
- **Incremental parsing.** `RequestParser` keeps state between reads, accepts multibulk and inline
  requests, and copies a bulk string only once it is complete. Limits: 64 KiB per inline request
  or header line, 512 MiB per bulk string, 1,048,576 arguments per request. A malformed stream gets
  one `Protocol error` reply and the connection is closed.
- **Binary safety.** Bulk strings are decoded as UTF-8 with `surrogateescape`, so any bytes
  round-trip unchanged while text stays ordinary `str`.
- **The embedded shell** calls the same `Database.execute` without a session.

## 2. Connection security: TLS, protected mode and authentication

```mermaid
flowchart TD
    A["TCP connection accepted by asyncio.start_server"] --> B{"--tls?"}
    B -- yes --> C{"TLS handshake done within 10 s?"}
    C -- "no / failed / plaintext client" --> X1["connection closed by asyncio"]
    C -- yes --> D
    B -- no --> D{"protected mode on and no password?"}
    D -- yes --> E{"peer address loopback? (is_loopback_address)"}
    E -- no --> X2["-DENIED ... reply, connection closed"]
    E -- yes --> F
    D -- no --> F{"fewer than --max-clients connections?"}
    F -- no --> X3["-ERR max number of clients reached, closed"]
    F -- yes --> G["ClientConnection with Session(password), authenticated = (password is None)"]
    G --> H{"command"}
    H -- QUIT --> Q["OK, close"]
    H -- "unknown / wrong arity" --> E1["ERR reply, as in Redis"]
    H -- "AUTH or HELLO (no_auth)" --> I{"check_credentials: user default, hmac.compare_digest"}
    I -- match --> J["session.authenticated = True, OK"]
    I -- mismatch --> K["WRONGPASS, state unchanged"]
    H -- "other, not authenticated" --> N["NOAUTH, before the lock: no side effects"]
    H -- "other, authenticated" --> R["executed normally"]
```

The TLS context is built before any data is loaded, so a bad certificate or key stops the server
early. Details and limits: [SECURITY.md](SECURITY.md).

## 3. Persistence: snapshots, append-only file and recovery

```mermaid
flowchart TD
    subgraph Startup["Startup: MiniKVServer.start()"]
        T[create TLS context, if --tls] --> L{AOF enabled and file exists?}
        L -- yes --> V{aof_version}
        V -- "2 (MINIKV-AOF 2)" --> RA["load_aof: replay through Database.execute, a truncated last command is cut off, corruption stops the start"]
        V -- "1 (MiniKV ≤ 0.7.0)" --> LG["LegacyAofReplayer: replay and decide expiry questions, strict mode refuses when not exact"]
        V -- newer --> ERR[refuse to start]
        L -- no --> SN{snapshot exists?}
        SN -- yes --> RS["read_snapshot: CRC-32 checked, expired keys skipped"]
        SN -- no --> EMPTY[empty dataset]
        RA --> END
        LG --> END
        RS --> END
        EMPTY --> END
        END["Database.loading() ends: expired keys removed"] --> ST["PersistenceManager.start(): open AOF, create it from the data if missing, convert a v1 file (backup first), log expired keys as DEL"]
        ST --> LISTEN[asyncio.start_server: accept clients]
    end
    subgraph Runtime
        W[modifying command] --> AP["AppendOnlyFile.append: RESP, relative expiry as PXAT/PEXPIREAT"]
        AP --> GC[group commit: flush, fsync under always]
        CR["server cron every 100 ms"] --> FS[everysec fsync if due]
        CR --> AS["save rules met: background_save"]
        CR --> AR["AOF grew 100 % and ≥ 64 MiB: background_rewrite_aof"]
        AS --> BG["copy dataset under the lock, write in a thread: temp file, fsync, os.replace"]
        AR --> RW["copy dataset under the lock, new writes go to the old log and a buffer, thread writes the compact log, buffer appended, os.replace"]
    end
    subgraph Shutdown["Shutdown: SIGINT/SIGTERM (Windows: also SIGBREAK)"]
        SD[stop accepting, close connections] --> WT[wait for background jobs]
        WT --> FSV[final snapshot if save rules exist]
        FSV --> CL[AOF flushed, fsynced and closed]
    end
```

- **Only real changes are logged.** The storage keeps a dirty counter; a command is logged only if
  it changed it. Reads, a failed `SET ... NX` or `DEL` of a missing key never reach the log.
- **Time-independent entries.** `SET k v EX 60` is logged as `SET k v PXAT <unix-ms>`, and
  `EXPIRE k 60` as `PEXPIREAT k <unix-ms>`.
- **Expiry while loading.** Since 0.8.0 expired keys are logged as `DEL` (lazy or active expiry),
  and nothing expires while the AOF is replayed, so replaying a log later always reproduces the
  dataset of the last run. Keys past their expiry are removed after loading, before clients are
  accepted.
- **Atomic files.** Snapshots and rewritten logs are written to a temporary file in the same
  directory, fsynced and moved into place with `os.replace`; the directory is fsynced where the
  platform allows it (not on Windows).
- **Snapshot format v2** (big-endian; strings are a `u32` length and UTF-8 bytes):

  ```text
  "MINIKV" | version u16 | records... | 0xFF | count u64 | crc32 u32
  record:  0x01 key type value  |  0x02 expire_at_ms(i64) key type value
  type:    0 string               1 hash: u32 n + (field value)*
           2 list: u32 n + item*  3 set: u32 n + member* (sorted)
  ```

  Version 1 files (MiniKV 0.4–0.6, strings only) are still read.
- **AOF format v2** starts with the command `MINIKV-AOF 2`. A rewrite emits containers as
  `HSET`/`RPUSH`/`SADD` commands of at most 64 elements, followed by `PEXPIREAT` for keys with an
  expiry.
- **Failures.** A failed snapshot is logged and retried after 5 seconds; a failed rewrite keeps
  the old log; a failed AOF write or fsync closes the affected connections without a reply (see
  group commit below). The in-memory change of that command stays (see Known limitations in the
  README).

### Upgrading an append-only file of MiniKV 0.7.0 or earlier

MiniKV 0.4.0–0.7.0 did not log expired keys and replayed the AOF against the current clock, so a
key whose TTL had passed could come back after a restart. 0.8.0 and later analyse such a file
when loading it. Only commands that create a missing key (`INCR` family, `HSET`, `HINCRBY`,
`LPUSH`, `RPUSH`, `SADD`, `SET ... KEEPTTL`) on a key whose expiry has passed are affected; MiniKV
decides as many of them as the file allows. Then:

- **The file can be restored exactly:** it is loaded, kept as `appendonly.aof.v1.bak`
  (`.v1.1.bak`, ... if that exists), verified, and replaced by a version 2 log.
- **It cannot:** with the default `--aof-legacy-replay strict` the server refuses to start, names
  the keys and changes no file. `--aof-legacy-replay assume-alive` applies those commands to the
  key as it was; `--aof-legacy-replay previous` replays as 0.7.0 did. The backup is kept in both
  cases.

The simplest upgrade path: run `BGREWRITEAOF` on the old server, wait for it to finish, then
start the new version — a rewritten log always converts exactly. The analysis was checked by
fuzzing 15,000 random old-format files, not proven formally, which is why the original file is
always kept.

## 4. Expiry and eviction

```mermaid
flowchart TD
    CMD[Database.execute, under the lock] --> RE["storage.remove_expired(): pop due keys from the expiry min-heap, O(k log n)"]
    CRON["server cron every 100 ms: Database.remove_expired()"] --> RE
    LAZY["a command looks up a key past its expiry"] --> DELK[key deleted: lazy expiry]
    RE --> REC["expired keys recorded"]
    DELK --> REC
    REC --> LOGDEL["logged as DEL before the command's own entry (take_expired)"]
    CMD --> MM{"maxmemory set, used_memory over it, not loading?"}
    MM -- no --> RUN[run the handler]
    MM -- yes --> EV["_evict: storage.eviction_candidate() until under the limit"]
    EV --> POOL["sample --maxmemory-samples keys into a 16-entry pool, best LRU idle time, LFU counter, TTL or random"]
    POOL --> DEL2["delete candidate, log DEL, count evicted_keys"]
    DEL2 --> MM2{under the limit?}
    MM2 -- yes --> RUN
    MM2 -- "no candidate left" --> OOM{command flagged denyoom?}
    OOM -- yes --> ERRO["OOM command not allowed when used memory > 'maxmemory'."]
    OOM -- no --> RUN
```

- **Expiry** times are absolute integer milliseconds, read only through the `Clock`, so tests use
  `ManualClock` instead of `sleep`. Stale heap entries left by TTL changes are skipped and
  periodically compacted.
- **Accesses.** A key counts as accessed (for LRU idle time and the LFU counter) exactly when Redis
  counts it: lookups by `GET`, `SET`, `HSET`, `EXPIRE`, `LPOP` and the like, but not `EXISTS`,
  `TYPE`, `TTL`/`PTTL`, `EXPIRETIME`, `KEYS` or `OBJECT`.
- **LFU** uses Redis' 8-bit logarithmic counter: new keys start at 5, an access increments it with
  probability `1 / ((counter - 5) × lfu-log-factor + 1)`, and it decays by one per
  `lfu-decay-time` minutes.
- **Policies:** `noeviction` (default), `allkeys-lru`, `allkeys-lfu`, `allkeys-random`,
  `volatile-lru`, `volatile-lfu`, `volatile-random`, `volatile-ttl`. Nothing is evicted while
  loading; the first command afterwards enforces the limit. One write may overshoot the limit,
  because the check runs before the command, as in Redis.

### Memory limit and eviction

`--maxmemory` limits an estimate of the dataset. Commands flagged `denyoom` (`SET`, the `INCR`
family, `HSET`, `HINCRBY`, `LPUSH`, `RPUSH`, `SADD`) get the `OOM` error when nothing can be
evicted; reads, deletes and `EXPIRE` keep working.

### What "used memory" means

Pure Python cannot cheaply measure one key's memory, and the process does not shrink when keys are
deleted. MiniKV therefore limits an **estimate**: for each key, `sys.getsizeof` of the key and the
value plus a fixed allowance for MiniKV's bookkeeping (dict entry, expiry heap, eviction metadata).
A hash, list or set counts its own structure plus its length times the average size of its first
16 elements, so every write stays O(1). Against `tracemalloc`, the estimate came out at 92–100 % of
the memory allocated for the data (Python 3.13, Linux). The process itself uses more (interpreter,
client buffers, background copies). Sizes are maintained only while a limit is set. The
estimate is not exposed over the network and is never compared with Redis' memory figures; the
[benchmarks](BENCHMARKS.md) compare process RSS instead.

## 5. Group commit

With `appendfsync always`, an acknowledged write must be on disk; with `everysec` and `no`, it must
at least have reached the operating system, so that a crash of the MiniKV process alone never
loses an acknowledged write. Syncing after every command would cost one `fsync` per write, so the
server batches like Redis does at the end of an event-loop iteration:

```mermaid
sequenceDiagram
    participant A as Connection A
    participant B as Connection B
    participant C as Connection C
    participant DB as Database / AppendOnlyFile (deferred)
    participant GC as GroupCommitter
    participant EL as Event loop
    A->>DB: execute SET (append to buffer)
    A->>GC: wait_durable()
    GC->>EL: needs_commit() → schedule _run with call_soon
    B->>DB: execute SET (append to buffer)
    B->>GC: wait_durable() → joins the pending commit
    C->>DB: execute GET
    C->>GC: wait_durable() → joins too (no one may see a write before it is durable)
    EL->>GC: _run()
    GC->>DB: commit(): flush to the OS, fsync once under always
    alt commit succeeded
        GC-->>A: done → reply +OK
        GC-->>B: done → reply +OK
        GC-->>C: done → reply value
    else flush or fsync failed
        GC-->>A: PersistenceError → connection closed, no reply
        GC-->>B: PersistenceError → connection closed, no reply
        GC-->>C: PersistenceError → connection closed, no reply
    end
```

Measured in 0.6.0 (`redis-benchmark`, 20 clients, `appendfsync always`): `SET` without pipelining
went from 5,563 to 16,992 req/s and with a pipeline of 16 from 4,699 to 54,645 req/s compared with
one fsync per write. The embedded library has no replies to hold back and keeps syncing after
every write under `always`. The commit runs on the event-loop thread, so all clients wait while it
runs, as in Redis.

### Durability: killed process versus power loss

Two different failures are easy to confuse. When **only the MiniKV process dies** (a crash, the
OOM killer, `kill -9`, `TerminateProcess` on Windows), everything the process handed to the
operating system survives, because the operating system writes it to disk later. When the
**operating system or the machine stops** (power loss, kernel panic, a VM being reset), only what
was already fsynced to the disk survives.

| Failure | `appendfsync always` | `appendfsync everysec` | `appendfsync no` | Snapshots only |
|---------|----------------------|------------------------|------------------|----------------|
| MiniKV process killed | No acknowledged write lost | No acknowledged write lost | No acknowledged write lost | Writes since the last snapshot |
| Power loss, OS crash | No acknowledged write lost, if the disk honours `fsync` | Writes not yet fsynced: **usually about the last second, not a hard bound** | Writes the OS had not yet written back (on Linux with default settings, typically up to about 30 seconds) | Writes since the last snapshot |

The first row holds because, under every policy, the server flushes a write from its own buffer to
the operating system before it sends the reply (group commit, above). A process test kills the
server with `SIGKILL`/`TerminateProcess` under each policy and checks that every acknowledged write
is back after a restart. The second row cannot be tested without cutting the power, and depends on
the hardware.

Why `everysec`'s "one second" is a target and not a guarantee:

- MiniKV fsyncs once at least one second has passed since the previous fsync, when a write
  arrives or when the 100 ms maintenance cycle runs. Normally the unsynced window is therefore
  about 1–1.1 seconds of writes.
- The fsync and the maintenance cycle run on the event loop. A long command (for example `KEYS`
  over a large dataset) or a slow disk whose fsync takes seconds delays the next fsync, and the
  window grows accordingly.
- If an fsync fails, the error is logged and the fsync is retried every 100 ms; a write whose own
  append triggers a failing fsync gets an error reply, but writes acknowledged in between stay
  unsynced until an fsync succeeds.
- `fsync` only guarantees durability when the storage stack honours it. A disk or virtual disk with
  a volatile write cache that ignores flush requests can lose more, under every policy.
- On Windows, a renamed file (snapshot, rewritten log) relies on NTFS journaling, because a
  directory cannot be fsynced there.

Choose `always` when an acknowledged write must survive a power loss, and accept its cost
(see [BENCHMARKS.md](BENCHMARKS.md)).

## Data types

| Type | Python structure | Notes |
|------|------------------|-------|
| String | `str` | Integers are stored as strings and parsed as strict signed 64-bit values |
| Hash | `dict[str, str]` | |
| List | `collections.deque[str]` | O(1) pushes and pops at both ends |
| Set | `set[str]` | Replies are sorted |

Values are read through `get_string`, `get_hash`, `get_list` and `get_set`, which raise `WRONGTYPE`
and count as a key access. After an in-place change, handlers call `storage.modified(key)` so the
dirty counter, the size estimate and the access metadata stay right, and an emptied container is
deleted immediately.

## Server lifecycle and shutdown

- `run_server` installs the shutdown handlers **before** loading data, so a stop request during a
  long load is not lost. On Unix it uses event-loop signal handlers for `SIGINT` and `SIGTERM`; on
  Windows, where the Proactor loop has no `add_signal_handler`, Python signal handlers for
  `SIGINT` and `SIGBREAK`.
- `MiniKVServer.stop` closes the listener, cancels the cron task, closes every connection in
  parallel (a TLS close is aborted after 2 seconds if the peer never answers), waits up to 5 seconds
  for connection tasks, and then closes persistence in a worker thread. The process exits with `0`,
  or `1` if data could not be flushed.
- On Windows, forceful termination (Task Manager, `taskkill /F`, `Stop-Process`, or
  `Popen.terminate()` from Python) calls `TerminateProcess`, which no program can intercept. To
  stop a MiniKV process started from Python gracefully, start it with
  `creationflags=subprocess.CREATE_NEW_PROCESS_GROUP` and send `signal.CTRL_BREAK_EVENT`. Even a
  forceful kill loses no acknowledged write that the append-only file has handed to the operating
  system (see group commit above); only a power loss can cost the writes not yet fsynced.
- Every 100 ms the cron task purges expired keys and runs the persistence duties (everysec fsync,
  automatic snapshots and rewrites), like Redis' `serverCron`.
