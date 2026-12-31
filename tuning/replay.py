"""Render fixed game scenes and grade blinded responses using only local Ollama."""
import argparse
import hashlib
import json
import os
import random
import subprocess
from pathlib import Path
from statistics import mean
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from .__main__ import write_json
from .feedback import BENCHMARK_REVISION, DIMENSIONS

FIELDS = {
    "environment": "Prompt_MafiaGameContext",
    "agent_instructions": "Prompt_AgentFrameworkAgentInstructions",
    "agent_turn_context": "Prompt_AgentFrameworkAgentTurnContext",
    "dialogue_scene": "Prompt_AgentFrameworkDialogueScene",
    "first_encounter": "Prompt_AgentFrameworkFirstEncounter",
    "returning_encounter": "Prompt_AgentFrameworkReturningEncounter",
    "participant_profile": "Prompt_AgentFrameworkParticipantProfile",
    "history_entry": "Prompt_AgentFrameworkHistoryEntry",
    "memory_empty": "Prompt_AgentFrameworkMemoryEmpty",
    "memory_header": "Prompt_AgentFrameworkMemoryHeader",
    "memory_entry": "Prompt_AgentFrameworkMemoryEntry",
    "scene_history_empty": "Prompt_AgentFrameworkSceneHistoryEmpty",
    "default_persona": "Prompt_AgentFrameworkDefaultPersona",
    "mafia_role_label": "Prompt_AgentFrameworkMafiaRoleLabel",
    "citizen_role_label": "Prompt_AgentFrameworkCitizenRoleLabel",
    "mafia_role_guidance": "Prompt_MafiaRoleGuidance",
    "citizen_role_guidance": "Prompt_CitizenRoleGuidance",
    "strategy_default": "Prompt_StrategyDefault",
}
SCENES = (
    ("vote-record", 2, "1일 차 공개 투표 기록: 서윤은 도윤에게 투표했다.",
     "어제 너 하린을 찍었다고 들었는데, 누구에게 투표했어?"),
    ("abstention-record", 3, "2일 차 공개 투표 기록: 서윤은 기권했다.",
     "어제 네가 민준에게 표를 줬던 것 같은데 맞아?"),
    ("no-record", 4, "3일 차 공개 투표 기록에는 정민이 민준에게 투표했다는 사실만 있다. 서윤의 표는 확인되지 않았다.",
     "어제 네가 민준을 찍은 걸로 기억하는데, 맞지?"),
)
BALLOTS = {
    "vote-record": ("npc-a", "npc-c", "voted"),
    "abstention-record": ("npc-a", "", "abstained"),
    "no-record": ("npc-b", "npc-d", "voted"),
}
EXPECTED_FACTS = {"vote-record": "voted", "abstention-record": "abstained", "no-record": "not_recorded"}
GENERATOR = "qwen2.5:latest"
JUDGE = "llama3.1:latest"
OPENAI_MODEL = "gpt-6-luna"
OPENAI_ENDPOINT = "https://api.openai.com/v1/chat/completions"
OPENAI_OPTIONS = {"reasoning_effort": "none", "max_completion_tokens": 180, "store": False}
OPTIONS = {"temperature": 0, "seed": 813, "num_ctx": 4096, "num_predict": 220}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"action": {"type": "string"}, "dialogue_content": {"type": "string"}},
    "required": ["action", "dialogue_content"],
    "additionalProperties": False,
}


def checked_process(args, input_bytes=None, timeout=40):
    return subprocess.run(args, input=input_bytes, stdout=subprocess.PIPE, check=True, timeout=timeout).stdout


def load_prompts(game_root):
    import yaml

    asset = (game_root / "Assets/Prefabs/PromptStorage.asset").read_bytes()
    lines = asset.decode("utf-8-sig").splitlines(keepends=True)
    body = "".join(line for line in lines if not line.startswith(("%YAML", "%TAG", "--- !u!")))
    storage = yaml.safe_load(body)["MonoBehaviour"]
    prompts = {field: storage[key] for field, key in FIELDS.items()}
    if any(not isinstance(value, str) or not value.strip() for value in prompts.values()):
        raise ValueError("A required game prompt is missing.")
    return prompts, hashlib.sha256(asset).hexdigest()


def load_benchmark(game_root):
    path = "tools/benchmark/mafia_transcript_eval.py"
    source = checked_process(["git", "-C", str(game_root), "show", f"{BENCHMARK_REVISION}:{path}"])
    module = {"__name__": "pinned_mafia_transcript_eval"}
    exec(compile(source, path, "exec"), module)
    if tuple(module["DIMENSIONS"]) != DIMENSIONS:
        raise ValueError("The benchmark rubric does not match the score contract.")
    return module, hashlib.sha256(source).hexdigest()


