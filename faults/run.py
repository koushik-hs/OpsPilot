"""Apply or reset a fault in the local Docker Compose stack."""

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from check import get_health


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo_app"
GOOD_CONFIG = DEMO / "nginx" / "nginx.good.conf"
RUNTIME_CONFIG = DEMO / "nginx" / "runtime" / "nginx.conf"
CONTAINER_CONFIG = "/etc/nginx/runtime/nginx.conf"


def compose(*args, timeout=45, check=True):
    result = subprocess.run(
        ["docker", "compose", "--file", str(DEMO / "compose.yaml"), *args],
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

    previous = RUNTIME_CONFIG.read_bytes() if RUNTIME_CONFIG.exists() else good
    if RUNTIME_CONFIG.exists() and previous == desired and proxy_responding(broken):
        return
    write_runtime_config(desired)
    try:
        reload_proxy()
        wait_until(lambda: proxy_responding(broken), 12, "The proxy did not serve the updated config")
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        write_runtime_config(previous)
        reload_proxy()
        raise


def worker(action, *, detach=False, check=True):
    options = ("-T", "--detach") if detach else ("-T",)
    return compose("exec", *options, "api", "python", "/app/session_worker.py", action, check=check, timeout=18)


def occupy_connections():
    worker("hold", detach=True)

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("break", "reset"))
    parser.add_argument("name", choices=FAULTS)
    args = parser.parse_args()
    try:
        fault_action = FAULTS[args.name][args.action == "reset"]
        fault_action()
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"{args.action} {args.name} failed: {exc}", file=sys.stderr)
        return 1
    print(f"{args.action} {args.name} OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
