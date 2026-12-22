"""Operator and evaluator metadata. Keep this outside the model tool catalog."""

import json
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def scenarios():
    catalog = Path(__file__).with_name("scenarios")
    result = {}
    for path in sorted(catalog.glob("*.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        if item["id"] != path.stem:
            raise ValueError(f"Scenario ID does not match its filename: {path.name}")
        result[item["id"]] = item
    return result


def run_fixture(operation, scenario):
    """Pass only an operator-selected, allowlisted scenario to the fault runner."""
    if operation not in ("break", "reset") or scenario not in scenarios():
        raise ValueError("Unsupported demo fixture")
    env = {name: os.environ[name] for name in (
        "PATH", "SystemRoot", "SystemDrive", "ProgramFiles", "ProgramData", "USERPROFILE", "HOME", "TEMP", "TMP",
        "OPSPILOT_PORT",
    ) if name in os.environ}
    env["COMPOSE_PROJECT_NAME"] = "opspilot-demo"
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    subprocess.run(
        [sys.executable, str(ROOT / "faults" / "run.py"), operation, scenario],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=True, timeout=100,
    )
