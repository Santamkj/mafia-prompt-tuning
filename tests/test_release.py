from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tuning.release import read_catalog, validate_patch
from tuning.rules import CLAUSES


class ReleaseGuardTests(TestCase):
    path = "_backend/AgentFrameworkService/prompt-defaults.json"

    def setUp(self):
        self.base = {
            "schema_version": 1,
            "defaults": {
                "ko": {"version": "test-ko-1", "prompts": {"dialogue": "대화", "meeting": "토론"}},
                "en": {"version": "test-en-1", "prompts": {"dialogue": "Conversation"}},
            },
            "legacy_defaults": {"ko": {"dialogue": "원래 대화"}},
        }
        self.candidate = deepcopy(self.base)
        korean = self.candidate["defaults"]["ko"]
        korean["version"] = "test-ko-2"
        korean["prompts"]["dialogue"] += "\n" + CLAUSES["ko"]

    def check(self, changes, paths=None):
        return validate_patch(self.base, changes, "ko", "test-ko-2", paths or [self.path])

    def test_allows_only_the_existing_rule_with_new_version(self):
        self.assertEqual(self.check(self.candidate), {
            "language": "ko", "base_version": "test-ko-1", "candidate_version": "test-ko-2",
            "field": "dialogue", "path": self.path,
        })

    def test_blocks_service_or_workflow_changes_alongside_valid_catalog(self):
        for path in ("render.yaml", ".github/workflows/run.yml", "../prompt-defaults.json"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "approved prompt catalog"):
                self.check(self.candidate, [self.path, path])

    def test_retains_other_language_legacy_pack_and_protected_prompts(self):
        for location in (("legacy_defaults", "ko"), ("defaults", "en"),
                         ("defaults", "ko", "prompts", "meeting")):
            new_pack = deepcopy(self.candidate)
            item = new_pack
            for key in location[:-1]:
                item = item[key]
            item[location[-1]] = "unauthorized change"
            with self.subTest(location=location), self.assertRaisesRegex(ValueError, "outside"):
                self.check(new_pack)

    def test_blocks_injected_prompt_text_or_a_repeated_rule(self):
        self.candidate["defaults"]["ko"]["prompts"]["dialogue"] += "\nAdditional text"
        with self.assertRaisesRegex(ValueError, "outside"):
            self.check(self.candidate)
        self.base["defaults"]["ko"]["prompts"]["dialogue"] += "\n" + CLAUSES["ko"]
        with self.assertRaisesRegex(ValueError, "once"):
            self.check(self.candidate)

    def test_duplicate_fields_are_rejected_before_the_diff(self):
        with TemporaryDirectory() as directory:
            catalog = Path(directory) / "pack.json"
            catalog.write_bytes(b'{"schema_version":1,"schema_version":1}')
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read_catalog(catalog)
