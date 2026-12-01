"""Security options of `serve`, `connect` and `benchmark`: passwords, protected mode, TLS."""

from __future__ import annotations

import argparse
import io
from collections.abc import Callable
from pathlib import Path

import pytest

from minikv.auth import Secret
from minikv.cli import app
from minikv.cli.app import _client_settings, _server_tls, build_parser, main
from minikv.cli.repl import Repl, holds_credentials
from minikv.server import ServerConfig
from minikv.tls import TLSConfig
from tests.helpers import ServerThread, free_port, kill_if_running, spawn_minikv, stop_process
from tests.helpers import wait_for

CERTS = Path(__file__).parent / "tls"
PASSWORD = "test-only-password"


def serve_args(*argv: str) -> argparse.Namespace:
    return build_parser().parse_args(["serve", *argv])


def connect_args(*argv: str) -> argparse.Namespace:
    return build_parser().parse_args(["connect", *argv])


def test_secure_defaults() -> None:
    args = serve_args()
    assert args.protected_mode == "yes" and args.requirepass is None  # type: ignore[attr-defined]
    assert _server_tls(args, {}) is None
    assert ServerConfig().protected_mode and ServerConfig().password is None
    assert ServerConfig().host == "127.0.0.1"


def test_server_tls_from_options_and_environment() -> None:
    cert, key = str(CERTS / "server.pem"), str(CERTS / "server.key")
    argv = ("--tls", "--tls-cert-file", cert, "--tls-key-file", key)
    from_options = _server_tls(serve_args(*argv), {})
    assert from_options == TLSConfig(Path(cert), Path(key))
    env = {"MINIKV_TLS": "yes", "MINIKV_TLS_CERT_FILE": cert, "MINIKV_TLS_KEY_FILE": key}
    assert _server_tls(serve_args(), env) == from_options
    assert _server_tls(serve_args(), {**env, "MINIKV_TLS": "no"}) is None


@pytest.mark.parametrize(
    ("argv", "env", "message"),
    [
        (["--tls"], {}, "needs --tls-cert-file and --tls-key-file"),
        (["--tls-cert-file", "c.pem"], {}, "need --tls"),
        ([], {"MINIKV_TLS": "maybe"}, "MINIKV_TLS must be yes or no"),
        ([], {"MINIKV_TLS": "1", "MINIKV_TLS_CERT_FILE": "c.pem"}, "needs --tls-cert-file"),
    ],
)
def test_invalid_server_tls_settings(argv: list[str], env: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _server_tls(serve_args(*argv), env)


def test_client_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    password_file = tmp_path / "pw"
    password_file.write_text(PASSWORD + "\n")
    settings = _client_settings(connect_args("--password-file", str(password_file)), {})
    assert isinstance(settings["password"], Secret)
    assert settings["password"].reveal() == PASSWORD and settings["tls"] is False
    env = {"MINIKV_PASSWORD": PASSWORD, "MINIKV_TLS": "yes", "MINIKV_TLS_CA_FILE": "ca.pem",
           "MINIKV_TLS_SERVER_NAME": "db.local"}
    settings = _client_settings(connect_args(), env)
    assert settings["tls"] is True and settings["tls_ca_file"] == Path("ca.pem")
    assert settings["tls_server_name"] == "db.local"
    monkeypatch.setattr("getpass.getpass", lambda prompt: PASSWORD)
    asked = _client_settings(connect_args("--askpass"), {})
    assert asked["password"].reveal() == PASSWORD  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="more than once"):
        _client_settings(connect_args("--askpass"), {"MINIKV_PASSWORD": "x"})
    with pytest.raises(ValueError, match="need --tls"):
        _client_settings(connect_args("--tls-ca-file", "ca.pem"), {})


def test_connect_has_no_password_option() -> None:
    # No abbreviations: "--password X" must not silently become "--password-file X" (which
    # would then print the password as a file name in its error message).
    for argv in (["connect", "--password", PASSWORD], ["connect", "-a", PASSWORD],
                 ["benchmark", "--password", PASSWORD], ["serve", "--requirepass-f", "x"]):
        with pytest.raises(SystemExit):
            build_parser().parse_args(argv)


# --- connect and benchmark against a running server -----------------------------------------


@pytest.fixture
def secured(server_factory: Callable[..., ServerThread]) -> ServerThread:
    return server_factory(password=Secret(PASSWORD))


