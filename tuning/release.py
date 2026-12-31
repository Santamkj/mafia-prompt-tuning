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
PUBLIC_MANIFEST_PATH = "mafia-simulation/prompt-release.json"
PUBLIC_RULE = "verify_own_vote"
MANIFEST_MAX_BYTES = 16 * 1024
ALLOWED_PATHS = {
    "AgentFrameworkService/prompt-defaults.json",
    "_backend/AgentFrameworkService/prompt-defaults.json",
    PUBLIC_MANIFEST_PATH,
}


def _object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate property in a prompt catalog.")
        result[key] = value
    return result


def read_catalog(path, limit=MAX_PACK_BYTES):
    with path.open("rb") as source:
        payload = source.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Prompt catalog exceeds its allowed size.")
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


def public_selection(document, language):
    if (not isinstance(document, dict) or set(document) != {"schema_version", "defaults"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or not isinstance(document["defaults"], dict) or set(document["defaults"]) != set(CLAUSES)
            or len(json.dumps(document, ensure_ascii=False).encode("utf-8")) > MANIFEST_MAX_BYTES):
        raise ValueError("Unsupported public prompt manifest.")
    for slot in document["defaults"].values():
        if (not isinstance(slot, dict) or set(slot) != {"base_version", "version", "rule"}
                or any(not isinstance(slot[k], str) or not VERSION.fullmatch(slot[k])
                       for k in ("base_version", "version"))):
            raise ValueError("Invalid public prompt selection.")
        if slot["rule"] is None and slot["version"] == slot["base_version"]:
            continue
        if slot["rule"] != PUBLIC_RULE or slot["version"] != slot["base_version"] + "-vote1":
            raise ValueError("Only the approved vote rule may be selected.")
    return document["defaults"][language]


def prepare_public_release(base, language, base_version):
    if language not in CLAUSES:
        raise ValueError("Unsupported release language.")
    active = public_selection(base, language)
    if active["version"] != base_version or active["rule"] is not None:
        raise ValueError("A public release must select the approved rule once on the baked version.")
    target_version = active["base_version"] + "-vote1"
    proposed = deepcopy(base)
    proposed["defaults"][language].update(version=target_version, rule=PUBLIC_RULE)
    public_selection(proposed, language)
    evidence = {"language": language, "base_version": base_version, "candidate_version": target_version,
                "field": PROMPT_FIELD, "rule": PUBLIC_RULE, "path": PUBLIC_MANIFEST_PATH}
    return proposed, evidence


def validate_public_release(base, proposed, language, expected_version):
    active = public_selection(base, language)
    public_selection(proposed, language)
    expected, evidence = prepare_public_release(base, language, active["version"])
    if evidence["candidate_version"] != expected_version:
        raise ValueError("The candidate version does not match the approved rule.")
    if proposed != expected:
        raise ValueError("Public release may only change the selected language and approved rule.")
    return evidence


def validate_patch(base, proposed, language, expected_version, paths):
    if len(paths) != 1 or paths[0] not in ALLOWED_PATHS:
        raise ValueError("Release must modify only the approved prompt catalog.")
    if language not in CLAUSES or not VERSION.fullmatch(expected_version):
        raise ValueError("Invalid release language or version.")
    if paths[0] == PUBLIC_MANIFEST_PATH:
        return validate_public_release(base, proposed, language, expected_version)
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
    limit = MANIFEST_MAX_BYTES if args.paths == [PUBLIC_MANIFEST_PATH] else MAX_PACK_BYTES
    evidence = validate_patch(read_catalog(args.base, limit), read_catalog(args.proposed, limit),
                              args.language, args.version, args.paths)
    print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
