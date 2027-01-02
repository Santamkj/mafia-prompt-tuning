import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from test_quality_draft import init_manifest_checkout
from test_round_activation import Database
from tuning.git_release import verify_commit
from tuning.quality_draft import write_draft
from tuning.release import PUBLIC_MANIFEST_PATH
from tuning.rollback_draft import prepare_rollback


class RollbackDraftTests(TestCase):
    round_id = UUID(int=1)

    @patch("tuning.rollback_draft.verify_remote")
    @patch("tuning.rollback_draft.public_main")
    def test_cancelled_candidate_rolls_back_only_its_language_and_preserves_a_newer_other_language(
        self, main, remote
    ):
        with TemporaryDirectory() as directory:
            repository = Path(directory)
            git, _, original = init_manifest_checkout(repository)
            git("add", "--", PUBLIC_MANIFEST_PATH)
            git("commit", "-qm", "Baseline")
            base = git("rev-parse", "HEAD")
            first, first_version = write_draft(repository, base, "ko", "fixture-ko")
            other, other_version = write_draft(repository, first, "en", "fixture-en")
            main.return_value = other
            db = Database(("cancelled", "ko", "fixture-ko", first_version, "v1-" + "a" * 64, base, first))
            result = prepare_rollback(db, self.round_id, repository)
            self.assertEqual(result["status"], "rollback_drafted")
            self.assertEqual(result["parent"], other)
            proof = verify_commit(repository, other, result["commit"], "ko", "fixture-ko", restore_from=base)
            self.assertEqual(proof["path"], PUBLIC_MANIFEST_PATH)
            restored = json.loads(git("show", f'{result["commit"]}:{PUBLIC_MANIFEST_PATH}'))
            self.assertEqual(restored["defaults"]["ko"], original["defaults"]["ko"])
            self.assertEqual(restored["defaults"]["en"]["version"], other_version)
            self.assertEqual(git("rev-parse", "HEAD"), base)

    @patch("tuning.rollback_draft.write_manifest_draft")
    @patch("tuning.rollback_draft.verify_remote")
    @patch("tuning.rollback_draft.public_main")
    @patch("tuning.rollback_draft.uninterrupted_selection")
    @patch("tuning.rollback_draft.public_selection")
    @patch("tuning.rollback_draft._pack")
    @patch("tuning.rollback_draft.verify_commit")
    def test_never_overwrites_a_different_release_or_an_already_active_baseline(
        self, verify, pack, selection, uninterrupted, main, remote, write
    ):
        release = ("published", "en", "fixture-en", "fixture-en-vote1", "v1-" + "a" * 64, "b" * 40, "c" * 40)
        verify.return_value = {"path": PUBLIC_MANIFEST_PATH, "base_version": "fixture-en"}
        main.return_value = "d" * 40
        active = {"version": "fixture-en"}
        selection.side_effect = [active, active, active, {"version": "new-cohort"}]
        self.assertEqual(prepare_rollback(Database(release), self.round_id, Path(".")),
                         {"status": "baseline_already_active"})
        uninterrupted.side_effect = ValueError("Another release superseded this candidate")
        self.assertEqual(prepare_rollback(Database(release), self.round_id, Path(".")),
                         {"status": "release_scope_changed"})
        write.assert_not_called()
