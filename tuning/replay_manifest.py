"""Verify that a public manifest changes only the intended live action prompt."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
from statistics import mean

from .release import MANIFEST_MAX_BYTES, PUBLIC_MANIFEST_PATH, read_catalog, validate_patch
from .replay import (
    BENCHMARK_REVISION, DIMENSIONS, GENERATOR, JUDGE, SCENES_BY_LANGUAGE, checked_process, generate,
    grade, load_benchmark, ollama_json,
)
from .rules import CLAUSES


FINGERPRINT = re.compile(r"v1-[0-9a-f]{64}\Z")


def _identity(rendered, language, expected_version):
    version = rendered.get("version") or {}
    fingerprint = version.get("effective_fingerprint")
    if (version.get("language") != language or version.get("source") != "default"
            or not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint)
            or version.get("default_fingerprint") != fingerprint
            or version.get("effective_version") != expected_version
            or version.get("default_version") != expected_version):
        raise ValueError("The service did not render the expected default prompt.")
    return {"version": expected_version, "fingerprint": fingerprint}


def render_manifest(renderer, catalog, manifest, language, *, fixtures=None):
    fixtures = SCENES_BY_LANGUAGE[language] if fixtures is None else fixtures
    fixtures = [{"id": scene, "day": day, "record": record, "question": question}
                for scene, day, record, question in fixtures]
    request = json.dumps({"language": language, "scenes": fixtures}).encode("utf-8")
    return json.loads(checked_process(["dotnet", str(renderer), str(catalog), str(manifest), "--replay-action"],
                                      request))


def compare_actions(baseline, candidate, language, evidence, *, fixtures=None):
    first = _identity(baseline, language, evidence["base_version"])
    second = _identity(candidate, language, evidence["candidate_version"])
    if first["fingerprint"] == second["fingerprint"]:
        raise ValueError("Baseline and candidate fingerprints must differ.")
    system = baseline.get("system")
    if not isinstance(system, str) or not system.strip() or system != candidate.get("system"):
        raise ValueError("The candidate may not change the system prompt.")

    cases = {scene[0] for scene in (SCENES_BY_LANGUAGE[language] if fixtures is None else fixtures)}
    base_tasks, next_tasks = baseline.get("scenes"), candidate.get("scenes")
    if (not isinstance(base_tasks, dict) or not isinstance(next_tasks, dict)
            or base_tasks.keys() != cases or next_tasks.keys() != cases):
        raise ValueError("Both rendered packs must include the same synthetic scenes.")

    patch = "\n" + CLAUSES[language]
    outputs = {}
    for case in sorted(cases):
        old_task, new_task = base_tasks[case], next_tasks[case]
        if (not isinstance(old_task, str) or not old_task.strip() or not isinstance(new_task, str)
                or patch in old_task or new_task.count(patch) != 1):
            raise ValueError("The candidate must change only the approved dialogue sentence in every case.")
        before_clause, _, action_context = new_task.partition(patch)
        # The service trims the end of the dialogue template before joining the action context.
        # Appending a sentence can make a trailing empty placeholder render as blank lines.
        restored = "\n\n".join(part for part in (before_clause.rstrip(), action_context.lstrip()) if part)
        if restored != old_task:
            raise ValueError("The candidate must change only the approved dialogue sentence in every case.")
        outputs[case] = {"baseline": hashlib.sha256(old_task.encode("utf-8")).hexdigest(),
                         "candidate": hashlib.sha256(new_task.encode("utf-8")).hexdigest()}
    return {"language": language, "mode": "participant_dialogue",
            "baseline": first, "candidate": second, "scenes": outputs}


def screen_quality(quality):
    """Use complete paired synthetic results to decide whether broader testing is warranted."""
    count = len(quality["scenes"])
    if count != 3 or any(quality["scored_scenes"][label] != count or quality["scores"][label] is None
                         for label in ("baseline", "candidate")):
        return {"decision": "hold", "reason": "incomplete_comparison"}
    if quality["vote_grounded"]["candidate"] != count:
        return {"decision": "hold", "reason": "vote_facts_regressed_or_unverified"}
    baseline, candidate = (quality["scores"][label] for label in ("baseline", "candidate"))
    regressed = [axis for axis in DIMENSIONS if candidate[axis] < baseline[axis]]
    if regressed:
        return {"decision": "hold", "reason": "quality_regression", "dimensions": regressed}
    if not any(candidate[axis] > baseline[axis] for axis in DIMENSIONS):
        return {"decision": "hold", "reason": "no_measured_quality_gain"}
    return {"decision": "broader_evaluation", "reason": "synthetic_screen_passed"}


def score_actions(baseline, candidate, language, benchmark_root, port, *, fixtures=None):
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    url = f"http://127.0.0.1:{port}"
    installed = {model["name"]: model["digest"] for model in ollama_json(url, "/api/tags")["models"]
                 if not model.get("remote_model") and not model.get("remote_host")}
    if not all(installed.get(model) for model in (GENERATOR, JUDGE)):
        raise ValueError("Install the designated local generator and judge before scoring.")
    benchmark, benchmark_digest = load_benchmark(benchmark_root)
    fixtures = SCENES_BY_LANGUAGE[language] if fixtures is None else fixtures
    packs = {"baseline": baseline, "candidate": candidate}
    answers = {}
    order = random.Random(813)
    for index, (scene, _, _, _) in enumerate(fixtures, 1):
        answers[scene] = {}
        variants = list(packs)
        order.shuffle(variants)
        for slot, label in enumerate(variants, 1):
            pack = packs[label]
            try:
                answers[scene][label] = generate(url, pack["system"], pack["scenes"][scene],
                                                  index == len(fixtures) and slot == len(variants),
                                                  participant_reply=True)
            except ValueError:
                answers[scene][label] = None
    results = {}
    for index, (scene, day, record, question) in enumerate(fixtures, 1):
        pair = answers[scene]
        variants = list(pair)
        order.shuffle(variants)
        results[scene] = {}
        for slot, label in enumerate(variants, 1):
            generated = pair[label]
            if generated is None:
                results[scene][label] = {"ratings": None, "vote_grounded": None, "error": "invalid_dialogue"}
                continue
            try:
                result = grade(benchmark, url, f"sample-{index}-{slot}", day, generated["text"], record, question,
                               language, check_ballot=True)
            except ValueError:
                results[scene][label] = {"ratings": None, "vote_grounded": None, "error": "invalid_grade"}
            else:
                results[scene][label] = {"ratings": result["ratings"], "vote_grounded": result["vote_grounded"]}

    means, counts = {}, {}
    for label in packs:
        scored = [pair[label]["ratings"] for pair in results.values() if pair[label]["ratings"] is not None]
        counts[label] = len(scored)
        means[label] = ({axis: round(mean(row[axis] for row in scored), 3) for axis in DIMENSIONS}
                        if len(scored) == len(fixtures) else None)
    report = {"scope": "three_synthetic_scenes" if len(fixtures) == 3 else "expanded_synthetic_scenes",
            "benchmark_revision": BENCHMARK_REVISION,
            "benchmark_sha256": benchmark_digest, "models": {model: installed[model] for model in (GENERATOR, JUDGE)},
            "local_generation_calls": len(fixtures) * len(packs),
            "local_judge_calls": sum(answer is not None for pair in answers.values() for answer in pair.values()),
            "external_model_calls": 0, "scenes": results, "scores": means, "scored_scenes": counts,
            "vote_grounded": {label: sum(pair[label]["vote_grounded"] is True for pair in results.values())
                              for label in packs}}
    return {**report, "screening": screen_quality(report)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renderer", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--language", required=True, choices=tuple(CLAUSES))
    parser.add_argument("--benchmark-root", type=Path, help="Score the synthetic scenes using the pinned local benchmark.")
    parser.add_argument("--ollama-port", type=int, default=18946)
    args = parser.parse_args()
    if not 1 <= args.ollama_port <= 65535:
        parser.error("Supply a valid local Ollama port.")
    evidence = validate_patch(read_catalog(args.baseline, MANIFEST_MAX_BYTES),
                              read_catalog(args.candidate, MANIFEST_MAX_BYTES),
                              args.language, args.version, [PUBLIC_MANIFEST_PATH])
    baseline = render_manifest(args.renderer, args.catalog, args.baseline, args.language)
    candidate = render_manifest(args.renderer, args.catalog, args.candidate, args.language)
    proof = compare_actions(baseline, candidate, args.language, evidence)
    if args.benchmark_root is not None:
        proof["quality"] = score_actions(baseline, candidate, args.language, args.benchmark_root, args.ollama_port)
    print(json.dumps(proof, sort_keys=True))


if __name__ == "__main__":
    main()
