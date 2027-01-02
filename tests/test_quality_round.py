from copy import deepcopy
from unittest import TestCase
from uuid import UUID

import test_local_quality as fixtures
from tuning.feedback import DIMENSIONS
from tuning.local_quality import score_round
from tuning.quality_round import lease_quality_round, quality_samples
from test_round_activation import Database


class QualityRoundTests(TestCase):
    @staticmethod
    def fixtures():
        def sample(begin, seq, rating, incomplete=False):
            games = [fixtures.journal(i) for i in range(begin, begin + 10)]
            if incomplete:
                games.append(fixtures.journal(begin + 10, outcome="time_limit"))
            records = fixtures.LocalQualityTests().project(games)
            return score_round(records, {"ollama_prompt": fixtures.rubric},
                               lambda *_: dict.fromkeys(DIMENSIONS, rating), fixtures.cohort(), seq)
        return {"baseline": sample(1, 1, 5), "previous": sample(11, 2, 4),
                "current": sample(21, 3, 4, incomplete=True)}

    def test_only_scored_games_are_sent_for_leasing(self):
        rounds = self.fixtures()
        reason, group, samples = quality_samples(rounds, "ko")
        self.assertEqual(reason, "eligible")
        expected = sorted(game["game_id"] for game in rounds["current"]["games"] if game["complete"])
        self.assertEqual(samples, expected)
        db = Database((True,))
        round_id = UUID(int=42)
        result = lease_quality_round(db, round_id, group, samples)
        self.assertEqual(result, {"status": "leased", "games": 10})
        self.assertEqual(db.calls[0][1], (round_id, "ko", "v12", group["default_fingerprint"], "day", expected))

    def test_missing_consent_returns_hold_without_outputting_sample_ids(self):
        _, group, samples = quality_samples(self.fixtures(), "ko")
        result = lease_quality_round(Database((False,)), UUID(int=42), group, samples)
        self.assertEqual(result, {"status": "hold", "reason": "consented_game_set_unavailable"})

    def test_experiments_and_nonrepeated_declines_cannot_stage_a_round(self):
        rounds = self.fixtures()
        experimental = deepcopy(rounds)
        for current in experimental.values():
            current["cohort"].update(source="experiment", effective_fingerprint="v1-" + "b" * 64)
        reason, _, samples = quality_samples(experimental, "ko")
        self.assertEqual((reason, samples), ("experiment_reference_only", []))
        for game in rounds["previous"]["games"]:
            game["annotation"]["items"][0]["ratings"] = dict.fromkeys(DIMENSIONS, 5)
        reason, _, samples = quality_samples(rounds, "ko")
        self.assertEqual((reason, samples), ("regression_not_repeated", []))
