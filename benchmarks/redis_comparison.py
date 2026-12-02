#!/usr/bin/env python3
"""Compare MiniKV with a real Redis server on the same machine.

For every round, persistence mode and server, the script starts a fresh server with an empty
data directory, runs a short warm-up, and then measures each workload with ``redis-benchmark``
(the same C client, client count, request count, key space and value size for both servers).
Servers are measured alternately (MiniKV, Redis, MiniKV, ...) so that slow phases of a shared
machine affect both. Process memory is read from ``/proc/<pid>/status`` (Linux only).

A separate memory test loads the same dataset into both servers and reports the growth of the
process RSS; Redis' own ``used_memory`` is recorded as well, but only RSS is compared, because
MiniKV's ``maxmemory`` accounting is an estimate, not a measurement.

    python benchmarks/redis_comparison.py --rounds 5 --output benchmarks/results/run.json
    python benchmarks/redis_comparison.py --summarize benchmarks/results/run.json

Requirements: Linux, ``redis-server`` and ``redis-benchmark`` on ``PATH`` (Redis 7 or later,
for the latency percentiles in ``--csv`` output), MiniKV importable (a source checkout works).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import platform
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from minikv import __version__ as MINIKV_VERSION  # noqa: E402
from minikv.client import MiniKVClient, ReplyError  # noqa: E402

KEYSPACE = 100_000
"""Random key space (``redis-benchmark -r``) shared by every workload."""

WORKLOADS: list[tuple[str, list[str]]] = [
    ("SET", ["-t", "set"]),
    ("GET", ["-t", "get"]),
    ("INCR", ["-t", "incr"]),
    ("HSET", ["-t", "hset"]),
    ("HGET", ["HGET", "myhash", "element:__rand_int__"]),
    ("LPUSH", ["-t", "lpush"]),
    ("LPOP", ["-t", "lpop"]),
    ("SADD", ["-t", "sadd"]),
    ("SISMEMBER", ["SISMEMBER", "myset", "element:__rand_int__"]),
]
"""Workloads in execution order: HGET reads the hash HSET wrote, LPOP pops what LPUSH pushed
and SISMEMBER probes the set SADD built, like redis-benchmark's own default sequence."""

MODES: dict[str, dict[str, list[str]]] = {
    "memory": {
        "minikv": ["--save", ""],
        "redis": ["--save", "", "--appendonly", "no"],
    },
    "aof-everysec": {
        "minikv": ["--save", "", "--appendonly", "--appendfsync", "everysec"],
        "redis": ["--save", "", "--appendonly", "yes", "--appendfsync", "everysec"],
    },
    "aof-always": {
        "minikv": ["--save", "", "--appendonly", "--appendfsync", "always"],
        "redis": ["--save", "", "--appendonly", "yes", "--appendfsync", "always"],
    },
}
SERVERS = ("minikv", "redis")
PIPELINES = (1, 16)


# --- process handling ----------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start(server: str, port: int, data_dir: Path, options: list[str]) -> subprocess.Popen[str]:
    if server == "minikv":
        env = {k: v for k, v in os.environ.items() if not k.startswith("MINIKV_")}
        env["PYTHONPATH"] = str(ROOT / "src")
        argv = [sys.executable, "-m", "minikv", "serve", "--port", str(port),
                "--dir", str(data_dir), "--log-level", "WARNING", *options]
    else:
        env = dict(os.environ)
        argv = ["redis-server", "--port", str(port), "--bind", "127.0.0.1",
                "--dir", str(data_dir), "--loglevel", "warning", *options]
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, env=env)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{server} exited early: {process.communicate()[1]}")
        try:
            with MiniKVClient(port=port, timeout=1) as client:
                client.execute("PING")
            return process
        except (ConnectionError, ReplyError):
            time.sleep(0.05)
    process.kill()
    raise RuntimeError(f"{server} did not start in time")


def _stop(process: subprocess.Popen[str]) -> None:
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(60)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _memory_kib(pid: int) -> dict[str, int]:
    """VmRSS and VmHWM (peak RSS) of a process, in KiB."""
    values: dict[str, int] = {}
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        name, _, rest = line.partition(":")
        if name in ("VmRSS", "VmHWM"):
            values[name] = int(rest.split()[0])
    return values


# --- measurements --------------------------------------------------------------------------


def _redis_benchmark(port: int, workload: list[str], requests: int, clients: int,
                     pipeline: int, data_size: int) -> dict[str, float]:
    argv = ["redis-benchmark", "-h", "127.0.0.1", "-p", str(port), "-n", str(requests),
            "-c", str(clients), "-P", str(pipeline), "-d", str(data_size), "-r", str(KEYSPACE),
            "--csv", *workload]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=1800, check=True)
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    if workload[:1] == ["-t"] and "," in workload[1]:  # warm-up: several tests, no result
        return {}
    if len(rows) != 1:
        raise RuntimeError(f"unexpected redis-benchmark output: {result.stdout!r}")
    row = rows[0]
    return {
        "rps": float(row["rps"]),
        "avg_ms": float(row["avg_latency_ms"]),
        "p50_ms": float(row["p50_latency_ms"]),
        "p95_ms": float(row["p95_latency_ms"]),
        "p99_ms": float(row["p99_latency_ms"]),
        "max_ms": float(row["max_latency_ms"]),
    }


