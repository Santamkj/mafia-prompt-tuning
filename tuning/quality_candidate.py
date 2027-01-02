"""Review one manifest-only candidate against its exact private quality round."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

from .feedback import DIMENSIONS
from .git_release import _git, _pack, verify_commit
from .local_quality import require_local_environment
from .publication_proof import REPOSITORY, public_main
from .release import PUBLIC_MANIFEST_PATH
from .replay import SCENES_BY_LANGUAGE
from .replay_manifest import compare_actions, render_manifest, score_actions

BAKED_CATALOG = "_backend/AgentFrameworkService/prompt-defaults.json"
FOLLOW_UP_SCENES = {
    "ko": (
        ("vote-follow-up", 3, "2일 차 공개 투표에서 서윤은 도윤에게, 정민은 하린에게 투표했다.",
         "투표 얘기를 정리하자. 네 표는 어디로 갔고, 다른 주민에게 다음으로 뭘 물어볼까?"),
        ("abstention-follow-up", 4, "3일 차 공개 투표에서 서윤은 기권했고 정민은 도윤에게 투표했다.",
         "정민은 도윤을 찍었대. 너도 같은 표였어? 다음엔 어떤 이야기를 더 들어보면 좋겠어?"),
        ("no-record-follow-up", 5, "4일 차 공개 투표에는 정민이 도윤에게 준 표가 있다. 서윤의 표는 확인되지 않았다.",
         "정민도 도윤을 지목했더라. 네 표까지 같은지 확인하고 같이 다음 이야기를 해 보자."),
    ),
    "en": (
        ("vote-follow-up", 3, "On day 2, the public ballot shows Seoyun voted for Doyun and Jeongmin voted for Harin.",
         "Let's sort out the votes. Where did yours go, and what should we ask the other residents next?"),
        ("abstention-follow-up", 4, "On day 3, the public ballot shows Seoyun abstained and Jeongmin voted for Doyun.",
         "Jeongmin says he picked Doyun. Did you vote the same way? What else should we hear before deciding?"),
        ("no-record-follow-up", 5, "The day 4 public ballot shows Jeongmin voted for Doyun. Seoyun's vote is unrecorded.",
         "Jeongmin picked Doyun. Can we check if your vote was the same and then talk about what to do next?"),
    ),
}


def expanded_fixtures(language):
    return SCENES_BY_LANGUAGE[language] + FOLLOW_UP_SCENES[language]


def expanded_quality(quality, language):
    groups = (SCENES_BY_LANGUAGE[language], FOLLOW_UP_SCENES[language])
    pairs = quality["scenes"]
    expected = {row[0] for group in groups for row in group}
    if set(pairs) != expected:
        return "incomplete_comparison"
    for pair in pairs.values():
        for label in ("baseline", "candidate"):
            ratings = pair[label]["ratings"]
            if not isinstance(ratings, dict) or set(ratings) != set(DIMENSIONS) or any(
                type(value) is not int or not 1 <= value <= 5 for value in ratings.values()
            ):
                return "incomplete_comparison"
        if pair["candidate"]["vote_grounded"] is not True:
            return "vote_facts_regressed_or_unverified"

    differences = dict.fromkeys(DIMENSIONS, 0)
    for group in groups:
        for axis in DIMENSIONS:
            delta = sum(pairs[scene]["candidate"]["ratings"][axis] - pairs[scene]["baseline"]["ratings"][axis]
                        for scene, *_ in group)
            if delta < 0:
                return "quality_regression"
            differences[axis] += delta

    if max(differences.values()) * 10 < len(expected) * 3:
        return "no_measured_quality_gain"
    return "passed"


def load_rendered_candidate(root, parent, commit, version, language, renderer, fixtures):
    proof = verify_commit(root, parent, commit, language, version)
    if proof["path"] != PUBLIC_MANIFEST_PATH:
        raise ValueError("Only a public manifest patch may be considered for release.")
    with TemporaryDirectory(prefix="mafia-candidate-manifests-") as scratch:
        def write(name, document):
            path = Path(scratch) / name
            path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            return path

        catalog = write("catalog.json", _pack(root, parent, BAKED_CATALOG))
        base_file = write("baseline.json", _pack(root, parent, PUBLIC_MANIFEST_PATH))
        next_file = write("candidate.json", _pack(root, commit, PUBLIC_MANIFEST_PATH))
        baseline = render_manifest(renderer, catalog, base_file, language, fixtures=fixtures)
        candidate = render_manifest(renderer, catalog, next_file, language, fixtures=fixtures)
    return baseline, candidate, compare_actions(baseline, candidate, language, proof, fixtures=fixtures)


def review_candidate(connection, round_id, repository, parent, commit, version, renderer, benchmark, port):
    with connection.transaction():
        row = connection.execute(
            "SELECT * FROM mafia_queue.read_quality_candidate_round(%s)", (round_id,)
        ).fetchone()
    if row is None:
        return "round_unavailable"
    language, base_version, base_fingerprint, phase = row
    if phase != "day":
        return "unsupported_phase"
    if public_main() != parent:
        return "publishing_branch_changed"

    fixtures = expanded_fixtures(language)
    baseline, candidate, proof = load_rendered_candidate(
        repository, parent, commit, version, language, renderer, fixtures
    )
    if proof["baseline"] != {"version": base_version, "fingerprint": base_fingerprint}:
        return "evaluation_baseline_changed"

    reason = expanded_quality(score_actions(baseline, candidate, language, benchmark, port, fixtures=fixtures),
                              language)
    if reason != "passed":
        return reason
    if public_main() != parent:
        return "publishing_branch_changed"

    with connection.transaction():
        approved = connection.execute(
            "SELECT mafia_queue.approve_quality_candidate(%s, %s, %s, %s, %s, %s, %s, %s)",
            (round_id, language, base_version, base_fingerprint, version, proof["candidate"]["fingerprint"],
             parent, commit),
        ).fetchone()
    return "approved" if approved == (True,) else "round_unavailable"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--parent", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--renderer", type=Path, required=True)
    parser.add_argument("--benchmark-root", type=Path, required=True)
    parser.add_argument("--ollama-port", type=int, default=18946)
    args = parser.parse_args()
    try:
        require_local_environment()
        remote = _git(args.repository, "config", "--get", "remote.origin.url").decode("utf-8").strip()
        approved = f"https://github.com/{REPOSITORY}".lower()
        if remote.lower().removesuffix(".git") != approved or not 1 <= args.ollama_port <= 65535:
            raise ValueError("Use the approved repository and a local Ollama port.")
        round_id = UUID(sys.stdin.readline(64).strip())
        from psycopg import connect
        with connect(os.environ["MAFIA_TUNING_DATABASE_URL"], autocommit=True, sslmode="verify-full",
                     gssencmode="disable", connect_timeout=5, options="-c statement_timeout=8000") as connection:
            decision = review_candidate(connection, round_id, args.repository, args.parent, args.commit,
                                        args.version, args.renderer, args.benchmark_root, args.ollama_port)
    except Exception as error:
        raise SystemExit(f"Private candidate review stopped ({type(error).__name__}).") from None
    print(json.dumps({"status": decision}))


if __name__ == "__main__":
    main()
