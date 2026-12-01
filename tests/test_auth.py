"""Password authentication: AUTH, HELLO ... AUTH, NOAUTH, sessions, sources and leaks.

Passwords here are obviously fake ("test-only-..."); none is real.
"""

from __future__ import annotations

import logging
import pickle
import socket
from collections.abc import Callable
from pathlib import Path

import pytest

from minikv import Database
from minikv.auth import (
    PASSWORD_ENV,
    PASSWORD_FILE_ENV,
    PasswordSourceError,
    Secret,
    check_credentials,
    read_password_file,
    resolve_password,
)
from minikv.benchmark import BenchmarkConfig
from minikv.client import AuthenticationError, MiniKVClient
from minikv.commands import default_registry
from minikv.commands.base import CommandSpec, Session
from minikv.commands.server import HELLO_NOAUTH, NO_PASSWORD_CONFIGURED
from minikv.errors import CommandError, NoAuthError, UnsupportedProtocolError, WrongPassError
from minikv.persistence import PersistenceConfig, PersistenceManager
from minikv.protocol import encode_command, encode_response
from minikv.responses import OK
from minikv.server import ServerConfig
from tests.helpers import ServerThread, connect, recv_exactly, recv_until_closed

PASSWORD = "test-only-password"
WRONGPASS = b"-WRONGPASS invalid username-password pair or user is disabled.\r\n"
NOAUTH = b"-NOAUTH Authentication required.\r\n"


def resp(*commands: list[str]) -> bytes:
    return b"".join(encode_command(command) for command in commands)


def exchange(sock: socket.socket, data: bytes, expected: bytes) -> bytes:
    sock.sendall(data)
    return recv_exactly(sock, len(expected))


@pytest.fixture
def secured(server_factory: Callable[..., ServerThread]) -> ServerThread:
    return server_factory(password=Secret(PASSWORD))


# --- the Secret type ---------------------------------------------------------------------


def test_secret_never_shows_the_password() -> None:
    secret = Secret(PASSWORD)
    for text in (repr(secret), str(secret), f"{secret}", repr([secret]), repr({"p": secret})):
        assert PASSWORD not in text
    assert secret.reveal() == PASSWORD
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(TypeError):
        hash(secret)
    assert (secret == Secret(PASSWORD)) is False  # no equality, only matches()


def test_secret_matches_in_constant_time_terms() -> None:
    secret = Secret("päss-wörd")
    assert secret.matches("päss-wörd")
    assert not secret.matches("päss-wörd ")
    assert not secret.matches("")
    assert not secret.matches("PÄSS-WÖRD")
    binary = "\udcff\udcfe"  # bytes that are not UTF-8, as the RESP parser decodes them
    assert Secret(binary).matches(binary)


@pytest.mark.parametrize("value", ["", None, b"bytes"])
def test_secret_rejects_invalid_values(value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        Secret(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("password", "user", "candidate", "ok"),
    [
        (None, "default", "anything", True),  # Redis' default user is "nopass"
        (None, "other", "anything", False),
        (PASSWORD, "default", PASSWORD, True),
        (PASSWORD, "default", "wrong", False),
        (PASSWORD, "DEFAULT", PASSWORD, False),  # user names are case-sensitive
        (PASSWORD, "other", PASSWORD, False),
    ],
)
def test_check_credentials(password: str | None, user: str, candidate: str, ok: bool) -> None:
    secret = Secret(password) if password else None
    assert check_credentials(secret, user, candidate) is ok


# --- password sources ----------------------------------------------------------------------


@pytest.mark.parametrize("content", [b"test-only\n", b"test-only\r\n", b"test-only"])
def test_password_file_line_endings(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "pw"
    path.write_bytes(content)
    assert read_password_file(path).reveal() == "test-only"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "is empty"),
        (b"\n", "is empty"),
        (b"one\ntwo\n", "single line"),
        (b"\xff\xfe", "not valid UTF-8"),
        (b"x" * 70_000, "too large"),
    ],
)
def test_bad_password_files(tmp_path: Path, content: bytes, message: str) -> None:
    path = tmp_path / "pw"
    path.write_bytes(content)
    with pytest.raises(PasswordSourceError, match=message):
        read_password_file(path)


def test_missing_password_file(tmp_path: Path) -> None:
    with pytest.raises(PasswordSourceError, match="cannot read password file"):
        read_password_file(tmp_path / "missing")


