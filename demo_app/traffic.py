"""Generate concurrent reads and writes through Nginx."""

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from urllib.request import Request, urlopen


def send(base_url, worker, sequence):
    request = Request(f"{base_url}/items")
    if sequence % 4 == 0:
        request = Request(
            request.full_url,
            data=json.dumps({"name": f"Traffic item {worker + 1}-{sequence // 4 + 1}"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    try:
        with urlopen(request, timeout=5) as response:
            response.read()
            return response.status < 400
    except (OSError, HTTPException):
        return False


def generate(base_url, seconds, workers, interval=0.08):
    deadline = time.monotonic() + seconds

    def drive(worker):
        count = 0
        failures = 0
        while time.monotonic() < deadline:
            failures += not send(base_url, worker, count)
            count += 1
            time.sleep(interval)
        return count, failures

    with ThreadPoolExecutor(max_workers=workers) as pool:
        totals = list(pool.map(drive, range(workers)))
    return sum(count for count, _ in totals), sum(failures for _, failures in totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=15)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('OPSPILOT_PORT', '8080')}")
    args = parser.parse_args()
    if args.seconds <= 0 or args.workers < 1:
        parser.error("seconds and workers must be positive")
    count, failures = generate(args.url.rstrip("/"), args.seconds, args.workers)
    print(f"Traffic sent {count} requests, {failures} failed")
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
