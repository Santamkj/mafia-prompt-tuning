"""Check that a proposed release changes only the approved default-prompt slot."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re

from .rules import CLAUSES


MAX_PACK_BYTES = 256 * 1024
PROMPT_FIELD = "dialogue"
VERSION = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
ALLOWED_PATHS = {
    "AgentFrameworkService/prompt-defaults.json",
    "_backend/AgentFrameworkService/prompt-defaults.json",
}


def _object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate property in a prompt catalog.")
        result[key] = value
    return result


def read_catalog(path):
    with path.open("rb") as source:
        payload = source.read(MAX_PACK_BYTES + 1)
    return read_catalog_bytes(payload)


def read_catalog_bytes(payload):
    if not 0 < len(payload) <= MAX_PACK_BYTES:
        raise ValueError("Prompt catalog exceeds its allowed size.")
    return json.loads(payload, object_pairs_hook=_object_without_duplicates)


def catalog_entry(catalog, language):
    if (not isinstance(catalog, dict) or set(catalog) != {"schema_version", "defaults", "legacy_defaults"}
            or type(catalog["schema_version"]) is not int or catalog["schema_version"] != 1
            or not isinstance(catalog["defaults"], dict)):
        raise ValueError("Unsupported catalog shape.")
    entry = catalog["defaults"].get(language)
    if (not isinstance(entry, dict) or set(entry) != {"version", "prompts"}
            or not isinstance(entry["version"], str) or not VERSION.fullmatch(entry["version"])
            or not isinstance(entry["prompts"], dict) or not isinstance(entry["prompts"].get(PROMPT_FIELD), str)):
        raise ValueError("The catalog has no supported dialogue slot.")
    return entry


def validate_patch(base, proposed, language, expected_version, paths):
    if len(paths) != 1 or paths[0] not in ALLOWED_PATHS:
        raise ValueError("Release must modify only the approved prompt catalog.")
    if language not in CLAUSES or not VERSION.fullmatch(expected_version):
        raise ValueError("Invalid release language or version.")
    entry = catalog_entry(base, language)
    previous = entry["prompts"][PROMPT_FIELD]
    if entry["version"] == expected_version or CLAUSES[language] in previous:
        raise ValueError("Use a fresh version and apply each rule once.")

    expected = deepcopy(base)
    slot = expected["defaults"][language]
    slot["version"] = expected_version
    slot["prompts"][PROMPT_FIELD] = previous.rstrip() + "\n" + CLAUSES[language]
    if proposed != expected:
        raise ValueError("Proposed release changes values outside the approved dialogue rule.")
    return {"language": language, "base_version": entry["version"], "candidate_version": expected_version,
            "field": PROMPT_FIELD, "path": paths[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--proposed", type=Path, required=True)
    parser.add_argument("--language", choices=tuple(CLAUSES), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("paths", nargs="+", help="Complete list of paths modified by the proposed commit.")
    args = parser.parse_args()
    evidence = validate_patch(read_catalog(args.base), read_catalog(args.proposed),
                              args.language, args.version, args.paths)
    print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
