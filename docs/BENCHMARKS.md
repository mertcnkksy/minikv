# Benchmarks: MiniKV compared with Redis

MiniKV and a real Redis server were measured on the same machine, under the same conditions, with
the same client. The numbers are **indicative**: they come from one small cloud machine, and they
show orders of magnitude, not precise ratios. Redis is written in C and optimised for over 15
years; MiniKV is an interpreted Python program built for clarity, so the outcome is expected — the
point of measuring is to know by how much, and where the gap is smallest.

## Summary

- **Throughput:** without pipelining, MiniKV serves **15–26 %** of Redis' requests per second
  (medians of 17,500–31,900 vs. 76,300–147,300 req/s across workloads and persistence modes); with
  a pipeline of 16, **6–15 %** (51,600–98,500 vs. 363,600–1,369,900 req/s). Redis gains far more from pipelining because MiniKV spends most of
  its time executing Python per command, not waiting for the network.
- **Latency** with 50 clients, no pipelining, persistence off: MiniKV p50 **1.9–2.3 ms** and p99
  2.6–4.6 ms; Redis p50 **0.16–0.22 ms** and p99 0.46–0.75 ms.
- **Durability costs less, relatively, in MiniKV:** with `appendfsync always`, Redis' writes
  without pipelining run at 53–76 % of its in-memory speed and MiniKV's at 79–92 %, because the
  interpreter, not the `fsync`, is MiniKV's bottleneck. Both servers share one `fsync` among all
  writes of an event-loop pass.
- **Memory:** the same dataset (103,000 keys, 400,000 values) made MiniKV's process grow by
  **83 MiB** and Redis' by **32 MiB** (2.6×). An idle MiniKV process starts at 24 MiB RSS, Redis at
  13 MiB.

```mermaid
xychart-beta
    title "MiniKV throughput as % of Redis (in memory, no pipelining)"
    x-axis [SET, GET, INCR, HSET, HGET, LPUSH, LPOP, SADD, SISMEMBER]
    y-axis "% of Redis req/s" 0 --> 100
    bar [16, 19, 17, 15, 18, 19, 20, 17, 17]
```

```mermaid
xychart-beta
    title "MiniKV throughput as % of Redis (in memory, pipeline 16)"
    x-axis [SET, GET, INCR, HSET, HGET, LPUSH, LPOP, SADD, SISMEMBER]
    y-axis "% of Redis req/s" 0 --> 100
    bar [8, 10, 8, 8, 9, 6, 7, 8, 8]
```

```mermaid
xychart-beta
    title "RSS growth for the same dataset (MiB)"
    x-axis ["MiniKV 0.9.0", "Redis 7.0.15"]
    y-axis "MiB" 0 --> 100
    bar [83.3, 31.7]
```

## Environment

