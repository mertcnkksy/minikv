"""Console entry point for the ``minikv`` command.

Modes:

* ``minikv`` - interactive shell on an embedded, in-process database.
* ``minikv serve`` - run the TCP server.
* ``minikv connect`` - interactive shell (or one-shot command) against a server.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from minikv import __version__
from minikv.benchmark import SUPPORTED_TESTS, BenchmarkConfig, format_results, run_benchmark
from minikv.cli.formatting import format_error, format_response
from minikv.cli.repl import Repl
from minikv.client import MiniKVClient
from minikv.constants import DEFAULT_HOST, DEFAULT_PORT
from minikv.engine import Database
from minikv.errors import MiniKVError
from minikv.storage import EvictionPolicy, MemoryConfig, parse_memory_size
from minikv.storage.eviction import MAX_SAMPLES, MIN_SAMPLES

logger = logging.getLogger(__name__)

_EPILOG = f"""\
examples:
  minikv                              embedded shell (data lives in this process)
  minikv serve --port {DEFAULT_PORT}              start the server (snapshots in the current dir)
  minikv serve --dir data --appendonly  log every write to data/appendonly.aof
  minikv serve --save ""              pure in-memory server, nothing written to disk
  minikv serve --maxmemory 100mb --maxmemory-policy allkeys-lru   cache with LRU eviction
  minikv connect                      shell connected to the server
  minikv connect SET greeting hello   run one command and exit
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

    serve = modes.add_parser("serve", help="run the MiniKV TCP server")
    serve.add_argument("--host", default=DEFAULT_HOST,
                       help=f"interface to bind (default: {DEFAULT_HOST}; 0.0.0.0 for all)")
    serve.add_argument("-p", "--port", type=_port, default=DEFAULT_PORT,
                       help=f"TCP port (default: {DEFAULT_PORT})")
    serve.add_argument("--max-clients", type=_positive_int, default=10_000,
                       help="maximum simultaneous clients (default: 10000)")
    serve.add_argument("--log-level", default="INFO",
                       choices=["DEBUG", "INFO", "WARNING", "ERROR"], type=str.upper,
                       help="logging verbosity (default: INFO)")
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

    connect = modes.add_parser("connect", help="connect to a running MiniKV server")
    connect.add_argument("--host", default=DEFAULT_HOST, help=f"server host (default: {DEFAULT_HOST})")
    connect.add_argument("-p", "--port", type=_port, default=DEFAULT_PORT,
                         help=f"server port (default: {DEFAULT_PORT})")
    connect.add_argument("--no-banner", action="store_true", default=argparse.SUPPRESS,
                         help="do not print the welcome banner")
    connect.add_argument("command", nargs=argparse.REMAINDER,
                         help="run this command once and exit instead of starting a shell")

    bench = modes.add_parser("benchmark", help="measure the throughput and latency of a server")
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
    return parser


def _enable_line_editing() -> None:
    """Enable history and arrow-key editing where :mod:`readline` is available."""
    try:
        import readline  # noqa: F401  (imported for its side effect)
    except ImportError:  # pragma: no cover - e.g. Windows without pyreadline
        pass


def _run_serve(args: argparse.Namespace) -> int:
    from minikv.persistence import DEFAULT_SAVE_RULES, PersistenceConfig, PersistenceManager
    from minikv.server import ServerConfig, run_server

    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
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
        ServerConfig(host=args.host, port=args.port, max_clients=args.max_clients),
        database,
        PersistenceManager(database, persistence_config),
    )


def _run_connect(args: argparse.Namespace) -> int:
    client = MiniKVClient(args.host, args.port)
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

        _enable_line_editing()
        return Repl(
            client,
            prompt=f"{args.host}:{args.port}> ",
            show_banner=not args.no_banner,
            banner=f"Connected to MiniKV at {args.host}:{args.port}. "
            "Type HELP for commands, QUIT to exit.",
        ).run()


def _run_benchmark(args: argparse.Namespace) -> int:
    import json

    config = BenchmarkConfig(
        host=args.host, port=args.port, requests=args.requests, clients=args.clients,
        pipeline=args.pipeline, data_size=args.data_size, keyspace=args.keyspace,
        tests=args.tests,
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
    _enable_line_editing()
    return Repl(Database(), show_banner=not args.no_banner).run()
