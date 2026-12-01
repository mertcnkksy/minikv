"""Console entry point for the ``minikv`` command.

Modes:

* ``minikv`` - interactive shell on an embedded, in-process database.
* ``minikv serve`` - run the TCP server.
* ``minikv connect`` - interactive shell (or one-shot command) against a server.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from minikv import __version__
from minikv.benchmark import SUPPORTED_TESTS, BenchmarkConfig, format_results, run_benchmark
from minikv.cli.formatting import format_error, format_response
from minikv.cli.repl import Repl
from minikv.auth import PasswordSourceError, Secret, resolve_password
from minikv.client import MiniKVClient
from minikv.constants import DEFAULT_HOST, DEFAULT_PORT
from minikv.engine import Database
from minikv.errors import MiniKVError
from minikv.storage import EvictionPolicy, MemoryConfig, parse_memory_size
from minikv.storage.eviction import MAX_SAMPLES, MIN_SAMPLES
from minikv.tls import TLSConfig, TLSConfigError

TLS_ENV = "MINIKV_TLS"
TLS_CERT_FILE_ENV = "MINIKV_TLS_CERT_FILE"
TLS_KEY_FILE_ENV = "MINIKV_TLS_KEY_FILE"
TLS_CA_FILE_ENV = "MINIKV_TLS_CA_FILE"
TLS_SERVER_NAME_ENV = "MINIKV_TLS_SERVER_NAME"

logger = logging.getLogger(__name__)

_EPILOG = f"""\
examples:
  minikv                              embedded shell (data lives in this process)
  minikv serve --port {DEFAULT_PORT}              start the server (snapshots in the current dir)
  minikv serve --dir data --appendonly  log every write to data/appendonly.aof
  minikv serve --save ""              pure in-memory server, nothing written to disk
  minikv serve --maxmemory 100mb --maxmemory-policy allkeys-lru   cache with LRU eviction
  minikv serve --host 0.0.0.0 --requirepass-file pw.txt   accept remote clients with a password
  minikv serve --tls --tls-cert-file cert.pem --tls-key-file key.pem   TLS listener
  minikv connect                      shell connected to the server
  minikv connect SET greeting hello   run one command and exit
  minikv connect --askpass            prompt for the password (or set MINIKV_PASSWORD_FILE)
  minikv benchmark -n 100000 -P 16    measure throughput and latency
  redis-cli -p {DEFAULT_PORT} PING                 any Redis client works too
