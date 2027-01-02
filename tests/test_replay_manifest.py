import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from tuning.replay import DIMENSIONS, GENERATOR, JUDGE, SCENES_BY_LANGUAGE
from tuning.replay_manifest import compare_actions, score_actions, screen_quality
from tuning.rules import CLAUSES


def render(language, version, fingerprint, patched=False):
    return {
        "version": {"language": language, "source": "default", "default_version": version,
                    "effective_version": version, "default_fingerprint": fingerprint,
                    "effective_fingerprint": fingerprint},
        "system": "Fixture system instructions.",
        "scenes": {scene: question + ("\n\n\n" + CLAUSES[language] if patched else "") + "\n\ncontext"
                   for scene, _, _, question in SCENES_BY_LANGUAGE[language]},
    }


class ManifestReplayTests(unittest.TestCase):
    def test_same_three_participant_actions_are_compared_for_korean_and_english(self):
        for language in SCENES_BY_LANGUAGE:
            with self.subTest(language=language):
                old = render(language, "fixture-1", "v1-" + "a" * 64)
                new = render(language, "fixture-1-vote1", "v1-" + "b" * 64, patched=True)
                evidence = {"base_version": "fixture-1", "candidate_version": "fixture-1-vote1"}
                report = compare_actions(old, new, language, evidence)
                self.assertEqual(report["language"], language)
                self.assertEqual(report["mode"], "participant_dialogue")
                self.assertEqual(len(report["scenes"]), 3)
                self.assertNotIn(old["system"], str(report))
                for scene, pair in report["scenes"].items():
                    self.assertNotIn(old["scenes"][scene], str(report))
                    self.assertNotEqual(pair["baseline"], pair["candidate"])

    def test_rejects_mismatched_identity_missing_cases_and_changed_context(self):
        language = "en"
        old = render(language, "fixture-1", "v1-" + "a" * 64)
        new = render(language, "fixture-1-vote1", "v1-" + "b" * 64, patched=True)
        evidence = {"base_version": "fixture-1", "candidate_version": "fixture-1-vote1"}
        for key, change in (
            ("system", lambda item: item.update(system="Different system")),
            ("fingerprint", lambda item: item["version"].update(effective_fingerprint="v1-" + "c" * 64)),
            ("missing case", lambda item: item["scenes"].pop("no-record")),
            ("inert change", lambda item: item["scenes"].update(old["scenes"])),
            ("question change", lambda item: item["scenes"].update({"vote-record": item["scenes"]["vote-record"] + " altered"})),
        ):
            with self.subTest(key=key):
                invalid = deepcopy(new)
                change(invalid)
                with self.assertRaises(ValueError):
                    compare_actions(old, invalid, language, evidence)

    @patch("tuning.replay_manifest.grade")
    @patch("tuning.replay_manifest.generate")
    @patch("tuning.replay_manifest.load_benchmark")
    @patch("tuning.replay_manifest.ollama_json")
    def test_incomplete_model_pairs_cannot_get_an_overall_quality_average(self, models, benchmark, generate, grade):
        models.return_value = {"models": [{"name": name, "digest": "local-fixture"} for name in (GENERATOR, JUDGE)]}
        benchmark.return_value = {}, "fixture-digest"
        old = render("en", "fixture-1", "v1-" + "a" * 64)
        new = render("en", "fixture-1-vote1", "v1-" + "b" * 64, patched=True)
        rejected = new["scenes"]["no-record"]

        def response(_url, _system, prompt, _unload, *, participant_reply):
            self.assertTrue(participant_reply)
            if prompt == rejected:
                raise ValueError("Fixture invalid dialogue")
            return {"text": "Fixture conversation text"}

        generate.side_effect = response
        grade.return_value = {"ratings": dict.fromkeys(DIMENSIONS, 4), "vote_grounded": True}
        report = score_actions(old, new, "en", Path("fixture"), 18946)
        self.assertEqual(report["scored_scenes"], {"baseline": 3, "candidate": 2})
        self.assertEqual(report["vote_grounded"], {"baseline": 3, "candidate": 2})
        self.assertEqual(report["scores"]["baseline"], dict.fromkeys(DIMENSIONS, 4))
        self.assertIsNone(report["scores"]["candidate"])
        self.assertEqual(report["scenes"]["no-record"]["candidate"]["error"], "invalid_dialogue")
        self.assertEqual(report["local_judge_calls"], 5)
        self.assertEqual(report["external_model_calls"], 0)
        self.assertNotIn("Fixture conversation text", str(report))

    def test_candidate_requires_complete_factual_and_quality_results_for_broader_evaluation(self):
        quality = {"scenes": SCENES_BY_LANGUAGE["en"], "scored_scenes": {"baseline": 3, "candidate": 3},
                   "vote_grounded": {"baseline": 3, "candidate": 3},
                   "scores": {"baseline": dict.fromkeys(DIMENSIONS, 4), "candidate": dict.fromkeys(DIMENSIONS, 4)}}
        self.assertEqual(screen_quality(quality)["reason"], "no_measured_quality_gain")
        quality["scores"]["candidate"]["social_reasoning"] = 4.667
        self.assertEqual(screen_quality(quality)["decision"], "broader_evaluation")
        quality["scores"]["candidate"]["naturalness"] = 3
        self.assertEqual(screen_quality(quality),
                         {"decision": "hold", "reason": "quality_regression", "dimensions": ["naturalness"]})
        quality["vote_grounded"]["candidate"] = 2
        self.assertEqual(screen_quality(quality)["reason"], "vote_facts_regressed_or_unverified")
        quality["scored_scenes"]["candidate"] = 2
        self.assertEqual(screen_quality(quality)["reason"], "incomplete_comparison")