| Item | Value |
|------|-------|
| Date | 2026-12-02 |
| MiniKV | 0.9.0, the `v0.9.0` tag. 1.0.0 changes no server code these workloads use (its fixes concern `KEYS` patterns and the Python client's reply parser), so the results apply to 1.0.0 |
| Redis | `redis-server` 7.0.15 (Ubuntu package, jemalloc) |
| Client | `redis-benchmark` 7.0.15 for both servers |
| Python | CPython 3.13.18 |
| CPU | Intel Xeon @ 2.30 GHz, **2 vCPUs** (shared cloud VM) |
| RAM | 7.8 GiB |
| OS | Ubuntu 24.04.5 LTS, Linux 6.18 |
| Disk | ext4 on a virtual disk (data directories on it, not on tmpfs, so `fsync` is real) |

## Method

The script [`benchmarks/redis_comparison.py`](../benchmarks/redis_comparison.py) runs the whole
comparison and stores every individual measurement in
[`benchmarks/results/redis-comparison-2026-12-02.json`](../benchmarks/results/redis-comparison-2026-12-02.json).

- **Same client and load for both servers:** `redis-benchmark` with 50 clients, 100,000 requests
  per test, 32-byte values and a random key space of 100,000 (`-r 100000`), with pipeline 1 and 16.
- **Workloads, in this order:** `SET`, `GET`, `INCR`, `HSET`, `HGET`, `LPUSH`, `LPOP`, `SADD`,
  `SISMEMBER`. `HGET`, `LPOP` and `SISMEMBER` read the hash, list and set that the preceding test
  wrote, as in `redis-benchmark`'s own default sequence. `HGET` and `SISMEMBER` are run as custom
  commands (`HGET myhash element:__rand_int__`), the others with `-t`.
- **Equivalent persistence settings**, snapshots off in every mode:

  | Mode | MiniKV | Redis |
  |------|--------|-------|
  | In memory | `--save ""` | `--save "" --appendonly no` |
  | AOF everysec | `--save "" --appendonly --appendfsync everysec` | `--save "" --appendonly yes --appendfsync everysec` |
  | AOF always | `--save "" --appendonly --appendfsync always` | `--save "" --appendonly yes --appendfsync always` |

- **Fresh server per run** with an empty data directory, then a warm-up (20,000 `SET` and `GET`
  requests) whose results are discarded.
- **5 rounds, alternating:** each round measures every mode on both servers; the server that goes
  first alternates between rounds, so slow phases of the shared machine affect both. Tables show the
  **median** of the 5 rounds and the min–max range of requests per second; latencies are medians of
  the per-run percentiles reported by `redis-benchmark`.
- **Process memory:** `VmRSS` and `VmHWM` (peak) from `/proc/<pid>/status` after each server's
  throughput run.
- **Dataset memory:** a fresh server (persistence off) per round; RSS before and after loading
  100,000 strings (`key:N`, 32-byte values) and 1,000 hashes, lists and sets of 100 elements each
  (103,000 keys, 400,000 values) through pipelined commands; the growth is compared. Redis'
  `INFO memory` `used_memory_dataset` (26.1 MiB) is recorded for reference. MiniKV's estimated
  `used_memory` (what `--maxmemory` limits) is **not** compared with Redis' RSS: it is an estimate of
  the data only, while RSS measures the process.

Reproduce on Linux with `redis-server` and `redis-benchmark` on `PATH` (about 20–60 minutes,
depending on the machine):

```bash
python benchmarks/redis_comparison.py --rounds 5 --data-root /path/on/a/real/disk \
    --output benchmarks/results/my-run.json
python benchmarks/redis_comparison.py --summarize benchmarks/results/my-run.json
```

## Results

### In memory (persistence off)

| Test | P | MiniKV req/s (min–max) | Redis req/s (min–max) | MiniKV / Redis | MiniKV p50 / p95 / p99 ms | Redis p50 / p95 / p99 ms |
|---|---:|---:|---:|---:|---:|---:|
| SET | 1 | 22,272 (19,889–24,944) | 138,889 (133,333–181,488) | 0.16 | 2.143 / 2.703 / 4.383 | 0.191 / 0.327 / 0.583 |
| GET | 1 | 24,919 (22,396–26,103) | 133,333 (130,039–168,634) | 0.19 | 1.951 / 2.295 / 3.983 | 0.159 / 0.279 / 0.671 |
| INCR | 1 | 23,073 (21,177–23,770) | 132,979 (112,994–140,056) | 0.17 | 2.063 / 2.455 / 3.775 | 0.191 / 0.303 / 0.663 |
| HSET | 1 | 21,377 (19,778–22,614) | 145,138 (123,153–166,945) | 0.15 | 2.215 / 2.679 / 4.607 | 0.175 / 0.295 / 0.591 |
| HGET | 1 | 24,225 (22,143–25,265) | 136,799 (128,700–158,228) | 0.18 | 2.007 / 2.399 / 3.607 | 0.183 / 0.271 / 0.503 |
| LPUSH | 1 | 23,261 (20,925–24,938) | 121,212 (109,409–141,844) | 0.19 | 2.063 / 2.439 / 4.191 | 0.207 / 0.295 / 0.751 |
| LPOP | 1 | 23,159 (22,065–25,458) | 118,624 (112,108–140,056) | 0.20 | 2.103 / 2.279 / 2.559 | 0.215 / 0.303 / 0.559 |
| SADD | 1 | 23,223 (20,704–24,783) | 138,696 (129,534–172,117) | 0.17 | 2.311 / 2.511 / 4.383 | 0.175 / 0.287 / 0.639 |
| SISMEMBER | 1 | 22,826 (21,935–24,734) | 132,802 (126,904–177,936) | 0.17 | 2.263 / 2.375 / 3.767 | 0.191 / 0.271 / 0.463 |
| SET | 16 | 71,174 (65,531–73,368) | 854,701 (657,895–943,396) | 0.08 | 10.503 / 13.415 / 20.335 | 0.831 / 1.111 / 1.799 |
| GET | 16 | 87,032 (83,403–100,806) | 877,193 (763,359–1,123,596) | 0.10 | 9.191 / 9.375 / 10.711 | 0.775 / 1.087 / 1.327 |
| INCR | 16 | 76,161 (70,872–85,034) | 1,000,000 (781,250–1,063,830) | 0.08 | 9.767 / 12.127 / 16.527 | 0.751 / 0.967 / 1.407 |
| HSET | 16 | 67,568 (63,371–74,683) | 800,000 (584,795–869,565) | 0.08 | 11.927 / 13.239 / 16.015 | 0.871 / 1.367 / 1.679 |
| HGET | 16 | 83,056 (73,314–84,246) | 970,874 (719,424–1,000,000) | 0.09 | 9.151 / 13.967 / 19.695 | 0.767 / 0.943 / 1.207 |
| LPUSH | 16 | 82,237 (76,746–92,166) | 1,369,863 (1,063,830–1,587,302) | 0.06 | 9.975 / 10.759 / 14.039 | 0.471 / 0.679 / 2.399 |
| LPOP | 16 | 98,522 (86,505–102,459) | 1,369,863 (1,063,830–1,515,152) | 0.07 | 7.775 / 9.143 / 12.727 | 0.527 / 0.695 / 0.855 |
| SADD | 16 | 76,278 (72,886–90,171) | 925,926 (613,497–1,075,269) | 0.08 | 10.207 / 12.191 / 18.863 | 0.759 / 1.159 / 1.431 |
| SISMEMBER | 16 | 84,175 (78,616–93,197) | 1,111,111 (671,141–1,315,790) | 0.08 | 9.607 / 11.391 / 15.335 | 0.655 / 0.855 / 0.983 |

### AOF, `appendfsync everysec`

| Test | P | MiniKV req/s (min–max) | Redis req/s (min–max) | MiniKV / Redis | MiniKV p50 / p95 / p99 ms | Redis p50 / p95 / p99 ms |
|---|---:|---:|---:|---:|---:|---:|
| SET | 1 | 27,518 (22,826–28,902) | 147,275 (139,276–194,932) | 0.19 | 1.655 / 2.247 / 4.615 | 0.183 / 0.351 / 0.567 |
| GET | 1 | 24,242 (22,346–25,145) | 127,877 (123,305–147,710) | 0.19 | 1.983 / 2.303 / 3.143 | 0.191 / 0.327 / 0.751 |
| INCR | 1 | 29,647 (25,310–33,014) | 138,889 (120,048–162,602) | 0.21 | 1.559 / 2.079 / 4.567 | 0.183 / 0.343 / 0.591 |
| HSET | 1 | 26,976 (22,573–29,638) | 134,953 (133,690–190,114) | 0.20 | 1.727 / 2.239 / 4.519 | 0.191 / 0.407 / 0.887 |
| HGET | 1 | 22,774 (22,026–25,233) | 145,560 (134,590–178,253) | 0.16 | 2.087 / 2.447 / 4.343 | 0.175 / 0.263 / 0.471 |
| LPUSH | 1 | 29,163 (27,270–31,878) | 134,409 (122,399–185,529) | 0.22 | 1.575 / 2.247 / 4.655 | 0.199 / 0.271 / 0.495 |
| LPOP | 1 | 31,908 (27,871–32,884) | 140,845 (121,359–178,253) | 0.23 | 1.463 / 1.951 / 3.823 | 0.183 / 0.271 / 0.551 |
| SADD | 1 | 29,595 (26,759–31,888) | 141,243 (130,548–197,239) | 0.21 | 1.575 / 2.343 / 4.455 | 0.191 / 0.263 / 0.455 |
| SISMEMBER | 1 | 23,585 (21,409–24,196) | 137,741 (127,389–177,305) | 0.17 | 2.031 / 2.407 / 4.007 | 0.191 / 0.271 / 0.439 |
| SET | 16 | 61,125 (53,562–65,833) | 657,895 (591,716–699,301) | 0.09 | 12.351 / 14.591 / 22.303 | 1.143 / 1.391 / 1.607 |
| GET | 16 | 87,032 (74,627–95,785) | 980,392 (775,194–1,020,408) | 0.09 | 8.999 / 11.263 / 15.879 | 0.759 / 0.935 / 1.327 |
| INCR | 16 | 64,516 (58,548–68,918) | 714,286 (483,092–826,446) | 0.09 | 11.255 / 16.943 / 22.943 | 1.023 / 1.271 / 1.695 |
| HSET | 16 | 54,585 (51,787–55,188) | 555,556 (418,410–598,802) | 0.10 | 13.639 / 20.079 / 23.567 | 1.335 / 1.783 / 2.127 |
| HGET | 16 | 82,645 (73,046–86,505) | 847,458 (813,008–1,136,364) | 0.10 | 9.095 / 12.127 / 16.175 | 0.855 / 1.095 / 1.247 |
| LPUSH | 16 | 67,797 (65,920–72,046) | 934,579 (751,880–1,052,632) | 0.07 | 11.119 / 14.991 / 20.783 | 0.767 / 0.951 / 1.287 |
| LPOP | 16 | 73,421 (69,252–79,936) | 1,010,101 (769,231–1,111,111) | 0.07 | 9.895 / 14.927 / 16.495 | 0.719 / 0.903 / 0.991 |
| SADD | 16 | 78,064 (76,046–86,730) | 781,250 (581,395–869,565) | 0.10 | 9.335 / 13.631 / 16.271 | 0.895 / 1.423 / 2.255 |
| SISMEMBER | 16 | 84,034 (76,511–87,873) | 980,392 (869,565–1,098,901) | 0.09 | 9.071 / 11.695 / 17.391 | 0.743 / 0.919 / 1.079 |

### AOF, `appendfsync always`

| Test | P | MiniKV req/s (min–max) | Redis req/s (min–max) | MiniKV / Redis | MiniKV p50 / p95 / p99 ms | Redis p50 / p95 / p99 ms |
|---|---:|---:|---:|---:|---:|---:|
| SET | 1 | 17,544 (14,885–19,924) | 78,431 (56,211–80,321) | 0.22 | 2.695 / 3.951 / 6.671 | 0.567 / 0.783 / 1.263 |
| GET | 1 | 24,564 (22,904–24,963) | 134,953 (121,212–161,290) | 0.18 | 1.975 / 2.319 / 4.063 | 0.191 / 0.263 / 0.487 |
| INCR | 1 | 19,619 (18,762–20,929) | 76,453 (70,572–90,827) | 0.26 | 2.359 / 3.247 / 5.735 | 0.559 / 0.855 / 1.471 |
| HSET | 1 | 18,409 (15,952–18,929) | 76,278 (59,312–79,936) | 0.24 | 2.551 / 3.511 / 5.143 | 0.567 / 0.823 / 2.207 |
| HGET | 1 | 23,441 (22,119–23,964) | 134,409 (121,359–143,678) | 0.17 | 2.055 / 2.415 / 4.327 | 0.191 / 0.279 / 0.591 |
| LPUSH | 1 | 20,076 (18,911–22,012) | 81,433 (71,531–84,104) | 0.25 | 2.375 / 3.335 / 5.127 | 0.535 / 0.759 / 1.327 |
| LPOP | 1 | 21,340 (20,777–23,815) | 89,928 (75,075–94,518) | 0.24 | 2.247 / 2.927 / 4.359 | 0.479 / 0.703 / 1.279 |
| SADD | 1 | 19,153 (17,313–19,650) | 80,257 (72,833–84,890) | 0.24 | 2.567 / 3.303 / 5.023 | 0.543 / 0.791 / 1.311 |
| SISMEMBER | 1 | 23,674 (22,085–24,085) | 133,869 (126,743–138,504) | 0.18 | 2.031 / 2.407 / 4.383 | 0.191 / 0.271 / 0.463 |
| SET | 16 | 56,117 (52,438–59,453) | 425,532 (314,465–460,830) | 0.13 | 13.727 / 17.791 / 29.055 | 1.751 / 2.575 / 4.239 |
| GET | 16 | 90,909 (82,576–99,404) | 884,956 (826,446–909,091) | 0.10 | 8.231 / 9.863 / 10.119 | 0.799 / 1.007 / 2.911 |
| INCR | 16 | 61,275 (58,106–66,578) | 483,092 (381,679–520,833) | 0.13 | 12.463 / 15.543 / 24.911 | 1.631 / 1.967 / 2.567 |
| HSET | 16 | 51,600 (47,192–52,549) | 363,636 (291,545–406,504) | 0.14 | 14.671 / 20.543 / 26.287 | 2.047 / 2.783 / 4.407 |
| HGET | 16 | 85,179 (74,349–88,261) | 909,091 (746,269–980,392) | 0.09 | 9.031 / 10.575 / 13.503 | 0.823 / 0.999 / 1.103 |
| LPUSH | 16 | 62,344 (57,571–69,013) | 561,798 (355,872–625,000) | 0.11 | 12.407 / 14.663 / 18.991 | 1.319 / 2.519 / 3.751 |
| LPOP | 16 | 76,104 (62,814–78,003) | 617,284 (454,545–680,272) | 0.12 | 10.071 / 12.719 / 17.295 | 1.247 / 1.519 / 2.711 |
| SADD | 16 | 76,453 (70,077–80,192) | 502,513 (420,168–526,316) | 0.15 | 10.127 / 13.071 / 16.527 | 1.415 / 2.415 / 3.471 |
| SISMEMBER | 16 | 88,574 (66,401–92,764) | 1,030,928 (800,000–1,149,425) | 0.09 | 8.431 / 11.583 / 14.935 | 0.727 / 0.887 / 1.015 |

### Process memory after the throughput runs (median RSS / peak RSS, MiB)

| Mode | MiniKV | Redis |
|---|---:|---:|
| memory | 125.2 / 126.9 | 52.4 / 52.4 |
| aof-everysec | 125.2 / 126.8 | 52.7 / 52.7 |
| aof-always | 125.2 / 126.7 | 52.5 / 52.5 |

### Dataset memory (RSS growth while loading the same dataset, MiB)

| Server | RSS before | RSS after | Growth (min–max) | Keys |
|---|---:|---:|---:|---:|
| minikv | 24.2 | 107.5 | 83.3 (83.3–83.4) | 103,000 |
| redis | 12.6 | 44.3 | 31.7 (31.7–31.7) | 103,000 |

Redis `INFO memory` `used_memory_dataset` (median): 26.1 MiB.

## Reading the results

- **Spread.** Single runs of the same configuration varied by up to about ±25 % (for example Redis
  `SET` with pipeline 16: 657,895–943,396 req/s). Differences of a few percent between rows are
  noise; the ratios between MiniKV and Redis are stable across rounds.
- **Where MiniKV's time goes.** Without pipelining both servers are partly bound by system calls
  and the client; with pipelining, Redis' cost per command is a fraction of a microsecond while
  MiniKV's is several microseconds of Python (parsing, dispatch, the handler, encoding), so the
  gap widens.
- **AOF everysec faster than in memory?** For writes without pipelining, MiniKV measured faster
  with `everysec` than with persistence off in 4 of 5 rounds (for example `SET` 27,500 vs. 22,300
  req/s). We have not profiled this. A likely cause is that with an append-only file every write
  goes through group commit, which defers replies to the end of the event-loop pass and so batches
  the replies of many clients into fewer system calls; without persistence there is nothing to
  commit and each read's replies are written at once. Reads, which never wait for a commit, show
  no such difference.
- **Durability:** under `always`, both servers sync once per event-loop pass. Redis' writes
  without pipelining lose 24–47 % of their in-memory speed, MiniKV's 8–21 %, because MiniKV's CPU
  time per command dominates the `fsync`. Reads are unaffected in both.
- **Memory:** a Python `str` or `dict` entry carries object headers, pointers and hash-table
  overhead that Redis avoids with compact encodings (listpacks, embedded strings, integer sets).
  MiniKV's RSS after the throughput runs (125 MiB vs. Redis' 52 MiB) includes the data written by
  the benchmark itself.

