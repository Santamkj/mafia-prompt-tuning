"""Project one local game journal cohort onto the existing public benchmark contract."""

import hashlib
import json
import re
import unicodedata


MAX_RECORD_BYTES = 256 * 1024
MAX_EXPORT_BYTES = 1024 * 1024
MAX_EVENTS = 500
PHASE_KIND = {"day": ("Day", "npc_dialogue"), "meeting": ("Meeting", "discussion")}
GAME_FIELDS = {"id", "language", "defaultVersion", "defaultFingerprint", "effectiveFingerprint", "source"}
EVENT_FIELDS = {"seq", "day", "phase", "kind", "actor", "target", "text"}
ALIAS = re.compile(r"agent-(?:[1-9]|1[0-2])\Z")
GAME_ID = re.compile(r"[a-f0-9]{32}\Z")
VERSION = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
FINGERPRINT = re.compile(r"v1-[a-f0-9]{64}\Z")
UNSAFE = re.compile(
    r"\b(?:sk-[\w-]{12,}|AIza[\w-]{20,}|gh[pousr]_[\w-]{12,}|gsk_[\w-]{12,}|[a-f0-9]{64})\b"
    r"|\bBearer\s+[\w.\/-]+|\b(?:api[_ -]?key|password|secret|session[_ -]?token)\s*[:=]"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b[\w.%+-]+@[\w.-]+\.[a-z]{2,}\b"
    r"|\b(?:\+82[- .]?)?0?1[016789][- .]?\d{3,4}[- .]?\d{4}\b",
    re.IGNORECASE,
)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate property in a game journal.")
        result[key] = value
    return result


def _check_identity(game):
    if (not isinstance(game, dict) or game.keys() != GAME_FIELDS
            or not _matches(GAME_ID, game["id"])
            or game["language"] not in ("ko", "en") or not _matches(VERSION, game["defaultVersion"])
            or not _matches(FINGERPRINT, game["defaultFingerprint"])
            or not _matches(FINGERPRINT, game["effectiveFingerprint"])
            or game["source"] not in ("default", "experiment")
            or (game["source"] == "default") != (game["defaultFingerprint"] == game["effectiveFingerprint"])):
        raise ValueError("Invalid game journal prompt identity.")


def _to_entry(event, phase, kind):
    if (event["kind"] != kind or event["phase"].lower() != phase.lower() or
            not _matches(ALIAS, event["actor"]) or
            event["target"] not in ("", "system") and not _matches(ALIAS, event["target"])):
        return None
    text = unicodedata.normalize("NFKC", event["text"]).strip()
    if (not text or len(text) > 2000 or UNSAFE.search(text)
            or any(ord(char) < 32 and char not in "\t\r\n" for char in text)):
        return None
    return {"itemId": f'entry-{event["seq"]}', "day": event["day"], "phase": phase,
            "speakerId": event["actor"], "targetId": event["target"], "text": text,
            "visibility": "DiscussionRecord"}


def project_game(record, *, language, group, source, default_version, fingerprint, default_fingerprint=None):
    if (not isinstance(record, dict) or record.keys() != {"schemaVersion", "game", "prompts", "events"}
            or type(record["schemaVersion"]) is not int or record["schemaVersion"] != 2):
        raise ValueError("Unsupported journal record contract.")
    phase, kind = PHASE_KIND[group]
    game = record["game"]
    _check_identity(game)
    if source == "default":
        default_fingerprint = fingerprint
    if not _matches(FINGERPRINT, default_fingerprint):
        raise ValueError("An experimental cohort needs its exact baseline fingerprint.")
    if (game["language"], game["source"], game["defaultVersion"], game["effectiveFingerprint"]) != (
            language, source, default_version, fingerprint) or game["defaultFingerprint"] != default_fingerprint:
        return None

    previous = 0
    terminal = False
    finished = False
    items = []
    events = record["events"]
    if not isinstance(events, list) or len(events) > 1000:
        raise ValueError("Invalid journal event count.")
    participant_aliases = set()
    for event in events:
        if (not isinstance(event, dict) or event.keys() != EVENT_FIELDS or terminal
                or type(event["seq"]) is not int or event["seq"] <= previous
                or type(event["day"]) is not int or not 0 <= event["day"] <= 100
                or not all(isinstance(event[key], str) for key in ("kind", "phase", "actor", "target", "text"))):
            raise ValueError("Invalid game journal event sequence.")
        previous = event["seq"]
        if event["kind"] == "participant_dialogue":
            participant_aliases.add(event["actor"])
        terminal = event["kind"] == "end"
        if terminal:
            if event["phase"] != "ended" or event["actor"] != "system" or event["target"]:
                raise ValueError("Invalid game completion event.")
            finished = event["text"] in {"town_win", "mafia_win"}
        row = _to_entry(event, phase, kind)
        if row:
            items.append(row)

    items = [row for row in items if not participant_aliases.intersection((row["speakerId"], row["targetId"]))]
    if not items:
        return None
    ident = hashlib.sha256(f'{game["id"]}:{group}:{fingerprint}'.encode("ascii")).hexdigest()[:24]
    return {
        "evaluationSetId": f"journal-{ident}",
        "source": "web_public_dialogue_subset",
        "language": language,
        "phase": phase,
        "defaultPromptVersion": default_version,
        "defaultPromptFingerprint": game["defaultFingerprint"],
        "effectivePromptFingerprint": fingerprint,
        "promptSource": source,
        "complete": finished,
        "eligibleEntries": len(items),
        "entries": items[:MAX_EVENTS],
    }


def convert_export(path, **cohort):
    seen = set()
    size = 0
    count = 0
    with path.open("rb") as handle:
        while line := handle.readline(MAX_RECORD_BYTES + 2):
            size += len(line)
            if len(line) > MAX_RECORD_BYTES + 1 or size > MAX_EXPORT_BYTES:
                raise ValueError("Journal import exceeds the evaluation batch limit.")
            if not line.strip():
                continue
            record = json.loads(line, object_pairs_hook=_unique_fields)
            if isinstance(record, dict) and "schemaVersion" not in record:
                continue  # Vote-only exports have a separate rules-based path.
            evaluation = project_game(record, **cohort)
            if evaluation is None:
                continue
            ident = evaluation["evaluationSetId"]
            if ident in seen:
                raise ValueError("A game may appear only once in an evaluation batch.")
            seen.add(ident)
            count += len(evaluation["entries"])
            if count > MAX_EVENTS:
                raise ValueError("Journal import exceeds the evaluation event limit.")
            yield evaluation
