"""Run a deterministic, non-publishing cycle on a synthetic fixture."""
import argparse
import json
from pathlib import Path

from .budget import BudgetDenied, Ledger
from .rules import CLAUSES, FIELD, MAX_FILE_BYTES, propose, validate_candidate, validate_logs


def read_small_json(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Input exceeds 64 KiB.")

    def unique_keys(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("Duplicate JSON key.")
            obj[key] = value
        return obj

    return json.loads(data, object_pairs_hook=unique_keys)


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_cycle(fixture, baseline_file, language, out):
    games = validate_logs(read_small_json(fixture))
    baseline = read_small_json(baseline_file)
    if (not isinstance(baseline, dict) or baseline.get("language") != language
            or not isinstance(baseline.get(FIELD), str)):
        raise ValueError("Invalid baseline fixture.")
    out.mkdir(parents=True, exist_ok=False)
    ledger = Ledger(out / "ledger.sqlite3")
    try:
        ledger.reserve_model("production-check", "unverified", "model", 20, 20)
    except BudgetDenied as denial:
        if str(denial) != "free_model_not_verified":
            raise
    else:
        raise AssertionError("An unapproved model obtained a reservation.")
    ledger.reserve_runner("synthetic-cycle", 300)
    candidate, affected = propose(games, baseline, language)
    if candidate is None:
        raise ValueError("Synthetic scenario did not produce the expected candidate.")
    patched = validate_candidate(candidate, baseline, language, games)
    if (sum(patched.get(key) != value for key, value in baseline.items()) != 1
            or set(patched) != set(baseline) or not patched[FIELD].endswith(CLAUSES[language])):
        raise AssertionError("The patch changed fields outside the approved rule.")
    write_json(out / "candidate.json", candidate)
    write_json(out / "patched-default.fixture.json", patched)
    report = {
        "status": "candidate_validated",
        "scope": "synthetic",
        "feedback_required": True,
        "affected_games": affected,
        "rule": candidate["rule"],
        "patched_fields": [FIELD],
        "unapproved_model_blocked": True,
        "external_model_calls": 0,
        "published": False,
        "queue_state": "pending_activation",
        "quality_evaluation": "not_measured",
        "reserved_runner_seconds": 300,
    }
    write_json(out / "report.json", report)
    print(json.dumps(report, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--language", required=True, choices=tuple(CLAUSES))
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    run_cycle(args.fixture, args.baseline, args.language, args.out)


if __name__ == "__main__":
    main()
