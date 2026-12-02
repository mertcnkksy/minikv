# Security

MiniKV implements the access control of a single-user Redis: one password, protected mode and
TLS. These features follow Redis' behaviour and are covered by tests, including differential tests
against a real Redis, but **they have not been audited**. MiniKV is a learning and portfolio
project; do not use it to guard data that matters.

## Threat model in one paragraph

The features below protect a MiniKV server from clients that can reach its port but do not know
the password, and protect the password and the data from passive observers on the network (with
TLS). They do not protect against anyone who can read the server's files, memory or process
list, against a client that knows the password (every authenticated client can read and change
everything), or against denial of service: there is no rate limiting, no per-client memory limit
beyond the protocol limits, and an authenticated client can, for example, run `KEYS *` on a large
dataset or `FLUSHDB`.

## Authentication

```bash
python3 -c "import pathlib, secrets; pathlib.Path('minikv_password.txt').write_text(secrets.token_urlsafe(32) + '\n')"
chmod 600 minikv_password.txt                # only you (the server runs as you here)
minikv serve --requirepass-file minikv_password.txt
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect
minikv connect --askpass                     # prompts without echoing
redis-cli -p 6380 --askpass                  # or REDISCLI_AUTH=... redis-cli -p 6380
```

- Redis' `requirepass` model: one password for the `default` user. A new connection may run only
  `AUTH`, `HELLO` (to authenticate) and `QUIT`; any other command gets
  `NOAUTH Authentication required.` and has no side effect: the check runs before the database
  lock, so nothing expires, is evicted or is logged. As in Redis, an unknown command or a wrong
  argument count is reported before `NOAUTH`.
- `AUTH password`, `AUTH default password` and `HELLO 2 AUTH default password` authenticate the
  connection. A wrong pair gets `WRONGPASS invalid username-password pair or user is disabled.`
  A failed `AUTH` on an authenticated connection leaves it authenticated (as in Redis).
  Authentication belongs to one connection; a reconnect must authenticate again.
- Without a configured password, `AUTH default <anything>` succeeds and `AUTH <password>` gets
  Redis' `AUTH <password> called without any password configured for the default user...` error.
- Passwords are compared in constant time (`hmac.compare_digest`). In the code they are
  `minikv.auth.Secret` values: masked in `repr()` and `str()`, not picklable, and compared by
  identity only with `==`. They are never written to the append-only file or snapshots (`AUTH`
  and `HELLO` are not writes), never logged and never put into an error message; the interactive
  shell keeps `AUTH` and `HELLO ... AUTH` lines out of its history. Tests check the AOF, the
  snapshot and the logs for the password.
- The embedded `Database` has no connections and never asks for a password.

### Password sources

The server takes **exactly one** of `--requirepass-file FILE`, `MINIKV_PASSWORD_FILE`,
`MINIKV_PASSWORD` or `--requirepass PASSWORD`. Two sources, an empty password, or a file with more
than one line stop the server with exit code 2, so a forgotten environment variable can never
silently replace the password you meant. Prefer a file: options are visible to other local users
in the process list, and the server logs a warning when `--requirepass` is used.

A password file holds one line; a final `\n` or `\r\n` is ignored. It must be UTF-8: a UTF-16
file (what `>` writes in Windows PowerShell 5.1) is refused, and a byte order mark written by some
editors becomes part of the password. The Python one-liner above works in bash and PowerShell (use
`python` on Windows).

The clients (`minikv connect`, `minikv benchmark`) read the password from `--password-file`,
`--askpass` (a prompt without echo), `MINIKV_PASSWORD_FILE` or `MINIKV_PASSWORD`; they have no
option that takes the password itself. `MiniKVClient(password=..., username=...)` authenticates
every new connection before sending anything else; if that fails it raises `AuthenticationError`,
closes the connection and sends no command. A failed write is never resent automatically.

Subcommand options are never abbreviated: before 0.9.0, `--password X` was silently expanded to
`--password-file X`, which would have read a file named after the password.

## Protected mode

With `--protected-mode yes` (the default) and **no password**, the server accepts clients only
from loopback addresses (`127.0.0.0/8`, `::1`, IPv4-mapped `::ffff:127.0.0.1`), judged by the
socket's real peer address, never by anything the client sends. Other clients get one `-DENIED`
error and are disconnected, even with an explicit `--host 0.0.0.0`, as in Redis. Set a password to
accept remote clients (they must then authenticate) or, only on a network you trust,
`--protected-mode no`; the server logs a warning when it accepts remote clients without a password.
The default bind address is `127.0.0.1`.

