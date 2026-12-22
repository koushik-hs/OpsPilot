"""Operator and evaluator metadata. Keep this outside the model tool catalog."""

import json
from functools import lru_cache
from pathlib import Path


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
