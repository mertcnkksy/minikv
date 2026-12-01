"""Protected mode: without a password, only loopback clients are accepted.

The decision uses the connection's real peer address. The end-to-end tests connect through
this machine's own non-loopback address (found without sending any packet), so the server
sees a genuine remote peer; they are skipped only on a machine without one.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import Callable

import pytest

from minikv.auth import Secret
from minikv.client import MiniKVClient
from minikv.protocol import encode_command
from minikv.server.server import PROTECTED_MODE_REPLY, is_loopback_address
from tests.helpers import ServerThread, recv_exactly, recv_until_closed

PASSWORD = "test-only-password"


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.42.0.7", True),  # all of 127.0.0.0/8
        ("::1", True),
        ("0:0:0:0:0:0:0:1", True),
        ("::ffff:127.0.0.1", True),  # IPv4-mapped IPv6, as dual-stack sockets report it
        ("10.0.0.1", False),
        ("192.168.1.20", False),
        ("172.17.0.1", False),  # a Docker bridge gateway is not loopback
        ("::ffff:10.0.0.1", False),
        ("fe80::1%eth0", False),
        ("2001:db8::1", False),
        ("0.0.0.0", False),
        ("localhost", False),  # names are not resolved: only real peer addresses count
        ("", False),
        (None, False),
        (("127.0.0.1", 1), False),
    ],
)
def test_is_loopback_address(host: object, loopback: bool) -> None:
    assert is_loopback_address(host) is loopback


def non_loopback_ipv4() -> str:
    """This machine's address on its default route (a UDP connect sends nothing)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere
            address = probe.getsockname()[0]
    except OSError:
        pytest.skip("no non-loopback IPv4 interface on this machine")
    if is_loopback_address(address) or address == "0.0.0.0":
        pytest.skip("no non-loopback IPv4 interface on this machine")
    return address


def raw_reply(host: str, port: int, data: bytes, size: int) -> bytes:
    with socket.create_connection((host, port), timeout=3) as sock:
        sock.sendall(data)
        return recv_exactly(sock, size)


def test_remote_client_is_refused_without_password(
    server_factory: Callable[..., ServerThread], caplog: pytest.LogCaptureFixture
) -> None:
    remote = non_loopback_ipv4()
    caplog.set_level(logging.INFO, logger="minikv.server")
    running = server_factory(host="0.0.0.0")
    with socket.create_connection((remote, running.port), timeout=3) as sock:
        reply = recv_until_closed(sock)  # sent without waiting for a command, then closed
    assert reply == PROTECTED_MODE_REPLY
    assert reply.startswith(b"-DENIED ")
    assert f"refusing client from {remote}: protected mode" in caplog.text
    assert "without a password: protected mode accepts clients only from" in caplog.text
    assert running.server.client_count == 0  # a refused client is never registered
    with MiniKVClient(port=running.port) as local:
        assert local.execute("PING")  # loopback still works


def test_remote_client_must_authenticate_with_password(
    server_factory: Callable[..., ServerThread],
) -> None:
    remote = non_loopback_ipv4()
    running = server_factory(host="0.0.0.0", password=Secret(PASSWORD))
    noauth = b"-NOAUTH Authentication required.\r\n"
    assert raw_reply(remote, running.port, encode_command(["GET", "k"]), len(noauth)) == noauth
    client = MiniKVClient(remote, running.port, password=PASSWORD)
    assert client.execute("SET", "k", "v").value == "OK"  # type: ignore[union-attr]
    client.close()


def test_protected_mode_off_accepts_remote_clients(
    server_factory: Callable[..., ServerThread], caplog: pytest.LogCaptureFixture
) -> None:
    remote = non_loopback_ipv4()
    caplog.set_level(logging.WARNING, logger="minikv.server")
    running = server_factory(host="0.0.0.0", protected_mode=False)
    assert raw_reply(remote, running.port, b"PING\r\n", 7) == b"+PONG\r\n"
    assert "protected mode is disabled and no password is set" in caplog.text


def test_loopback_server_logs_no_warning(
    server_factory: Callable[..., ServerThread], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="minikv.server")
    server_factory()  # 127.0.0.1, protected mode, no password: the safe default
    assert caplog.text == ""


def ipv6_loopback_available() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not ipv6_loopback_available(), reason="IPv6 loopback is not available")
def test_ipv6_loopback_client_is_accepted(server_factory: Callable[..., ServerThread]) -> None:
    running = server_factory(host="::1")
    assert raw_reply("::1", running.port, b"PING\r\n", 7) == b"+PONG\r\n"