"""


def _port(value: str) -> int:
    """argparse type for TCP ports."""
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port: {value!r}") from None
    if not 0 <= port <= 65_535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return port


def _positive_int(value: str) -> int:
    """argparse type for positive integers."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _non_negative_int(value: str) -> int:
    """argparse type for integers >= 0."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return number


def _memory_size(value: str) -> int:
    """argparse type for Redis-style memory sizes such as ``100mb``."""
    try:
        return parse_memory_size(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid memory size: {value!r} (examples: 0, 1048576, 100mb, 1gb)"
        ) from None


def _samples(value: str) -> int:
    """argparse type for ``--maxmemory-samples``."""
    number = _positive_int(value)
    if not MIN_SAMPLES <= number <= MAX_SAMPLES:
        raise argparse.ArgumentTypeError(f"must be between {MIN_SAMPLES} and {MAX_SAMPLES}")
    return number


def _bench_tests(value: str) -> tuple[str, ...]:
    """argparse type for ``ping,set,get``-style test lists."""
    tests = tuple(part.strip().upper() for part in value.split(",") if part.strip())
    unknown = [test for test in tests if test not in SUPPORTED_TESTS]
    if unknown or not tests:
        raise argparse.ArgumentTypeError(
            f"unknown tests: {', '.join(unknown) or '(none)'}; "
            f"choose from {', '.join(t.lower() for t in SUPPORTED_TESTS)}"
        )
    return tests


def _save_rules(value: str) -> tuple[tuple[int, int], ...]:
    """argparse type for Redis-style save rules: ``"3600 1 300 100"`` or ``""``."""
    parts = value.split()
    if len(parts) % 2:
        raise argparse.ArgumentTypeError("save rules come in '<seconds> <changes>' pairs")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid save rules: {value!r}") from None
    rules = tuple(zip(numbers[::2], numbers[1::2], strict=True))
    if any(seconds < 1 or changes < 1 for seconds, changes in rules):
        raise argparse.ArgumentTypeError("save rule values must be positive")
    return rules


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the ``minikv`` command."""
    parser = argparse.ArgumentParser(
        prog="minikv",
        description="MiniKV - a Redis-inspired in-memory key-value database.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--no-banner", action="store_true", help="do not print the welcome banner")
    modes = parser.add_subparsers(dest="mode", metavar="{serve,connect,benchmark}")

    serve = modes.add_parser("serve", allow_abbrev=False, help="run the MiniKV TCP server")
    serve.add_argument("--host", default=DEFAULT_HOST,
                       help=f"interface to bind (default: {DEFAULT_HOST}; 0.0.0.0 for all)")
    serve.add_argument("-p", "--port", type=_port, default=DEFAULT_PORT,
                       help=f"TCP port (default: {DEFAULT_PORT})")
    serve.add_argument("--max-clients", type=_positive_int, default=10_000,
                       help="maximum simultaneous clients (default: 10000)")
    serve.add_argument("--log-level", default="INFO",
                       choices=["DEBUG", "INFO", "WARNING", "ERROR"], type=str.upper,
                       help="logging verbosity (default: INFO)")
    security = serve.add_argument_group(
        "security",
        "The password can also come from the environment: MINIKV_PASSWORD or "
        "MINIKV_PASSWORD_FILE (one source only). TLS settings can come from MINIKV_TLS=yes, "
        "MINIKV_TLS_CERT_FILE and MINIKV_TLS_KEY_FILE; options win over the environment.",
    )
    security.add_argument("--requirepass-file", type=Path, metavar="FILE",
                          help="require clients to authenticate with the password in FILE "
                               "(its only line)")
    security.add_argument("--requirepass", metavar="PASSWORD",
                          help="require this password; visible to other local users in the "
                               "process list, prefer --requirepass-file")
    security.add_argument("--protected-mode", choices=["yes", "no"], default="yes",
                          help="without a password, accept clients only from the loopback "
                               "interface (default: yes)")
    security.add_argument("--tls", action="store_true", default=None,
                          help="accept only TLS connections (TLS 1.2 or later)")
    security.add_argument("--tls-cert-file", type=Path, metavar="FILE",
                          help="PEM certificate chain for --tls")
    security.add_argument("--tls-key-file", type=Path, metavar="FILE",
                          help="PEM private key for --tls (not encrypted)")
    persistence = serve.add_argument_group("persistence")
    persistence.add_argument("--dir", default=".", type=Path,
                             help="directory for data files (default: current directory)")
    persistence.add_argument("--dbfilename", default="dump.mkv",
                             help="snapshot file name (default: dump.mkv)")
    persistence.add_argument("--save", type=_save_rules, default=None, metavar="RULES",
                             help='snapshot rules as "<seconds> <changes> ..." pairs; "" disables '
                                  "(default: \"3600 1 300 100 60 10000\")")
    persistence.add_argument("--appendonly", action="store_true",
                             help="log every write to an append-only file")
    persistence.add_argument("--appendfilename", default="appendonly.aof",
                             help="append-only file name (default: appendonly.aof)")
    persistence.add_argument("--appendfsync", default="everysec",
                             choices=["always", "everysec", "no"],
                             help="append-only file fsync policy (default: everysec)")
    persistence.add_argument("--aof-legacy-replay", default="strict",
                             choices=["strict", "assume-alive", "previous"],
                             help="for an append-only file of MiniKV 0.7.0 or earlier that "
                                  "cannot be restored exactly: refuse to start (strict), apply "
                                  "undecidable commands to the key as it was (assume-alive), or "
                                  "replay it as 0.7.0 did (previous) (default: strict)")
    memory = serve.add_argument_group("memory limit and eviction")
    memory.add_argument("--maxmemory", type=_memory_size, default=0, metavar="SIZE",
                        help="limit for the estimated dataset size, e.g. 100mb or 1gb "
                             "(k/m/g = 1000^n, kb/mb/gb = 1024^n); 0 = no limit (default: 0)")
    memory.add_argument("--maxmemory-policy", default=EvictionPolicy.NOEVICTION.value,
                        choices=[policy.value for policy in EvictionPolicy], metavar="POLICY",
                        help="what to do at the limit: "
                             + ", ".join(policy.value for policy in EvictionPolicy)
                             + " (default: noeviction)")
    memory.add_argument("--maxmemory-samples", type=_samples, default=5, metavar="N",
                        help=f"keys sampled per eviction, {MIN_SAMPLES}-{MAX_SAMPLES} (default: 5)")
    memory.add_argument("--lfu-log-factor", type=_non_negative_int, default=10, metavar="N",
                        help="how slowly LFU counters grow (default: 10)")
    memory.add_argument("--lfu-decay-time", type=_non_negative_int, default=1, metavar="MINUTES",
                        help="minutes per LFU counter decrement; 0 = no decay (default: 1)")

    connect = modes.add_parser(
        "connect", allow_abbrev=False, help="connect to a running MiniKV server"
    )
    connect.add_argument("--host", default=DEFAULT_HOST, help=f"server host (default: {DEFAULT_HOST})")
    connect.add_argument("-p", "--port", type=_port, default=DEFAULT_PORT,
                         help=f"server port (default: {DEFAULT_PORT})")
    connect.add_argument("--no-banner", action="store_true", default=argparse.SUPPRESS,
                         help="do not print the welcome banner")
    _add_client_security_options(connect)
    connect.add_argument("command", nargs=argparse.REMAINDER,
                         help="run this command once and exit instead of starting a shell")

    bench = modes.add_parser(
        "benchmark", allow_abbrev=False, help="measure the throughput and latency of a server"
    )
    bench.add_argument("--host", default=DEFAULT_HOST, help=f"server host (default: {DEFAULT_HOST})")
    bench.add_argument("-p", "--port", type=_port, default=DEFAULT_PORT,
                       help=f"server port (default: {DEFAULT_PORT})")
    bench.add_argument("-n", "--requests", type=_positive_int, default=10_000,
                       help="total requests per test (default: 10000)")
    bench.add_argument("-c", "--clients", type=_positive_int, default=10,
                       help="parallel connections (default: 10)")
    bench.add_argument("-P", "--pipeline", type=_positive_int, default=1,
                       help="requests per round trip (default: 1)")
    bench.add_argument("-d", "--data-size", type=_non_negative_int, default=3,
                       help="SET value size in bytes (default: 3)")
    bench.add_argument("-r", "--keyspace", type=_positive_int, default=10_000,
                       help="number of distinct keys (default: 10000)")
    bench.add_argument("-t", "--tests", type=_bench_tests, default=SUPPORTED_TESTS,
                       help="comma-separated tests (default: ping,set,get)")
    bench.add_argument("--json", action="store_true", help="print results as JSON")
    _add_client_security_options(bench)
    return parser


