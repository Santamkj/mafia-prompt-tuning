import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tuning.feedback import BENCHMARK_REVISION, DIMENSIONS, evaluate_local_feedback
from tuning.journal_projection import convert_export
from tuning.local_quality import private_path, require_local_environment, score_round


FINGERPRINT = "v1-" + "a" * 64


def journal(number, *, language="ko", participant=False, outcome="town_win"):
    def row(seq, actor, target, text, *, kind="npc_dialogue", day=1, phase="day"):
        return dict(seq=seq, actor=actor, target=target, text=text, kind=kind, day=day, phase=phase)

    events = [row(1, "agent-1", "agent-2", "두 사람의 투표가 같았어." if language == "ko" else "Their votes match."),
              row(2, "agent-2", "agent-1", "그러면 둘에게 이유를 물어보자." if language == "ko" else "Let's ask them why."),
              row(3, "agent-3", "agent-1", "A single line on another day", day=2)]
    if participant:
        events.extend([row(4, "agent-4", "agent-1", "Private user message", kind="participant_dialogue"),
                       row(5, "agent-1", "agent-4", "Response to the private message"),
                       row(6, "agent-2", "agent-1", "player@example.invalid")])
    events.append(row(len(events) + 1, "system", "", outcome, kind="end", day=2, phase="ended"))
    return {
        "schemaVersion": 2, "prompts": {"dialogue": "Private experiment prompt"},
        "game": {"id": f"{number:032x}", "language": language, "defaultVersion": "v12",
                 "defaultFingerprint": FINGERPRINT, "effectiveFingerprint": FINGERPRINT, "source": "default"},
        "events": events,
    }


def cohort(language="ko"):
    return {
        "language": language, "phase": "day", "game_model": "fixture-model", "ruleset": "fixture-rules",
        "default_prompt_version": "v12", "default_fingerprint": FINGERPRINT,
        "effective_fingerprint": FINGERPRINT, "source": "default",
        "grader_id": "b" * 64, "rubric_version": BENCHMARK_REVISION,
    }


def rubric(item, context):
    return ("너는 한국어 Mafia Game 대화 평가자다.\n"
            "- naturalness: 한국의 실제 Mafia Game에서 가능한 말투와 상호작용인가\n"
            + " ".join(row["text"] for row in context) + " " + item["text"])


class LocalQualityTests(unittest.TestCase):
    def project(self, journals, language="ko"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.ndjson"
            path.write_text("\n".join(json.dumps(game) for game in journals), encoding="utf-8")
            return list(convert_export(path, language=language, group="day", source="default",
                                       default_version="v12", fingerprint=FINGERPRINT))

    def test_filters_different_versions_and_participant_material_before_scoring(self):
        other = journal(12)
        other["game"]["defaultVersion"] = "another-version"
        projected = self.project([journal(11, participant=True), other])
        self.assertEqual(len(projected), 1)
        received = []

        def judge(prompt, timeout):
            received.append(prompt)
            return {**dict.fromkeys(DIMENSIONS, 4), "notes": "do not retain this"}

        result = score_round(projected, {"ollama_prompt": rubric}, judge, cohort(), 1)
        self.assertEqual(len(received), 1)
        self.assertIn("두 사람의 투표", received[0])
        self.assertNotIn("A single line", received[0])
        for text in ("private", "Private", "player@example", "do not retain", "두 사람의 투표"):
            self.assertNotIn(text, json.dumps(result, ensure_ascii=False))
        self.assertNotIn("Private", received[0])
        self.assertNotIn("player@example", received[0])
        self.assertEqual(result["games"][0]["annotation"]["items"][0]["ratings"]["responsiveness"], 4)

    def test_only_consecutive_completed_english_samples_trigger_feedback(self):
        def sample(start, sequence, rating):
            records = self.project([journal(i, language="en") for i in range(start, start + 10)], "en")

            def judge(prompt, timeout):
                self.assertIn("English-language Mafia game", prompt)
                return dict.fromkeys(DIMENSIONS, rating)

            return score_round(records, {"ollama_prompt": rubric}, judge, cohort("en"), sequence)

        rounds = {"baseline": sample(1, 1, 5), "previous": sample(11, 8, 4), "current": sample(21, 9, 4)}
        self.assertEqual(evaluate_local_feedback(rounds, "en")["decision"], "feedback_required")
        rounds["current"]["cohort"]["game_model"] = "different-model"
        self.assertEqual(evaluate_local_feedback(rounds, "en")["reason"], "incomparable_cohorts")
        rounds["current"] = rounds["previous"]
        with self.assertRaises(ValueError):
            evaluate_local_feedback(rounds, "en")

    def test_budget_and_incomplete_games_make_no_model_call(self):
        records = self.project([journal(1, outcome="time_limit"), journal(2)])
        ticks = iter((0, 121))
        round_result = score_round(records, {"ollama_prompt": rubric},
                                   lambda *_: self.fail("Budget or game completion was ignored."),
                                   cohort(), 1, clock=lambda: next(ticks))
        self.assertEqual([game["annotation"]["items"][0]["error"] for game in round_result["games"]],
                         ["incomplete_game", "budget"])

    def test_path_and_ci_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory)
            self.assertEqual(private_path(local / "scores.json"), local.resolve() / "scores.json")
            (local / ".git").mkdir()
            with self.assertRaises(ValueError):
                private_path(local / "scores.json")
        with patch("tuning.local_quality.os.getenv", return_value="true"), self.assertRaises(ValueError):
            require_local_environment()


if __name__ == "__main__":
    unittest.main()
