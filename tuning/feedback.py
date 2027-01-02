"""Replay synthetic score-only projections of the pinned transcript benchmark."""
import re
from fractions import Fraction
from statistics import mean

BENCHMARK_REVISION = "2ee6cb6bd46d0d46fec83fa221a4cc21898143b7"
DIMENSIONS = ("naturalness", "mafia_relevance", "responsiveness", "social_reasoning")
COHORT_FIELDS = {
    "language", "phase", "game_model", "ruleset", "default_prompt_version",
    "grader_id", "rubric_version",
}
ROUND_NAMES = ("baseline", "previous", "current")
MIN_GAMES = 10
MIN_COVERAGE = Fraction(95, 100)
MIN_DROP = Fraction(3, 10)


def _shape(value, keys, label):
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError(f"Invalid {label} fields.")


def _fixture_id(value):
    return isinstance(value, str) and re.fullmatch(r"fixture-[a-zA-Z0-9_-]{1,56}", value) is not None


def _private_id(value):
    return isinstance(value, str) and re.fullmatch(r"journal-(?:round-)?[a-f0-9]{24}(?:-entry-[1-9][0-9]{0,3})?", value) is not None


def valid_score(item):
    return not item["error"] and all(type(score) is int and 1 <= score <= 5 for score in item["ratings"].values())


def _score_game(game, cohort, valid_id, annotator):
    _shape(game, {"game_id", "complete", "expected_items", "annotation"}, "game")
    game_id = game["game_id"]
    expected = game["expected_items"]
    if (not valid_id(game_id) or type(game["complete"]) is not bool
            or not isinstance(expected, list) or not 1 <= len(expected) <= 64
            or any(not valid_id(item) for item in expected) or len(set(expected)) != len(expected)):
        raise ValueError("Invalid game or expected item IDs.")

    sheet = game["annotation"]
    _shape(sheet, {"schema_version", "source_evaluation_set_id", "annotator_type",
                   "annotator_id", "items"}, "score sheet")
    if (sheet["schema_version"] != "1.0" or sheet["source_evaluation_set_id"] != game_id
            or sheet["annotator_type"] != annotator or sheet["annotator_id"] != cohort["grader_id"]
            or not isinstance(sheet["items"], list) or len(sheet["items"]) > len(expected)):
        raise ValueError("Invalid synthetic score sheet identity or item count.")

    remaining = set(expected)
    valid = []
    for item in sheet["items"]:
        _shape(item, {"item_id", "phase", "ratings", "error"}, "score item")
        item_id = item["item_id"]
        if (not valid_id(item_id) or item_id not in remaining
                or not isinstance(item["phase"], str) or item["phase"].lower() != cohort["phase"]
                or not isinstance(item["error"], str)):
            raise ValueError("Unknown, repeated or mismatched score item.")
        remaining.remove(item_id)
        ratings = item["ratings"]
        _shape(ratings, set(DIMENSIONS), "ratings")
        if valid_score(item):
            valid.append(ratings)
    return len(expected), valid


