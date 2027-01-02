"""Publish only a privately approved prompt manifest to the allowed website branch."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID

from .git_release import _git, verify_commit
from .local_quality import require_local_environment
from .publication_proof import REF, REPOSITORY, public_main
from .release import PUBLIC_MANIFEST_PATH

PUBLIC_REMOTE = f"https://github.com/{REPOSITORY}.git"
PUSH_TIMEOUT = 12


def verify_remote(repository):
    for args in (("remote", "get-url", "--all", "origin"), ("remote", "get-url", "--push", "--all", "origin")):
        remote = _git(repository, *args).decode("utf-8").strip().lower()
        if remote.removesuffix(".git") != PUBLIC_REMOTE.lower().removesuffix(".git"):
            raise ValueError("The publishing checkout does not target the allowed website repository.")


def push_exact_commit(repository, parent, commit):
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repository), "-c", "push.followTags=false",
             "push", "--no-verify", f"--force-with-lease={REF}:{parent}", PUBLIC_REMOTE, f"{commit}:{REF}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=PUSH_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
        )
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        return False


def publish_quality_round(connection, round_id, repository, *, apply=False):
    verify_remote(repository)
    select = "SELECT * FROM mafia_queue.read_quality_release(%s, %s)"
    with connection.transaction():
        release = connection.execute(select, (round_id, False)).fetchone()
    if release is None:
        return "round_unavailable"

    state, language, base_version, base_fingerprint, version, fingerprint, parent, commit = release
    proof = verify_commit(repository, parent, commit, language, version)
    if proof["path"] != PUBLIC_MANIFEST_PATH or proof["base_version"] != base_version:
        return "commit_does_not_match_approved_prompt"
    remote_head = public_main()
    if state == "published" and remote_head == commit:
        return "published_pending_activation"
    if remote_head != parent:
        return "publishing_branch_changed"
    if not apply:
        return "ready"

    if state == "leased":
        # Commit this binding before network I/O so an interrupted push can be reconciled.
        with connection.transaction():
            bound = connection.execute(
                "SELECT mafia_queue.record_bound_publication(%s, %s, %s, %s, %s, %s, %s, %s)",
                (round_id, language, base_version, base_fingerprint, version, fingerprint, parent, commit),
            ).fetchone()
        if bound != (True,):
            return "round_unavailable"
    with connection.transaction():
        fenced = connection.execute(select, (round_id, True)).fetchone()
        if fenced != ("published", *release[1:]):
            return "round_unavailable"
        # verify_commit checked that this is an immediate child of the exact old ref.
        pushed = push_exact_commit(repository, parent, commit)

    if public_main() == commit:
        return "published_pending_activation"
    return "awaiting_public_readback" if pushed else "push_unconfirmed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        require_local_environment()
        round_id = UUID(sys.stdin.readline(64).strip())
        from psycopg import connect
        with connect(os.environ["MAFIA_TUNING_DATABASE_URL"], autocommit=True, sslmode="verify-full",
                     gssencmode="disable", connect_timeout=5,
                     options="-c statement_timeout=8000 -c idle_in_transaction_session_timeout=16000") as connection:
            decision = publish_quality_round(connection, round_id, args.repository, apply=args.apply)
    except Exception as error:
        raise SystemExit(f"Private quality publication stopped ({type(error).__name__}).") from None
    print(json.dumps({"status": decision}))


if __name__ == "__main__":
    main()
