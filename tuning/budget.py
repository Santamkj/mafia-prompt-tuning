"""Shared quota ledger. Model I/O belongs to a separate adapter."""
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone

SUPPLIER_CEILINGS = (2, 6000, 12, 36000)
MAX_INPUT = 2500
MAX_OUTPUT = 500
MODEL_DAILY = (12, 36000)
MODEL_MONTHLY = (240, 720000)
RUNNER_DAILY_SECONDS = 12 * 60
RUNNER_MONTHLY_SECONDS = 360 * 60


class BudgetDenied(Exception):
    """No operation may start when the ledger raises this exception."""


@dataclass(frozen=True)
class FreeModel:
    supplier: str
    model: str
    ceilings: tuple  # RPM, combined TPM, RPD, combined TPD
    reset_day: str
    free_verified: bool = False


class Ledger:
    def __init__(self, path, approved_models=(), clock=None):
        self.path = path
        self.models = {(m.supplier, m.model): m for m in approved_models}
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reservations (
                    id TEXT PRIMARY KEY, resource TEXT NOT NULL,
                    timestamp REAL NOT NULL, day TEXT NOT NULL, month TEXT NOT NULL,
                    supplier TEXT NOT NULL, model TEXT NOT NULL, supplier_day TEXT NOT NULL,
                    units INTEGER NOT NULL, open INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS window_by_resource
                    ON reservations(resource, timestamp);
                CREATE INDEX IF NOT EXISTS day_by_resource ON reservations(resource, day);
                CREATE INDEX IF NOT EXISTS month_by_resource ON reservations(resource, month);
            """)

    @staticmethod
    def _usage(db, resource, conditions, *args):
        return db.execute(
            "SELECT COUNT(*), COALESCE(SUM(units), 0) FROM reservations WHERE resource=? AND "
            + conditions, (resource, *args),
        ).fetchone()

    @staticmethod
    def _enforce(used, proposed, limit, window):
        if any(a + b > cap for a, b, cap in zip(used, proposed, limit)):
            raise BudgetDenied(window)

    def reserve_model(self, request_id, supplier, model, input_tokens, output_tokens):
        profile = self.models.get((supplier, model))
        if profile is None or not profile.free_verified:
            raise BudgetDenied("free_model_not_verified")
        if (len(profile.ceilings) != 4 or any(type(v) is not int or v <= 0 for v in profile.ceilings)
                or not profile.reset_day):
            raise BudgetDenied("supplier_limits_unavailable")
        if (type(input_tokens) is not int or type(output_tokens) is not int
                or not 1 <= input_tokens <= MAX_INPUT or not 1 <= output_tokens <= MAX_OUTPUT):
            raise BudgetDenied("request_token_limit")
        self._reserve(request_id, "model", input_tokens + output_tokens, profile)

    def reserve_runner(self, request_id, seconds):
        if type(seconds) is not int or not 1 <= seconds <= RUNNER_DAILY_SECONDS:
            raise BudgetDenied("runner_request_limit")
        self._reserve(request_id, "runner", seconds, None)

    def _reserve(self, request_id, resource, units, profile):
        now = self.clock().astimezone(timezone.utc)
        day, month, timestamp = now.date().isoformat(), now.strftime("%Y-%m"), now.timestamp()
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM reservations WHERE id=?", (request_id,)).fetchone():
                raise BudgetDenied("duplicate_reservation")
            if resource == "model":
                if db.execute("SELECT 1 FROM reservations WHERE resource='model' AND open=1 LIMIT 1").fetchone():
                    raise BudgetDenied("concurrency_limit")
                proposed = (1, units)
                minute = self._usage(db, resource, "timestamp>?", timestamp - 60)
                self._enforce(minute, proposed, SUPPLIER_CEILINGS[:2], "minute_limit")
                self._enforce(self._usage(db, resource, "day=?", day),
                              proposed, MODEL_DAILY, "daily_limit")
                self._enforce(self._usage(db, resource, "month=?", month),
                              proposed, MODEL_MONTHLY, "monthly_limit")
                caps = tuple(value * 4 // 5 for value in profile.ceilings)
                self._enforce(
                    self._usage(db, resource, "timestamp>? AND supplier=? AND model=?",
                                timestamp - 60, profile.supplier, profile.model),
                    proposed, caps[:2], "supplier_minute_limit",
                )
                self._enforce(
                    self._usage(db, resource, "supplier_day=? AND supplier=? AND model=?",
                                profile.reset_day, profile.supplier, profile.model),
                    proposed, caps[2:], "supplier_day_limit",
                )
            else:
                self._enforce(self._usage(db, resource, "day=?", day), (1, units),
                              (float("inf"), RUNNER_DAILY_SECONDS), "runner_daily_limit")
                self._enforce(self._usage(db, resource, "month=?", month), (1, units),
                              (float("inf"), RUNNER_MONTHLY_SECONDS), "runner_monthly_limit")
            db.execute(
                "INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?,?)",
                (request_id, resource, timestamp, day, month,
                 profile.supplier if profile else "", profile.model if profile else "",
                 profile.reset_day if profile else "", units, int(resource == "model")),
            )

    def settle_model(self, request_id, measured_tokens=None):
        """Keep the reservation on timeout, cancellation after sending or unknown usage."""
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT units, open FROM reservations WHERE id=? AND resource='model'",
                             (request_id,)).fetchone()
            if not row or not row[1]:
                raise BudgetDenied("reservation_not_open")
            if measured_tokens is not None and (type(measured_tokens) is not int or measured_tokens < 0):
                raise BudgetDenied("invalid_usage")
            units = row[0] if measured_tokens is None else measured_tokens
            db.execute("UPDATE reservations SET units=?, open=0 WHERE id=?", (units, request_id))