def _add_client_security_options(parser: argparse.ArgumentParser) -> None:
    """Add the password and TLS options shared by ``connect`` and ``benchmark``."""
    group = parser.add_argument_group(
        "security",
        "The password can also come from MINIKV_PASSWORD or MINIKV_PASSWORD_FILE (one source "
        "only); there is no option to pass it on the command line. TLS settings can come from "
        "MINIKV_TLS=yes, MINIKV_TLS_CA_FILE and MINIKV_TLS_SERVER_NAME.",
    )
    group.add_argument("--askpass", action="store_true",
                       help="prompt for the password without echoing it")
    group.add_argument("--password-file", type=Path, metavar="FILE",
                       help="authenticate with the password in FILE (its only line)")
    group.add_argument("--tls", action="store_true", default=None,
                       help="connect with TLS; the certificate and host name are verified")
    group.add_argument("--tls-ca-file", type=Path, metavar="FILE",
                       help="PEM file of CA certificates to trust (default: the system's)")
    group.add_argument("--tls-server-name", metavar="NAME",
                       help="name the certificate must be valid for (default: --host)")


_TRUE = {"1", "yes", "true", "on"}
_FALSE = {"", "0", "no", "false", "off"}


def _env_flag(environ: Mapping[str, str], name: str) -> bool:
    value = environ.get(name, "").strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ValueError(f"{name} must be yes or no, got {environ[name]!r}")


def _server_tls(args: argparse.Namespace, environ: Mapping[str, str]) -> TLSConfig | None:
    """Return the server's TLS settings from the options and the environment."""
    enabled = bool(args.tls) or _env_flag(environ, TLS_ENV)
    cert = args.tls_cert_file or (Path(environ[TLS_CERT_FILE_ENV])
                                  if environ.get(TLS_CERT_FILE_ENV) else None)
    key = args.tls_key_file or (Path(environ[TLS_KEY_FILE_ENV])
                                if environ.get(TLS_KEY_FILE_ENV) else None)
    if not enabled:
        if args.tls_cert_file or args.tls_key_file:
            raise ValueError("--tls-cert-file and --tls-key-file need --tls")
        return None
    if cert is None or key is None:
        raise ValueError("--tls needs --tls-cert-file and --tls-key-file")
    return TLSConfig(cert, key)


def _client_settings(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, object]:
    """Return the password and TLS keyword arguments for :class:`MiniKVClient`."""
    password = resolve_password(
        file=args.password_file, file_option_name="--password-file",
        prompt=args.askpass, environ=environ,
    )
    tls = bool(args.tls) or _env_flag(environ, TLS_ENV)
    ca_file = args.tls_ca_file or (Path(environ[TLS_CA_FILE_ENV])
                                   if environ.get(TLS_CA_FILE_ENV) else None)
    server_name = args.tls_server_name or environ.get(TLS_SERVER_NAME_ENV) or None
    if not tls and (args.tls_ca_file or args.tls_server_name):
        raise ValueError("--tls-ca-file and --tls-server-name need --tls")
    return {"password": password, "tls": tls, "tls_ca_file": ca_file if tls else None,
            "tls_server_name": server_name if tls else None}


