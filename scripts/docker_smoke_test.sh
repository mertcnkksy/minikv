#!/usr/bin/env bash
# End-to-end smoke test of the MiniKV container image.
#
# Usage:
#   scripts/docker_smoke_test.sh [IMAGE]          (default IMAGE: minikv:latest)
#
# Environment:
#   MINIKV_SMOKE_HOST_PORT  also publish the server on this host port (on 127.0.0.1) and
#                           check what clients outside the container get
#   MINIKV_SMOKE_RUN_ARGS   extra `docker run` arguments (e.g. "--network host")
#
# Verifies: non-root user; protected mode (no password: health check works over the
# container's loopback, clients from outside are refused with -DENIED); a password from
# MINIKV_PASSWORD_FILE (health check, NOAUTH/AUTH, the password never in the logs); reads
# and writes; graceful `docker stop` (exit code 0, data flushed); data surviving a new
# container on the same volume; TLS with the test-only certificates in tests/tls.
set -euo pipefail

IMAGE="${1:-minikv:latest}"
NAME="minikv-smoke-$$"
VOLUME="minikv-smoke-data-$$"
HOST_PORT="${MINIKV_SMOKE_HOST_PORT:-}"
read -r -a RUN_ARGS <<< "${MINIKV_SMOKE_RUN_ARGS:-}"
TLS_DIR="$(cd "$(dirname "$0")/../tests/tls" && pwd)"
WORK="$(mktemp -d)"
# A throwaway password for this run only; it is never printed.
PASSWORD="smoke-test-only-$$-$RANDOM$RANDOM"
printf '%s\n' "$PASSWORD" > "$WORK/password"
chmod 644 "$WORK/password"   # read by the container's unprivileged user

step() { printf '==> %s\n' "$*"; }
fail() {
    printf 'FAIL: %s\n' "$*" >&2
    docker logs "$NAME" 2>&1 | grep -vF "$PASSWORD" >&2 || true
    exit 1
}
cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

PASSWORD_ARGS=(-e MINIKV_PASSWORD_FILE=/run/secrets/minikv_password
               -v "$WORK/password:/run/secrets/minikv_password:ro")
TLS_ARGS=(-v "$TLS_DIR:/tls:ro" -e MINIKV_TLS=yes -e MINIKV_TLS_CERT_FILE=/tls/server.pem
          -e MINIKV_TLS_KEY_FILE=/tls/server.key -e MINIKV_TLS_CA_FILE=/tls/ca.pem)

start_container() {  # start_container [docker run options...]
    local publish=()
    if [[ -n "$HOST_PORT" ]]; then
        publish=(-p "127.0.0.1:${HOST_PORT}:6380")
    fi
    # A short health interval keeps the test fast; the probe command is the image's own.
    docker run -d --name "$NAME" "${publish[@]}" "${RUN_ARGS[@]}" "$@" \
        --health-interval 1s -v "$VOLUME:/data" "$IMAGE" >/dev/null
}

wait_healthy() {
    local status
    for _ in $(seq 1 60); do
        [[ "$(docker inspect -f '{{.State.Running}}' "$NAME")" == "true" ]] \
            || fail "container exited while starting"
        status="$(docker inspect -f '{{.State.Health.Status}}' "$NAME")"
        [[ "$status" == "healthy" ]] && return 0
        sleep 1
    done
    fail "container did not become healthy (last status: $status)"
}

# `docker exec` inherits the container's environment, so the CLI authenticates (and uses
# TLS) exactly like the health check does.
cli() { docker exec "$NAME" minikv connect --no-banner "$@"; }

expect() {  # expect <description> <expected> <actual>
    [[ "$3" == "$2" ]] || fail "$1: expected [$2], got [$3]"
}

expect_int_between() {  # expect_int_between <description> <min> <max> <actual "(integer) N">
    local value="${4#(integer) }"
    if [[ ! "$value" =~ ^-?[0-9]+$ ]] || (( value < $2 || value > $3 )); then
        fail "$1: expected an integer in [$2, $3], got [$4]"
    fi
}

# host_lines <count> <inline command lines...>: send them on one plaintext connection to the
# host port and print the first <count> reply lines.
host_lines() {
    local count="$1" line reply
    shift
    exec 3<>"/dev/tcp/127.0.0.1/$HOST_PORT"
    for line in "$@"; do printf '%s\r\n' "$line" >&3; done
    for _ in $(seq 1 "$count"); do
        if read -r -t 5 reply <&3; then printf '%s\n' "${reply%$'\r'}"; else printf '<none>\n'; fi
    done
    exec 3>&-
}