def test_resolve_password_sources(tmp_path: Path) -> None:
    path = tmp_path / "pw"
    path.write_text("from-file\n")
    assert resolve_password(environ={}) is None
    option = resolve_password(option="from-option", environ={})
    assert option is not None and option.reveal() == "from-option"
    from_file = resolve_password(file=path, environ={})
    assert from_file is not None and from_file.reveal() == "from-file"
    env = resolve_password(environ={PASSWORD_ENV: "from-env"})
    assert env is not None and env.reveal() == "from-env"
    env_file = resolve_password(environ={PASSWORD_FILE_ENV: str(path)})
    assert env_file is not None and env_file.reveal() == "from-file"
    asked = resolve_password(prompt=True, environ={}, ask=lambda prompt: "typed")
    assert asked is not None and asked.reveal() == "typed"


@pytest.mark.parametrize(
    ("kwargs", "environ", "named"),
    [
        ({"option": "a"}, {PASSWORD_ENV: "b"}, "--requirepass, MINIKV_PASSWORD"),
        ({}, {PASSWORD_ENV: "a", PASSWORD_FILE_ENV: "f"}, "MINIKV_PASSWORD, MINIKV_PASSWORD_FILE"),
        ({"option": "a", "prompt": True}, {}, "--requirepass, --askpass"),
    ],
)
def test_several_password_sources_are_an_error(
    kwargs: dict[str, object], environ: dict[str, str], named: str
) -> None:
    with pytest.raises(PasswordSourceError, match="more than once") as error:
        resolve_password(environ=environ, **kwargs)  # type: ignore[arg-type]
    assert named in str(error.value)
    assert "'a'" not in str(error.value) and "'b'" not in str(error.value)


def test_empty_password_source_is_an_error() -> None:
    with pytest.raises(PasswordSourceError, match="MINIKV_PASSWORD is empty"):
        resolve_password(environ={PASSWORD_ENV: ""})
    with pytest.raises(PasswordSourceError, match="--requirepass is empty"):
        resolve_password(option="", environ={})


# --- the engine with a session --------------------------------------------------------------


def session() -> Session:
    return Session(Secret(PASSWORD))


def test_embedded_api_never_authenticates() -> None:
    db = Database()
    assert db.execute("SET", "k", "v").value == "OK"  # type: ignore[union-attr]
    with pytest.raises(CommandError, match="called without any password configured"):
        db.execute("AUTH", "anything")
    assert db.execute("AUTH", "default", "anything").value == "OK"  # type: ignore[union-attr]
    with pytest.raises(WrongPassError):
        db.execute("AUTH", "other", "anything")
    assert db.execute("HELLO", "2", "AUTH", "default", "x")[0] == "server"  # type: ignore[index]


def test_unauthenticated_session_gets_noauth() -> None:
    db = Database()
    client = session()
    with pytest.raises(NoAuthError, match=r"^NOAUTH Authentication required\.$"):
        db.execute("GET", "k", session=client)
    # As in Redis, unknown commands and wrong argument counts are reported first.
    with pytest.raises(CommandError, match="unknown command 'NOSUCH'"):
        db.execute("NOSUCH", "x", session=client)
    with pytest.raises(CommandError, match="wrong number of arguments for 'get'"):
        db.execute("GET", session=client)


def _minimal_call(name: str, arity: int) -> list[str]:
    return [name, *["x"] * (abs(arity) - 1)]


@pytest.mark.parametrize(
    "spec", [spec for spec in default_registry() if not spec.no_auth], ids=lambda spec: spec.name
)
def test_every_other_command_needs_authentication(spec: CommandSpec) -> None:
    db = Database()
    db.execute("SET", "x", "kept")
    with pytest.raises(NoAuthError):
        db.execute(*_minimal_call(spec.name, spec.arity), session=session())
    assert db.execute("GET", "x") == "kept"
    assert db.storage.dirty == 1


def test_noauth_has_no_side_effects(clock: object) -> None:
    from minikv.clock import ManualClock

    assert isinstance(clock, ManualClock)
    db = Database(clock=clock)
    logged: list[list[str]] = []
    db.add_write_listener(lambda commands: logged.extend(list(c) for c in commands))
    db.execute("SET", "gone", "v", "PX", "10")
    clock.advance(milliseconds=10)
    logged.clear()
    with pytest.raises(NoAuthError):
        db.execute("FLUSHDB", session=session())
    assert logged == []  # not even the expired key's DEL: nothing ran
    assert db.storage.peek("gone") is None  # lazily invisible, but not purged and logged yet