## Limitations of this comparison

- One 2-vCPU shared virtual machine; the client, the server and the operating system compete for
  two cores, which penalises both servers, and other tenants add noise.
- Redis 7.0.15 locally; CI uses Redis 8.0.5 for compatibility tests, but performance was not
  measured with it.
- Small values (32 bytes) and a key space of 100,000; large values, long pipelines or many
  thousands of connections were not measured.
- Only the listed workloads; no mixed or realistic application workload.
- `redis-benchmark` runs `CONFIG GET` at start-up, which MiniKV answers with an unknown-command
  error; the tool then continues normally.

## Earlier measurements

These were taken during development on similar machines; they compare MiniKV versions or
configurations with each other, not with Redis.

**Cost of authentication and TLS** (0.9.0 development code vs. 0.8.0; medians of 7 alternating
rounds of `redis-benchmark`, 50,000 requests, 20 clients, persistence off, CPython 3.12; p99 in ms
in brackets):

| Server | SET, no pipeline | GET, no pipeline | SET, pipeline 16 | GET, pipeline 16 |
|--------|-----------------:|-----------------:|-----------------:|-----------------:|
| 0.8.0 | 21,300 (1.8) | 24,900 (1.6) | 83,800 (5.9) | 106,800 (4.1) |
| 0.9.0, no password | 22,600 (1.8) | 23,800 (1.5) | 80,800 (6.8) | 104,800 (4.1) |
| 0.9.0, password | 21,700 (2.0) | 23,300 (1.3) | 82,000 (7.1) | 100,600 (4.4) |
| 0.9.0, TLS | 17,400 (3.1) | 19,200 (2.3) | 67,900 (8.1) | 91,400 (6.6) |
| 0.9.0, TLS + password | 19,000 (2.5) | 19,300 (1.9) | 76,300 (8.2) | 94,200 (4.9) |

