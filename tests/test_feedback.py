import tempfile
import unittest
from pathlib import Path

from tuning.__main__ import read_small_json, run_cycle, write_json
from tuning.feedback import BENCHMARK_REVISION, DIMENSIONS, evaluate_feedback

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def scorecard(phase="meeting", count=10, *, language="ko"):
    cohort = {
        "language": language, "phase": phase, "game_model": "fixture-model",
        "ruleset": "fixture-rules", "default_prompt_version": "fixture-prompt-v1",
        "grader_id": "fixture-grader", "rubric_version": "fixture-rubric-v1",
    }
    rounds = {}
    for sequence, name in enumerate(("baseline", "previous", "current"), 1):
        games = []
        for index in range(count):
            game_id = f"fixture-{name}-{index}"
            items = [
                {
                    "item_id": f"{game_id}-{turn}",
                    "phase": phase.title(),
                    "ratings": dict.fromkeys(DIMENSIONS, 4),
                    "error": "",
                }
                for turn in range(2)
            ]
            games.append({
                "game_id": game_id,
                "complete": True,
                "expected_items": [item["item_id"] for item in items],
                "annotation": {
                    "schema_version": "1.0",
                    "source_evaluation_set_id": game_id,
                    "annotator_type": "synthetic",
                    "annotator_id": cohort["grader_id"],
                    "items": items,
                },
            })
        rounds[name] = {"round_id": f"fixture-{name}", "sequence": sequence, "cohort": dict(cohort), "games": games}
    return {"synthetic": True, "benchmark_revision": BENCHMARK_REVISION, "rounds": rounds}


def apply_drop(bundle, names, dimension="naturalness"):
    for name in names:
        for game in bundle["rounds"][name]["games"][:3]:
            for item in game["annotation"]["items"]:
                item["ratings"][dimension] = 3


