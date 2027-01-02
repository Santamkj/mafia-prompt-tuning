"""Verify a manifest commit against the public branch, Pages and a new game."""

import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .git_release import COMMIT, verify_commit, uninterrupted_selection
from .release import PUBLIC_MANIFEST_PATH, read_catalog_bytes
from .runtime import METADATA_LIMIT, TIMEOUT_SECONDS, NoRedirect, verify_published


REPOSITORY = "Santamkj/ProjectArchive.github.io"
REF = "refs/heads/main"


def public_main():
    request = Request(
        f"https://api.github.com/repos/{REPOSITORY}/git/ref/heads/main",
        headers={"Accept": "application/vnd.github+json", "Cache-Control": "no-cache",
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=TIMEOUT_SECONDS) as response:
            payload = response.read(METADATA_LIMIT + 1)
    except HTTPError as error:
        raise ValueError(f"Could not read the publishing branch (HTTP {error.code}).") from None
    if len(payload) > METADATA_LIMIT:
        raise ValueError("Publishing branch metadata exceeds its allowed size.")
    data = read_catalog_bytes(payload)
    obj = data.get("object") if isinstance(data, dict) else None
    commit = obj.get("sha") if isinstance(obj, dict) and obj.get("type") == "commit" else None
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit) or data.get("ref") != REF:
        raise ValueError("GitHub did not return the expected publishing branch.")
    return commit


def prove_publication(root, baseline, proposed, language, version, fingerprint, *, restore_from=None):
    change = verify_commit(root, baseline, proposed, language, version, restore_from=restore_from)
    if change["path"] != PUBLIC_MANIFEST_PATH:
        raise ValueError("Hosted verification requires a change to the public release manifest only.")

    main = public_main()
    selection = uninterrupted_selection(root, proposed, main, language)
    session = verify_published(language, version, fingerprint, expected_selection=selection)
    if public_main() != main:
        raise ValueError("The publishing branch changed during the new game check.")

    return {"repository": REPOSITORY, "ref": REF, "main_commit": main, "release_commit": proposed,
            "operation": "rollback" if restore_from is not None else "release",
            "base_version": change["base_version"], "session": session}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--baseline", required=True, help="Parent of the manifest-only commit.")
    parser.add_argument("--proposed", required=True, help="Full SHA of the authorized manifest-only commit.")
    parser.add_argument("--language", required=True, choices=("ko", "en"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--restore-from")
    args = parser.parse_args()
    print(json.dumps(prove_publication(args.repository, args.baseline, args.proposed, args.language,
                                      args.version, args.fingerprint, restore_from=args.restore_from),
                     sort_keys=True))


if __name__ == "__main__":
    main()
