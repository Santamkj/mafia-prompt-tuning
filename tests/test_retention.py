from unittest import TestCase
from unittest.mock import patch

from test_round_activation import Database
from tuning.retention import main, sweep_queue


class QueueRetentionTests(TestCase):
    def test_only_invokes_the_retention_function_and_returns_aggregate_status(self):
        for status in ("swept", "busy"):
            db = Database((status,))
            self.assertEqual(sweep_queue(db), status)
            self.assertEqual(db.calls, [("SELECT mafia_queue.run_queue_retention()", ())])

    def test_no_database_is_contacted_from_public_ci_or_without_a_maintenance_connection(self):
        with patch("sys.argv", ["retention"]):
            with patch("tuning.local_quality.os.getenv", return_value="true"), self.assertRaisesRegex(
                SystemExit, "ValueError"
            ):
                main()
            with patch("tuning.retention.os.getenv", side_effect=lambda *args: args[1] if len(args) > 1 else None):
                with self.assertRaisesRegex(SystemExit, "not configured"):
                    main()
