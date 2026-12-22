"""Apply or reset a fault in the local Docker Compose stack."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from evals.catalog import scenarios
from faults.check import get_health


DEMO = ROOT / "demo_app"
GOOD_CONFIG = DEMO / "nginx" / "nginx.good.conf"
RUNTIME_CONFIG = DEMO / "nginx" / "runtime" / "nginx.conf"
CONTAINER_CONFIG = "/etc/nginx/runtime/nginx.conf"
API_SETTINGS_FILE = DEMO / ".fixture-runtime.yaml"

API_SETTINGS = {
    "db_host": {"PGHOST": "database.invalid"},
    "db_name": {"PGDATABASE": "archive"},
    "cache_port": {"REDIS_URL": "redis://cache:6380/0"},
    "cache_host": {"REDIS_URL": "redis://storage.invalid:6379/0"},
    "empty_cache": {"REDIS_URL": ""},
}
ROLE_SETTINGS = {
    "limit": ("ALTER ROLE catalog_api CONNECTION LIMIT 0", "ALTER ROLE catalog_api CONNECTION LIMIT 5"),
    "connect": ("REVOKE CONNECT ON DATABASE catalog FROM catalog_api",
                "GRANT CONNECT ON DATABASE catalog TO catalog_api"),
}
PROXY_SETTINGS = {
    "loopback": (b"http://api:8000", b"http://127.0.0.1:8000"),
    "dns": (b"http://api:8000", b"http://service.invalid:8000"),
    "missing_health": (b"location / {", b"location = /health { return 404; }\n        location / {"),
    "denied_health": (b"location / {", b"location = /health { return 403; }\n        location / {"),
    "false_health": (b"location / {", b"location = /health { return 200 'ready'; }\n        location / {"),
    "wrong_listener": (b"listen 80;", b"listen 81;"),
}
SERVICES = frozenset(("proxy", "api", "db", "cache"))


def compose(*args, timeout=45, check=True):
    result = subprocess.run(
        ["docker", "compose", "--project-name", "opspilot-demo", "--file", str(DEMO / "compose.yaml"), *args],
        cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Docker Compose failed")
    return result


def wait_until(predicate, seconds, message):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise RuntimeError(message)
        time.sleep(0.2)


def stop_db():
    compose("stop", "--timeout", "5", "db")


def start_db():
    compose("up", "-d", "--wait", "--wait-timeout", "30", "db")


def write_runtime_config(contents):
    RUNTIME_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=RUNTIME_CONFIG.parent, delete=False) as pending:
        path = Path(pending.name)
        pending.write(contents)
    try:
        path.replace(RUNTIME_CONFIG)
    finally:
        path.unlink(missing_ok=True)


def reload_proxy():
    compose("exec", "-T", "proxy", "nginx", "-t", "-c", CONTAINER_CONFIG)
    compose("exec", "-T", "proxy", "nginx", "-s", "reload", "-c", CONTAINER_CONFIG)


def proxy_responding(broken):
    try:
        status, body = get_health()
    except OSError:
        return False
    if broken:
        return status == 502
    return status in (200, 503) and isinstance(body, dict) and "checks" in body


def configure_proxy(broken):
    good = GOOD_CONFIG.read_bytes()
    desired = good
    if broken:
        upstream = b"set $backend http://api:8000;"
        if good.count(upstream) != 1:
            raise RuntimeError("Could not find the API upstream in the last-known-good config")
        desired = good.replace(upstream, b"set $backend http://api:8001;")

    apply_proxy_config(desired, lambda: proxy_responding(broken))


def apply_proxy_config(desired, is_ready):
    present = RUNTIME_CONFIG.exists()
    previous = RUNTIME_CONFIG.read_bytes() if present else GOOD_CONFIG.read_bytes()
    consecutive = 0

    def settled():
        nonlocal consecutive
        # During a graceful reload, consecutive requests can reach different workers.
        consecutive = consecutive + 1 if is_ready() else 0
        return consecutive >= 4

    message = "The proxy did not settle into the updated config"
    if present and previous == desired and is_ready():
        wait_until(settled, 12, message)
        return
    write_runtime_config(desired)
    try:
        reload_proxy()
        wait_until(settled, 12, message)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        write_runtime_config(previous)
        reload_proxy()
        raise


def worker(action, *, detach=False, check=True):
    options = ("-T", "--detach") if detach else ("-T",)
    return compose("exec", *options, "api", "python", "/app/session_worker.py", action, check=check, timeout=18)


def occupy_connections(in_transaction=False):
    worker("hold-transactions" if in_transaction else "hold", detach=True)

    def worker_is_ready():
        result = worker("status", check=False)
        return result.returncode == 0 and result.stdout.strip() == "5"

    try:
        wait_until(worker_is_ready, 15, "The session worker did not open five connections")
    except (RuntimeError, subprocess.TimeoutExpired):
        worker("stop", check=False)
        raise


def release_connections():
    running_api = compose("ps", "--status", "running", "--quiet", "api").stdout.strip()
    if running_api:
        worker("stop")


FAULTS = {
    "db_down": (stop_db, start_db),
    "bad_proxy_config": (lambda: configure_proxy(True), lambda: configure_proxy(False)),
    "db_connections_exhausted": (occupy_connections, release_connections),
}


def demo_healthy():
    try:
        status, body = get_health()
    except OSError:
        return False
    return (status == 200 and isinstance(body, dict) and body.get("status") == "ok"
            and body.get("checks") == {"postgres": "ok", "redis": "ok"})


def change_api_settings(mode, reset):
    command = ("up", "-d", "--no-deps", "api")
    if reset:
        compose(*command, timeout=55)
        return
    API_SETTINGS_FILE.write_text(json.dumps({"services": {"api": {"environment": API_SETTINGS[mode]}}}),
                                 encoding="utf-8")
    try:
        compose("--file", str(API_SETTINGS_FILE), *command, timeout=55)
    finally:
        API_SETTINGS_FILE.unlink(missing_ok=True)


def change_fixture(name, reset):
    fixture = scenarios()[name]["fixture"]
    kind, value = fixture["kind"], fixture.get("value")
    if kind == "legacy":
        FAULTS[name][reset]()
        return
    if kind == "stop" and value and set(value) <= SERVICES:
        if reset:
            db = ("db",) if "db" in value else ()
            if db:
                compose("up", "-d", "--wait", "--wait-timeout", "30", "db")
            others = tuple(service for service in value if service != "db")
            if others:
                compose("up", "-d", "--no-deps", *others)
        else:
            compose("stop", "--timeout", "5", *value)
    elif kind == "proxy":
        if reset:
            configure_proxy(False)
        else:
            old, new = PROXY_SETTINGS[value]
            good = GOOD_CONFIG.read_bytes()
            if good.count(old) != 1:
                raise RuntimeError("The expected proxy setting is missing")
            apply_proxy_config(good.replace(old, new), lambda: not demo_healthy())
    elif kind == "api_env":
        change_api_settings(value, reset)
    elif kind == "db_role":
        compose("exec", "-T", "db", "psql", "-U", "postgres", "-d", "catalog",
                "-v", "ON_ERROR_STOP=1", "-c", ROLE_SETTINGS[value][reset])
    elif kind == "sessions" and value == "transactions":
        if reset:
            release_connections()
        else:
            occupy_connections(in_transaction=True)
    else:
        raise RuntimeError("Unsupported fixture")

    wait_until(lambda: demo_healthy() == reset, 25, "The public demo did not reach the expected health state")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("break", "reset"))
    parser.add_argument("name", choices=scenarios())
    args = parser.parse_args()
    try:
        change_fixture(args.name, args.action == "reset")
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"{args.action} {args.name} failed: {exc}", file=sys.stderr)
        return 1
    print(f"{args.action} {args.name} OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