stop_and_check_logs() {
    docker stop --time 30 "$NAME" >/dev/null
    expect "exit code" "0" "$(docker inspect -f '{{.State.ExitCode}}' "$NAME")"
    logs="$(docker logs "$NAME" 2>&1)"
    grep -q "shutdown signal received (SIGTERM)" <<< "$logs" || fail "SIGTERM was not handled gracefully"
    grep -q "server stopped" <<< "$logs" || fail "server did not stop cleanly"
    if grep -qF "$PASSWORD" <<< "$logs"; then fail "the password appears in the logs"; fi
}

step "Image runs as an unprivileged user"
expect "configured user" "minikv" "$(docker inspect -f '{{.Config.User}}' "$IMAGE")"

step "Protected mode without a password: health check over loopback, outsiders refused"
start_container
wait_healthy
uid="$(docker exec "$NAME" id -u)"
[[ "$uid" != "0" ]] || fail "server runs as root"
expect "PING inside the container" "PONG" "$(cli PING)"
if [[ -n "$HOST_PORT" && ${#RUN_ARGS[@]} -eq 0 ]]; then
    reply="$(host_lines 1 PING)"
    [[ "$reply" == -DENIED* ]] || fail "client outside the container was not refused: [$reply]"
fi
docker rm -f "$NAME" >/dev/null

step "Start with a password from MINIKV_PASSWORD_FILE and wait for the health check"
start_container "${PASSWORD_ARGS[@]}"
wait_healthy

step "Write and read data"
expect "SET" "OK" "$(cli SET greeting "merhaba dünya")"
expect "SET EX" "OK" "$(cli SET session x EX 3600)"
expect "GET" '"merhaba dünya"' "$(cli GET greeting)"
# Every `docker exec` starts a Python process, so on a slow CI runner a second or
# more can pass between SET and TTL (TTL rounds to whole seconds).
expect_int_between "TTL" 3590 3600 "$(cli TTL session)"
expect "GET without the password" "(error) NOAUTH Authentication required." \
    "$(docker exec "$NAME" env -u MINIKV_PASSWORD_FILE minikv connect --no-banner GET greeting)"
docker exec "$NAME" test -s /data/appendonly.aof || fail "append-only file was not written"

if [[ -n "$HOST_PORT" ]]; then
    step "Clients on host port $HOST_PORT must authenticate"
    expect "PING before AUTH" "-NOAUTH Authentication required." "$(host_lines 1 PING)"
    expect "wrong password" "-WRONGPASS invalid username-password pair or user is disabled." \
        "$(host_lines 1 "AUTH wrong-password")"
    replies="$(host_lines 2 "AUTH $PASSWORD" PING | tr '\n' ' ')"
    expect "AUTH then PING" "+OK +PONG " "$replies"
fi

step "Graceful docker stop"
stop_and_check_logs
grep -q "snapshot saved" <<< "$logs" || fail "final snapshot was not written"
docker rm "$NAME" >/dev/null

step "Data survives a new container on the same volume"
start_container "${PASSWORD_ARGS[@]}"
wait_healthy
expect "GET after restart" '"merhaba dünya"' "$(cli GET greeting)"
expect "EXISTS after restart" "(integer) 1" "$(cli EXISTS session)"
# Capture first: `docker logs | grep -q` fails under pipefail when grep exits early (SIGPIPE).
logs="$(docker logs "$NAME" 2>&1)"
grep -q "loaded" <<< "$logs" || fail "data was not loaded on startup"
docker rm -f "$NAME" >/dev/null

step "TLS with a password (test-only certificates from tests/tls)"
start_container "${PASSWORD_ARGS[@]}" "${TLS_ARGS[@]}"
wait_healthy
expect "GET over TLS" '"merhaba dünya"' "$(cli GET greeting)"
logs="$(docker logs "$NAME" 2>&1)"
grep -q "TLS enabled" <<< "$logs" || fail "server did not report TLS"
if [[ -n "$HOST_PORT" ]]; then
    reply="$(host_lines 1 PING)"
    [[ "$reply" != "+PONG" && "$reply" != -* ]] \
        || fail "a plaintext client got a RESP reply from the TLS listener: [$reply]"
    if command -v python3 >/dev/null; then
        replies="$(PASSWORD="$PASSWORD" python3 - "$HOST_PORT" "$TLS_DIR/ca.pem" <<'PY'
import os, socket, ssl, sys
context = ssl.create_default_context(cafile=sys.argv[2])
with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=5) as raw:
    with context.wrap_socket(raw, server_hostname="localhost") as tls:
        password = os.environ["PASSWORD"].encode()
        tls.sendall(b"*2\r\n$4\r\nAUTH\r\n$%d\r\n%s\r\n*1\r\n$4\r\nPING\r\n" % (len(password), password))
        data = b""
        while data.count(b"\r\n") < 2:
            data += tls.recv(1024)
print(data.decode().replace("\r\n", " ").strip())
PY
)"
        expect "AUTH then PING over TLS from the host" "+OK +PONG" "$replies"
    fi
fi
stop_and_check_logs

step "All Docker smoke tests passed"
