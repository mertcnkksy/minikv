"""TLS on the listener and in the client, with the test-only certificates in tests/tls."""

from __future__ import annotations

import asyncio
import socket
import ssl
from collections.abc import Callable
from pathlib import Path

import pytest

from minikv import Database
from minikv.auth import Secret
from minikv.client import AuthenticationError, MiniKVClient
from minikv.persistence import PersistenceConfig, PersistenceManager
from minikv.server import MiniKVServer, ServerConfig
from minikv.tls import TLSConfig, TLSConfigError, create_client_context, create_server_context
from tests.helpers import ServerThread, recv_until_closed, wait_for

CERTS = Path(__file__).parent / "tls"
CA = CERTS / "ca.pem"
PASSWORD = "test-only-password"


def tls(name: str = "server", handshake_timeout: float = 10.0) -> TLSConfig:
    return TLSConfig(CERTS / f"{name}.pem", CERTS / f"{name}.key", handshake_timeout)


def tls_client(port: int, **kwargs: object) -> MiniKVClient:
    kwargs.setdefault("tls_ca_file", CA)
    return MiniKVClient(port=port, tls=True, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def tls_server(server_factory: Callable[..., ServerThread]) -> ServerThread:
    return server_factory(tls=tls())


# --- contexts and configuration ------------------------------------------------------------


def test_contexts_require_tls_1_2_and_verify_by_default() -> None:
    server = create_server_context(tls())
    assert server.minimum_version == ssl.TLSVersion.TLSv1_2
    client = create_client_context(CA)
    assert client.minimum_version == ssl.TLSVersion.TLSv1_2
    assert client.check_hostname and client.verify_mode == ssl.CERT_REQUIRED
    system = create_client_context()  # the system's CAs
    assert system.check_hostname and system.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.parametrize(
    ("cert", "key", "message"),
    [
        ("missing.pem", "server.key", "cannot load TLS certificate"),
        ("server.pem", "missing.key", "cannot load TLS certificate"),
        ("server.pem", "wrong-host.key", "KEY_VALUES_MISMATCH|key values mismatch"),
        ("server.key", "server.key", "cannot load TLS certificate"),  # not a certificate
        ("server.pem", "encrypted.key", "encrypted private keys are not supported"),
    ],
)
def test_bad_certificate_or_key_is_refused(cert: str, key: str, message: str) -> None:
    with pytest.raises(TLSConfigError, match=message) as error:
        create_server_context(TLSConfig(CERTS / cert, CERTS / key))
    assert "BEGIN" not in str(error.value)  # file names only, never contents


def test_bad_ca_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TLSConfigError, match="cannot load TLS CA file"):
        create_client_context(tmp_path / "missing.pem")


def test_handshake_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError):
        tls(handshake_timeout=0)


def test_server_refuses_to_start_before_loading_data(tmp_path: Path) -> None:
    database = Database()
    database.execute("SET", "k", "v")
    manager = PersistenceManager(database, PersistenceConfig(directory=tmp_path, aof_enabled=True))
    config = ServerConfig(port=0, tls=TLSConfig(CERTS / "server.pem", CERTS / "wrong-host.key"))
    server = MiniKVServer(database, config, manager)
    with pytest.raises(TLSConfigError):
        asyncio.run(server.start())
    assert not server.is_serving
    assert list(tmp_path.iterdir()) == []  # nothing was loaded or created


# --- connections ---------------------------------------------------------------------------


def test_tls_round_trip(tls_server: ServerThread) -> None:
    with tls_client(tls_server.port) as client:
        assert client.execute("SET", "k", "v").value == "OK"  # type: ignore[union-attr]
        assert client.execute("GET", "k") == "v"
        version = client._sock.version()  # type: ignore[union-attr]
    assert version in ({"TLSv1.3"} if ssl.HAS_TLSv1_3 else {"TLSv1.2"})