## TLS

```bash
minikv serve --tls --tls-cert-file server.pem --tls-key-file server.key \
    --requirepass-file minikv_password.txt
MINIKV_PASSWORD_FILE=minikv_password.txt minikv connect --tls --tls-ca-file ca.pem
redis-cli -p 6380 --tls --cacert ca.pem --askpass
```

- Standard `ssl` module and asyncio's TLS support: TLS 1.2 minimum, TLS 1.3 where available, the
  platform's default ciphers. No custom cryptography.
- A TLS listener speaks only TLS: a plaintext client fails the handshake and is disconnected. A
  handshake that does not finish within 10 seconds is aborted.
- The server refuses to start, before loading any data, if the certificate or key is missing,
  unreadable, mismatched or encrypted (encrypted keys are not supported).
- Clients verify the certificate chain and the host name by default (`--tls-ca-file` for a private
  CA, `--tls-server-name` when connecting by another name). A failed verification is an error,
  never a fallback to plaintext.
- TLS and passwords combine; with TLS the password does not cross the network in clear text.
- Not supported: client certificates (mutual TLS), certificate reloading, cipher selection.
- The certificates and keys in [`tests/tls/`](../tests/tls/README.md) are **test-only**: their
  private keys are public. Never use them outside the test suite.

Settings can also come from the environment: `MINIKV_TLS=yes`, `MINIKV_TLS_CERT_FILE`,
`MINIKV_TLS_KEY_FILE` (server), `MINIKV_TLS_CA_FILE`, `MINIKV_TLS_SERVER_NAME` (clients). Options
win over the environment.

## Docker and Compose

- The image runs as the unprivileged `minikv` user and keeps protected mode on. Without a password
  it answers only its own loopback interface (the health check); clients through a published port
  get `DENIED`. Set a password before publishing the port, and publish it on `127.0.0.1` unless
  other machines must connect (then also use TLS).
- The health check (`minikv connect PING`) reads the same `MINIKV_PASSWORD*` and `MINIKV_TLS*`
  variables as the server. It connects to `127.0.0.1`, so with your own certificate either include
  `127.0.0.1` in its subject alternative names or set `MINIKV_TLS_SERVER_NAME`.
- `docker-compose.yml` publishes `127.0.0.1:6380` and reads the password from the Compose secret
  `minikv_password.txt`. `.gitignore` and `.dockerignore` keep that file out of Git and out of the
  build context.

### Password file permissions

A Compose file secret, like a `-v` mount, is a bind mount: the file keeps its host owner and mode
inside the container, and Compose ignores `uid`, `gid` and `mode` for file secrets outside Swarm.
The server runs as the `minikv` user, so that user must be able to read the file — and nobody else
should. On Linux:

```bash
uid=$(docker compose run --rm --no-deps --entrypoint id minikv -u)   # or: docker run --rm --entrypoint id minikv -u
sudo chown "$uid:$(id -g)" minikv_password.txt && sudo chmod 440 minikv_password.txt
```

This makes the container user the owner, gives your group read access (for
`minikv connect` on the host), and leaves other local users without access. Avoid `chmod 644`,
which lets every local user read the password. On Docker Desktop (Windows, macOS), files are
shared without Unix owners; keep the file in your own user folder, where your account's
permissions protect it.

## Differences from Redis

- No ACL: one `default` user, no `ACL` command, no `CONFIG SET requirepass`, no password rotation
  without a restart.
- The `DENIED` message has MiniKV's own wording (it names MiniKV's options instead of Redis'
  `CONFIG SET`); the outcome, one error and then the connection closes, is the same.
- `HELLO` without authentication returns Redis 8's text for the `NOAUTH` error
  (`...the HELLO <proto> AUTH <user> <pass> option...`); Redis 7.0 omits `<proto>`.
- TLS is switched on for the one listening port (`--tls`) instead of Redis' separate `tls-port`.

## Known limitations

- No rate limiting of `AUTH` attempts: use a long random password.
- One password, no rotation without a restart, no client certificates.
- The password is an ordinary Python `str` in the server's memory while it runs.
- Any authenticated client can run expensive commands: `KEYS` scans every key and `FLUSHDB`
  deletes everything. (Patterns with many `*` no longer make `KEYS` slow; see
  [COMPATIBILITY.md](COMPATIBILITY.md#glob-matching).)
- The features have tests but no independent security review.

## Reporting a problem

Open an issue on GitHub. Do not include passwords, private keys or data you care about.
