from copy import deepcopy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tuning.publication_proof import prove_publication, public_main
from tuning.release import PUBLIC_MANIFEST_PATH, prepare_public_release


class PublicationProofTests(TestCase):
    fingerprint = "v1-" + "a" * 64

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "--quiet", "--initial-branch=main", "--template=")
        hooks = self.root / ".git" / "no-hooks"
        hooks.mkdir()
        self.git("config", "core.hooksPath", str(hooks))
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.manifest = self.root / PUBLIC_MANIFEST_PATH
        self.manifest.parent.mkdir()
        self.base_document = {"schema_version": 1, "defaults": {
            language: {"base_version": f"fixture-{language}", "version": f"fixture-{language}", "rule": None}
            for language in ("ko", "en")
        }}
        self.base = self.commit("Baseline", self.base_document)
        self.candidate_document, _ = prepare_public_release(self.base_document, "ko", "fixture-ko")
        self.candidate = self.commit("Korean candidate", self.candidate_document)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.DEVNULL
                                       ).decode("ascii").strip()

    def commit(self, message, document):
        self.manifest.write_text(json.dumps(document), encoding="utf-8")
        self.git("add", "--", PUBLIC_MANIFEST_PATH)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def verify(self, target=None, parent=None, version="fixture-ko-vote1", **kwargs):
        target = self.candidate if target is None else target
        parent = self.base if parent is None else parent
        return prove_publication(self.root, parent, target, "ko", version, self.fingerprint, **kwargs)

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_other_language_release_does_not_invalidate_proof(self, main, verify_game):
        next_document, _ = prepare_public_release(self.candidate_document, "en", "fixture-en")
        main.return_value = self.commit("English candidate", next_document)
        verify_game.return_value = {"new_session_verified": True}

        evidence = self.verify()

        self.assertEqual(evidence["operation"], "release")
        self.assertEqual(evidence["release_commit"], self.candidate)
        self.assertEqual(evidence["main_commit"], main.return_value)
        verify_game.assert_called_once_with("ko", "fixture-ko-vote1", self.fingerprint,
                                            expected_selection=self.candidate_document["defaults"]["ko"])

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_pending_or_rolled_back_release_never_probes_the_live_game(self, main, verify_game):
        main.return_value = self.base
        with self.assertRaisesRegex(ValueError, "publishing history"):
            self.verify()

        self.commit("Rollback", self.base_document)
        main.return_value = self.commit("Same version published again", self.candidate_document)
        with self.assertRaisesRegex(ValueError, "rolled back"):
            self.verify()
        verify_game.assert_not_called()

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_merge_does_not_treat_a_side_branch_commit_as_the_publishing_commit(self, main, verify_game):
        self.git("branch", "candidate", self.candidate)
        self.git("reset", "--hard", self.base)
        self.git("commit", "--allow-empty", "-qm", "Publishing branch advanced")
        self.git("merge", "--no-ff", "-qm", "Merged the candidate", "candidate")
        main.return_value = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "first-parent publishing history"):
            self.verify()
        verify_game.assert_not_called()

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_manifest_replaced_with_nonregular_git_entry_is_rejected(self, main, verify_game):
        blob = self.git("rev-parse", f"{self.candidate}:{PUBLIC_MANIFEST_PATH}")
        self.git("update-index", "--cacheinfo", f"120000,{blob},{PUBLIC_MANIFEST_PATH}")
        self.git("commit", "-qm", "Changed manifest file type")
        main.return_value = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "regular Git blob"):
            self.verify()
        verify_game.assert_not_called()

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_rollback_can_be_verified_as_its_own_operation(self, main, verify_game):
        rollback = self.commit("Rollback", self.base_document)
        main.return_value = rollback
        verify_game.return_value = {"new_session_verified": True}
        evidence = self.verify(rollback, self.candidate, "fixture-ko", restore_from=self.base)
        self.assertEqual(evidence["operation"], "rollback")
        self.assertEqual(evidence["release_commit"], rollback)

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_moving_branch_invalidates_even_successful_new_game_check(self, main, verify_game):
        main.side_effect = [self.candidate, self.base]
        verify_game.return_value = {"new_session_verified": True}
        with self.assertRaisesRegex(ValueError, "changed during"):
            self.verify()
        verify_game.assert_called_once()

    @patch("tuning.publication_proof.verify_published")
    @patch("tuning.publication_proof.public_main")
    def test_rejects_candidate_that_changes_another_file_before_any_public_request(self, main, verify_game):
        self.git("reset", "--hard", self.base)
        (self.root / "unrelated.txt").write_text("fixture", encoding="utf-8")
        self.git("add", "--", "unrelated.txt")
        invalid = self.commit("Candidate with unrelated change", self.candidate_document)
        with self.assertRaisesRegex(ValueError, "exactly one file"):
            self.verify(invalid)
        main.assert_not_called()
        verify_game.assert_not_called()


class PublishingBranchTests(TestCase):
    @patch("tuning.publication_proof.build_opener")
    def test_reads_only_expected_commit_reference_without_credentials(self, opener):
        response = opener.return_value.open.return_value.__enter__.return_value
        current = "f" * 40
        reference = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": current}}
        response.read.return_value = json.dumps(reference).encode("ascii")

        self.assertEqual(public_main(), current)
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertTrue(request.full_url.endswith("/Santamkj/ProjectArchive.github.io/git/ref/heads/main"))
        self.assertIsNone(request.get_header("Authorization"))

        wrong_ref = deepcopy(reference)
        wrong_ref["ref"] = "refs/heads/other"
        response.read.return_value = json.dumps(wrong_ref).encode("ascii")
        with self.assertRaisesRegex(ValueError, "publishing branch"):
            public_main()
