"""Docker execution boundary for the isolated OpsPilot demo."""

import re
import subprocess
from pathlib import Path
from typing import Optional


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo_app"
_COMPOSE = ("docker", "compose", "--project-name", "opspilot-demo", "--file", str(DEMO / "compose.yaml"))


def compose(*args: str, input: Optional[bytes] = None, timeout: int = 12) -> subprocess.CompletedProcess:
    return subprocess.run([*_COMPOSE, *args], cwd=ROOT, capture_output=True, input=input, timeout=timeout)


def start_container(container_id: bytes) -> subprocess.CompletedProcess:
    if not re.fullmatch(rb"[0-9a-f]{64}", container_id):
        raise RuntimeError("Expected one demo container ID")
    return subprocess.run(
        ["docker", "container", "start", container_id.decode("ascii")],
        cwd=ROOT, capture_output=True, timeout=20,
    )
