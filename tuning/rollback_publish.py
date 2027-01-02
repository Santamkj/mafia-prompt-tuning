"""Fence and publish an exact prompt rollback, then verify the restored public default."""

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import URLError
from uuid import UUID

from .git_release import COMMIT, _git, uninterrupted_selection, verify_commit
from .local_quality import require_local_environment
from .publication_proof import REF, REPOSITORY, prove_publication, public_main
from .quality_publish import push_exact_commit, verify_remote
from .release import PUBLIC_MANIFEST_PATH


def publish_rollback(connection, round_id, repository, rollback, *, apply=False):
    verify_remote(repository)
    if not COMMIT.fullmatch(rollback):
        raise ValueError("Provide the full approved rollback commit SHA.")

    with connection.transaction():
        release = connection.execute(
            "SELECT * FROM mafia_queue.read_bound_rollback(%s)", (round_id,)
        ).fetchone()
    if release is None:
        return "release_unavailable"

    _, language, base_version, version, _, earlier, original, base_fingerprint = release
    published = verify_commit(repository, earlier, original, language, version)
    if published["path"] != PUBLIC_MANIFEST_PATH or published["base_version"] != base_version:
        return "release_scope_changed"
    parent = _git(repository, "rev-parse", rollback + "^1").strip().decode("ascii")
    patch = verify_commit(repository, parent, rollback, language, base_version, restore_from=earlier)
    if patch["path"] != PUBLIC_MANIFEST_PATH or patch["base_version"] != version:
        return "rollback_scope_changed"

    head = public_main()
    try:
        # The original release must have been active at the intended parent.
        uninterrupted_selection(repository, original, parent, language)
        if head != parent:
            # A retry may find the rollback already public, including an
            # intervening publication that only changed the other language.
            uninterrupted_selection(repository, rollback, head, language)
    except ValueError:
        return "publishing_branch_changed"
    if not apply:
        return "ready" if head == parent else "rollback_pending_readback"
    if public_main() != head:
        return "publishing_branch_changed"

    with connection.transaction():
        fenced = connection.execute(
            "SELECT mafia_queue.fence_bound_rollback(%s, %s, %s)", (round_id, earlier, original)
        ).fetchone()
    if fenced != (True,):
        return "release_unavailable"

    if head == parent and not push_exact_commit(repository, parent, rollback):
        if public_main() != rollback:
            return "rollback_push_unconfirmed"

    try:
        readback = prove_publication(repository, parent, rollback, language, base_version, base_fingerprint,
                                     restore_from=earlier)
    except (URLError, OSError, ValueError):
        return "rollback_pending_readback"

    session = {
        "language": language, "version": base_version, "fingerprint": base_fingerprint,
        "source": "default", "new_session_verified": True,
    }
    if (readback.get("operation") != "rollback" or readback.get("repository") != REPOSITORY
            or readback.get("ref") != REF or readback.get("release_commit") != rollback
            or readback.get("base_version") != version or readback.get("session") != session):
        return "rollback_pending_readback"
    return "rolled_back"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        require_local_environment()
        round_id = UUID(sys.stdin.readline(64).strip())
        from psycopg import connect
        with connect(os.environ["MAFIA_TUNING_DATABASE_URL"], autocommit=True, sslmode="verify-full",
                     gssencmode="disable", connect_timeout=5, options="-c statement_timeout=8000") as connection:
            decision = publish_rollback(connection, round_id, args.repository, args.commit, apply=args.apply)
    except Exception as error:
        raise SystemExit(f"Private rollback publication stopped ({type(error).__name__}).") from None
    print(json.dumps({"status": decision}))


if __name__ == "__main__":
    main()
