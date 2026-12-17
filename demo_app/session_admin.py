"""Fixed PostgreSQL operations invoked with the demo's restricted logins."""

import argparse
import json
import os
import sys

import psycopg
from psycopg.rows import dict_row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("list", "terminate"))
    operation = parser.parse_args().operation
    try:
        if operation == "list":
            user, password = os.environ["METRICS_DB_USER"], os.environ["METRICS_DB_PASSWORD"]
        else:
            request = json.load(sys.stdin)
            user, password = "catalog_maintenance", request["password"]

        with psycopg.connect(
            user=user, password=password, application_name="catalog-operations", row_factory=dict_row,
            connect_timeout=2, options="-c statement_timeout=8000", autocommit=True,
        ) as db:
            if operation == "list":
                cursor = db.execute("SELECT * FROM catalog_ops.db_sessions()")
            else:
                cursor = db.execute("SELECT * FROM catalog_ops.terminate_db_sessions(%s::integer[])", (request["pids"],))
            print(json.dumps(cursor.fetchall(), allow_nan=False))
    except (psycopg.Error, OSError, ValueError, KeyError, TypeError):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
