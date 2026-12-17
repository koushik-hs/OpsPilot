"""Build the local stack and verify the Week 1 app and fault cycles."""

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

from check import BASE_URL
from run import FAULTS, GOOD_CONFIG, ROOT, RUNTIME_CONFIG, compose, wait_until


SCRIPTS = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def command(script, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args], cwd=ROOT,
        capture_output=True, text=True, timeout=70,
    )


def check(stage, expected=0, status=None):
    result = command("check.py")
    print(f"  {stage}: exit {result.returncode} | {result.stdout.strip()}", flush=True)
    require(result.returncode == expected, result.stderr or f"Unexpected check exit code at {stage}")
    if status is not None:
        require(f"HTTP {status}" in result.stdout, f"Expected HTTP {status} at {stage}")


def fault(action, name):
    result = command("run.py", action, name)
    require(result.returncode == 0, result.stderr or result.stdout)
    print(f"  {result.stdout.strip()}", flush=True)


def fetch(path, payload=None):
    request = Request(f"{BASE_URL}{path}")
    if payload is not None:
        request = Request(
            request.full_url, json.dumps(payload).encode(), {"Content-Type": "application/json"}, method="POST"
        )
    with urlopen(request, timeout=5) as response:
        return response.status, response.headers, response.read().decode()


def metric(name):
    status, _, body = fetch("/metrics")
    require(status == 200, f"Metrics returned HTTP {status}")
    sample = re.search(rf"^{re.escape(name)} (\S+)$", body, flags=re.MULTILINE)
    require(sample is not None, f"Missing metric {name}")
    return float(sample.group(1))


def test_api():
    status, _, _ = fetch("/items")
    require(status == 200, "GET /items failed")
    _, headers, _ = fetch("/items")
    require(headers.get("X-Cache") == "HIT", "The second GET did not hit Redis")

    status, _, body = fetch("/items", {"name": "Integration test item"})
    require(status == 201, "POST /items failed")
    created = json.loads(body)
    _, headers, body = fetch("/items")
    require(headers.get("X-Cache") == "MISS", "POST did not invalidate the cache")
    require(created in json.loads(body), "GET did not return the created item")
    require(metric("api_request_duration_seconds_count") > 0, "No request durations recorded")
    require("api_requests_total{" in fetch("/metrics")[2], "No request counts recorded")

    role = postgres("SELECT rolsuper, rolconnlimit FROM pg_roles WHERE rolname = 'catalog_api'")
    require(role == "f|5", f"Unexpected API role privileges or limit: {role}")
    print("API: GET cache hit, POST invalidation, request metrics, and non-superuser limit of five passed", flush=True)


def test_traffic():
    print("Health during traffic", flush=True)
    with subprocess.Popen(
        [sys.executable, str(ROOT / "demo_app" / "traffic.py"), "--seconds", "18", "--workers", "8"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as traffic:
        try:
            max_connections = 0
            for number in range(1, 13):
                check(f"check {number}/12", status=200)
                open_connections = metric("api_db_connections")
                require(0 <= open_connections <= 4, f"Unexpected API connection count: {open_connections}")
                max_connections = max(max_connections, open_connections)
                require(traffic.poll() is None, "Traffic exited before the concurrent checks finished")
                time.sleep(0.1)
            output, error = traffic.communicate(timeout=20)
            require(traffic.returncode == 0, error or output)
        finally:
            if traffic.poll() is None:
                traffic.terminate()
    print(f"  {output.strip()} | peak observed API connections: {max_connections:g}", flush=True)


def postgres(sql):
    return compose(
        "exec", "-T", "db", "psql", "-U", "postgres", "-d", "catalog", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql,
    ).stdout.strip()


def test_fault(name, failure_status):
    print(name, flush=True)
    check("healthy", status=200)
    previous_errors = metric("api_errors_total")
    try:
        fault("break", name)
        check("broken", 1, failure_status)
        if name == "db_down":
            require(metric("api_db_connections_available") == 0, "DB metric should be marked unavailable")
            require(metric("api_errors_total") > previous_errors, "Failed health request did not count as an error")
            print("  /metrics: HTTP 200 | database sample unavailable; request metrics served", flush=True)
        elif name == "db_connections_exhausted":
            require(metric("api_db_connections") == 5, "Expected five open API-role sessions")
            require(postgres("SELECT count(*) FROM pg_stat_activity WHERE usename = 'catalog_api' AND state = 'idle'") == "5",
                    "Expected all five API-role sessions to be idle")
            print("  /metrics: HTTP 200 | five idle API-role connections", flush=True)
        elif name == "bad_proxy_config":
            require(b"http://api:8001;" in RUNTIME_CONFIG.read_bytes(), "Runtime upstream port was not changed")
            require(b"http://api:8000;" in GOOD_CONFIG.read_bytes(), "Rollback config was altered")
    finally:
        fault("reset", name)
    check("recovered", status=200)
    fault("reset", name)
    check("second reset", status=200)
    if name == "bad_proxy_config":
        require(RUNTIME_CONFIG.read_bytes() == GOOD_CONFIG.read_bytes(), "Runtime config was not restored")


def test_session_termination():
    print("Idle session termination", flush=True)
    try:
        fault("break", "db_connections_exhausted")
        terminated = postgres(
            "SELECT pg_terminate_backend(pid, 2000) FROM pg_stat_activity "
            "WHERE usename = 'catalog_api' AND application_name = 'catalog-client' AND state = 'idle' LIMIT 1"
        )
        require(terminated == "t", "Could not terminate one of the idle sessions")
        for number in range(1, 4):
            check(f"probe {number}/3 after termination", status=200)
            require(metric("api_db_connections") == 4, "The closed session was replaced or another session closed")
            time.sleep(0.3)
        print("  Four idle sessions remained after a PostgreSQL backend was terminated", flush=True)
    finally:
        fault("reset", "db_connections_exhausted")
    require(metric("api_db_connections") == 0, "Reset left an idle API session open")


def test_logs():
    output = compose("logs", "--no-color", "--no-log-prefix", "api", "proxy").stdout
    records = [json.loads(line) for line in output.splitlines() if line.strip()]
    require({record["service"] for record in records} == {"api", "nginx"}, "Missing structured service logs")
    require(all({"timestamp", "service", "level", "message"} <= record.keys() for record in records),
            "Incomplete structured log record")
    require(any("Connection refused" in record["message"] for record in records if record["service"] == "nginx"),
            "Missing structured Nginx upstream connection error")
    native_logs = compose("logs", "--no-color", "--no-log-prefix", "db", "cache").stdout
    telemetry = output + native_logs + fetch("/metrics")[2] + compose("ps", "--all", "--format", "json").stdout
    require(all(name not in telemetry for name in FAULTS), "A fault name leaked into telemetry or container names")
    print("Logs: API and Nginx JSON parsed, upstream error preserved, no fault names leaked", flush=True)


def main():
    compose("up", "-d", "--build", "--wait", "--wait-timeout", "60", timeout=600)
    wait_until(lambda: command("check.py").returncode == 0, 20, "The stack did not become healthy")
    test_api()
    test_traffic()
    test_fault("db_down", 503)
    test_fault("bad_proxy_config", 502)
    test_fault("db_connections_exhausted", 503)
    test_session_termination()
    test_logs()
    check("final health", status=200)
    print("Week 1 integration passed", flush=True)


if __name__ == "__main__":
    main()
