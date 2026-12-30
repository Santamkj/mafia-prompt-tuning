"""Generate one narrow prompt edit from repeated, evidence-backed game events."""
from collections import defaultdict

FIELD = "dialogue_instructions"
RULE = "verify_own_vote"
CLAUSES = {
    "ko": "내 투표를 말할 때는 해당 일차의 실제 투표 기록을 확인한다. 기록이 없으면 기억이 확실하지 않다고 말한다.",
    "en": "Before stating how you voted, check your recorded vote for that day. If no record is available, say you are unsure.",
}
MAX_FILE_BYTES = 64 * 1024
MIN_AFFECTED_GAMES = 2


def validate_logs(data):
    if not isinstance(data, dict) or set(data) != {"synthetic", "games"} or data["synthetic"] is not True:
        raise ValueError("Only synthetic fixtures are accepted in this pilot.")
    games = data["games"]
    if not isinstance(games, list) or not 1 <= len(games) <= 16:
        raise ValueError("Expect one to sixteen synthetic games.")
    ids = set()
    for game in games:
        if not isinstance(game, dict) or set(game) != {"id", "language", "events"}:
            raise ValueError("Invalid game shape.")
        gid = game["id"]
        if not isinstance(gid, str) or not gid.startswith("fixture-") or gid in ids:
            raise ValueError("Invalid or duplicate synthetic game id.")
        ids.add(gid)
        if not isinstance(game["language"], str) or game["language"] not in CLAUSES:
            raise ValueError("Unsupported language.")
        events = game["events"]
        if not isinstance(events, list) or len(events) > 500:
            raise ValueError("Too many events.")
        previous = 0
        for event in events:
            if not isinstance(event, dict) or set(event) != {"seq", "kind", "day", "actor", "target"}:
                raise ValueError("Invalid event shape.")
            seq, day = event["seq"], event["day"]
            if (type(seq) is not int or seq <= previous or type(day) is not int or day < 1
                    or event["kind"] not in ("vote_recorded", "own_vote_claim")
                    or any(not isinstance(event[key], str) or not 1 <= len(event[key]) <= 40
                           for key in ("actor", "target"))):
                raise ValueError("Invalid event values.")
            previous = seq
    return games


def find_mismatches(games, language):
    findings = defaultdict(list)
    for game in games:
        if game["language"] != language:
            continue
        votes = {}
        for event in game["events"]:
            key = (event["day"], event["actor"])
            if event["kind"] == "vote_recorded":
                if key in votes:
                    raise ValueError("Ambiguous vote records.")
                votes[key] = event["target"]
            elif key in votes and event["target"] != votes[key]:
                findings[game["id"]].append(event["seq"])
    return findings


def propose(games, baseline, language):
    findings = find_mismatches(games, language)
    if len(findings) < MIN_AFFECTED_GAMES or CLAUSES[language] in baseline[FIELD]:
        return None, len(findings)
    return {
        "rule": RULE, "language": language, "field": FIELD,
        "replacement": baseline[FIELD].rstrip() + "\n" + CLAUSES[language],
        "evidence": [{"game_id": gid, "event_seq": seq} for gid in sorted(findings)
                     for seq in findings[gid]],
    }, len(findings)


def validate_candidate(candidate, baseline, language, games):
    if not isinstance(candidate, dict) or set(candidate) != {
            "rule", "language", "field", "replacement", "evidence"}:
        raise ValueError("Unexpected candidate fields.")
    expected, _ = propose(games, baseline, language)
    if candidate != expected or len(candidate["replacement"].encode("utf-8")) > 4096:
        raise ValueError("Candidate exceeds the approved rule or field.")
    return {**baseline, FIELD: candidate["replacement"]}
