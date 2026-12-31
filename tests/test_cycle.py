import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from test_feedback import apply_drop, scorecard
from tuning.__main__ import read_small_json, write_json
from tuning.cycle import FeedbackCycle
from tuning.queue import RETENTION_SECONDS
from tuning.rules import CLAUSES, FIELD

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class IntegratedCycleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = 0
        self.cycle = self.reopen()
        self.baseline = read_small_json(FIXTURES / "defaults.ko.json")
        self.cycle.seed("ko", "fixture-v12", self.baseline)

    def reopen(self):
        return FeedbackCycle(self.root / "cycle.sqlite3", lambda: self.now)

    def enqueue(self, *batches):
        for batch in batches:
            self.cycle.enqueue(batch, "ko", "fixture-v12")

    def states(self):
        return {row["id"]: row["state"] for row in self.cycle.status()}

    def prepare_candidate(self):
        self.enqueue("fixture-01", "fixture-02")
        return self.cycle.prepare("ko", FIXTURES / "logs.json", self.root / "evaluation")

    def test_candidate_clears_only_after_a_new_session_loads_the_exact_prompt(self):
        old_game = self.cycle.start_game("fixture-old-game", "ko")
        result = self.prepare_candidate()
        lease_id = result["lease_id"]
        version = result["candidate_version"]
        self.assertEqual(result["status"], "candidate_validated")
        self.assertFalse(self.cycle.confirm(lease_id, old_game["game_id"]))
        self.assertEqual(self.states(), {"fixture-01": "pending", "fixture-02": "pending"})

        self.assertTrue(self.cycle.publish(lease_id))
        self.now += 1
        self.enqueue("fixture-03")
        self.cycle = self.reopen()
        self.assertTrue(self.cycle.publish(lease_id))
        self.assertIsNone(self.cycle.lease("ko", "fixture-v12"))
        self.assertFalse(self.cycle.confirm(lease_id, "fixture-never-opened"))
        self.assertEqual(self.cycle.start_game(old_game["game_id"], "ko"), old_game)
        self.assertFalse(self.cycle.confirm(lease_id, old_game["game_id"]))
        self.assertTrue(all(value == "pending" for value in self.states().values()))

        new_game = self.cycle.start_game("fixture-new-game", "ko")
        patched = read_small_json(self.root / "evaluation" / "patched-default.fixture.json")
        self.assertEqual(new_game["version"], version)
        self.assertEqual(new_game["prompts"], patched)
        self.assertEqual(new_game["prompts"]["protected_rules"], old_game["prompts"]["protected_rules"])
        self.assertTrue(new_game["prompts"][FIELD].endswith(CLAUSES["ko"]))
        self.assertNotEqual(new_game["digest"], old_game["digest"])
        self.assertTrue(all(value == "pending" for value in self.states().values()))
        self.cycle = self.reopen()
        self.assertTrue(self.cycle.confirm(lease_id, new_game["game_id"]))
        self.assertTrue(self.cycle.confirm(lease_id, new_game["game_id"]))
        self.assertEqual(self.states(), {"fixture-01": "consumed", "fixture-02": "consumed", "fixture-03": "pending"})
        self.assertFalse(self.cycle.enqueue("fixture-01", "ko", "fixture-v12"))

    def test_a_round_without_a_candidate_releases_its_inputs(self):
        self.enqueue("fixture-03")
        result = self.cycle.prepare("ko", FIXTURES / "logs.json", self.root / "normal")
        self.assertEqual(result["status"], "feedback_not_needed")
        self.assertFalse(self.cycle.publish(result["lease_id"]))
        self.assertEqual(self.states(), {"fixture-03": "pending"})
        self.assertEqual(self.cycle.lease("ko", "fixture-v12")["batch_ids"], ["fixture-03"])

    def test_withdrawal_after_publication_restores_default_and_blocks_clear(self):
        result = self.prepare_candidate()
        lease_id = result["lease_id"]
        self.assertTrue(self.cycle.publish(lease_id))
        old_candidate_game = self.cycle.start_game("fixture-before-withdrawal", "ko")
        self.assertTrue(self.cycle.revoke("fixture-01"))
        self.cycle = self.reopen()
        self.assertFalse(self.cycle.confirm(lease_id, old_candidate_game["game_id"]))
        self.assertEqual(self.cycle.start_game("fixture-after-withdrawal", "ko")["version"], "fixture-v12")
        self.assertEqual(self.states(), {"fixture-01": "revoked", "fixture-02": "pending"})

    def test_published_round_survives_worker_timeout_but_not_batch_expiry(self):
        result = self.prepare_candidate()
        lease_id = result["lease_id"]
        self.assertTrue(self.cycle.publish(lease_id))
        self.now = 3600
        self.assertEqual(self.cycle.start_game("fixture-within-retention", "ko")["version"],
                         result["candidate_version"])
        self.now = RETENTION_SECONDS
        self.assertFalse(self.cycle.confirm(lease_id, "fixture-within-retention"))
        self.assertEqual(self.cycle.start_game("fixture-after-expiry", "ko")["version"], "fixture-v12")
        self.assertEqual(self.states(), {"fixture-01": "expired", "fixture-02": "expired"})

    def test_korean_score_backed_round_requires_its_own_lease_and_new_game(self):
        self.check_score_backed_round("ko", "logs.json", "fixture")

    def test_english_score_backed_round_requires_its_own_lease_and_new_game(self):
        self.cycle.seed("en", "fixture-v12", read_small_json(FIXTURES / "defaults.en.json"))
        self.check_score_backed_round("en", "logs.en.json", "fixture-en")

    def check_score_backed_round(self, language, fixture_name, id_prefix):
        other_language = "ko" if language == "en" else "en"
        self.cycle.seed(other_language, "fixture-v12",
                        read_small_json(FIXTURES / f"defaults.{other_language}.json"))
        self.cycle.enqueue("fixture-unrelated-input", other_language, "fixture-v12")
        data = read_small_json(FIXTURES / fixture_name)
        template = data["games"][2]
        for index in range(4, 11):
            game = deepcopy(template)
            game["id"] = f"{id_prefix}-{index:02}"
            data["games"].append(game)
        fixture = self.root / "expanded.json"
        write_json(fixture, data)
        ids = [game["id"] for game in data["games"]]
        for batch_id in ids:
            self.cycle.enqueue(batch_id, language, "fixture-v12")
        old_game = self.cycle.start_game("fixture-before-scored-round", language)
        unrelated_game = self.cycle.start_game("fixture-other-language", other_language)
        score = scorecard(language=language)
        apply_drop(score, ["previous", "current"])
        for group in score["rounds"].values():
            group["cohort"]["default_prompt_version"] = "fixture-v12"
        with self.assertRaisesRegex(ValueError, "Score evidence does not match"):
            self.cycle.prepare(language, fixture, self.root / "rejected", scorecard=score)
        for game, batch_id in zip(score["rounds"]["current"]["games"], ids):
            game["game_id"] = batch_id
            game["annotation"]["source_evaluation_set_id"] = batch_id
        result = self.cycle.prepare(language, fixture, self.root / "scored", scorecard=score)
        self.assertEqual(result["status"], "candidate_validated")
        self.assertEqual(set(result["batch_ids"]), set(ids))
        lease_id = result["lease_id"]
        self.assertTrue(self.cycle.publish(lease_id))
        self.assertFalse(self.cycle.confirm(lease_id, old_game["game_id"]))
        self.assertFalse(self.cycle.confirm(lease_id, unrelated_game["game_id"]))
        self.assertTrue(all(value == "pending" for value in self.states().values()))
        game = self.cycle.start_game("fixture-scored-game", language)
        self.assertEqual(game["version"], result["candidate_version"])
        self.assertNotEqual(game["digest"], old_game["digest"])
        self.assertTrue(game["prompts"][FIELD].endswith(CLAUSES[language]))
        self.assertTrue(self.cycle.confirm(lease_id, game["game_id"]))
        self.assertEqual(self.states(), dict.fromkeys(ids, "consumed") | {"fixture-unrelated-input": "pending"})


if __name__ == "__main__":
    unittest.main()