def _enable_line_editing() -> Callable[[], None] | None:
    """Enable history and arrow-key editing where :mod:`readline` is available.

    Returns:
        A function that removes the most recent history entry (used for lines
        holding a password), or ``None`` without :mod:`readline`.
    """
    try:
        import readline
    except ImportError:  # pragma: no cover - e.g. Windows without pyreadline
        return None

    def forget_last() -> None:
        length = readline.get_current_history_length()
        if length:
            readline.remove_history_item(length - 1)

    return forget_last


def _run_serve(args: argparse.Namespace) -> int:
    from minikv.persistence import DEFAULT_SAVE_RULES, PersistenceConfig, PersistenceManager
    from minikv.server import ServerConfig, run_server

    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        password = resolve_password(option=args.requirepass, file=args.requirepass_file)
        tls = _server_tls(args, os.environ)
    except (PasswordSourceError, ValueError) as exc:
        logger.error("could not start server: %s", exc)
        return 2
    if args.requirepass is not None:
        logger.warning(
            "--requirepass puts the password on the command line, where other local users can "
            "see it in the process list; prefer --requirepass-file or MINIKV_PASSWORD_FILE"
        )
    save_rules = DEFAULT_SAVE_RULES if args.save is None else args.save
    persistence_config = PersistenceConfig(
        directory=args.dir,
        snapshot_filename=args.dbfilename,
        save_rules=save_rules,
        aof_enabled=args.appendonly,
        aof_filename=args.appendfilename,
        aof_fsync=args.appendfsync,
        aof_legacy_replay=args.aof_legacy_replay,
    )
    memory = MemoryConfig(
        maxmemory=args.maxmemory,
        policy=EvictionPolicy(args.maxmemory_policy),
        samples=args.maxmemory_samples,
        lfu_log_factor=args.lfu_log_factor,
        lfu_decay_time=args.lfu_decay_time,
    )
    if memory.limited:
        logger.info(
            "memory limit %d bytes (estimated dataset size), policy %s",
            memory.maxmemory,
            memory.policy,
        )
    database = Database(memory=memory)
    return run_server(
        ServerConfig(
            host=args.host,
            port=args.port,
            max_clients=args.max_clients,
            password=password,
            protected_mode=args.protected_mode == "yes",
            tls=tls,
        ),
        database,
        PersistenceManager(database, persistence_config),
    )


def _run_connect(args: argparse.Namespace) -> int:
    try:
        settings = _client_settings(args, os.environ)
        client = MiniKVClient(args.host, args.port, **settings)  # type: ignore[arg-type]
    except (PasswordSourceError, ValueError, TLSConfigError) as exc:
        print(f"minikv connect: {exc}", file=sys.stderr)
        return 2
    try:
        client.connect()
    except ConnectionError as exc:
        print(exc, file=sys.stderr)
        return 1

    with client:
        if args.command:
            try:
                print(format_response(client.execute(*args.command)))
            except MiniKVError as exc:
                print(format_error(exc))
                return 1
            except ConnectionError as exc:
                print(exc, file=sys.stderr)
                return 1
            return 0

        forget_line = _enable_line_editing()
        security = (" over TLS" if client.tls else "") + (
            ", authenticated" if client.authenticates else ""
        )
        return Repl(
            client,
            prompt=f"{args.host}:{args.port}> ",
            show_banner=not args.no_banner,
            banner=f"Connected to MiniKV at {args.host}:{args.port}{security}. "
            "Type HELP for commands, QUIT to exit.",
            forget_line=forget_line,
        ).run()


def _run_benchmark(args: argparse.Namespace) -> int:
    import json

    try:
        security = _client_settings(args, os.environ)
    except (PasswordSourceError, ValueError) as exc:
        print(f"minikv benchmark: {exc}", file=sys.stderr)
        return 2
    config = BenchmarkConfig(
        host=args.host, port=args.port, requests=args.requests, clients=args.clients,
        pipeline=args.pipeline, data_size=args.data_size, keyspace=args.keyspace,
        tests=args.tests, **security,  # type: ignore[arg-type]
    )
    if not args.json:
        print(f"Benchmarking MiniKV at {args.host}:{args.port} "
              f"({args.requests:,} requests, {args.clients} clients, pipeline {args.pipeline})...")
    try:
        results = run_benchmark(config)
    except ConnectionError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps([result.to_dict() for result in results], indent=2))
    else:
        print(format_results(results))
    errors = sum(result.errors for result in results)
    if errors:
        print(f"{errors} request(s) failed", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ``minikv`` command.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code.
    """
    args = build_parser().parse_args(argv)
    if args.mode == "serve":
        return _run_serve(args)
    if args.mode == "connect":
        return _run_connect(args)
    if args.mode == "benchmark":
        return _run_benchmark(args)
    return Repl(
        Database(), show_banner=not args.no_banner, forget_line=_enable_line_editing()
    ).run()