def test_tls_by_server_name_and_ipv4_address(tls_server: ServerThread) -> None:
    with MiniKVClient("localhost", tls_server.port, tls=True, tls_ca_file=CA) as by_name:
        assert by_name.execute("PING")
    with tls_client(tls_server.port, tls_server_name="localhost") as by_sni:
        assert by_sni.execute("PING")


def test_untrusted_certificate_is_rejected(server_factory: Callable[..., ServerThread]) -> None:
    running = server_factory(tls=tls("untrusted-server"))
    client = tls_client(running.port)
    with pytest.raises(ConnectionError, match="TLS handshake .* failed: .*certificate"):
        client.execute("PING")
    assert not client.connected


def test_host_name_mismatch_is_rejected(server_factory: Callable[..., ServerThread]) -> None:
    running = server_factory(tls=tls("wrong-host"))
    with pytest.raises(ConnectionError, match="TLS handshake .* failed: IP address mismatch"):
        tls_client(running.port).execute("PING")
    with pytest.raises(ConnectionError, match="[Hh]ostname mismatch"):
        tls_client(running.port, tls_server_name="localhost").execute("PING")


def test_plaintext_client_is_refused_by_tls_listener(tls_server: ServerThread) -> None:
    with socket.create_connection(("127.0.0.1", tls_server.port), timeout=5) as sock:
        sock.sendall(b"PING\r\n")
        try:
            data = recv_until_closed(sock)
        except ConnectionResetError:
            data = b""
    assert b"PONG" not in data and not data.startswith(b"-")  # no RESP over plaintext
    assert wait_for(lambda: tls_server.server.client_count == 0)


def test_tls_client_never_falls_back_to_plaintext(server: ServerThread) -> None:
    client = tls_client(server.port, timeout=3)
    with pytest.raises(ConnectionError, match="TLS handshake"):
        client.execute("PING")
    assert not client.connected


def test_handshake_timeout_closes_silent_clients(
    server_factory: Callable[..., ServerThread],
) -> None:
    running = server_factory(tls=tls(handshake_timeout=0.2))
    with socket.create_connection(("127.0.0.1", running.port), timeout=5) as sock:
        assert recv_until_closed(sock) == b""  # never sends a ClientHello: dropped
    with tls_client(running.port) as client:  # the listener keeps working
        assert client.execute("PING")


def test_tls_with_authentication(server_factory: Callable[..., ServerThread]) -> None:
    running = server_factory(tls=tls(), password=Secret(PASSWORD))
    with tls_client(running.port, password=PASSWORD) as client:
        assert client.execute("SET", "k", "v").value == "OK"  # type: ignore[union-attr]
    with pytest.raises(AuthenticationError):
        tls_client(running.port, password="wrong-test-only").execute("GET", "k")
    with tls_client(running.port) as anonymous:
        with pytest.raises(Exception, match="NOAUTH"):
            anonymous.execute("GET", "k")


def test_tls_pipeline(tls_server: ServerThread) -> None:
    commands = [["SET", f"k{i}", "v" * 100] for i in range(2000)] + [["DBSIZE"]]
    with tls_client(tls_server.port) as client:
        replies = client.pipeline(commands)
    assert replies[-1] == 2000 and len(replies) == 2001


def test_tls_persistence_and_shutdown(
    server_factory: Callable[..., ServerThread], tmp_path: Path
) -> None:
    config = PersistenceConfig(directory=tmp_path, aof_enabled=True, aof_fsync="always")
    database = Database()
    first = server_factory(database, persistence=PersistenceManager(database, config), tls=tls())
    client = tls_client(first.port)
    client.execute("SET", "k", "v")
    first.stop()  # with the TLS client still connected
    assert wait_for(lambda: not first.server.is_serving)
    restarted = Database()
    second = server_factory(restarted, persistence=PersistenceManager(restarted, config), tls=tls())
    with tls_client(second.port) as again:
        assert again.execute("GET", "k") == "v"
    client.close()