def test_connect_one_shot_with_password_sources(
    secured: ServerThread, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    port = str(secured.port)
    assert main(["connect", "-p", port, "PING"]) == 1
    assert "NOAUTH" in capsys.readouterr().out
    monkeypatch.setenv("MINIKV_PASSWORD", PASSWORD)
    assert main(["connect", "-p", port, "SET", "k", "v"]) == 0
    monkeypatch.setenv("MINIKV_PASSWORD", "wrong-test-only")
    assert main(["connect", "-p", port, "SET", "k", "changed"]) == 1
    assert "authentication failed: WRONGPASS" in capsys.readouterr().err
    assert secured.db.execute("GET", "k") == "v"
    monkeypatch.delenv("MINIKV_PASSWORD")
    password_file = tmp_path / "pw"
    password_file.write_text(PASSWORD)
    monkeypatch.setenv("MINIKV_PASSWORD_FILE", str(password_file))
    assert main(["connect", "-p", port, "GET", "k"]) == 0
    assert capsys.readouterr().out.strip() == '"v"'
    assert main(["connect", "-p", port, "--password-file", str(password_file), "PING"]) == 2
    assert "more than once" in capsys.readouterr().err


def test_benchmark_with_password_and_tls(
    server_factory: Callable[..., ServerThread], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    running = server_factory(
        password=Secret(PASSWORD), tls=TLSConfig(CERTS / "server.pem", CERTS / "server.key")
    )
    monkeypatch.setenv("MINIKV_PASSWORD", PASSWORD)
    argv = ["benchmark", "-p", str(running.port), "-n", "200", "-c", "2", "-t", "set,get",
            "--tls", "--tls-ca-file", str(CERTS / "ca.pem")]
    assert main(argv) == 0
    output = capsys.readouterr().out
    assert "SET" in output and "GET" in output
    monkeypatch.delenv("MINIKV_PASSWORD")
    assert main([*argv[:-3]]) == 1  # neither TLS nor a password: refused


def test_repl_forgets_lines_with_credentials() -> None:
    lines = iter(["SET k v", "AUTH default x", "hello 2 auth default x", "GET k", "QUIT"])
    forgotten: list[int] = []
    Repl(_Echo(), input_func=lambda prompt: next(lines), output=io.StringIO(), show_banner=False,
         forget_line=lambda: forgotten.append(1)).run()
    assert len(forgotten) == 2
    assert holds_credentials("auth 'unterminated") and not holds_credentials("SET AUTH x")


class _Echo:
    def execute(self, *command: str) -> object:
        return "ok"


# --- the real `minikv serve` process --------------------------------------------------------


def test_serve_with_password_file_and_warnings(tmp_path: Path) -> None:
    password_file = tmp_path / "pw"
    password_file.write_text(PASSWORD + "\n")
    port = free_port()
    process = spawn_minikv("serve", "--port", str(port), "--save", "",
                           "--requirepass-file", str(password_file))
    try:
        from minikv.client import MiniKVClient

        client = MiniKVClient(port=port, password=PASSWORD)

        def answers() -> bool:
            try:
                return client.execute("PING") is not None
            except ConnectionError:
                return False

        assert wait_for(answers, timeout=10)
        client.close()
    finally:
        output = stop_process(process)
        kill_if_running(process)
    assert "password authentication required" in output
    assert PASSWORD not in output


@pytest.mark.parametrize(
    ("argv", "env", "message", "code"),
    [
        (["--requirepass", "x"], {"MINIKV_PASSWORD": "y"}, "more than once", 2),
        (["--tls"], {}, "needs --tls-cert-file", 2),
        (["--tls", "--tls-cert-file", str(CERTS / "server.pem"),
          "--tls-key-file", str(CERTS / "encrypted.key")], {}, "encrypted private keys", 1),
    ],
)
def test_serve_refuses_unsafe_configurations(
    argv: list[str], env: dict[str, str], message: str, code: int
) -> None:
    process = spawn_minikv("serve", "--port", str(free_port()), "--save", "", *argv, env=env)
    try:
        output, _ = process.communicate(timeout=20)
    finally:
        kill_if_running(process)
    assert process.returncode == code
    assert message in output
    assert "ready to accept connections" not in output


def test_requirepass_option_warns_about_the_process_list(tmp_path: Path) -> None:
    port = free_port()
    process = spawn_minikv("serve", "--port", str(port), "--save", "", "--requirepass", PASSWORD)
    try:
        from minikv.client import MiniKVClient

        client = MiniKVClient(port=port, password=PASSWORD)
        assert wait_for(lambda: _answers(client), timeout=10)
        client.close()
    finally:
        output = stop_process(process)
        kill_if_running(process)
    assert "visible" not in output or "process list" in output
    assert "see it in the process list" in output
    assert PASSWORD not in output


def _answers(client: object) -> bool:
    try:
        return client.execute("PING") is not None  # type: ignore[attr-defined]
    except ConnectionError:
        return False


def test_module_constants_document_the_environment() -> None:
    assert app.TLS_ENV == "MINIKV_TLS"
    assert {app.TLS_CERT_FILE_ENV, app.TLS_KEY_FILE_ENV, app.TLS_CA_FILE_ENV,
            app.TLS_SERVER_NAME_ENV} == {"MINIKV_TLS_CERT_FILE", "MINIKV_TLS_KEY_FILE",
                                         "MINIKV_TLS_CA_FILE", "MINIKV_TLS_SERVER_NAME"}