def test_auth_command() -> None:
    db = Database()
    client = session()
    with pytest.raises(WrongPassError):
        db.execute("AUTH", "wrong", session=client)
    with pytest.raises(WrongPassError):
        db.execute("AUTH", "other-user", PASSWORD, session=client)
    with pytest.raises(WrongPassError):
        db.execute("AUTH", "DEFAULT", PASSWORD, session=client)
    assert not client.authenticated
    with pytest.raises(CommandError, match="^ERR syntax error$"):
        db.execute("AUTH", "a", "b", "c", session=client)
    with pytest.raises(CommandError, match="wrong number of arguments for 'auth'"):
        db.execute("AUTH", session=client)
    assert db.execute("AUTH", PASSWORD, session=client).value == "OK"  # type: ignore[union-attr]
    assert client.authenticated
    assert db.execute("GET", "k", session=client) is None
    # A later failed AUTH does not log the connection out (as in Redis).
    with pytest.raises(WrongPassError):
        db.execute("AUTH", "wrong", session=client)
    assert client.authenticated
    other = session()
    assert db.execute("auth", "default", PASSWORD, session=other) == OK


def test_hello_and_authentication() -> None:
    db = Database()
    client = session()
    for command in (["HELLO"], ["HELLO", "2"], ["HELLO", "2", "SETNAME", "app"]):
        with pytest.raises(NoAuthError) as error:
            db.execute(*command, session=client)
        assert str(error.value) == f"NOAUTH {HELLO_NOAUTH}"
    with pytest.raises(CommandError, match="^ERR Syntax error in HELLO option 'AUTH'$"):
        db.execute("HELLO", "2", "AUTH", "default", session=client)
    with pytest.raises(CommandError, match="^ERR Syntax error in HELLO option 'foo'$"):
        db.execute("HELLO", "2", "foo", session=client)
    with pytest.raises(CommandError, match="Client names cannot contain spaces"):
        db.execute("HELLO", "2", "AUTH", "default", PASSWORD, "SETNAME", "my app", session=client)
    assert not client.authenticated  # the name was invalid: nothing was applied
    with pytest.raises(WrongPassError):
        db.execute("HELLO", "2", "AUTH", "default", "wrong", session=client)
    with pytest.raises(UnsupportedProtocolError):  # MiniKV speaks RESP2 only
        db.execute("HELLO", "3", "AUTH", "default", PASSWORD, session=client)
    assert not client.authenticated
    reply = db.execute("HELLO", "2", "auth", "default", PASSWORD, "setname", "app", session=client)
    assert isinstance(reply, list) and reply[:2] == ["server", "minikv"]
    assert client.authenticated and client.name == "app"


def test_session_repr_hides_the_password() -> None:
    assert PASSWORD not in repr(session())
    assert PASSWORD not in repr(ServerConfig(password=Secret(PASSWORD)))
    assert PASSWORD not in repr(BenchmarkConfig(password=Secret(PASSWORD)))
    assert PASSWORD not in repr(MiniKVClient(password=PASSWORD))


# --- over the network ------------------------------------------------------------------------


def test_server_without_password_needs_no_auth(server: ServerThread) -> None:
    with connect(server.port) as sock:
        assert exchange(sock, resp(["PING"]), b"+PONG\r\n") == b"+PONG\r\n"
        expected = f"-ERR {NO_PASSWORD_CONFIGURED}\r\n".encode()
        assert exchange(sock, resp(["AUTH", "x"]), expected) == expected


def test_noauth_auth_and_pipelining(secured: ServerThread) -> None:
    with connect(secured.port) as sock:
        assert exchange(sock, resp(["SET", "k", "v"]), NOAUTH) == NOAUTH
        assert exchange(sock, resp(["AUTH", "wrong"]), WRONGPASS) == WRONGPASS
        # One write: a refused GET, the AUTH, then the GET again.
        expected = NOAUTH + b"+OK\r\n" + b"$-1\r\n"
        sent = resp(["GET", "k"], ["AUTH", PASSWORD], ["GET", "k"])
        assert exchange(sock, sent, expected) == expected
    assert secured.db.execute("EXISTS", "k") == 0  # the refused SET never ran


def test_inline_commands_need_authentication_too(secured: ServerThread) -> None:
    with connect(secured.port) as sock:
        assert exchange(sock, b"FLUSHDB\r\n", NOAUTH) == NOAUTH
        assert exchange(sock, f"AUTH {PASSWORD}\r\n".encode(), b"+OK\r\n") == b"+OK\r\n"
        assert exchange(sock, b"PING\r\n", b"+PONG\r\n") == b"+PONG\r\n"


def test_authentication_is_per_connection(secured: ServerThread) -> None:
    with connect(secured.port) as first, connect(secured.port) as second:
        assert exchange(first, resp(["AUTH", PASSWORD]), b"+OK\r\n") == b"+OK\r\n"
        assert exchange(first, resp(["SET", "k", "v"]), b"+OK\r\n") == b"+OK\r\n"
        assert exchange(second, resp(["GET", "k"]), NOAUTH) == NOAUTH
    with connect(secured.port) as again:  # a new connection starts unauthenticated
        assert exchange(again, resp(["GET", "k"]), NOAUTH) == NOAUTH