A password costs nothing measurable (it is compared once per connection, then each command checks
a flag); TLS costs roughly 10–20 % of the throughput and raises tail latency.

**Group commit** (0.6.0 vs. 0.5.0, `appendfsync always`, `redis-benchmark`, 20 clients, best of
three runs): `SET` without pipelining 5,563 → 16,992 req/s (3.1×), with a pipeline of 16
4,699 → 54,645 req/s (11.6×).

**Memory-limit bookkeeping** (0.8.0 development code vs. 0.7.0, Python 3.13): with `--maxmemory`
set, `Database.execute` costs about 0.7–0.8 µs more per `SET` (≈ 23 %) and the network benchmark
about 10 % less throughput; without a limit, 3–7 % less, within run-to-run noise.

## Built-in tools

- `minikv benchmark` (Python threads as clients, so it reports lower numbers than
  `redis-benchmark` for the same server) works everywhere MiniKV runs, including Windows and the
  container: `minikv benchmark -n 100000 -c 10 -P 16 -t set,get --json`.
- `benchmarks/run_benchmarks.py` compares MiniKV's persistence modes with `minikv benchmark`; CI
  runs it on every push and attaches the table to the workflow summary. CI runners are shared
  machines whose results vary 1.5–2× between runs, so CI numbers are not used for comparisons.
