"""Prepare a local single-language rollback for the exact release bound to a round."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from uuid import UUID

from .git_release import _pack, uninterrupted_selection, verify_commit
from .local_quality import require_local_environment
from .publication_proof import public_main
from .quality_draft import write_manifest_draft
from .quality_publish import verify_remote
from .release import PUBLIC_MANIFEST_PATH, public_selection


def prepare_rollback(connection, round_id, repository):
    verify_remote(repository)
    with connection.transaction():
        release = connection.execute(
            "SELECT * FROM mafia_queue.read_rollback_publication(%s)", (round_id,)
        ).fetchone()
    if release is None:
        return {"status": "release_unavailable"}

    state, language, base_version, version, _, earlier, candidate = release
    if state not in ("published", "cleared", "cancelled"):
        return {"status": "release_unavailable"}
    original = verify_commit(repository, earlier, candidate, language, version)
    if original["path"] != PUBLIC_MANIFEST_PATH or original["base_version"] != base_version:
        return {"status": "release_scope_changed"}

    head = public_main()
    current = _pack(repository, head, PUBLIC_MANIFEST_PATH)
    previous = public_selection(_pack(repository, earlier, PUBLIC_MANIFEST_PATH), language)
    if public_selection(current, language) == previous:
        return {"status": "baseline_already_active"}
    try:
        uninterrupted_selection(repository, candidate, head, language)
    except ValueError:
        return {"status": "release_scope_changed"}
    if public_main() != head:
        return {"status": "publishing_branch_changed"}

    proposed = deepcopy(current)
    proposed["defaults"][language] = previous
    rollback = write_manifest_draft(
        repository, head, language, base_version, proposed, restore_from=earlier,
    )
    return {"status": "rollback_drafted", "language": language, "parent": head, "commit": rollback,
            "version": base_version, "restore_from": earlier}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args()
    try:
        require_local_environment()
        round_id = UUID(sys.stdin.readline(64).strip())
        from psycopg import connect
        with connect(os.environ["MAFIA_TUNING_DATABASE_URL"], autocommit=True, sslmode="verify-full",
                     gssencmode="disable", connect_timeout=5, options="-c statement_timeout=8000") as connection:
            result = prepare_rollback(connection, round_id, args.repository)
    except Exception as error:
        raise SystemExit(f"Private rollback draft stopped ({type(error).__name__}).") from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
