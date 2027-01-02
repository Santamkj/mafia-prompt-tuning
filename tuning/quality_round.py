"""Lease only the consented games that supplied a private quality decision."""

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import UUID

from .feedback import MIN_GAMES, evaluate_local_feedback, valid_score
from .local_quality import load_local_rounds, require_local_environment


def quality_samples(rounds, language):
    result = evaluate_local_feedback(rounds, language)
    current = rounds["current"]
    cohort = current["cohort"]
    if cohort["source"] != "default":
        return "experiment_reference_only", cohort, []
    if result["decision"] != "feedback_required":
        return result["reason"], cohort, []

    # Use the same scored-game definition as the feedback comparison. Only
    # these games supplied a rating, so failed and incomplete games stay queued.
    samples = sorted(
        game["game_id"] for game in current["games"]
        if game["complete"] and any(valid_score(item) for item in game["annotation"]["items"])
    )
    if len(samples) != result["rounds"]["current"]["scored_games"] or not MIN_GAMES <= len(samples) <= 12:
        raise ValueError("The scored games do not match the bounded quality cohort.")
    return "eligible", cohort, samples


def lease_quality_round(connection, round_id, cohort, samples):
    with connection.transaction():
        leased = connection.execute(
            "SELECT mafia_queue.lease_quality_round(%s, %s, %s, %s, %s, %s)",
            (round_id, cohort["language"], cohort["default_prompt_version"], cohort["default_fingerprint"],
             cohort["phase"], samples),
        ).fetchone()
    return ({"status": "leased", "games": len(samples)} if leased == (True,)
            else {"status": "hold", "reason": "consented_game_set_unavailable"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", choices=("ko", "en"), required=True)
    for name in ("baseline", "previous", "current"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        require_local_environment()
        rounds = load_local_rounds(args)
        reason, cohort, samples = quality_samples(rounds, args.language)
        if samples:
            round_id = UUID(sys.stdin.readline(64).strip())
            url = os.environ["MAFIA_TUNING_DATABASE_URL"]
            from psycopg import connect
            with connect(url, autocommit=True, sslmode="verify-full", gssencmode="disable", connect_timeout=5,
                         options="-c statement_timeout=8000") as connection:
                result = lease_quality_round(connection, round_id, cohort, samples)
        else:
            result = {"status": "hold", "reason": reason}
    except Exception as error:
        raise SystemExit(f"Private quality round stopped ({type(error).__name__}).") from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