class FeedbackTests(unittest.TestCase):
    def test_stable_and_single_round_regression(self):
        bundle = scorecard()
        self.assertEqual(evaluate_feedback(bundle, "ko")["decision"], "feedback_not_needed")
        apply_drop(bundle, ["current"])
        result = evaluate_feedback(bundle, "ko")
        self.assertEqual((result["decision"], result["reason"]), ("hold", "regression_not_repeated"))

    def test_same_metric_drop_in_two_rounds_includes_exact_boundary(self):
        bundle = scorecard()
        apply_drop(bundle, ["previous", "current"])
        result = evaluate_feedback(bundle, "ko")
        self.assertEqual(result["decision"], "feedback_required")
        self.assertEqual(result["regressed_dimensions"], ["naturalness"])
        self.assertEqual(result["rounds"]["current"]["mean"]["naturalness"], 3.7)

    def test_day_relevance_is_reported_but_does_not_trigger_feedback(self):
        bundle = scorecard(phase="day")
        apply_drop(bundle, ["previous", "current"], "mafia_relevance")
        result = evaluate_feedback(bundle, "ko")
        self.assertEqual(result["decision"], "feedback_not_needed")
        self.assertNotIn("mafia_relevance", result["decision_dimensions"])
        self.assertEqual(result["rounds"]["current"]["mean"]["mafia_relevance"], 3.7)

    def test_incomplete_games_and_low_coverage_are_held(self):
        self.assertEqual(evaluate_feedback(scorecard(count=9), "ko")["reason"], "insufficient_scores")
        bundle = scorecard()
        bundle["rounds"]["previous"]["games"][0]["complete"] = False
        self.assertEqual(evaluate_feedback(bundle, "ko")["decision"], "hold")
        bundle = scorecard()
        games = bundle["rounds"]["current"]["games"]
        games[0]["annotation"]["items"][0]["error"] = "synthetic grading failure"
        self.assertEqual(evaluate_feedback(bundle, "ko")["decision"], "feedback_not_needed")
        games[1]["annotation"]["items"].pop()
        result = evaluate_feedback(bundle, "ko")
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["rounds"]["current"]["coverage"], 0.9)
        self.assertEqual(result["rounds"]["current"]["failed_or_missing_items"], 2)
        self.assertNotIn("synthetic grading failure", str(result))

    def test_rounds_must_be_consecutive_and_comparable(self):
        bundle = scorecard()
        bundle["rounds"]["current"]["sequence"] = 4
        self.assertEqual(evaluate_feedback(bundle, "ko")["reason"], "nonconsecutive_samples")
        bundle["rounds"]["current"]["cohort"]["game_model"] = "fixture-different-model"
        self.assertEqual(evaluate_feedback(bundle, "ko")["reason"], "incomparable_cohorts")

    def test_games_receive_equal_weight_with_different_number_of_items(self):
        bundle = scorecard()
        game = bundle["rounds"]["current"]["games"][0]
        for index in range(10):
            item_id = f"fixture-extra-{index}"
            game["expected_items"].append(item_id)
            game["annotation"]["items"].append({
                "item_id": item_id, "phase": "Meeting", "ratings": dict.fromkeys(DIMENSIONS, 2), "error": "",
            })
        for item in game["annotation"]["items"]:
            item["ratings"]["naturalness"] = 2
        current = evaluate_feedback(bundle, "ko")["rounds"]["current"]
        self.assertEqual(current["mean"]["naturalness"], 3.8)
        self.assertEqual(current["low_score_rate"]["naturalness"], 0.1)

    def test_raw_text_wrong_revision_and_duplicates_are_rejected(self):
        bundle = scorecard()
        bundle["synthetic"] = False
        with self.assertRaisesRegex(ValueError, "pinned synthetic"):
            evaluate_feedback(bundle, "ko")
        bundle["synthetic"] = True
        bundle["benchmark_revision"] = "unapproved"
        with self.assertRaisesRegex(ValueError, "pinned synthetic"):
            evaluate_feedback(bundle, "ko")
        bundle = scorecard()
        item = bundle["rounds"]["current"]["games"][0]["annotation"]["items"][0]
        item["text"] = "Excluded from a score-only projection."
        with self.assertRaisesRegex(ValueError, "score item fields"):
            evaluate_feedback(bundle, "ko")
        del item["text"]
        bundle["rounds"]["current"]["games"][0]["annotation"]["items"][1]["item_id"] = item["item_id"]
        with self.assertRaisesRegex(ValueError, "repeated"):
            evaluate_feedback(bundle, "ko")

    def test_a_match_cannot_supply_evidence_for_multiple_rounds(self):
        bundle = scorecard()
        bundle["rounds"]["current"]["games"][0] = bundle["rounds"]["previous"]["games"][0]
        with self.assertRaisesRegex(ValueError, "more than one score sample"):
            evaluate_feedback(bundle, "ko")

    def test_cycle_scorecard_controls_candidate_and_keeps_queue_when_held(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            score_path = root / "scores.json"
            bundle = scorecard()
            apply_drop(bundle, ["current"])
            write_json(score_path, bundle)
            run_cycle(FIXTURES / "logs.json", FIXTURES / "defaults.ko.json", "ko", root / "held", score_path)
            report = read_small_json(root / "held" / "report.json")
            self.assertEqual((report["status"], report["queue_state"]), ("hold", "retained"))
            self.assertFalse((root / "held" / "candidate.json").exists())
            apply_drop(bundle, ["previous"])
            write_json(score_path, bundle)
            run_cycle(FIXTURES / "logs.json", FIXTURES / "defaults.ko.json", "ko", root / "passed", score_path)
            report = read_small_json(root / "passed" / "report.json")
            self.assertEqual((report["status"], report["queue_state"]), ("candidate_validated", "pending_activation"))
            self.assertTrue((root / "passed" / "candidate.json").exists())
            self.assertEqual(report["external_model_calls"], 0)
            self.assertFalse(report["published"])
