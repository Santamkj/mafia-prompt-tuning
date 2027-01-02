from pathlib import Path
from subprocess import check_output
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from test_round_activation import Database
from tuning.quality_publish import PUBLIC_REMOTE, publish_quality_round, push_exact_commit, verify_remote
from tuning.release import PUBLIC_MANIFEST_PATH


class QualityPublisherTests(TestCase):
    parent, commit = "a" * 40, "b" * 40
    fingerprint = "v1-" + "c" * 64
    release = ("leased", "ko", "fixture", fingerprint, "fixture-vote1", "v1-" + "d" * 64, parent, commit)
    bound = ("published", *release[1:])
    proof = {"path": PUBLIC_MANIFEST_PATH, "base_version": "fixture"}
    args = (UUID(int=1), Path("."))

    def test_git_publish_uses_the_exact_old_main_and_changes_only_main(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            working, bare = root / "work", root / "published"
            working.mkdir()
            bare.mkdir()

            def git(cwd, *args):
                return check_output(["git", "-C", str(cwd), *args]).decode("utf-8").strip()

            git(working, "init", "-q", "--initial-branch=main", "--template=")
            git(bare, "init", "-q", "--bare", "--initial-branch=main", "--template=")
            git(working, "config", "user.name", "Fixture")
            git(working, "config", "user.email", "fixture@example.test")
            git(working, "config", "commit.gpgsign", "false")
            git(working, "config", "core.hooksPath", str(root / "no-hooks"))
            for label in ("earlier", "parent", "candidate"):
                git(working, "commit", "--allow-empty", "-qm", label)
            candidate, parent, earlier = git(working, "rev-list", "HEAD").splitlines()
            git(working, "push", bare.as_uri(), f"{earlier}:refs/heads/main", f"{earlier}:refs/heads/untouched")
            with patch("tuning.quality_publish.PUBLIC_REMOTE", bare.as_uri()):
                self.assertFalse(push_exact_commit(working, parent, candidate))
                self.assertEqual(git(bare, "rev-parse", "main"), earlier)
                git(working, "push", bare.as_uri(), f"{parent}:refs/heads/main")
                self.assertTrue(push_exact_commit(working, parent, candidate))
                self.assertEqual(git(bare, "rev-parse", "main"), candidate)
                self.assertEqual(git(bare, "rev-parse", "untouched"), earlier)

    @patch("tuning.quality_publish._git")
    def test_multiple_push_urls_cannot_pass_the_repository_guard(self, git):
        git.side_effect = (PUBLIC_REMOTE.encode(), (PUBLIC_REMOTE + "\nhttps://another.invalid/repo.git").encode())
        with self.assertRaises(ValueError):
            verify_remote(Path("."))

    @patch("tuning.quality_publish.push_exact_commit")
    @patch("tuning.quality_publish.public_main")
    @patch("tuning.quality_publish.verify_commit", return_value=proof)
    @patch("tuning.quality_publish.verify_remote")
    def test_dry_run_and_remote_drift_never_push(self, remote, verify, head, push):
        head.return_value = self.parent
        db = Database(self.release)
        self.assertEqual(publish_quality_round(db, *self.args), "ready")
        self.assertEqual(len(db.calls), 1)
        head.return_value = "f" * 40
        db = Database(self.release)
        self.assertEqual(publish_quality_round(db, *self.args, apply=True), "publishing_branch_changed")
        self.assertEqual(len(db.calls), 1)
        push.assert_not_called()

    @patch("tuning.quality_publish.push_exact_commit")
    @patch("tuning.quality_publish.public_main")
    @patch("tuning.quality_publish.verify_commit", return_value=proof)
    @patch("tuning.quality_publish.verify_remote")
    def test_only_the_fenced_commit_is_pushed_and_never_cleared_here(self, remote, verify, head, push):
        head.side_effect = (self.parent, self.commit)
        db = Database(self.release, (True,), self.bound)

        def push_while_fenced(repo, parent, commit):
            self.assertTrue(db.in_transaction)
            self.assertEqual(parent, self.parent)
            self.assertEqual(commit, self.commit)
            return True

        push.side_effect = push_while_fenced
        self.assertEqual(publish_quality_round(db, *self.args, apply=True), "published_pending_activation")
        self.assertIn("record_bound_publication", db.calls[1][0])
        self.assertEqual(db.calls[2][1], (self.args[0], True))
        self.assertEqual(len(db.calls), 3)

    @patch("tuning.quality_publish.push_exact_commit")
    @patch("tuning.quality_publish.public_main")
    @patch("tuning.quality_publish.verify_commit", return_value=proof)
    @patch("tuning.quality_publish.verify_remote")
    def test_withdrawal_after_binding_prevents_the_push(self, remote, verify, head, push):
        head.return_value = self.parent
        db = Database(self.release, (True,), None)
        self.assertEqual(publish_quality_round(db, *self.args, apply=True), "round_unavailable")
        push.assert_not_called()

    @patch("tuning.quality_publish.push_exact_commit", return_value=False)
    @patch("tuning.quality_publish.public_main")
    @patch("tuning.quality_publish.verify_commit", return_value=proof)
    @patch("tuning.quality_publish.verify_remote")
    def test_ambiguous_transport_does_not_repeat_the_bound_push_if_it_arrived(self, remote, verify, head, push):
        head.side_effect = (self.parent, self.commit, self.commit)
        db = Database(self.bound, self.bound)
        self.assertEqual(publish_quality_round(db, *self.args, apply=True), "published_pending_activation")
        self.assertEqual(publish_quality_round(Database(self.bound), *self.args, apply=True),
                         "published_pending_activation")
        push.assert_called_once()
