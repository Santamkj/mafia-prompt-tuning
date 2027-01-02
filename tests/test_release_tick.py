from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from test_round_activation import Database
from tuning.release_tick import advance_release


class ReleaseTickTests(TestCase):
    def setUp(self):
        self.publisher = Database()
        self.inputs = (UUID(int=1), Path("fixture"))
        self.ready = [("ready", "publisher", "one-database", True),
                      ("ready", "activator", "one-database", True)]
        for name in ("assess_role", "publish_quality_round", "activate_round"):
            patcher = patch("tuning.release_tick." + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.assess_role.side_effect = self.ready
        self.publish_quality_round.return_value = "published_pending_activation"
        self.activate_round.return_value = "cleared"

    def test_dry_run_reads_readiness_and_leaves_queue_and_publication_unchanged(self):
        activator = Database(None)
        self.assertEqual(advance_release(self.publisher, activator, *self.inputs), "published_pending_activation")
        self.publish_quality_round.assert_called_once_with(self.publisher, *self.inputs, apply=False)
        self.activate_round.assert_not_called()

    def test_apply_publishes_then_invokes_the_real_new_game_verifier(self):
        activator = Database(None)
        self.assertEqual(advance_release(self.publisher, activator, *self.inputs, apply=True), "cleared")
        self.publish_quality_round.assert_called_once_with(self.publisher, *self.inputs, apply=True)
        self.activate_round.assert_called_once_with(activator, self.inputs[1], self.inputs[0])

    def test_pending_readback_exits_without_another_publish_or_clear_attempt(self):
        self.activate_round.side_effect = ValueError("The public catalog is still on the previous pack.")
        self.assertEqual(advance_release(self.publisher, Database(None), *self.inputs, apply=True),
                         "waiting_for_public_pack")
        self.publish_quality_round.assert_called_once()
        self.activate_round.assert_called_once()

    def test_bound_release_can_be_confirmed_after_the_other_language_advances(self):
        self.publish_quality_round.return_value = "publishing_branch_changed"
        self.assertEqual(advance_release(self.publisher, Database(("published",)), *self.inputs, apply=True),
                         "cleared")
        self.activate_round.assert_called_once()

    def test_prevents_unsafe_roles_and_stale_retention_before_any_operation(self):
        for second, expected in (
            (("ready", "publisher", "one-database", True), "role_separation_failed"),
            (("ready", "activator", "another-database", True), "role_separation_failed"),
            (("excess_privileges", None, None, False), "roles_not_ready"),
            (("ready", "activator", "one-database", False), "retention_not_current"),
        ):
            with self.subTest(expected=expected):
                self.assess_role.side_effect = (self.ready[0], second)
                db = Database()
                self.assertEqual(advance_release(self.publisher, db, *self.inputs, apply=True), expected)
                self.assertFalse(db.calls)
        self.publish_quality_round.assert_not_called()
        self.activate_round.assert_not_called()

    def test_already_cleared_round_is_never_pushed_again(self):
        self.assertEqual(advance_release(self.publisher, Database(("cleared",)), *self.inputs, apply=True),
                         "already_cleared")
        self.publish_quality_round.assert_not_called()
        self.activate_round.assert_not_called()