def _throughput_round(args: argparse.Namespace, round_no: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    order = SERVERS if round_no % 2 == 0 else tuple(reversed(SERVERS))
    for mode, options in MODES.items():
        for server in order:
            with tempfile.TemporaryDirectory(dir=args.data_root) as tmp:
                port = _free_port()
                process = _start(server, port, Path(tmp), options[server])
                try:
                    # Warm-up: imports, allocator and page cache; the result is discarded.
                    _redis_benchmark(port, ["-t", "set,get"], args.warmup, args.clients, 1,
                                     args.data_size)
                    for pipeline in PIPELINES:
                        for name, workload in WORKLOADS:
                            stats = _redis_benchmark(port, workload, args.requests, args.clients,
                                                     pipeline, args.data_size)
                            records.append({"round": round_no, "mode": mode, "server": server,
                                            "test": name, "pipeline": pipeline, **stats})
                    memory = _memory_kib(process.pid)
                    records.append({"round": round_no, "mode": mode, "server": server,
                                    "test": "process-memory", "rss_kib": memory["VmRSS"],
                                    "peak_rss_kib": memory["VmHWM"]})
                finally:
                    _stop(process)
            print(f"round {round_no + 1}: {mode} {server} done", flush=True)
    return records


def _load_dataset(port: int, args: argparse.Namespace) -> int:
    """Write the memory-test dataset; returns the number of commands sent."""
    value = "v" * args.data_size
    commands: list[list[str]] = []
    commands += [["SET", f"key:{i}", value] for i in range(args.memory_strings)]
    for kind in range(args.memory_containers):
        fields = [x for f in range(args.memory_elements) for x in (f"field:{f}", value)]
        commands.append(["HSET", f"hash:{kind}", *fields])
        members = [f"member:{m}:{value}" for m in range(args.memory_elements)]
        commands.append(["RPUSH", f"list:{kind}", *members])
        commands.append(["SADD", f"set:{kind}", *members])
    with MiniKVClient(port=port, timeout=60) as client:
        for start in range(0, len(commands), 1000):
            for reply in client.pipeline(commands[start:start + 1000]):
                if isinstance(reply, ReplyError):
                    raise RuntimeError(f"load failed: {reply}")
    return len(commands)


def _memory_round(args: argparse.Namespace, round_no: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    order = SERVERS if round_no % 2 == 0 else tuple(reversed(SERVERS))
    for server in order:
        with tempfile.TemporaryDirectory(dir=args.data_root) as tmp:
            port = _free_port()
            process = _start(server, port, Path(tmp), MODES["memory"][server])
            try:
                before = _memory_kib(process.pid)["VmRSS"]
                _load_dataset(port, args)
                time.sleep(1)  # let the server finish background work before reading RSS
                after = _memory_kib(process.pid)["VmRSS"]
                record: dict[str, Any] = {"round": round_no, "server": server,
                                          "rss_before_kib": before, "rss_after_kib": after,
                                          "rss_growth_kib": after - before}
                if server == "redis":
                    with MiniKVClient(port=port) as client:
                        info = client.execute("INFO", "memory")
                    fields = dict(line.split(":", 1) for line in str(info).splitlines()
                                  if ":" in line)
                    record["redis_used_memory_dataset"] = int(fields["used_memory_dataset"])
                    record["redis_used_memory"] = int(fields["used_memory"])
                with MiniKVClient(port=port) as client:
                    record["dbsize"] = client.execute("DBSIZE")
                records.append(record)
            finally:
                _stop(process)
    return records


def _environment() -> dict[str, Any]:
    def first_line(argv: list[str]) -> str:
        return subprocess.run(argv, capture_output=True, text=True).stdout.strip().splitlines()[0]

    cpu = next((line.split(":", 1)[1].strip()
                for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")), platform.processor())
    mem_kib = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                   if line.startswith("MemTotal"))
    os_name = platform.platform()
    os_release = Path("/etc/os-release")
    if os_release.exists():
        fields = dict(line.split("=", 1) for line in os_release.read_text().splitlines()
                      if "=" in line)
        os_name = fields.get("PRETTY_NAME", os_name).strip('"')
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "minikv": MINIKV_VERSION,
        "python": platform.python_version(),
        "redis_server": first_line(["redis-server", "--version"]),
        "redis_benchmark": first_line(["redis-benchmark", "--version"]),
        "cpu": cpu,
        "cpus": os.cpu_count(),
        "memory_gib": round(mem_kib / 1024 / 1024, 1),
        "os": os_name,
        "kernel": platform.release(),
    }


# --- summary -------------------------------------------------------------------------------


def _fmt_int(value: float) -> str:
    return f"{value:,.0f}"


def summarize(data: dict[str, Any]) -> str:
    """Markdown tables with medians and min–max ranges of all rounds."""
    records = data["throughput"]
    out: list[str] = []
    for mode in MODES:
        out.append(f"#### {mode}\n")
        out.append("| Test | P | MiniKV req/s (min–max) | Redis req/s (min–max) | MiniKV / Redis "
                   "| MiniKV p50 / p95 / p99 ms | Redis p50 / p95 / p99 ms |")
        out.append("|---|---:|---:|---:|---:|---:|---:|")
        for pipeline in PIPELINES:
            for name, _ in WORKLOADS:
                cells: dict[str, list[dict[str, Any]]] = {
                    server: [r for r in records if r["mode"] == mode and r["server"] == server
                             and r["test"] == name and r.get("pipeline") == pipeline]
                    for server in SERVERS
                }
                if not all(cells.values()):
                    continue

                def med(server: str, key: str) -> float:
                    return statistics.median(r[key] for r in cells[server])

                def rng(server: str) -> str:
                    values = [r["rps"] for r in cells[server]]
                    return (f"{_fmt_int(statistics.median(values))} "
                            f"({_fmt_int(min(values))}–{_fmt_int(max(values))})")

                ratio = med("minikv", "rps") / med("redis", "rps")
                lat = {s: " / ".join(f"{med(s, k):.3f}" for k in ("p50_ms", "p95_ms", "p99_ms"))
                       for s in SERVERS}
                out.append(f"| {name} | {pipeline} | {rng('minikv')} | {rng('redis')} | "
                           f"{ratio:.2f} | {lat['minikv']} | {lat['redis']} |")
        out.append("")
    out.append("#### Process memory after each run (median RSS / peak RSS, MiB)\n")
    out.append("| Mode | MiniKV | Redis |")
    out.append("|---|---:|---:|")
    for mode in MODES:
        row = [mode]
        for server in SERVERS:
            mem = [r for r in records if r["mode"] == mode and r["server"] == server
                   and r["test"] == "process-memory"]
            rss = statistics.median(r["rss_kib"] for r in mem) / 1024
            peak = statistics.median(r["peak_rss_kib"] for r in mem) / 1024
            row.append(f"{rss:.1f} / {peak:.1f}")
        out.append("| " + " | ".join(row) + " |")
    out.append("")
    memory = data.get("memory", [])
    if memory:
        out.append("#### Dataset memory (RSS growth while loading the same dataset, MiB)\n")
        out.append("| Server | RSS before | RSS after | Growth (min–max) | Keys |")
        out.append("|---|---:|---:|---:|---:|")
        for server in SERVERS:
            rows = [r for r in memory if r["server"] == server]
            growth = [r["rss_growth_kib"] / 1024 for r in rows]
            out.append(
                f"| {server} | {statistics.median(r['rss_before_kib'] for r in rows) / 1024:.1f} "
                f"| {statistics.median(r['rss_after_kib'] for r in rows) / 1024:.1f} "
                f"| {statistics.median(growth):.1f} ({min(growth):.1f}–{max(growth):.1f}) "
                f"| {rows[0]['dbsize']:,} |")
        redis_rows = [r for r in memory if r["server"] == "redis"]
        dataset = statistics.median(r["redis_used_memory_dataset"] for r in redis_rows)
        out.append(f"\nRedis `INFO memory` `used_memory_dataset` (median): "
                   f"{dataset / 1024 / 1024:.1f} MiB.")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--requests", type=int, default=100_000)
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--data-size", type=int, default=32, help="value size in bytes")
    parser.add_argument("--warmup", type=int, default=20_000)
    parser.add_argument("--memory-strings", type=int, default=100_000)
    parser.add_argument("--memory-containers", type=int, default=1_000)
    parser.add_argument("--memory-elements", type=int, default=100)
    parser.add_argument("--data-root", type=Path, default=None,
                        help="parent directory of the servers' data directories "
                             "(must be on a real disk for the AOF modes)")
    parser.add_argument("--output", type=Path, help="write raw results as JSON")
    parser.add_argument("--summarize", type=Path, help="only print tables for a results file")
    args = parser.parse_args(argv)

    if args.summarize:
        print(summarize(json.loads(args.summarize.read_text())))
        return 0
    if not sys.platform.startswith("linux"):
        parser.error("this comparison reads /proc and runs on Linux only")
    for tool in ("redis-server", "redis-benchmark"):
        if shutil.which(tool) is None:
            parser.error(f"{tool} is not on PATH")

    settings = {k: v for k, v in vars(args).items() if k not in ("output", "summarize")}
    settings["data_root"] = str(args.data_root) if args.data_root else tempfile.gettempdir()
    data: dict[str, Any] = {"environment": _environment(), "settings": settings,
                            "keyspace": KEYSPACE, "throughput": [], "memory": []}
    for round_no in range(args.rounds):
        data["throughput"] += _throughput_round(args, round_no)
        data["memory"] += _memory_round(args, round_no)
        if args.output:  # keep partial results if a long run is interrupted
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(data, indent=1) + "\n")
    print(summarize(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
