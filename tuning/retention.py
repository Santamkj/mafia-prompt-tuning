"""Run one retention pass on the private queue without reading or logging game data."""

import argparse
import json
import os

from .local_quality import require_local_environment


def sweep_queue(connection):
    with connection.transaction():
        result = connection.execute("SELECT mafia_queue.run_queue_retention()", ()).fetchone()
    if result not in (("swept",), ("busy",)):
        raise ValueError("Unexpected retention status.")
    return result[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        require_local_environment()
        url = os.getenv("MAFIA_TUNING_MAINTENANCE_DATABASE_URL")
        if not url:
            raise SystemExit("The private retention database is not configured.")
        from psycopg import connect
        with connect(url, autocommit=True, sslmode="verify-full", gssencmode="disable", connect_timeout=5,
                     options="-c statement_timeout=8000") as connection:
            status = sweep_queue(connection)
    except Exception as error:
        raise SystemExit(f"Private retention pass stopped ({type(error).__name__}).") from None
    print(json.dumps({"status": status}))


if __name__ == "__main__":
    main()
