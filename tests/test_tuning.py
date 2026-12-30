import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tuning.__main__ import read_small_json, run_cycle
from tuning.budget import BudgetDenied, FreeModel, Ledger
from tuning.rules import FIELD, MAX_FILE_BYTES, propose, validate_candidate, validate_logs

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures/logs.json"
BASELINE = ROOT / "fixtures/defaults.ko.json"


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.sqlite3"
        self.now = datetime(2026, 1, 1, 0, tzinfo=timezone.utc)
        self.approved = (
            FreeModel("fixture-a", "mock", (100, 100000, 10000, 10000000), "fixture-day", True),
            FreeModel("fixture-b", "mock", (100, 100000, 10000, 10000000), "fixture-day", True),
        )
        self.ledger = Ledger(self.path, self.approved, lambda: self.now)

    def reserve(self, rid, supplier="fixture-a"):
        self.ledger.reserve_model(rid, supplier, "mock", 2500, 500)

    def complete(self, rid, supplier="fixture-a"):
        self.reserve(rid, supplier)
        self.ledger.settle_model(rid)

    def test_unverified_model_and_request_size_are_denied(self):
        with self.assertRaisesRegex(BudgetDenied, "free_model_not_verified"):
            self.reserve("paid", "unapproved")
        with self.assertRaisesRegex(BudgetDenied, "request_token_limit"):
            self.ledger.reserve_model("oversize", "fixture-a", "mock", 2501, 500)

    def test_supplier_headroom_stops_before_lower_limit(self):
        narrow = FreeModel("narrow", "mock", (100, 2000, 100, 10000), "fixture-day", True)
        ledger = Ledger(self.path, (narrow,), lambda: self.now)
        with self.assertRaisesRegex(BudgetDenied, "supplier_minute_limit"):
            ledger.reserve_model("too-large", "narrow", "mock", 1600, 1)
        ledger.reserve_model("just-fits", "narrow", "mock", 1100, 500)

    def test_rolling_minute_and_switching_provider_share_global_counters(self):
        self.complete("1")
        self.complete("2", "fixture-b")
        with self.assertRaisesRegex(BudgetDenied, "minute_limit"):
            self.reserve("3")
        self.now += timedelta(seconds=61)
        self.reserve("3")

    def test_daily_budget_applies_to_all_providers_and_resets(self):
        for i in range(12):
            self.complete(str(i), "fixture-b" if i % 2 else "fixture-a")
            self.now += timedelta(minutes=1)
        with self.assertRaisesRegex(BudgetDenied, "daily_limit"):
            self.reserve("over", "fixture-b")
        self.now += timedelta(days=1)
        self.reserve("next-day")

    def test_monthly_budget_survives_new_process_and_resets(self):
        for day in range(20):
            for minute in range(12):
                self.complete(f"{day}-{minute}")
                self.now += timedelta(minutes=1)
            self.now += timedelta(days=1)
        self.ledger = Ledger(self.path, self.approved, lambda: self.now)
        with self.assertRaisesRegex(BudgetDenied, "monthly_limit"):
            self.reserve("over", "fixture-b")
        self.now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        self.reserve("next-month")

    def test_atomic_admission_under_concurrency(self):
        def attempt(rid):
            try:
                self.reserve(rid)
                return "allowed"
            except BudgetDenied as denial:
                return str(denial)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ("a", "b")))
        self.assertCountEqual(results, ["allowed", "concurrency_limit"])

    def test_missing_usage_is_charged_against_next_request(self):
        narrow = FreeModel("narrow", "mock", (100, 5000, 100, 10000), "fixture-day", True)
        ledger = Ledger(self.path, (narrow,), lambda: self.now)
        ledger.reserve_model("one", "narrow", "mock", 2500, 500)
        ledger.settle_model("one")
        with self.assertRaisesRegex(BudgetDenied, "supplier_minute_limit"):
            ledger.reserve_model("two", "narrow", "mock", 1500, 500)
        with self.assertRaisesRegex(BudgetDenied, "duplicate_reservation"):
            ledger.reserve_model("one", "narrow", "mock", 10, 10)

    def test_runner_day_and_month_limits(self):
        for day in range(30):
            self.ledger.reserve_runner(f"ci-{day}", 720)
            with self.assertRaisesRegex(BudgetDenied, "runner_daily_limit"):
                self.ledger.reserve_runner(f"ci-extra-{day}", 1)
            self.now += timedelta(days=1)
        with self.assertRaisesRegex(BudgetDenied, "runner_monthly_limit"):
            self.ledger.reserve_runner("ci-over-month", 1)


class CycleTests(unittest.TestCase):
    def setUp(self):
        self.data = read_small_json(FIXTURE)
        self.baseline = read_small_json(BASELINE)
        self.games = validate_logs(self.data)

    def test_claim_before_record_and_valid_claim_do_not_pollute_candidate(self):
        candidate, affected = propose(self.games, self.baseline, "ko")
        self.assertEqual(affected, 2)
        self.assertEqual(candidate["evidence"], [
            {"game_id": "fixture-01", "event_seq": 2},
            {"game_id": "fixture-02", "event_seq": 2},
        ])

    def test_candidate_cannot_rewrite_another_field(self):
        candidate, _ = propose(self.games, self.baseline, "ko")
        candidate["field"] = "protected_rules"
        with self.assertRaises(ValueError):
            validate_candidate(candidate, self.baseline, "ko", self.games)

    def test_rule_is_not_appended_twice(self):
        candidate, _ = propose(self.games, self.baseline, "ko")
        patched = validate_candidate(candidate, self.baseline, "ko", self.games)
        self.assertIn(self.baseline[FIELD], patched[FIELD])
        self.assertIsNone(propose(self.games, patched, "ko")[0])

    def test_non_synthetic_and_low_sample_fail_closed(self):
        self.assertIsNone(propose(self.games[:1], self.baseline, "ko")[0])
        self.data["synthetic"] = False
        with self.assertRaises(ValueError):
            validate_logs(self.data)

    def test_oversize_and_duplicate_json_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder) / "bad.json"
            f.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "64 KiB"):
                read_small_json(f)
            f.write_bytes(b'{"key":1,"key":2}')
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read_small_json(f)

    def test_synthetic_cycle_writes_candidate_and_never_marks_release(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            run_cycle(FIXTURE, BASELINE, "ko", out)
            report = read_small_json(out / "report.json")
            self.assertEqual(report["external_model_calls"], 0)
            self.assertEqual(report["queue_state"], "pending_activation")
            self.assertFalse(report["published"])
            self.assertEqual(report["quality_evaluation"], "not_measured")


if __name__ == "__main__":
    unittest.main()
