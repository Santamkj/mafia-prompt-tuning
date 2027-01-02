import json
from pathlib import Path
from stat import S_IREAD, S_IWRITE
from subprocess import check_output
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from test_round_activation import Database
from tuning.quality_draft import prepare_quality_draft, write_draft
from tuning.release import PUBLIC_MANIFEST_PATH


def init_manifest_checkout(root):
    def git(*args):
        return check_output(["git", "-C", str(root), *args]).decode("utf-8").strip()

    git("init", "-q", "--initial-branch=main", "--template=")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.test")
    git("config", "core.hooksPath", str(root / "no-hooks"))
    git("config", "commit.gpgsign", "false")
    manifest = root / PUBLIC_MANIFEST_PATH
    manifest.parent.mkdir()
    document = {"schema_version": 1, "defaults": {
        name: {"base_version": f"fixture-{name}", "version": f"fixture-{name}", "rule": None}
        for name in ("ko", "en")
    }}
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return git, manifest, document


class QualityDraftTests(TestCase):
    parent = "a" * 40
    fingerprint = "v1-" + "c" * 64
    row = ("ko", "fixture-ko", fingerprint, "day")
    selection = {"base_version": "fixture-ko", "version": "fixture-ko", "rule": None}
    live = {
        "language": "ko", "version": "fixture-ko", "fingerprint": fingerprint,
        "source": "default", "new_session_verified": True,
    }
    args = (UUID(int=1), Path("."))

    def test_draft_has_a_stable_ref_and_changes_only_the_manifest_without_touching_the_checkout(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            git, manifest, document = init_manifest_checkout(root)
            unrelated = root / "unrelated.txt"
            unrelated.write_text("existing", encoding="utf-8")
            git("add", "--", PUBLIC_MANIFEST_PATH, "unrelated.txt")
            git("commit", "-qm", "Baseline")
            parent = git("rev-parse", "HEAD")
            unrelated.write_text("staged", encoding="utf-8")
            git("add", "--", "unrelated.txt")
            manifest.write_text("user worktree edit", encoding="utf-8")
            before = git("status", "--porcelain")
            # Simulate a blob omitted by a partial clone. The draft must copy
            # its tree reference without fetching or modifying that asset.
            blob = git("rev-parse", "HEAD:unrelated.txt")
            omitted = (root / ".git" / "objects" / blob[:2] / blob[2:]).resolve()
            self.assertTrue(omitted.is_relative_to(root.resolve()))
            omitted.chmod(S_IREAD | S_IWRITE)
            omitted.unlink()
            for language in ("ko", "en"):
                candidate, version = write_draft(root, parent, language, f"fixture-{language}")
                self.assertEqual((candidate, version), write_draft(root, parent, language, f"fixture-{language}"))
                self.assertEqual(git("rev-parse", f"refs/heads/santamkj/prompt-draft/{language}-{parent}"), candidate)
                self.assertEqual(git("diff-tree", "-r", "--no-commit-id", "--name-only", parent, candidate),
                                 PUBLIC_MANIFEST_PATH)
                chosen = json.loads(git("show", f"{candidate}:{PUBLIC_MANIFEST_PATH}"))
                other = "en" if language == "ko" else "ko"
                self.assertEqual(chosen["defaults"][other], document["defaults"][other])
                self.assertEqual(chosen["defaults"][language]["version"], f"fixture-{language}-vote1")
            self.assertEqual(git("rev-parse", "HEAD"), parent)
            self.assertEqual(git("status", "--porcelain"), before)
            self.assertEqual(manifest.read_text(encoding="utf-8"), "user worktree edit")
            self.assertFalse(omitted.exists())

    @patch("tuning.quality_draft.write_draft")
    @patch("tuning.quality_draft.verify_published", return_value=live)
    @patch("tuning.quality_draft.public_selection", return_value=selection)
    @patch("tuning.quality_draft._pack")
    @patch("tuning.quality_draft.public_main", return_value=parent)
    @patch("tuning.quality_draft.verify_remote")
    def test_withdrawn_unsupported_or_changed_rounds_do_not_write_a_candidate(self, remote, main, pack,
                                                                           selection, verify, write):
        db = Database(self.row, None)
        self.assertEqual(prepare_quality_draft(db, *self.args), {"status": "round_unavailable"})
        main.side_effect = (self.parent, "e" * 40)
        self.assertEqual(prepare_quality_draft(Database(self.row), *self.args),
                         {"status": "evaluation_baseline_changed"})
        self.assertEqual(prepare_quality_draft(Database((*self.row[:3], "meeting")), *self.args),
                         {"status": "unsupported_phase"})
        write.assert_not_called()

    @patch("tuning.quality_draft.write_draft", return_value=("b" * 40, "fixture-ko-vote1"))
    @patch("tuning.quality_draft.verify_published", return_value=live)
    @patch("tuning.quality_draft.public_selection", return_value=selection)
    @patch("tuning.quality_draft._pack")
    @patch("tuning.quality_draft.public_main", return_value=parent)
    @patch("tuning.quality_draft.verify_remote")
    def test_checks_the_exact_live_default_without_holding_a_private_transaction(self, remote, main, pack,
                                                                                  selection, verify, write):
        db = Database(self.row, self.row)
        def confirmed(*args, **kwargs):
            self.assertFalse(db.in_transaction)
            return self.live
        verify.side_effect = confirmed
        self.assertEqual(prepare_quality_draft(db, *self.args), {
            "status": "drafted", "language": "ko", "parent": self.parent, "commit": "b" * 40,
            "version": "fixture-ko-vote1",
        })
        verify.assert_called_once_with("ko", "fixture-ko", self.fingerprint, expected_selection=self.selection)
        self.assertEqual(len(db.calls), 2)
        write.assert_called_once_with(self.args[1], self.parent, "ko", "fixture-ko")
