"""Prepare one approved public prompt manifest for an exact deployed baseline."""

import argparse
import json
from pathlib import Path

from .release import MANIFEST_MAX_BYTES, prepare_public_release, read_catalog
from .rules import CLAUSES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--base-version", required=True)
    parser.add_argument("--language", choices=tuple(CLAUSES), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    manifest, evidence = prepare_public_release(read_catalog(args.base, MANIFEST_MAX_BYTES), args.language,
                                                args.base_version)
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MANIFEST_MAX_BYTES:
        raise ValueError("The rendered manifest exceeds its allowed size.")
    with args.out.open("xb") as output:
        output.write(encoded)
    print(json.dumps(evidence, sort_keys=True))


if __name__ == "__main__":
    main()
