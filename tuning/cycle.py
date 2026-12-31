"""Run the feedback loop against persisted synthetic game defaults and sessions."""
import argparse
import hashlib
import json
from pathlib import Path

from .__main__ import evaluate_cycle, read_small_json, write_json
from .queue import Queue, cohort, fixture_id
from .rules import FIELD, validate_logs


def _prompt_data(prompt, language):
    if (not isinstance(prompt, dict) or set(prompt) != {"language", FIELD, "protected_rules"}
            or prompt["language"] != language
            or any(not isinstance(value, str) or not value.strip() for value in prompt.values())):
        raise ValueError("Invalid synthetic prompt pack.")
    encoded = json.dumps(prompt, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _default(db, language):
    return db.execute("""
        SELECT defaults.version, versions.prompt_json, versions.digest, defaults.publication_lease
        FROM current_defaults AS defaults
        JOIN prompt_versions AS versions USING(language,version)
        WHERE defaults.language=?
    """, (language,)).fetchone()


class FeedbackCycle(Queue):
    def seed(self, language, base_version, baseline):
        key = cohort(language, base_version)
        prompt = _prompt_data(baseline, language)
        with self._transaction() as (db, _):
            current = _default(db, language)
            if current:
                if current[:3] != (base_version, *prompt):
                    raise ValueError("The existing game default cannot be replaced by seed.")
                return False
            db.execute("INSERT INTO prompt_versions VALUES (?,?,?,?)", (*key, *prompt))
            db.execute("INSERT INTO current_defaults VALUES (?,?,NULL)", key)
            return True

    def prepare(self, language, fixture, out, limit=10, scorecard=None):
        games = {game["id"]: game for game in validate_logs(read_small_json(fixture))}
        with self._transaction() as (db, _):
            current = _default(db, language)
        if current is None:
            raise ValueError("Seed the synthetic game default before evaluating.")
        base_version, baseline_json, _, _ = current
        lease = self.lease(language, base_version, limit=limit)
        if lease is None:
            return {"status": "no_lease"}

        lease_id = lease["lease_id"]
        try:
            if any(batch not in games or games[batch]["language"] != language for batch in lease["batch_ids"]):
                raise ValueError("A leased batch is absent from the matching synthetic input.")
            selected = [games[batch] for batch in lease["batch_ids"]]
            if scorecard is not None:
                latest = scorecard["rounds"]["current"]
                if (latest["cohort"]["default_prompt_version"] != base_version or
                        {game["game_id"] for game in latest["games"]} != set(lease["batch_ids"])):
                    raise ValueError("Score evidence does not match the leased games and baseline.")
            report, patched = evaluate_cycle(
                selected, json.loads(baseline_json), language, out, scorecard, require_candidate=False,
            )
            result = {**lease, "base_version": base_version, "status": report["status"]}
            if patched is None:
                self.release(lease_id)
            else:
                result["candidate_version"] = self._register(lease_id, language, base_version, patched)
            write_json(out / "cycle.json", result)
            return result
        except Exception:
            self.release(lease_id)
            raise

    def _register(self, lease_id, language, base_version, patched):
        prompt = _prompt_data(patched, language)
        version = f"fixture-prompt-{prompt[1][:24]}"
        with self._transaction() as (db, _):
            lease = db.execute("SELECT state FROM leases WHERE id=?", (lease_id,)).fetchone()
            current = _default(db, language)
            if lease != ("active",) or current is None or current[0] != base_version:
                raise ValueError("The active baseline or lease changed during evaluation.")
            if current[2] == prompt[1]:
                raise ValueError("The candidate does not change the active prompt.")
            db.execute("INSERT OR IGNORE INTO prompt_versions VALUES (?,?,?,?)", (language, version, *prompt))
            stored = db.execute(
                "SELECT prompt_json,digest FROM prompt_versions WHERE language=? AND version=?", (language, version)
            ).fetchone()
            if stored != prompt:
                raise ValueError("The candidate version is already bound to another prompt.")
            db.execute("INSERT INTO candidates VALUES (?,?,?)", (lease_id, language, version))
            return version

    def publish(self, lease_id):
        with self._transaction() as (db, _):
            row = db.execute("""
                SELECT leases.state, leases.language, leases.base_version, candidates.version
                FROM leases JOIN candidates ON candidates.lease_id=leases.id WHERE leases.id=?
            """, (lease_id,)).fetchone()
            if row is None:
                return False
            state, language, base_version, candidate = row
            current = _default(db, language)
            if state == "published":
                return current is not None and current[0] == candidate and current[3] == lease_id
            if state != "active" or current is None or current[0] != base_version:
                return False
            db.execute("UPDATE current_defaults SET version=?,publication_lease=? WHERE language=?",
                       (candidate, lease_id, language))
            db.execute("UPDATE leases SET state='published' WHERE id=?", (lease_id,))
            return True

    def start_game(self, game_id, language):
        """Open or reopen a synthetic session with the actual resolved prompt pack."""
        fixture_id(game_id)
        with self._transaction() as (db, _):
            session = db.execute("""
                SELECT language,version,prompt_json,digest,publication_lease
                FROM synthetic_sessions WHERE id=?
            """, (game_id,)).fetchone()
            if session is None:
                current = _default(db, language)
                if current is None:
                    raise ValueError("There is no default for the requested game language.")
                session = (language, *current)
                db.execute("INSERT INTO synthetic_sessions VALUES (?,?,?,?,?,?)", (game_id, *session))
            if session[0] != language:
                raise ValueError("This game ID already belongs to a different language.")
            return {"game_id": game_id, "language": language, "version": session[1],
                    "prompts": json.loads(session[2]), "digest": session[3]}

    def confirm(self, lease_id, game_id):
        """Clear only after a persisted new game proves the published candidate was loaded."""
        fixture_id(game_id)
        with self._transaction() as (db, _):
            candidate = db.execute("""
                SELECT leases.state,candidates.language,candidates.version,versions.prompt_json,versions.digest
                FROM candidates JOIN leases ON leases.id=candidates.lease_id
                JOIN prompt_versions AS versions ON versions.language=candidates.language
                    AND versions.version=candidates.version
                WHERE candidates.lease_id=?
            """, (lease_id,)).fetchone()
            if candidate is None or candidate[0] not in ("published", "activated"):
                return False
            state, language, *pack = candidate
            session = db.execute("""
                SELECT language,version,prompt_json,digest,publication_lease
                FROM synthetic_sessions WHERE id=?
            """, (game_id,)).fetchone()
            if session != (language, *pack, lease_id):
                return False
            if state == "activated":
                return True
            if _default(db, language) != (*pack, lease_id):
                return False
            consumed = db.execute(
                "UPDATE batches SET state='consumed' WHERE lease_id=? AND state='pending'", (lease_id,)
            ).rowcount
            if not consumed:
                return False
            db.execute("UPDATE leases SET state='activated', activated_version=? WHERE id=?", (pack[0], lease_id))
            return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="operation", required=True)
    seed = commands.add_parser("seed")
    seed.add_argument("language")
    seed.add_argument("base_version")
    seed.add_argument("baseline", type=Path)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("language")
    prepare.add_argument("fixture", type=Path)
    prepare.add_argument("out", type=Path)
    prepare.add_argument("--limit", type=int, default=10)
    prepare.add_argument("--scorecard", type=Path)
    publish = commands.add_parser("publish")
    publish.add_argument("lease_id")
    game = commands.add_parser("start-game")
    game.add_argument("game_id")
    game.add_argument("language")
    confirm = commands.add_parser("confirm")
    confirm.add_argument("lease_id")
    confirm.add_argument("game_id")
    args = vars(parser.parse_args())
    cycle = FeedbackCycle(args.pop("db"))
    operation = args.pop("operation").replace("-", "_")
    for key in ("baseline", "scorecard"):
        if args.get(key) is not None:
            args[key] = read_small_json(args[key])
    print(json.dumps(getattr(cycle, operation)(**args), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
