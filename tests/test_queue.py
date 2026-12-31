import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tuning.queue import Queue, RETENTION_SECONDS


class QueueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "queue.sqlite3"
        self.now = 1000
        self.queue = self.open_queue()

    def open_queue(self):
        return Queue(self.db, lambda: self.now)

    def add(self, *ids, language="ko"):
        for batch_id in ids:
            self.queue.enqueue(batch_id, language, "fixture-v12")

    def states(self):
        return {row["id"]: row["state"] for row in self.queue.status()}

    def test_a_reopened_queue_preserves_the_frozen_batch_set(self):
        self.add("fixture-a", "fixture-b")
        self.add("fixture-english", language="en")
        lease = self.queue.lease("ko", "fixture-v12")
        self.assertEqual(lease["batch_ids"], ["fixture-a", "fixture-b"])
        self.now += 1
        self.add("fixture-late")
        self.queue = self.open_queue()
        rows = {row["id"]: row["lease_id"] for row in self.queue.status()}
        self.assertEqual(rows, {"fixture-a": lease["lease_id"], "fixture-b": lease["lease_id"],
                                "fixture-english": None, "fixture-late": None})
        self.assertTrue(self.queue.release(lease["lease_id"]))
        self.assertTrue(all(state == "pending" for state in self.states().values()))
        self.assertFalse(self.queue.enqueue("fixture-a", "ko", "fixture-v12"))

    def test_release_and_worker_timeout_preserve_batches(self):
        self.add("fixture-a")
        first = self.queue.lease("ko", "fixture-v12", seconds=10)
        self.assertIsNone(self.open_queue().lease("ko", "fixture-v12"))
        self.now += 10
        self.assertFalse(self.queue.release(first["lease_id"]))
        retry = self.open_queue().lease("ko", "fixture-v12")
        self.assertEqual(retry["batch_ids"], ["fixture-a"])
        self.assertNotEqual(retry["lease_id"], first["lease_id"])
        self.assertTrue(self.queue.release(retry["lease_id"]))
        self.assertEqual(self.states(), {"fixture-a": "pending"})

    def test_revoking_one_batch_invalidates_its_whole_lease(self):
        self.add("fixture-a", "fixture-b")
        lease = self.queue.lease("ko", "fixture-v12")
        self.assertTrue(self.queue.revoke("fixture-a"))
        self.assertFalse(self.queue.release(lease["lease_id"]))
        self.assertFalse(self.queue.revoke("fixture-a"))
        self.assertEqual(self.queue.lease("ko", "fixture-v12")["batch_ids"], ["fixture-b"])

    def test_retention_expiry_and_duplicate_submission_do_not_restore_a_batch(self):
        self.add("fixture-a")
        self.now += RETENTION_SECONDS - 1
        self.add("fixture-b")
        lease = self.queue.lease("ko", "fixture-v12")
        self.now += 1
        self.assertFalse(self.queue.release(lease["lease_id"]))
        self.assertEqual(self.states(), {"fixture-a": "expired", "fixture-b": "pending"})
        self.assertFalse(self.queue.enqueue("fixture-a", "ko", "fixture-v12"))
        self.assertEqual(self.queue.lease("ko", "fixture-v12")["batch_ids"], ["fixture-b"])

    def test_two_workers_cannot_lease_at_the_same_time(self):
        self.add("fixture-ko")
        self.add("fixture-en", language="en")
        workers = [(self.open_queue(), "ko"), (self.open_queue(), "en")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda item: item[0].lease(item[1], "fixture-v12"), workers))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_queue_rejects_non_fixture_inputs_and_cohort_rebinding(self):
        with self.assertRaisesRegex(ValueError, "synthetic"):
            self.queue.enqueue("real-session", "ko", "fixture-v12")
        self.add("fixture-a")
        with self.assertRaisesRegex(ValueError, "another cohort"):
            self.queue.enqueue("fixture-a", "en", "fixture-v12")


if __name__ == "__main__":
    unittest.main()