def _score_round(score_round, language, seen_games, *, local):
    _shape(score_round, {"round_id", "sequence", "cohort", "games"}, "round")
    cohort = score_round["cohort"]
    _shape(cohort, COHORT_FIELDS | ({"default_fingerprint", "effective_fingerprint", "source"} if local else set()),
           "cohort")
    valid_id, annotator = (_private_id, "local_ollama") if local else (_fixture_id, "synthetic")
    games = score_round["games"]
    sequence = score_round["sequence"]
    if (not valid_id(score_round["round_id"]) or type(sequence) is not int or sequence < 1
            or any(not isinstance(value, str) or not value or len(value) > 100 for value in cohort.values())
            or cohort["language"] != language or cohort["phase"] not in ("day", "meeting")
            or not isinstance(games, list) or len(games) > 32):
        raise ValueError("Invalid round sequence, cohort or game count.")
    if local and (
        any(not re.fullmatch(r"v1-[a-f0-9]{64}", cohort[key]) for key in ("default_fingerprint", "effective_fingerprint"))
        or not re.fullmatch(r"[a-f0-9]{64}", cohort["grader_id"])
        or cohort["rubric_version"] != BENCHMARK_REVISION
        or cohort["source"] not in ("default", "experiment")
        or (cohort["source"] == "default") != (cohort["default_fingerprint"] == cohort["effective_fingerprint"])
    ):
        raise ValueError("Invalid private evaluation provenance.")

    expected = scored = completed = 0
    game_scores = []
    for game in games:
        item_count, ratings = _score_game(game, cohort, valid_id, annotator)
        if game["game_id"] in seen_games:
            raise ValueError("A game cannot appear in more than one score sample.")
        seen_games.add(game["game_id"])
        if not game["complete"]:
            continue
        completed += 1
        expected += item_count
        scored += len(ratings)
        if ratings:
            game_scores.append(ratings)

    averages = {}
    low_rates = {}
    for dimension in DIMENSIONS:
        averages[dimension] = mean([
            Fraction(sum(row[dimension] for row in scores), len(scores)) for scores in game_scores
        ]) if game_scores else None
        low_rates[dimension] = mean([
            Fraction(sum(row[dimension] <= 2 for row in scores), len(scores)) for scores in game_scores
        ]) if game_scores else None
    coverage = Fraction(scored, expected) if expected else Fraction(0)
    return {
        "round_id": score_round["round_id"],
        "completed_games": completed,
        "scored_games": len(game_scores),
        "expected_items": expected,
        "valid_items": scored,
        "failed_or_missing_items": expected - scored,
        "coverage": coverage,
        "mean": averages,
        "low_score_rate": low_rates,
    }


def _number(value):
    return round(float(value), 4) if value is not None else None


def evaluate_feedback(scorecard, language):
    """Compare one baseline and two consecutive samples without making model calls."""
    _shape(scorecard, {"synthetic", "benchmark_revision", "rounds"}, "scorecard")
    if scorecard["synthetic"] is not True or scorecard["benchmark_revision"] != BENCHMARK_REVISION:
        raise ValueError("Only fixtures for the pinned synthetic score contract are accepted.")
    return _compare(scorecard["rounds"], language, local=False)


def evaluate_local_feedback(rounds, language):
    """Compare private, score-only samples from the pinned local judge."""
    return _compare(rounds, language, local=True)


def _compare(rounds, language, *, local):
    _shape(rounds, set(ROUND_NAMES), "rounds")
    seen_games = set()
    metrics = {name: _score_round(rounds[name], language, seen_games, local=local) for name in ROUND_NAMES}
    baseline, previous, current = (rounds[name] for name in ROUND_NAMES)
    if len({item["round_id"] for item in rounds.values()}) != len(ROUND_NAMES):
        raise ValueError("Score rounds must have distinct IDs.")
    dimensions = [name for name in DIMENSIONS if name != "mafia_relevance" or current["cohort"]["phase"] == "meeting"]
    result = {"decision": "hold", "reason": "insufficient_scores", "regressed_dimensions": []}
    if not baseline["cohort"] == previous["cohort"] == current["cohort"]:
        result["reason"] = "incomparable_cohorts"
    elif not baseline["sequence"] < previous["sequence"] == current["sequence"] - 1:
        result["reason"] = "nonconsecutive_samples"
    elif all(item["scored_games"] >= MIN_GAMES and item["coverage"] >= MIN_COVERAGE for item in metrics.values()):
        old, prior, latest = (metrics[name]["mean"] for name in ROUND_NAMES)
        recent_drops = [name for name in dimensions if old[name] - latest[name] >= MIN_DROP]
        repeated = [name for name in recent_drops if old[name] - prior[name] >= MIN_DROP]
        if repeated:
            result.update(decision="feedback_required", reason="repeated_regression", regressed_dimensions=repeated)
        elif recent_drops:
            result["reason"] = "regression_not_repeated"
        else:
            result.update(decision="feedback_not_needed", reason="within_baseline_threshold")
    for item in metrics.values():
        item["coverage"] = _number(item["coverage"])
        for key in ("mean", "low_score_rate"):
            item[key] = {name: _number(value) for name, value in item[key].items()}
    result.update(
        evaluation="private_local_scores" if local else "synthetic_score_replay",
        benchmark_revision=BENCHMARK_REVISION,
        language=language,
        phase=current["cohort"]["phase"],
        decision_dimensions=dimensions,
        rounds=metrics,
    )
    if local:
        result["prompt_source"] = current["cohort"]["source"]
        for row in metrics.values():
            del row["round_id"]
    return result
