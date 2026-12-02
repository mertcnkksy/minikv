# Command Reference

MiniKV implements **55 commands**. This list is checked against the command registry by
`tests/test_docs.py`, so a command cannot be added or removed without updating this page.
Behaviour that Redis also has is verified against a real `redis-server` by the differential tests
(see [COMPATIBILITY.md](COMPATIBILITY.md)).

Conventions:

- **Arity** follows Redis: the number of words including the command name; a negative number
  means "at least". A wrong count gets `ERR wrong number of arguments for '<name>' command`.
- **denyoom**: refused with an `OOM` error when the memory limit is exceeded and nothing can be
  evicted (see [ARCHITECTURE.md](ARCHITECTURE.md#memory-limit-and-eviction)). Same flags as Redis.
- **no auth**: allowed before a connection has authenticated (see [SECURITY.md](SECURITY.md)).
  `QUIT` is handled by the connection itself and is always allowed.
- Command names and options are case-insensitive; keys, values, fields and members are
  case-sensitive and binary-safe.

## Strings and keys

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `PING [message]` | -1 | | `PONG`, or the message |
| `SET key value [NX\|XX] [EX s\|PX ms\|EXAT ts\|PXAT ms-ts\|KEEPTTL]` | -3 | denyoom | `OK`, or nil if `NX`/`XX` fails |
| `GET key` | 2 | | Value or nil |
| `DEL key [key ...]` | -2 | | Number of keys removed |
| `EXISTS key [key ...]` | -2 | | Number of existing keys (repeats count again) |
| `KEYS pattern` | 2 | | Matching keys, **sorted** |
| `TYPE key` | 2 | | `string`, `hash`, `list`, `set` or `none` |
| `INCR key` | 2 | denyoom | New value |
| `DECR key` | 2 | denyoom | New value |
| `INCRBY key increment` | 3 | denyoom | New value |
| `DECRBY key decrement` | 3 | denyoom | New value |

- A plain `SET` removes any expiry; `KEEPTTL` keeps it. `SET` overwrites a key of any type.
- `INCR` and friends treat a missing key as `0`, keep the key's expiry, and fail with
  `ERR value is not an integer or out of range` or `ERR increment or decrement would overflow`.
- `KEYS` supports Redis glob syntax: `*`, `?`, `[abc]`, `[^abc]`, `[a-z]` and `\` escapes.

## Hashes

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `HSET key field value [field value ...]` | -4 | denyoom | Number of new fields |
| `HGET key field` | 3 | | Value or nil |
| `HMGET key field [field ...]` | -3 | | List, nil for missing fields |
| `HDEL key field [field ...]` | -3 | | Number of fields removed |
| `HGETALL key` | 2 | | `[field1, value1, field2, value2, ...]` |
| `HEXISTS key field` | 3 | | `1` or `0` |
| `HLEN key` | 2 | | Number of fields |
| `HKEYS key` | 2 | | All fields |
| `HVALS key` | 2 | | All values |
| `HINCRBY key field increment` | 4 | denyoom | New value |

## Lists

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `LPUSH key element [element ...]` | -3 | denyoom | New length (`LPUSH k a b` gives `b a`) |
| `RPUSH key element [element ...]` | -3 | denyoom | New length |
| `LPOP key [count]` | -2 | | Element, list of elements, or nil |
| `RPOP key [count]` | -2 | | Element, list of elements, or nil |
| `LRANGE key start stop` | 4 | | Inclusive range; negative indexes count from the end |
| `LLEN key` | 2 | | Length |
| `LINDEX key index` | 3 | | Element or nil |

## Sets

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `SADD key member [member ...]` | -3 | denyoom | Number of members added |
| `SREM key member [member ...]` | -3 | | Number of members removed |
| `SMEMBERS key` | 2 | | All members, **sorted** |
| `SISMEMBER key member` | 3 | | `1` or `0` |
| `SCARD key` | 2 | | Number of members |
| `SINTER key [key ...]` | -2 | | Intersection, **sorted** (missing keys are empty sets) |
| `SUNION key [key ...]` | -2 | | Union, **sorted** |
| `SDIFF key [key ...]` | -2 | | Difference, **sorted** |

Rules shared by hashes, lists and sets (all as in Redis):

- A command on a key of another type fails with
  `WRONGTYPE Operation against a key holding the wrong kind of value`.
- A container is created by its first write and **deleted when it becomes empty**.
- Changing a container keeps the key's expiry.

## Expiry

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `EXPIRE key seconds [NX\|XX\|GT\|LT]` | -3 | | `1` if the expiry was set, else `0` |
| `PEXPIRE key milliseconds [NX\|XX\|GT\|LT]` | -3 | | `1` / `0` |
| `EXPIREAT key unix-seconds [NX\|XX\|GT\|LT]` | -3 | | `1` / `0` |
| `PEXPIREAT key unix-ms [NX\|XX\|GT\|LT]` | -3 | | `1` / `0` |
| `TTL key` | 2 | | Seconds left, `-1` (no expiry) or `-2` (no key) |
| `PTTL key` | 2 | | Milliseconds left, `-1` or `-2` |
| `EXPIRETIME key` | 2 | | Unix time in seconds, `-1` or `-2` |
| `PEXPIRETIME key` | 2 | | Unix time in milliseconds, `-1` or `-2` |
| `PERSIST key` | 2 | | `1` if an expiry was removed, else `0` |

Flags: `NX` only if the key has no expiry, `XX` only if it has one, `GT`/`LT` only if the new
expiry is later/earlier (no expiry counts as infinite). An expiry in the past deletes the key.
Expiry times are stored as integer milliseconds since the Unix epoch.

## Key introspection

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `OBJECT FREQ\|IDLETIME\|HELP [key]` | -2 | | LFU counter (only under an `*-lfu` policy), idle seconds (not under `*-lfu`), or help lines |

`OBJECT ENCODING` and `OBJECT REFCOUNT` are not implemented: MiniKV has no Redis encodings.

## Server and connection

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `ECHO message` | 2 | | The message |
| `DBSIZE` | 1 | | Number of keys |
| `FLUSHDB [ASYNC\|SYNC]` | -1 | | `OK` (both modes delete synchronously) |
| `HELLO [protover [AUTH username password] [SETNAME clientname]]` | -1 | no auth | Server information; only protocol `2` (`HELLO 3` gets `NOPROTO`) |
| `AUTH [username] password` | -2 | no auth | `OK`, or a `WRONGPASS` error |

`QUIT` (connection-level, not in the registry) replies `OK` and closes the connection.

## Persistence

| Command | Arity | Flags | Reply |
|---------|------:|-------|-------|
| `SAVE` | 1 | | `OK` after a synchronous snapshot |
| `BGSAVE` | 1 | | `Background saving started` |
| `BGREWRITEAOF` | 1 | | `Background append only file rewriting started` |
| `LASTSAVE` | 1 | | Unix time of the last successful snapshot |

On a database without persistence (for example the embedded shell) these commands fail with
`ERR persistence is not configured`.

## Shell-only commands

The interactive shell (`minikv`, `minikv connect`) also understands `HELP [command]` and `EXIT`.
They are handled by the shell and never sent to a server.

## Not implemented

Everything else, notably `SCAN`, `INFO`, `CONFIG`, `CLIENT`, `MULTI`/`EXEC`, Pub/Sub, scripting,
streams, sorted sets, `SELECT` (one database only) and `ACL`. A client sending them gets
`ERR unknown command '<name>', with args beginning with: ...`, the same reply Redis gives for an
unknown command. See [COMPATIBILITY.md](COMPATIBILITY.md).