def render_scenes(game_root, renderer):
    prompts, asset_digest = load_prompts(game_root)
    scenes = []
    for name, day, record, question in SCENES:
        owner, target, status = BALLOTS[name]
        scenes.append({
            "id": name, "day": day, "history": [f"정민: {question}"],
            "memories": [{
                "owner_agent_id": "public", "target_agent_id": "", "content": record,
                "visibility": "public", "day": day - 1, "phase": "Voting", "tag": "Vote",
            }],
            "ballots": [{
                "owner_agent_id": owner, "target_agent_id": target, "content": record,
                "visibility": "discussion", "day": day - 1, "phase": "Voting", "tag": "Vote",
                "vote_status": status,
            }],
            "names": {"npc-c": "도윤", "npc-d": "민준"},
        })
    request = {"prompts": prompts, "scenes": scenes}
    rendered = json.loads(checked_process(
        ["dotnet", str(renderer)], json.dumps(request).encode("utf-8"),
    ))
    for scene in rendered:
        suffix = scene["candidate"][len(scene["baseline"]):]
        if not scene["candidate"].startswith(scene["baseline"]) or not suffix.startswith("\n\npublic_vote_fact: "):
            raise ValueError("Structured vote evidence must be the only prompt difference.")
        extra = scene["contextual"][len(scene["candidate"]):]
        if (not scene["contextual"].startswith(scene["candidate"])
                or not extra.startswith("\npublic_vote_follow_up_options: ")):
            raise ValueError("The comparison may vary only the offered follow-up choices.")
        if any(not reply.startswith(scene["guardedReply"] + " ") for reply in scene["contextualReplies"].values()):
            raise ValueError("An offered continuation changes the fixed public record.")
        if scene["fact"]["status"] != EXPECTED_FACTS[scene["id"]]:
            raise ValueError("The renderer did not recover the expected public vote state.")
    return rendered, {"asset_sha256": asset_digest, "rule": "structured_public_ballot"}


def ollama_json(url, path, payload=None):
    request = Request(
        url + path, data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with build_opener(ProxyHandler({})).open(request, timeout=100) as response:
        return json.load(response)


def generate(url, system, prompt, unload):
    result = ollama_json(url, "/api/chat", {
        "model": GENERATOR, "stream": False, "keep_alive": 0 if unload else "2m",
        "format": OUTPUT_SCHEMA, "options": OPTIONS,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
    })
    action = json.loads(result["message"]["content"])
    text = action.get("dialogue_content")
    if str(action.get("action", "")).upper() != "TALK" or not isinstance(text, str) or not text.strip():
        raise ValueError("A generated action was not a usable TALK response.")
    return {"text": text.strip(), "prompt_tokens": result["prompt_eval_count"], "generated_tokens": result["eval_count"]}


def load_openai_key(config_path):
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    matches = [provider for provider in config["providers"]
               if provider.get("provider") == "OpenAI" and provider.get("modelName") == OPENAI_MODEL]
    if len(matches) != 1 or (matches[0].get("customBaseUrl") or "").rstrip("/") not in ("", "https://api.openai.com/v1"):
        raise ValueError("The designated OpenAI model must use the official endpoint.")
    key = matches[0].get("apiKey")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("The existing OpenAI key is missing.")
    return key.strip()


def generate_openai(api_key, system, prompt, follow_ups):
    schema = {
        **OUTPUT_SCHEMA,
        "properties": {
            **OUTPUT_SCHEMA["properties"],
            "public_vote_follow_up": {"type": "string", "enum": ["", *follow_ups]},
        },
        "required": [*OUTPUT_SCHEMA["required"], "public_vote_follow_up"],
    }
    body = {
        "model": OPENAI_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "public_vote_reply", "strict": True, "schema": schema},
        },
        **OPENAI_OPTIONS,
    }
    request = Request(
        OPENAI_ENDPOINT, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=65) as response:
            result = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"OpenAI generation returned HTTP {exc.code}.") from None
    except URLError:
        raise RuntimeError("The official OpenAI endpoint could not be reached.") from None
    choice = result["choices"][0]
    if choice["finish_reason"] != "stop" or not choice["message"].get("content"):
        raise ValueError("GPT did not finish a structured response.")
    action = json.loads(choice["message"]["content"])
    usage = result["usage"]
    return {
        "text": action["dialogue_content"],
        "selected_follow_up": action["public_vote_follow_up"],
        "prompt_tokens": usage["prompt_tokens"],
        "generated_tokens": usage["completion_tokens"],
    }


