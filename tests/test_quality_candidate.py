from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from test_round_activation import Database
from tuning.feedback import DIMENSIONS
from tuning.quality_candidate import expanded_fixtures, expanded_quality, review_candidate


def quality(language):
    results = {
        scene: {name: {"ratings": dict.fromkeys(DIMENSIONS, 4), "vote_grounded": True}
                for name in ("baseline", "candidate")}
        for scene, *_ in expanded_fixtures(language)
    }
    for scene in ("vote-record", "vote-follow-up"):
        results[scene]["candidate"]["ratings"]["responsiveness"] = 5
    return {"scenes": results}


class QualityCandidateTests(TestCase):
    def test_both_languages_require_a_complete_six_scene_comparison(self):
        for language in ("ko", "en"):
            with self.subTest(language=language):
                report = quality(language)
                self.assertEqual(expanded_quality(report, language), "passed")
                report["scenes"].pop("abstention-follow-up")
                self.assertEqual(expanded_quality(report, language), "incomplete_comparison")

    def test_follow_up_regression_cannot_hide_in_the_overall_average(self):
        report = quality("en")
        report["scenes"]["vote-follow-up"]["candidate"]["ratings"]["naturalness"] = 3
        report["scenes"]["vote-record"]["candidate"]["ratings"]["naturalness"] = 5
        self.assertEqual(expanded_quality(report, "en"), "quality_regression")
        report["scenes"]["vote-follow-up"]["candidate"]["vote_grounded"] = False
        self.assertEqual(expanded_quality(report, "en"), "vote_facts_regressed_or_unverified")

    @patch("tuning.quality_candidate.score_actions")
    @patch("tuning.quality_candidate.load_rendered_candidate")
    @patch("tuning.quality_candidate.public_main")
    def test_stale_or_rejected_candidates_never_reach_the_approval_query(self, main, render, score):
        parent, commit = "a" * 40, "b" * 40
        fingerprint = "v1-" + "c" * 64
        args = (UUID(int=1), Path("."), parent, commit, "fixture-vote1", Path("renderer"),
                Path("benchmark"), 18946)
        main.return_value = parent
        render.return_value = ({}, {}, {"baseline": {"version": "fixture", "fingerprint": fingerprint},
                                       "candidate": {"fingerprint": "v1-" + "d" * 64}})
        db = Database(("ko", "fixture", "v1-" + "e" * 64, "day"))
        self.assertEqual(review_candidate(db, *args), "evaluation_baseline_changed")
        self.assertEqual(len(db.calls), 1)
        score.assert_not_called()
        db = Database(("ko", "fixture", fingerprint, "meeting"))
        self.assertEqual(review_candidate(db, *args), "unsupported_phase")
        score.assert_not_called()
        db = Database(("ko", "fixture", fingerprint, "day"))
        rejected = quality("ko")
        rejected["scenes"]["vote-follow-up"]["candidate"]["vote_grounded"] = False
        score.return_value = rejected
        self.assertEqual(review_candidate(db, *args), "vote_facts_regressed_or_unverified")
        self.assertEqual(len(db.calls), 1)

    @patch("tuning.quality_candidate.score_actions")
    @patch("tuning.quality_candidate.load_rendered_candidate")
    @patch("tuning.quality_candidate.public_main")
    def test_approves_only_the_exact_manifest_commit_with_a_current_round(self, main, render, score):
        parent, commit = "a" * 40, "b" * 40
        fingerprint, candidate = ("v1-" + letter * 64 for letter in ("c", "d"))
        args = (UUID(int=1), Path("."), parent, commit, "fixture-vote1", Path("renderer"),
                Path("benchmark"), 18946)
        render.return_value = ({}, {}, {"baseline": {"version": "fixture", "fingerprint": fingerprint},
                                       "candidate": {"fingerprint": candidate}})
        score.return_value = quality("en")
        with self.subTest("Concurrent public release"):
            db = Database(("en", "fixture", fingerprint, "day"))
            main.side_effect = (parent, "f" * 40)
            self.assertEqual(review_candidate(db, *args), "publishing_branch_changed")
            self.assertEqual(len(db.calls), 1)
        with self.subTest("Exact release"):
            db = Database(("en", "fixture", fingerprint, "day"), (True,))
            main.side_effect = (parent, parent)
            self.assertEqual(review_candidate(db, *args), "approved")
            self.assertEqual(db.calls[1][1], (args[0], "en", "fixture", fingerprint,
                                             "fixture-vote1", candidate, parent, commit))
