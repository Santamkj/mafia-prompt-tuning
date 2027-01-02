import os
from contextlib import contextmanager
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from tuning.publication_proof import REF, REPOSITORY
from tuning.round_activation import activate_round, main


class Database:
    def __init__(self, *rows):
        self.rows = iter(rows)
        self.calls = []
        self.in_transaction = False

    @contextmanager
    def transaction(self):
        assert not self.in_transaction
        self.in_transaction = True
        try:
            yield
        finally:
            self.in_transaction = False

    def execute(self, sql, args):
        assert self.in_transaction
        self.calls.append((sql, args))
        return self

    def fetchone(self):
        return next(self.rows)


class RoundActivationTests(TestCase):
    round_id = UUID(int=1)
    parent, commit = "a" * 40, "b" * 40
    fingerprint = "v1-" + "c" * 64
    published = ("published", "ko", "fixture-ko", "fixture-ko-vote1", fingerprint, parent, commit)

    def proof(self, **changes):
        return {"operation": "release", "repository": REPOSITORY, "ref": REF, "release_commit": self.commit,
                "base_version": "fixture-ko",
                "session": {"language": "ko", "version": "fixture-ko-vote1", "fingerprint": self.fingerprint,
                            "source": "default", "new_session_verified": True}, **changes}

    @patch("tuning.round_activation.prove_publication")
    def test_same_round_is_confirmed_after_a_new_game_without_holding_the_database_lock(self, verify):
        db = Database(self.published, (True,))
        checkout = Path(".")
        def verified(*args):
            self.assertFalse(db.in_transaction)
            return self.proof()
        verify.side_effect = verified

        self.assertEqual(activate_round(db, checkout, self.round_id), "cleared")
        verify.assert_called_once_with(checkout, self.parent, self.commit, "ko", "fixture-ko-vote1", self.fingerprint)
        self.assertEqual(db.calls, [
            ("SELECT * FROM mafia_queue.read_bound_publication(%s)", (self.round_id,)),
            ("SELECT mafia_queue.confirm_bound_publication(%s, %s, %s, %s, %s)",
             (self.round_id, "ko", "fixture-ko-vote1", self.fingerprint, self.commit)),
        ])

    @patch("tuning.round_activation.prove_publication")
    def test_missing_or_already_cleared_rounds_do_not_probe_a_game(self, verify):
        for row, expected in ((None, "unavailable"), (("cleared", *self.published[1:]), "already_cleared")):
            with self.subTest(expected=expected):
                db = Database(row)
                self.assertEqual(activate_round(db, Path("."), self.round_id), expected)
                self.assertEqual(len(db.calls), 1)
        verify.assert_not_called()

    @patch("tuning.round_activation.prove_publication")
    def test_rollback_wrong_commit_or_wrong_session_can_never_reach_clear(self, verify):
        for invalid in (self.proof(operation="rollback"), self.proof(release_commit=self.parent),
                        self.proof(base_version="other-base"), self.proof(session={"new_session_verified": True})):
            with self.subTest(invalid=invalid):
                db = Database(self.published)
                verify.return_value = invalid
                with self.assertRaisesRegex(ValueError, "approved publication"):
                    activate_round(db, Path("."), self.round_id)
                self.assertEqual(len(db.calls), 1)

    @patch("tuning.round_activation.prove_publication")
    def test_withdrawal_after_the_live_proof_does_not_report_success(self, verify):
        db = Database(self.published, (False,))
        verify.return_value = self.proof()
        self.assertEqual(activate_round(db, Path("."), self.round_id), "unavailable")
        self.assertEqual(len(db.calls), 2)

    @patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "Santamkj/mafia-prompt-tuning"},
                clear=True)
    @patch("sys.argv", ["round_activation", "--repository", "."])
    def test_public_ci_cannot_invoke_private_queue_activation(self):
        with self.assertRaisesRegex(SystemExit, "public synthetic workflow"):
            main()
