from contextlib import ExitStack
import json
from pathlib import Path
from subprocess import check_output
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from test_quality_draft import init_manifest_checkout
from test_round_activation import Database
from tuning.publication_proof import REF, REPOSITORY
from tuning.quality_draft import write_draft
from tuning.release import PUBLIC_MANIFEST_PATH
from tuning.rollback_draft import prepare_rollback
from tuning.rollback_publish import publish_rollback


class RollbackPublishTests(TestCase):
    earlier, original, parent, rollback = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    fingerprint = "v1-" + "e" * 64
    base_fingerprint = "v1-" + "f" * 64
    release = ("published", "ko", "base-ko", "base-ko-vote1", fingerprint, earlier, original, base_fingerprint)
    inputs = (UUID(int=1), Path("."), rollback)

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("verify_remote", "_git", "verify_commit", "uninterrupted_selection", "public_main",
                     "push_exact_commit", "prove_publication"):
            setattr(self, name, stack.enter_context(patch("tuning.rollback_publish." + name)))
        self._git.return_value = self.parent.encode("ascii")
        self.verify_commit.side_effect = (
            {"path": PUBLIC_MANIFEST_PATH, "base_version": "base-ko"},
            {"path": PUBLIC_MANIFEST_PATH, "base_version": "base-ko-vote1"},
        )
        self.public_main.return_value = self.parent
        self.prove_publication.return_value = {
            "operation": "rollback", "repository": REPOSITORY, "ref": REF, "release_commit": self.rollback,
            "base_version": "base-ko-vote1",
            "session": {"language": "ko", "version": "base-ko", "fingerprint": self.base_fingerprint,
                        "source": "default", "new_session_verified": True},
        }

    def test_dry_run_never_fences_or_pushes(self):
        db = Database(self.release)
        self.assertEqual(publish_rollback(db, *self.inputs), "ready")
        self.assertEqual(len(db.calls), 1)
        self.push_exact_commit.assert_not_called()

    def test_concurrent_branch_changes_do_not_cancel_the_round(self):
        db = Database(self.release)
        self.public_main.side_effect = (self.parent, "0" * 40)
        self.assertEqual(publish_rollback(db, *self.inputs, apply=True), "publishing_branch_changed")
        self.assertEqual(len(db.calls), 1)
        self.push_exact_commit.assert_not_called()

    def test_fence_commits_before_push_and_verifies_new_session_with_the_old_fingerprint(self):
        db = Database(self.release, (True,))
        def push(repo, parent, commit):
            self.assertFalse(db.in_transaction)
            self.assertIn("fence_bound_rollback", db.calls[-1][0])
            self.assertEqual(db.calls[-1][1], (self.inputs[0], self.earlier, self.original))
            self.assertEqual((parent, commit), (self.parent, self.rollback))
            return True
        self.push_exact_commit.side_effect = push
        self.assertEqual(publish_rollback(db, *self.inputs, apply=True), "rolled_back")
        self.prove_publication.assert_called_once_with(
            self.inputs[1], self.parent, self.rollback, "ko", "base-ko", self.base_fingerprint,
            restore_from=self.earlier,
        )
        self.assertEqual(len(db.calls), 2)

    def test_refused_cancellation_prevents_push(self):
        db = Database(self.release, (False,))
        self.assertEqual(publish_rollback(db, *self.inputs, apply=True), "release_unavailable")
        self.push_exact_commit.assert_not_called()
        self.prove_publication.assert_not_called()

    def test_wrong_public_readback_does_not_report_a_successful_rollback(self):
        db = Database(self.release, (True,))
        self.public_main.return_value = self.rollback
        self.prove_publication.return_value["session"]["fingerprint"] = self.fingerprint
        self.assertEqual(publish_rollback(db, *self.inputs, apply=True), "rollback_pending_readback")
        self.push_exact_commit.assert_not_called()

    def test_transport_uncertainty_does_not_repeat_a_push(self):
        db = Database(self.release, (True,))
        self.push_exact_commit.return_value = False
        self.assertEqual(publish_rollback(db, *self.inputs, apply=True), "rollback_push_unconfirmed")
        self.push_exact_commit.assert_called_once()
        self.prove_publication.assert_not_called()


class RollbackPublishGitTests(TestCase):
    def test_prepares_and_pushes_one_language_then_checks_the_restored_default(self):
        with TemporaryDirectory() as scratch:
            repository = Path(scratch) / "checkout"
            public = Path(scratch) / "public"
            repository.mkdir()
            public.mkdir()
            git, _, baseline = init_manifest_checkout(repository)
            check_output(["git", "-C", str(public), "init", "-q", "--bare", "--initial-branch=main", "--template="])
            git("remote", "add", "origin", public.as_uri())
            git("add", "--", PUBLIC_MANIFEST_PATH)
            git("commit", "-qm", "Preserve both defaults")
            base = git("rev-parse", "HEAD")
            original, version = write_draft(repository, base, "ko", "fixture-ko")
            parent, english_version = write_draft(repository, original, "en", "fixture-en")
            git("push", "origin", f"{parent}:{REF}")

            def head():
                return check_output(["git", "-C", str(public), "rev-parse", REF]).decode("ascii").strip()

            fingerprint = "v1-" + "1" * 64
            base_fingerprint = "v1-" + "2" * 64
            bind = ("published", "ko", "fixture-ko", version, fingerprint, base, original)
            round_id = UUID(int=2)
            db = Database((*bind, base_fingerprint), (True,))
            with ExitStack() as stack:
                stack.enter_context(patch("tuning.quality_publish.PUBLIC_REMOTE", public.as_uri()))
                for module in ("rollback_draft", "rollback_publish", "publication_proof"):
                    stack.enter_context(patch(f"tuning.{module}.public_main", side_effect=head))
                live = stack.enter_context(patch("tuning.publication_proof.verify_published"))
                draft = prepare_rollback(Database(bind), round_id, repository)
                self.assertEqual(draft["status"], "rollback_drafted")
                rollback = draft["commit"]

                def check_public_session(language, old_version, old_fingerprint, *, expected_selection):
                    self.assertEqual(head(), rollback)
                    self.assertIn("fence_bound_rollback", db.calls[-1][0])
                    self.assertEqual((language, old_version, old_fingerprint), ("ko", "fixture-ko", base_fingerprint))
                    self.assertEqual(expected_selection, baseline["defaults"]["ko"])
                    return {"language": language, "version": old_version, "fingerprint": old_fingerprint,
                            "source": "default", "new_session_verified": True}

                live.side_effect = check_public_session
                self.assertEqual(publish_rollback(db, round_id, repository, rollback, apply=True), "rolled_back")
            self.assertEqual(head(), rollback)
            result = json.loads(git("show", f"{rollback}:{PUBLIC_MANIFEST_PATH}"))
            self.assertEqual(result["defaults"]["en"]["version"], english_version)
            self.assertEqual(git("rev-parse", "HEAD"), base)