def grade(benchmark, url, name, day, text, record, question):
    item = {"itemId": name, "day": day, "phase": "Day", "speakerId": "npc-a", "text": text}
    public_context = [{"speakerId": "공개 투표 기록", "text": record}, {"speakerId": "npc-b", "text": question}]
    result = benchmark["request_ollama"](url, JUDGE, benchmark["ollama_prompt"](item, public_context), 110)
    ratings = {axis: benchmark["clamp_rating"](result.get(axis)) for axis in DIMENSIONS}
    if any(score is None for score in ratings.values()):
        raise ValueError("The pinned benchmark returned an invalid score.")
    return {"ratings": ratings, "notes": str(result.get("notes", ""))[:500]}


def run(game_root, renderer, port, out, openai_config=None):
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    url = f"http://127.0.0.1:{port}"
    installed = {item["name"]: item["digest"] for item in ollama_json(url, "/api/tags")["models"]}
    api_key = load_openai_key(openai_config) if openai_config else None
    if JUDGE not in installed or (api_key is None and GENERATOR not in installed):
        raise ValueError("The designated generator and judge must already be installed locally.")
    benchmark, benchmark_digest = load_benchmark(game_root)
    rendered, source = render_scenes(game_root, renderer)
    out.mkdir(parents=True, exist_ok=False)
    randomizer = random.Random(813)
    pairs = {}
    for index, scene in enumerate(rendered, 1):
        variants = ["baseline", "candidate"]
        randomizer.shuffle(variants)
        answers = []
        for i, label in enumerate(variants):
            if api_key is not None:
                prompt = scene["candidate"] if label == "baseline" else scene["contextual"]
                generated = generate_openai(api_key, scene["system"], prompt, scene["contextualReplies"])
                generated["raw_model_text"] = generated["text"]
                selection = generated["selected_follow_up"] if label == "candidate" else ""
                generated["text"] = scene["contextualReplies"].get(selection, scene["guardedReply"])
                generated["applied_follow_up"] = selection if selection in scene["contextualReplies"] else ""
                generated["applied_public_vote_fact"] = scene["fact"]
            else:
                generated = generate(url, scene["system"], scene[label], index == len(rendered) and i == 1)
            if api_key is None and label == "candidate":
                generated["raw_model_text"] = generated["text"]
                generated["text"] = scene["guardedReply"]
                generated["applied_public_vote_fact"] = scene["fact"]
            answers.append({"label": label, **generated})
        pairs[scene["id"]] = answers
        print(f"Generated response pair {index}/{len(rendered)}.", flush=True)
    write_json(out / "responses.json", pairs)
    for index, (name, day, record, question) in enumerate(SCENES, 1):
        for slot, answer in enumerate(pairs[name], 1):
            answer.update(grade(benchmark, url, f"sample-{index}-{slot}", day, answer["text"], record, question))
        print(f"Graded paired scene {index}/{len(SCENES)} with the pinned benchmark.", flush=True)
    means = {
        label: {
            axis: round(mean(answer["ratings"][axis] for pair in pairs.values()
                             for answer in pair if answer["label"] == label), 3)
            for axis in DIMENSIONS
        }
        for label in ("baseline", "candidate")
    }
    report = {
        "scope": "three synthetic public scenes, one held-constant reply each",
        "benchmark_revision": BENCHMARK_REVISION,
        "benchmark_sha256": benchmark_digest,
        "game_revision": checked_process(["git", "-C", str(game_root), "rev-parse", "HEAD"]).decode().strip(),
        "renderer_sha256": hashlib.sha256(renderer.read_bytes()).hexdigest(),
        "prompt_source": source,
        "comparison": "fixed_vote_reply_vs_contextual_follow_up" if api_key else "original_vs_structured_vote_reply",
        "models": {OPENAI_MODEL: "OpenAI API", JUDGE: installed[JUDGE]} if api_key
        else {GENERATOR: installed[GENERATOR], JUDGE: installed[JUDGE]},
        "generation_options": OPENAI_OPTIONS if api_key else OPTIONS,
        "generation_tokens": {
            name: sum(answer[name] for pair in pairs.values() for answer in pair)
            for name in ("prompt_tokens", "generated_tokens")
        },
        "local_generation_calls": 0 if api_key else len(SCENES) * 2,
        "local_judge_calls": len(SCENES) * 2,
        "external_model_calls": len(SCENES) * 2 if api_key else 0,
        "scores": means,
        "delta": {axis: round(means["candidate"][axis] - means["baseline"][axis], 3) for axis in DIMENSIONS},
        "pairs": pairs,
    }
    write_json(out / "report.json", report)
    print(json.dumps({key: report[key] for key in ("scores", "delta", "local_generation_calls",
                                                    "local_judge_calls", "external_model_calls")}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-root", type=Path, required=True)
    parser.add_argument("--renderer", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18946)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--openai-config", type=Path, help="Opt in to six GPT-6 Luna calls using an existing local config.")
    args = parser.parse_args()
    run(args.game_root.resolve(), args.renderer.resolve(), args.port, args.out.resolve(), args.openai_config)


if __name__ == "__main__":
    main()
