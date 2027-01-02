"""Draft one allowlisted prompt candidate for a verified private quality round."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

from .git_release import COMMIT, _git, _pack, verify_commit
from .local_quality import require_local_environment
from .publication_proof import public_main
from .quality_publish import verify_remote
from .release import PUBLIC_MANIFEST_PATH, prepare_public_release, public_selection
from .runtime import verify_published

ZERO_SHA = "0" * 40


def _draft_git(repository, arguments, *, data=None, index=None):
    environment = None if index is None else {**os.environ, "GIT_INDEX_FILE": str(index)}
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository), *arguments],
        input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False, env=environment,
    )
    return result.stdout.strip().decode("ascii") if result.returncode == 0 else None


def _resolve_draft(repository, ref, parent, language, version, restore_from):
    found = _draft_git(repository, ["rev-parse", "--verify", "--quiet", ref])
    if found is None:
        return None
    proof = verify_commit(repository, parent, found, language, version, restore_from=restore_from)
    if proof["path"] != PUBLIC_MANIFEST_PATH:
        raise ValueError("The existing local draft does not match the public manifest rule.")
    return found


def write_manifest_draft(repository, parent, language, version, proposed, *, restore_from=None):
    purpose = "prompt-rollback" if restore_from else "prompt-draft"
    ref = f"refs/heads/santamkj/{purpose}/{language}-{parent}"
    found = _resolve_draft(repository, ref, parent, language, version, restore_from)
    if found is not None:
        return found

    payload = (json.dumps(proposed, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with TemporaryDirectory(prefix="mafia-prompt-draft-") as workspace:
        index = Path(workspace) / "index"
        object_id = _draft_git(repository, ["hash-object", "-w", "--stdin"], data=payload)
        if object_id is None or not COMMIT.fullmatch(object_id):
            raise ValueError("The draft manifest could not be stored.")
        if (_draft_git(repository, ["read-tree", parent], index=index) is None
                or _draft_git(repository, ["update-index", "--cacheinfo",
                                            f"100644,{object_id},{PUBLIC_MANIFEST_PATH}"], index=index) is None):
            raise ValueError("The private draft index could not be updated.")
        # A partial checkout may omit unchanged release notes and WebGL blobs.
        # verify_commit below still checks the new blob and the entire tree diff.
        tree = _draft_git(repository, ["write-tree", "--missing-ok"], index=index)
        if tree is None or not COMMIT.fullmatch(tree):
            raise ValueError("The candidate tree could not be created.")
        message = f"Restore the {language} default prompt" if restore_from else f"Tune the {language} default dialogue prompt"
        commit = _draft_git(repository, ["commit-tree", tree, "-p", parent, "--no-gpg-sign", "-m", message])
        if commit is None or not COMMIT.fullmatch(commit):
            raise ValueError("The local candidate commit could not be created.")
        proof = verify_commit(repository, parent, commit, language, version, restore_from=restore_from)
        if proof["path"] != PUBLIC_MANIFEST_PATH:
            raise ValueError("The candidate touched a different Git path.")
        if _draft_git(repository, ["update-ref", ref, commit, ZERO_SHA]) is None:
            commit = _resolve_draft(repository, ref, parent, language, version, restore_from)
            if commit is None:
                raise ValueError("A stable local candidate ref could not be created.")
    return commit


def write_draft(repository, parent, language, base_version):
    active = _pack(repository, parent, PUBLIC_MANIFEST_PATH)
    proposed, evidence = prepare_public_release(active, language, base_version)
    version = evidence["candidate_version"]
    return write_manifest_draft(repository, parent, language, version, proposed), version


def prepare_quality_draft(connection, round_id, repository):
    verify_remote(repository)
    lookup = "SELECT * FROM mafia_queue.read_quality_candidate_round(%s)"
    with connection.transaction():
        row = connection.execute(lookup, (round_id,)).fetchone()
    if row is None:
        return {"status": "round_unavailable"}
    language, base_version, fingerprint, phase = row
    if phase != "day":
        return {"status": "unsupported_phase"}

    parent = public_main()
    selection = public_selection(_pack(repository, parent, PUBLIC_MANIFEST_PATH), language)
    if selection["version"] != base_version:
        return {"status": "evaluation_baseline_changed"}
    if selection["rule"] is not None:
        return {"status": "no_new_allowlisted_rule"}
    live = verify_published(language, base_version, fingerprint, expected_selection=selection)
    expected = {
        "language": language, "version": base_version, "fingerprint": fingerprint,
        "source": "default", "new_session_verified": True,
    }
    if live != expected or public_main() != parent:
        return {"status": "evaluation_baseline_changed"}
    with connection.transaction():
        if connection.execute(lookup, (round_id,)).fetchone() != row:
            return {"status": "round_unavailable"}

    commit, version = write_draft(repository, parent, language, base_version)
    return {"status": "drafted", "language": language, "parent": parent, "commit": commit, "version": version}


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
            outcome = prepare_quality_draft(connection, round_id, args.repository)
    except Exception as error:
        raise SystemExit(f"Private prompt draft stopped ({type(error).__name__}).") from None
    print(json.dumps(outcome))


if __name__ == "__main__":
    main()
