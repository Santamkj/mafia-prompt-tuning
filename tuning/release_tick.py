"""Advance an approved private release by one step without polling or calling a model."""

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import URLError
from uuid import UUID

from .local_quality import require_local_environment
from .operational_readiness import ROLE_ENV, assess_role
from .quality_publish import publish_quality_round
from .round_activation import activate_round


def advance_release(publisher, activator, round_id, repository, *, apply=False):
    publisher_access = assess_role(publisher, "publish")
    activation_access = assess_role(activator, "activation")
    publish_status, publish_login, publish_db, publish_retention = publisher_access
    activate_status, activate_login, activate_db, activate_retention = activation_access
    if publish_status != "ready" or activate_status != "ready":
        return "roles_not_ready"
    if publish_db is None or publish_db != activate_db or not publish_login or not activate_login or publish_login == activate_login:
        return "role_separation_failed"
    if not publish_retention or not activate_retention:
        return "retention_not_current"

    with activator.transaction():
        existing = activator.execute(
            "SELECT state FROM mafia_queue.read_bound_publication(%s)", (round_id,)
        ).fetchone()
    if existing == ("cleared",):
        return "already_cleared"

    state = publish_quality_round(publisher, round_id, repository, apply=apply)
    already_bound = existing == ("published",) and state == "publishing_branch_changed"
    if not apply or (state != "published_pending_activation" and not already_bound):
        return state
    # Each invocation observes once. A scheduled retry can resume without
    # publishing twice while Pages or Render finishes loading the release.
    try:
        return activate_round(activator, repository, round_id)
    except (URLError, OSError, ValueError):
        return state if already_bound else "waiting_for_public_pack"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        require_local_environment()
        publish_url = os.getenv(ROLE_ENV["publish"])
        activate_url = os.getenv(ROLE_ENV["activation"])
        if not publish_url or not activate_url:
            raise SystemExit("The private publication and activation connections are not configured.")
        round_id = UUID(sys.stdin.readline(64).strip())
        from psycopg import connect
        connection_options = {
            "autocommit": True, "sslmode": "verify-full", "gssencmode": "disable", "connect_timeout": 5,
            "options": "-c statement_timeout=8000 -c idle_in_transaction_session_timeout=16000",
        }
        with connect(publish_url, **connection_options) as publisher, connect(activate_url, **connection_options) as activator:
            state = advance_release(publisher, activator, round_id, args.repository, apply=args.apply)
    except Exception as error:
        raise SystemExit(f"Private release step stopped ({type(error).__name__}).") from None
    print(json.dumps({"status": state}))


if __name__ == "__main__":
    main()