def test_hello_auth_over_the_network(secured: ServerThread) -> None:
    info = encode_response(Database().execute("HELLO", "2"))
    with connect(secured.port) as sock:
        assert exchange(sock, resp(["HELLO", "2", "AUTH", "default", PASSWORD]), info) == info
        assert exchange(sock, resp(["PING"]), b"+PONG\r\n") == b"+PONG\r\n"
    with connect(secured.port) as sock:
        assert exchange(sock, resp(["HELLO", "2", "AUTH", "default", "x"]), WRONGPASS) == WRONGPASS


def test_quit_works_without_authentication(secured: ServerThread) -> None:
    with connect(secured.port) as sock:
        sock.sendall(resp(["QUIT"]))
        assert recv_until_closed(sock) == b"+OK\r\n"


@pytest.mark.parametrize(
    "command",
    [["GET", "k"], ["SET", "k", "v"], ["FLUSHDB"], ["SAVE"], ["BGSAVE"], ["BGREWRITEAOF"],
     ["LASTSAVE"], ["KEYS", "*"], ["DBSIZE"], ["PING"], ["OBJECT", "FREQ", "k"]],
)
def test_unauthenticated_commands_are_refused(
    server_factory: Callable[..., ServerThread], tmp_path: Path, command: list[str]
) -> None:
    database = Database()
    database.execute("SET", "k", "kept")
    manager = PersistenceManager(database, PersistenceConfig(directory=tmp_path, aof_enabled=True))
    running = server_factory(database, persistence=manager, password=Secret(PASSWORD))
    with connect(running.port) as sock:
        assert exchange(sock, resp(command), NOAUTH) == NOAUTH
    assert running.db.execute("GET", "k") == "kept"
    assert not (tmp_path / "dump.mkv").exists()


def test_client_authenticates_every_new_connection(secured: ServerThread) -> None:
    client = MiniKVClient(port=secured.port, password=PASSWORD)
    assert client.execute("SET", "k", "v").value == "OK"  # type: ignore[union-attr]
    client.close()  # e.g. the server restarted or the network dropped
    assert client.execute("GET", "k") == "v"
    assert client.pipeline([["GET", "k"], ["PING"]]) == ["v", client.execute("PING")]
    client.close()
    with MiniKVClient(port=secured.port, password=PASSWORD, username="default") as named:
        assert named.execute("GET", "k") == "v"


def test_client_with_wrong_password_sends_nothing_else(secured: ServerThread) -> None:
    client = MiniKVClient(port=secured.port, password="wrong-test-only")
    with pytest.raises(AuthenticationError, match="WRONGPASS"):
        client.execute("SET", "should-not-exist", "v")
    assert not client.connected
    assert secured.db.execute("EXISTS", "should-not-exist") == 0
    with pytest.raises(AuthenticationError):  # and never retried with the command
        client.pipeline([["SET", "should-not-exist", "v"]])
    assert secured.db.execute("EXISTS", "should-not-exist") == 0


def test_embedded_database_of_a_secured_server_is_unaffected(secured: ServerThread) -> None:
    assert secured.db.execute("SET", "local", "v").value == "OK"  # type: ignore[union-attr]
    assert secured.db.execute("GET", "local") == "v"


def test_password_never_reaches_disk_or_logs(
    server_factory: Callable[..., ServerThread], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    database = Database()
    config = PersistenceConfig(directory=tmp_path, aof_enabled=True, save_rules=((3600, 1),))
    manager = PersistenceManager(database, config)
    running = server_factory(database, persistence=manager, password=Secret(PASSWORD))
    with MiniKVClient(port=running.port) as raw:  # no automatic AUTH
        replies = raw.pipeline([["AUTH", "wrong-" + PASSWORD], ["AUTH", PASSWORD],
                                ["SET", "k", "v"], ["HELLO", "2", "AUTH", "default", PASSWORD],
                                ["AUTHH", PASSWORD]])
        assert replies[2] == raw.execute("SET", "k", "v")
    client = MiniKVClient(port=running.port, password=PASSWORD)
    client.execute("SET", "k2", "v2")
    client.execute("SAVE")
    client.execute("BGREWRITEAOF")
    client.close()
    running.stop()
    for path in tmp_path.iterdir():
        assert PASSWORD.encode() not in path.read_bytes(), path.name
    assert PASSWORD not in caplog.text
    assert "AUTH" not in "".join(path.read_text("latin-1") for path in tmp_path.iterdir())
