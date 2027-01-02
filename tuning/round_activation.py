"""Confirm and clear one authorized private round after a public new-game check."""

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import UUID

from .publication_proof import REF, REPOSITORY, prove_publication


def activate_round(connection, repository, round_id):
    with connection.transaction():
        published = connection.execute(
            "SELECT * FROM mafia_queue.read_bound_publication(%s)", (round_id,),
        ).fetchone()
    if published is None:
        return "unavailable"

    state, language, base_version, version, fingerprint, parent, commit = published
    if state == "cleared":
        return "already_cleared"
    if state != "published":
        raise ValueError("The round is not awaiting deployment confirmation.")

    # Close the short read transaction before contacting GitHub, Pages and Render.
    proof = prove_publication(repository, parent, commit, language, version, fingerprint)
    session = {"language": language, "version": version, "fingerprint": fingerprint,
               "source": "default", "new_session_verified": True}
    if (proof.get("operation") != "release" or proof.get("repository") != REPOSITORY or proof.get("ref") != REF
            or proof.get("base_version") != base_version or proof.get("release_commit") != commit
            or proof.get("session") != session):
        raise ValueError("The live session did not confirm this round's approved publication.")

    # SQL locks the queue and rechecks withdrawal, expiration and the exact approved commit.
    with connection.transaction():
        confirmed = connection.execute(
            "SELECT mafia_queue.confirm_bound_publication(%s, %s, %s, %s, %s)",
            (round_id, language, version, fingerprint, commit),
        ).fetchone()
    return "cleared" if confirmed == (True,) else "unavailable"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, type=Path,
                        help="Local checkout of the approved public publishing repository.")
    args = parser.parse_args()
    if (os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
            and os.environ.get("GITHUB_REPOSITORY", "").lower() == "santamkj/mafia-prompt-tuning"):
        raise SystemExit("The public synthetic workflow cannot activate private rounds.")
    url = os.environ.get("MAFIA_TUNING_DATABASE_URL")
    if not url:
        raise SystemExit("The private operations database is not configured.")
    try:
        round_id = UUID(sys.stdin.readline(64).strip())
        from psycopg import connect
        with connect(url, autocommit=True, sslmode="verify-full", gssencmode="disable", connect_timeout=5) as connection:
            status = activate_round(connection, args.repository, round_id)
    except Exception as error:
        raise SystemExit(f"Round activation stopped ({type(error).__name__}).") from None
    print(json.dumps({"status": status}))
    if status == "unavailable":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
