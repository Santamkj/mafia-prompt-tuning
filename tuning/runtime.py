"""Check that the deployed release actually loads a given default in a new game."""

import argparse
import json
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


SERVICE = "https://mafia-agent-framework.onrender.com/agent-framework"
ORIGIN = "https://santamkj.github.io"
METADATA_LIMIT = 32 * 1024
TIMEOUT_SECONDS = 45


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


def _request(path, method="GET", payload=None, token=None):
    headers = {"Origin": ORIGIN}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    if token is not None:
        headers["X-Agent-Session-Token"] = token
    request = Request(SERVICE + path, data=body, headers=headers, method=method)
    try:
        with build_opener(NoRedirect).open(request, timeout=TIMEOUT_SECONDS) as response:
            if response.headers.get("Access-Control-Allow-Origin") != ORIGIN:
                raise ValueError("The public site is not the allowed origin.")
            if method == "DELETE":
                return None
            if response.headers.get("Cache-Control") != "no-store":
                raise ValueError("The session version response must disable caching.")
            content = response.read(METADATA_LIMIT + 1)
    except HTTPError as error:
        raise ValueError(f"Runtime verification returned HTTP {error.code}.") from None
    if not 0 < len(content) <= METADATA_LIMIT:
        raise ValueError("Unexpected size of runtime response.")
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("Unexpected shape of runtime response.")
    return data


def _require_default(snapshot, language, version, fingerprint):
    if not isinstance(snapshot, dict) or any(snapshot.get(key) != value for key, value in {
        "language": language,
        "source": "default",
        "default_version": version,
        "effective_version": version,
        "default_fingerprint": fingerprint,
        "effective_fingerprint": fingerprint,
    }.items()):
        raise ValueError("The requested pack is not the effective default.")


def verify(language, version, fingerprint):
    if (language not in {"ko", "en"} or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", version)
            or not re.fullmatch(r"v1-[a-f0-9]{64}", fingerprint)):
        raise ValueError("Invalid expected language, version or fingerprint.")

    catalog = f"/prompt-defaults/{language}/version"
    _require_default(_request(catalog), language, version, fingerprint)
    # Session creation constructs agents without sending a model inference request.
    provider = {"provider": "OpenAI", "apiKey": "fixture-noncredential",
                "modelName": "gpt-4.1-mini", "rpm": 5, "tpm": 10_000}
    created = _request("/sessions", "POST", {
        "session_id": "", "language": language, "prompt_mode": "default",
        "provider_config_json": json.dumps({"providers": [provider]}),
        "is_observer": True,
        "prompts": {},
        "agents": [{"agent_id": f"fixture-{i}", "agent_name": f"Fixture {i}", "is_mafia": i == 0,
                    "provider": "OpenAI", "model_override": "", "persona": ""} for i in range(3)],
    })
    session = created.get("session_id")
    token = created.get("session_token")
    if (not isinstance(session, str) or not re.fullmatch(r"[a-f0-9]{32}", session)
            or not isinstance(token, str) or not re.fullmatch(r"[A-Fa-f0-9]{64}", token)):
        raise ValueError("The runtime did not create a valid session.")
    path = f"/sessions/{session}"
    try:
        _require_default(created.get("prompt_version"), language, version, fingerprint)
        _require_default(_request(path + "/prompt-version", token=token), language, version, fingerprint)
        _require_default(_request(catalog), language, version, fingerprint)
    finally:
        _request(path, method="DELETE", token=token)
    return {"language": language, "version": version, "fingerprint": fingerprint,
            "source": "default", "new_session_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=("ko", "en"))
    parser.add_argument("version")
    parser.add_argument("fingerprint")
    args = parser.parse_args()
    print(json.dumps(verify(args.language, args.version, args.fingerprint), sort_keys=True))


if __name__ == "__main__":
    main()
