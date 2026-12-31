"""Run a deterministic, non-publishing cycle on a synthetic fixture."""
import argparse
import json
from pathlib import Path

from .budget import BudgetDenied, Ledger
from .feedback import evaluate_feedback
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


def run_cycle(fixture, baseline_file, language, out, scorecard_file=None):
    games = validate_logs(read_small_json(fixture))
    baseline = read_small_json(baseline_file)
    scorecard = read_small_json(scorecard_file) if scorecard_file else None
    report, _ = evaluate_cycle(games, baseline, language, out, scorecard)
    return report


def evaluate_cycle(games, baseline, language, out, scorecard=None, require_candidate=True):
    if (not isinstance(baseline, dict) or baseline.get("language") != language
            or not isinstance(baseline.get(FIELD), str)):
        raise ValueError("Invalid baseline fixture.")
    feedback = evaluate_feedback(scorecard, language) if scorecard is not None else None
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
    feedback_required = feedback is None or feedback["decision"] == "feedback_required"
    candidate, affected = propose(games, baseline, language) if feedback_required else (None, None)
    if feedback is None and candidate is None:
        if require_candidate:
            raise ValueError("Synthetic scenario did not produce the expected candidate.")
        feedback_required = False
    patched = None
    if candidate is not None:
        patched = validate_candidate(candidate, baseline, language, games)
        if (sum(patched.get(key) != value for key, value in baseline.items()) != 1
                or set(patched) != set(baseline) or not patched[FIELD].endswith(CLAUSES[language])):
            raise AssertionError("The patch changed fields outside the approved rule.")
        write_json(out / "candidate.json", candidate)
        write_json(out / "patched-default.fixture.json", patched)
        status = "candidate_validated"
    elif feedback_required:
        status = "feedback_required_no_rule_candidate"
    else:
        status = feedback["decision"] if feedback is not None else "feedback_not_needed"
    report = {
        "status": status,
        "scope": "synthetic",
        "feedback_required": feedback_required,
        "affected_games": affected,
        "rule": candidate["rule"] if candidate is not None else None,
        "patched_fields": [FIELD] if candidate is not None else [],
        "unapproved_model_blocked": True,
        "external_model_calls": 0,
        "published": False,
        "queue_state": "pending_activation" if candidate is not None else "retained",
        "quality_evaluation": feedback["evaluation"] if feedback is not None else "not_measured",
        "reserved_runner_seconds": 300,
    }
    if feedback is not None:
        report["score_feedback"] = feedback
    write_json(out / "report.json", report)
    return report, patched


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--language", required=True, choices=tuple(CLAUSES))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--scorecard", type=Path, help="Optional synthetic benchmark score bundle.")
    args = parser.parse_args()
    report = run_cycle(args.fixture, args.baseline, args.language, args.out, args.scorecard)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
