"""Check six private queue logins without reading game records or changing the database."""

import argparse
import json
import os

from .local_quality import require_local_environment

ROLE_ENV = {
    "intake": "MAFIA_TUNING_INTAKE_DATABASE_URL",
    "retention": "MAFIA_TUNING_MAINTENANCE_DATABASE_URL",
    "evaluation": "MAFIA_TUNING_EVALUATION_DATABASE_URL",
    "publish": "MAFIA_TUNING_PUBLISH_DATABASE_URL",
    "activation": "MAFIA_TUNING_ACTIVATION_DATABASE_URL",
    "rollback": "MAFIA_TUNING_ROLLBACK_DATABASE_URL",
}
ROLE_STATUSES = {"ready", "schema_incomplete", "insufficient_privileges", "excess_privileges"}


def assess_role(connection, role):
    with connection.transaction():
        result = connection.execute("SELECT mafia_queue.check_operational_role(%s)", (role,)).fetchone()
        if result is None or result[0] not in ROLE_STATUSES:
            return "invalid_probe", None, None, False
        if result != ("ready",):
            return result[0], None, None, False
        identity = connection.execute(
            "SELECT session_user, instance_id, retention_current FROM mafia_queue.read_operational_identity()", ()
        ).fetchone()
    if identity is None:
        return "invalid_probe", None, None, False
    return "ready", *identity


def assess_connections(connect, urls):
    statuses = {}
    actors, instances, current_sweeps = [], [], []
    for role in ROLE_ENV:
        url = urls.get(role)
        if not url:
            statuses[role] = "missing_connection"
            continue
        try:
            with connect(url, autocommit=True, sslmode="verify-full", gssencmode="disable", connect_timeout=5,
                         options="-c statement_timeout=8000") as connection:
                status, actor, instance, current = assess_role(connection, role)
        except Exception as error:
            sqlstate = getattr(error, "sqlstate", None)
            statuses[role] = {
                "42883": "schema_incomplete", "3F000": "schema_incomplete", "42501": "insufficient_privileges",
            }.get(sqlstate, "connection_or_probe_failed")
            continue
        statuses[role] = status
        if status == "ready":
            actors.append(actor)
            instances.append(instance)
            current_sweeps.append(current)

    all_checked = len(actors) == len(ROLE_ENV)
    same_database = all_checked and len(set(instances)) == 1
    separated_logins = all_checked and len(set(actors)) == len(ROLE_ENV)
    retention_current = same_database and all(current_sweeps)
    return {
        "status": "ready" if same_database and separated_logins and retention_current else "not_ready",
        "roles": statuses,
        "same_database": same_database,
        "separated_logins": separated_logins,
        "retention_current": retention_current,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        require_local_environment()
        urls = {role: os.getenv(name) for role, name in ROLE_ENV.items()}
        if any(urls.values()):
            from psycopg import connect
        else:
            connect = None
        result = assess_connections(connect, urls)
    except Exception as error:
        raise SystemExit(f"Private readiness check stopped ({type(error).__name__}).") from None
    print(json.dumps(result))
    if result["status"] != "ready":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
