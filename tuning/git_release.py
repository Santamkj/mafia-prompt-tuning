"""Verify the actual Git objects in a one-commit release or rollback."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess

from .release import (
    ALLOWED_PATHS, MANIFEST_MAX_BYTES, MAX_PACK_BYTES, PROMPT_FIELD, PUBLIC_MANIFEST_PATH, VERSION,
    catalog_entry, public_selection, read_catalog_bytes, validate_patch,
)
from .rules import CLAUSES


COMMIT = re.compile(r"[0-9a-f]{40}\Z")


def _git(root, *args):
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), *args],
        check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
    )
    if result.returncode:
        raise ValueError("The Git repository did not contain the expected release objects.")
    return result.stdout


def _require_commit(root, object_id):
    if not COMMIT.fullmatch(object_id) or _git(root, "cat-file", "-t", object_id).strip() != b"commit":
        raise ValueError("Use the full commit SHA from the trusted repository.")


def _pack(root, object_id, path):
    object_name = f"{object_id}:{path}"
    item = _git(root, "ls-tree", "-z", object_id, "--", path)
    entry = rb"100644 blob [0-9a-f]+\t" + re.escape(path.encode("utf-8")) + rb"\x00"
    if not re.fullmatch(entry, item):
        raise ValueError("The prompt pack must be a regular Git blob.")
    size = int(_git(root, "cat-file", "-s", object_name))
    limit = MANIFEST_MAX_BYTES if path == PUBLIC_MANIFEST_PATH else MAX_PACK_BYTES
    if not 0 < size <= limit:
        raise ValueError("The committed prompt catalog exceeds its allowed size.")
    return read_catalog_bytes(_git(root, "cat-file", "blob", object_name))


def verify_commit(root, baseline, proposed, language, expected_version, *, restore_from=None):
    if language not in CLAUSES or not VERSION.fullmatch(expected_version):
        raise ValueError("Invalid release language or version.")
    _require_commit(root, baseline)
    _require_commit(root, proposed)
    parents = _git(root, "rev-list", "--parents", "-n", "1", proposed).decode("ascii").split()
    if parents != [proposed, baseline]:
        raise ValueError("Prepare one release commit directly on the requested baseline.")

    diff = _git(root, "diff-tree", "-r", "--no-commit-id", "--raw", "-z", "--no-renames", baseline, proposed)
    parts = diff.split(b"\x00")
    if len(parts) != 3 or parts[2] != b"":
        raise ValueError("The release must change exactly one file.")
    meta, path_raw, _ = parts
    path = path_raw.decode("utf-8")
    if path not in ALLOWED_PATHS or not re.fullmatch(rb":100644 100644 [0-9a-f]+ [0-9a-f]+ M", meta):
        raise ValueError("The release must modify the existing regular prompt catalog only.")

    current = _pack(root, baseline, path)
    next_pack = _pack(root, proposed, path)
    if restore_from is None:
        result = validate_patch(current, next_pack, language, expected_version, [path])
    else:
        _require_commit(root, restore_from)
        if restore_from == baseline:
            raise ValueError("Restore from an earlier known-good release.")
        _git(root, "merge-base", "--is-ancestor", restore_from, baseline)
        earlier = _pack(root, restore_from, path)
        lookup = public_selection if path == PUBLIC_MANIFEST_PATH else catalog_entry
        previous = lookup(earlier, language)
        active = lookup(current, language)
        if active["version"] == expected_version or previous["version"] != expected_version:
            raise ValueError("The requested version does not identify the earlier catalog entry.")
        expected = deepcopy(current)
        expected_entry = expected["defaults"][language]
        expected_entry["version"] = expected_version
        if path == PUBLIC_MANIFEST_PATH:
            expected_entry["rule"] = previous["rule"]
            public_selection(next_pack, language)
        else:
            expected_entry["prompts"][PROMPT_FIELD] = previous["prompts"][PROMPT_FIELD]
        if expected_entry != previous or next_pack != expected:
            raise ValueError("Rollback must restore only the exact earlier catalog entry for this language.")
        result = {"language": language, "base_version": active["version"],
                  "candidate_version": expected_version, "path": path, "restore_from": restore_from}
    return {**result, "base_commit": baseline, "proposed_commit": proposed}


def uninterrupted_selection(root, release, head, language):
    """Reject a release that never reached main, or was rolled back and later reselected."""
    _require_commit(root, release)
    _require_commit(root, head)
    # Follow the commits actually published on main, including the results of merges.
    since_release = (head, "^" + release)
    history = _git(root, "rev-list", "--first-parent", *since_release).decode("ascii").split()
    if head != release and (not history or
                            _git(root, "rev-parse", history[-1] + "^1").strip() != release.encode("ascii")):
        raise ValueError("The release is missing from the first-parent publishing history.")
    selected = public_selection(_pack(root, release, PUBLIC_MANIFEST_PATH), language)
    changes = _git(root, "rev-list", "--first-parent", "--full-history", *since_release, "--",
                   PUBLIC_MANIFEST_PATH).decode("ascii").split()
    for commit in changes:
        if public_selection(_pack(root, commit, PUBLIC_MANIFEST_PATH), language) != selected:
            raise ValueError("The requested language was changed or rolled back after this release.")
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--proposed", required=True)
    parser.add_argument("--language", choices=tuple(CLAUSES), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--restore-from")
    args = parser.parse_args()
    result = verify_commit(args.repository, args.baseline, args.proposed, args.language, args.version,
                           restore_from=args.restore_from)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
