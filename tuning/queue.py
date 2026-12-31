"""A persistent, synthetic-only rehearsal of the feedback queue."""
import argparse
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

RETENTION_SECONDS = 14 * 24 * 60 * 60
DEFAULT_LEASE_SECONDS = 15 * 60


def fixture_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"fixture-[a-zA-Z0-9_-]{1,56}", value):
        raise ValueError("Only synthetic fixture IDs and versions can enter this queue.")
    return value


def cohort(language, version):
    if language not in ("ko", "en"):
        raise ValueError("Unsupported game language.")
    return language, fixture_id(version)


class Queue:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS leases (
                    id TEXT PRIMARY KEY, language TEXT NOT NULL, base_version TEXT NOT NULL,
                    expires_at REAL NOT NULL, state TEXT NOT NULL, activated_version TEXT
                );
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY, language TEXT NOT NULL, base_version TEXT NOT NULL,
                    received_at REAL NOT NULL, expires_at REAL NOT NULL,
                    state TEXT NOT NULL, lease_id TEXT REFERENCES leases(id)
                );
                CREATE INDEX IF NOT EXISTS pending_by_cohort
                    ON batches(language,base_version,state,lease_id,received_at);
                CREATE TABLE IF NOT EXISTS prompt_versions (
                    language TEXT NOT NULL, version TEXT NOT NULL, prompt_json TEXT NOT NULL,
                    digest TEXT NOT NULL, PRIMARY KEY(language,version)
                );
                CREATE TABLE IF NOT EXISTS current_defaults (
                    language TEXT PRIMARY KEY, version TEXT NOT NULL, publication_lease TEXT REFERENCES leases(id),
                    FOREIGN KEY(language,version) REFERENCES prompt_versions(language,version)
                );
                CREATE TABLE IF NOT EXISTS candidates (
                    lease_id TEXT PRIMARY KEY REFERENCES leases(id), language TEXT NOT NULL, version TEXT NOT NULL,
                    FOREIGN KEY(language,version) REFERENCES prompt_versions(language,version)
                );
                CREATE TABLE IF NOT EXISTS synthetic_sessions (
                    id TEXT PRIMARY KEY, language TEXT NOT NULL, version TEXT NOT NULL,
                    prompt_json TEXT NOT NULL, digest TEXT NOT NULL, publication_lease TEXT REFERENCES leases(id),
                    FOREIGN KEY(language,version) REFERENCES prompt_versions(language,version)
                );
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            db.execute("UPDATE batches SET state='expired' WHERE state='pending' AND expires_at<=?", (now,))
            db.execute("""
                UPDATE leases SET state='expired' WHERE
                    (state='active' AND expires_at<=?) OR
                    (state IN ('active','published') AND id IN (SELECT lease_id FROM batches WHERE state='expired'))
            """, (now,))
            self._restore_inactive_rounds(db)
            yield db, now

    @staticmethod
    def _restore_inactive_rounds(db):
        db.execute("""
            UPDATE current_defaults SET version=(
                SELECT base_version FROM leases WHERE id=current_defaults.publication_lease
            ), publication_lease=NULL
            WHERE publication_lease IN (SELECT id FROM leases WHERE state IN ('expired','revoked','released'))
        """)
        db.execute("""
            UPDATE batches SET lease_id=NULL WHERE state='pending' AND
                lease_id IN (SELECT id FROM leases WHERE state IN ('expired','revoked','released'))
        """)

    def enqueue(self, batch_id, language, base_version):
        batch_id = fixture_id(batch_id)
        key = cohort(language, base_version)
        with self._transaction() as (db, now):
            existing = db.execute("SELECT language,base_version FROM batches WHERE id=?", (batch_id,)).fetchone()
            if existing:
                if existing != key:
                    raise ValueError("A submitted batch ID is already bound to another cohort.")
                return False
            db.execute("INSERT INTO batches VALUES (?,?,?,?,?,'pending',NULL)",
                       (batch_id, *key, now, now + RETENTION_SECONDS))
            return True

    def lease(self, language, base_version, limit=10, seconds=DEFAULT_LEASE_SECONDS):
        key = cohort(language, base_version)
        if type(limit) is not int or not 1 <= limit <= 100 or type(seconds) is not int or not 1 <= seconds <= 3600:
            raise ValueError("Invalid batch limit or lease duration.")
        with self._transaction() as (db, now):
            if db.execute("SELECT 1 FROM leases WHERE state IN ('active','published') LIMIT 1").fetchone():
                return None
            batches = [row[0] for row in db.execute("""
                SELECT id FROM batches
                WHERE language=? AND base_version=? AND state='pending' AND lease_id IS NULL
                ORDER BY received_at,id LIMIT ?
            """, (*key, limit))]
            if not batches:
                return None
            lease_id = uuid4().hex
            db.execute("INSERT INTO leases VALUES (?,?,?,?,'active',NULL)", (lease_id, *key, now + seconds))
            db.executemany("UPDATE batches SET lease_id=? WHERE id=?", ((lease_id, batch) for batch in batches))
            return {"lease_id": lease_id, "batch_ids": batches}

    def release(self, lease_id):
        with self._transaction() as (db, _):
            changed = db.execute(
                "UPDATE leases SET state='released' WHERE id=? AND state IN ('active','published')", (lease_id,)
            ).rowcount
            if changed:
                self._restore_inactive_rounds(db)
            return changed == 1

    def revoke(self, batch_id):
        batch_id = fixture_id(batch_id)
        with self._transaction() as (db, _):
            row = db.execute("SELECT lease_id FROM batches WHERE id=? AND state='pending'", (batch_id,)).fetchone()
            if row is None:
                return False
            db.execute("UPDATE batches SET state='revoked' WHERE id=?", (batch_id,))
            if row[0] is not None:
                db.execute("UPDATE leases SET state='revoked' WHERE id=? AND state IN ('active','published')", row)
                self._restore_inactive_rounds(db)
            return True

    def status(self):
        with self._transaction() as (db, _):
            db.row_factory = sqlite3.Row
            batches = db.execute("SELECT id,language,base_version,state,lease_id FROM batches ORDER BY received_at,id")
            return [dict(row) for row in batches]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("batch_id")
    lease = commands.add_parser("lease")
    for command in (enqueue, lease):
        command.add_argument("language", choices=("ko", "en"))
        command.add_argument("base_version")
    lease.add_argument("--limit", type=int, default=10)
    commands.add_parser("release").add_argument("lease_id")
    commands.add_parser("revoke").add_argument("batch_id")
    commands.add_parser("status")
    args = vars(parser.parse_args())
    queue = Queue(args.pop("db"))
    operation = args.pop("command")
    print(json.dumps(getattr(queue, operation)(**args), sort_keys=True))


if __name__ == "__main__":
    main()
