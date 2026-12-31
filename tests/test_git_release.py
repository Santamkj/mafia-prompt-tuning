from copy import deepcopy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase

from tuning.git_release import verify_commit
from tuning.rules import CLAUSES


class GitReleaseTests(TestCase):
    pack = "_backend/AgentFrameworkService/prompt-defaults.json"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "--quiet", "--initial-branch=main", "--template=")
        hooks = self.root / ".git" / "test-no-hooks"
        hooks.mkdir()
        self.git("config", "core.hooksPath", str(hooks))
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.original = {
            "schema_version": 1,
            "defaults": {
                "ko": {"version": "ko-1", "prompts": {"dialogue": "대화", "meeting": "토론"}},
                "en": {"version": "en-1", "prompts": {"dialogue": "Conversation"}},
            },
            "legacy_defaults": {"ko": {"dialogue": "공개 빌드 대화"}},
        }
        self.write_pack(self.original)
        self.base = self.commit()
        self.update = deepcopy(self.original)
        self.update["defaults"]["ko"]["version"] = "ko-2"
        self.update["defaults"]["ko"]["prompts"]["dialogue"] += "\n" + CLAUSES["ko"]

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.DEVNULL).decode().strip()

    def write_pack(self, value):
        path = self.root / self.pack
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "-qm", "Synthetic test change")
        return self.git("rev-parse", "HEAD")

    def test_reads_the_actual_committed_pack_and_ignores_worktree_edits(self):
        self.write_pack(self.update)
        proposed = self.commit()
        (self.root / "render.yaml").write_text("uncommitted fixture", encoding="utf-8")
        evidence = verify_commit(self.root, self.base, proposed, "ko", "ko-2")
        self.assertEqual(evidence["path"], self.pack)
        self.assertEqual(evidence["candidate_version"], "ko-2")
        self.assertEqual(evidence["proposed_commit"], proposed)

    def test_extra_committed_files_cannot_be_omitted_from_the_guard(self):
        self.write_pack(self.update)
        (self.root / "render.yaml").write_text("extra fixture", encoding="utf-8")
        proposed = self.commit()
        with self.assertRaisesRegex(ValueError, "exactly one file"):
            verify_commit(self.root, self.base, proposed, "ko", "ko-2")

    def test_requires_the_current_base_and_a_regular_file(self):
        self.write_pack(self.update)
        self.git("add", "--chmod=+x", self.pack)
        self.git("commit", "-qm", "Synthetic mode change")
        head = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "regular prompt catalog"):
            verify_commit(self.root, self.base, head, "ko", "ko-2")
        with self.assertRaisesRegex(ValueError, "full commit SHA"):
            verify_commit(self.root, "main", head, "ko", "ko-2")

    def test_an_exact_language_rollback_does_not_revert_a_newer_other_language(self):
        self.write_pack(self.update)
        self.commit()
        updated_english = deepcopy(self.update)
        updated_english["defaults"]["en"]["version"] = "en-2"
        updated_english["defaults"]["en"]["prompts"]["dialogue"] += " revised."
        self.write_pack(updated_english)
        active = self.commit()
        bad_rollback = self.original
        self.write_pack(bad_rollback)
        bad_candidate = self.commit()
        with self.assertRaisesRegex(ValueError, "exact earlier catalog entry"):
            verify_commit(self.root, active, bad_candidate, "ko", "ko-1", restore_from=self.base)

        self.git("checkout", "--quiet", "--detach", active)
        rollback = deepcopy(updated_english)
        rollback["defaults"]["ko"] = self.original["defaults"]["ko"]
        self.write_pack(rollback)
        proposed = self.commit()
        evidence = verify_commit(self.root, active, proposed, "ko", "ko-1", restore_from=self.base)
        self.assertEqual(evidence["restore_from"], self.base)
        with self.assertRaisesRegex(ValueError, "directly on the requested baseline"):
            verify_commit(self.root, self.base, proposed, "ko", "ko-1", restore_from=self.base)
