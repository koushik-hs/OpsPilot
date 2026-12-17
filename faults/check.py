"""Check Nginx, the API, and both data services through the public endpoint."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


BASE_URL = f"http://127.0.0.1:{os.environ.get('OPSPILOT_PORT', '8080')}"


def get_health():
    try:
        response = urlopen(f"{BASE_URL}/health", timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        try:
            body = json.load(response)
        except (UnicodeError, ValueError):
            body = None
        return response.status, body


def main():
    try:
        status, body = get_health()
    except (OSError, URLError) as exc:
        print(f"FAIL | health endpoint unreachable: {exc}")
        return 1

    checks = body.get("checks") if isinstance(body, dict) else None
    if not isinstance(checks, dict):
        print(f"FAIL | HTTP {status} | no API health response")
        return 1

    postgres, redis = checks.get("postgres"), checks.get("redis")
    healthy = status == 200 and body.get("status") == postgres == redis == "ok"
    print(f"{'PASS' if healthy else 'FAIL'} | HTTP {status} | PostgreSQL {postgres} | Redis {redis}")
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
