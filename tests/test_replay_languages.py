import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tuning.replay import DIMENSIONS, EXPECTED_FACTS, contextual_reply, generate, grade, render_scenes


class ReplayLanguageTests(TestCase):
    @patch("tuning.replay.checked_process")
    @patch("tuning.replay.load_prompts")
    def test_english_replay_uses_english_cases_and_the_same_structured_ballots(self, load, process):
        load.return_value = {"environment": "fixture world"}, "sample"
        process.return_value = json.dumps([
            {"id": name, "baseline": "fixture", "candidate": "fixture\n\npublic_vote_fact: {}",
             "contextual": "fixture\n\npublic_vote_fact: {}\npublic_vote_follow_up_options: {}",
             "fact": {"status": expected}, "contextualReplies": {}, "guardedReply": "fact"}
            for name, expected in EXPECTED_FACTS.items()
        ]).encode()
        root = Path("fixture-game")
        _, report = render_scenes(root, Path("fixture-renderer.dll"), "en")
        load.assert_called_once_with(root, "en")
        request = json.loads(process.call_args.args[1])
        self.assertEqual(request["language"], "en")
        self.assertEqual(request["scenes"][0]["names"]["npc-c"], "Doyun")
        self.assertIn("yesterday", request["scenes"][0]["history"][0])
        self.assertEqual(report["language"], "en")

    def test_english_judge_preserves_the_pinned_rubric_and_uses_an_english_declaration(self):
        def request(_url, _name, prompt, _timeout):
            self.assertEqual(prompt, "You evaluate English-language Mafia game dialogue.\n"
                             "- naturalness: Could this wording and interaction occur in an English-language Mafia game?\n"
                             "fixture social reasoning rubric")
            return {axis: 3 for axis in DIMENSIONS}

        pinned = {
            "ollama_prompt": lambda _item, _context: "너는 한국어 Mafia Game 대화 평가자다.\n"
            "- naturalness: 한국의 실제 Mafia Game에서 가능한 말투와 상호작용인가\nfixture social reasoning rubric",
            "request_ollama": request,
            "clamp_rating": lambda value: value,
        }
        score = grade(pinned, "fixture", "candidate", 3, "I abstained.", "Abstained", "Did you vote?", "en")
        self.assertEqual(score["ratings"], {axis: 3 for axis in DIMENSIONS})

    def test_ballot_grading_preserves_quality_scores_and_marks_unresolved_votes(self):
        for value, expected in ((True, True), (False, False), ("true", None), (None, None)):
            with self.subTest(grade=value):
                def response(_url, _name, prompt, _timeout):
                    self.assertIn("A fixture benchmark rubric.", prompt)
                    self.assertIn("JSON boolean named vote_grounded", prompt)
                    return dict.fromkeys(DIMENSIONS, 3) | {"vote_grounded": value}

                pinned = {"ollama_prompt": lambda *_: "A fixture benchmark rubric.",
                          "request_ollama": response, "clamp_rating": lambda score: score}
                result = grade(pinned, "fixture", "sample", 3, "I abstained.", "Abstained", "Did you vote?",
                               check_ballot=True)
                self.assertEqual(result["vote_grounded"], expected)
                self.assertEqual(result["ratings"], dict.fromkeys(DIMENSIONS, 3))

    @patch("tuning.replay.ollama_json")
    def test_participant_reply_uses_the_same_fields_as_the_game(self, local_request):
        local_request.return_value = {
            "message": {"content": '{"dialogue_content":"I abstained.","continue_dialogue":false}'},
            "prompt_eval_count": 1, "eval_count": 1,
        }
        reply = generate("fixture", "fixture", "fixture", True, participant_reply=True)
        self.assertEqual(reply["text"], "I abstained.")
        self.assertEqual(local_request.call_args.args[2]["format"]["required"],
                         ["dialogue_content", "continue_dialogue"])
        with self.assertRaisesRegex(ValueError, "usable dialogue"):
            generate("fixture", "fixture", "fixture", True)

    def test_contextual_selection_cannot_change_the_vote_record_or_add_model_text(self):
        scene = {"guardedReply": "I abstained.", "fact": {"status": "abstained"},
                 "contextualReplies": {"ask_source": "I abstained. What made you remember it that way?"}}
        raw = {"text": "I voted for the wrong person.", "selected_follow_up": "ask_source"}
        selected = contextual_reply(raw, scene)
        self.assertEqual(selected["text"], scene["contextualReplies"]["ask_source"])
        self.assertEqual(selected["applied_public_vote_fact"], scene["fact"])
        baseline = contextual_reply(raw, scene, apply_follow_up=False)
        self.assertEqual(baseline["text"], "I abstained.")
        invalid = contextual_reply({**raw, "selected_follow_up": ["unapproved"]}, scene)
        self.assertEqual(invalid["text"], "I abstained.")
