"""Run the real activation worker against synthetic Git, PostgreSQL and game sessions."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tuning import publication_proof, runtime
from tuning.quality_draft import write_draft
from tuning.release import PUBLIC_MANIFEST_PATH, public_selection
from tuning.round_activation import activate_round


class Relay:
    def __init__(self, args, prefix=""):
        self.process = subprocess.Popen(args, text=True, encoding="utf-8", stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE)
        self.lines = Queue()
        self.prefix = prefix
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def receive(self):
        deadline = monotonic() + 20
        while True:
            line = self.lines.get(timeout=max(0, deadline - monotonic()))
            if line is None:
                raise RuntimeError("Synthetic child exited before returning its reply.")
            if line.startswith(self.prefix) and (self.prefix or line.startswith("{")):
                reply = json.loads(line[len(self.prefix):])
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        return self.receive()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.process.stdout.close()


class QueueFixture:
    def __init__(self, node):
        self.node = node

    @contextmanager
    def transaction(self):
        self.node.send({"operation": "begin"})
        try:
            yield
        except BaseException:
            self.node.send({"operation": "rollback"})
            raise
        else:
            self.node.send({"operation": "commit"})

    def query(self, sql, *params):
        return self.node.send({"operation": "query", "sql": sql, "params": params})["rows"]

    def execute(self, sql, params):
        parts = sql.split("%s")
        statement = "".join(part + f"${index}" for index, part in enumerate(parts[:-1], 1)) + parts[-1]
        return FixtureResult(self.query(statement, *(str(value) if isinstance(value, UUID) else value for value in params)))


class FixtureResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return tuple(self.rows[0]) if self.rows else None


def register_batches(db, korean, english):
    db.query("SELECT mafia_queue.run_queue_retention()")
    samples = []
    for index in range(1, 13):
        key, game = str(UUID(int=index)), UUID(int=index + 100)
        language, baseline = ("en", english) if index == 12 else ("ko", korean)
        fingerprint = baseline["default_fingerprint"]
        consent = db.query(
            """SELECT mafia_queue.issue_consent($1::uuid,$2::uuid,decode(repeat('01',32),'hex'),
                $3,$4,$5,$5,'default')""", key, str(game), language, baseline["default_version"], fingerprint,
        )
        assert consent == [[True]], "Synthetic consent was not accepted."
        recorded = db.query(
            """SELECT mafia_queue.accept_batch($1::uuid,$2::uuid,decode(repeat('01',32),'hex'),$1::uuid,$3::jsonb)""",
            key, str(game), json.dumps([{"kind": "vote_abstained", "day": 1, "actor": "agent-1", "target": ""}]),
        )
        assert recorded == [["accepted"]], "Synthetic vote was not admitted."
        if index <= 10:
            digest = hashlib.sha256(f"{game.hex}:day:{fingerprint}".encode("ascii")).hexdigest()[:24]
            samples.append("journal-" + digest)
    return samples


def bind_round(db, round_id, baseline, candidate, parent, commit, samples):
    if db.query(
        """SELECT mafia_queue.lease_quality_round($1::uuid,'ko',$2,$3,'day',
             ARRAY(SELECT jsonb_array_elements_text($4::jsonb)))""",
        str(round_id), baseline["default_version"], baseline["default_fingerprint"], json.dumps(samples),
    ) != [[True]]:
        raise AssertionError("The release cohort was not leased.")
    args = (str(round_id), "ko", baseline["default_version"], baseline["default_fingerprint"],
            candidate["default_version"], candidate["default_fingerprint"], parent, commit)
    assert db.query("SELECT mafia_queue.approve_quality_candidate($1::uuid,$2,$3,$4,$5,$6,$7,$8)", *args) == [[True]]
    assert db.query("SELECT mafia_queue.record_bound_publication($1::uuid,$2,$3,$4,$5,$6,$7,$8)", *args) == [[True]]


def assert_payloads(db, consumed, pending):
    rows = db.query("SELECT id, state, payload IS NULL AS cleared FROM mafia_queue.batch ORDER BY id")
    expected = [
        [str(UUID(int=index)), "consumed" if index <= consumed else "pending", index <= consumed]
        for index in range(1, consumed + pending + 1)
    ]
    assert rows == expected, "The evaluator cleared an unexpected set of synthetic games."


def build_candidate(repo, korean, english):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()

    git("init", "-q", "--initial-branch=main", "--template=")
    git("config", "user.name", "Activation Fixture")
    git("config", "user.email", "fixture@example.test")
    git("config", "commit.gpgsign", "false")
    git("config", "core.hooksPath", str(repo / "no-hooks"))
    path = repo / PUBLIC_MANIFEST_PATH
    path.parent.mkdir()
    manifest = {"schema_version": 1, "defaults": {
        locale: {"base_version": row["default_version"], "version": row["default_version"], "rule": None}
        for locale, row in (("ko", korean), ("en", english))
    }}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    git("add", "--", PUBLIC_MANIFEST_PATH)
    git("commit", "-qm", "Synthetic release baseline")
    parent = git("rev-parse", "HEAD")
    commit, _ = write_draft(repo, parent, "ko", korean["default_version"])
    return parent, commit, manifest, json.loads(git("show", f"{commit}:{PUBLIC_MANIFEST_PATH}"))


def expect_hold(db, repo, round_id, reason="effective default"):
    try:
        activate_round(db, repo, round_id)
    except ValueError as error:
        assert reason in str(error), f"Unexpected rejection: {error}"
    else:
        raise AssertionError("Activation accepted a stale or unrelated session.")
    assert_payloads(db, 0, 12)


def run(service, node, repo):
    url = service.receive()["url"]
    parsed = urlsplit(url)
    assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port
    node.receive()
    db = QueueFixture(node)
    real_request = runtime._request
    with patch.object(runtime, "SERVICE", url.rstrip("/") + "/agent-framework"), patch.object(runtime, "TIMEOUT_SECONDS", 10):
        korean = real_request("/prompt-defaults/ko/version")
        english = real_request("/prompt-defaults/en/version")
        parent, commit, baseline, released = build_candidate(repo, korean, english)
        request = {
            "language": "ko", "session_id": "", "prompt_mode": "default", "prompts": {}, "is_observer": True,
            "provider_config_json": json.dumps({"providers": [{
                "provider": "OpenAI", "modelName": "gpt-4.1-mini", "apiKey": "fixture-noncredential", "rpm": 5, "tpm": 10000,
            }]}),
            "agents": [{"agent_id": f"fixture-{i}", "agent_name": f"Fixture {i}", "is_mafia": i == 0,
                        "provider": "OpenAI", "persona": "", "model_override": ""} for i in range(3)],
        }
        old = real_request("/sessions", "POST", request)
        service.send(released)
        candidate = real_request("/prompt-defaults/ko/version")
        assert candidate["default_version"] == released["defaults"]["ko"]["version"]
        assert candidate["default_fingerprint"] != korean["default_fingerprint"]
        round_id = UUID(int=600)
        bind_round(db, round_id, korean, candidate, parent, commit, register_batches(db, korean, english))
        with patch.object(publication_proof, "public_main", return_value=commit), patch.object(
            runtime, "_manifest_selection", side_effect=lambda language: public_selection(released, language)
        ):
            service.send(baseline)
            expect_hold(db, repo, round_id)
            service.send(released)

            def stale_create(path, method="GET", payload=None, token=None, **options):
                if path == "/sessions" and method == "POST":
                    # The claimed fingerprint looks right, but the actual signed
                    # game session still resolves to the previous default.
                    return {**old, "prompt_version": candidate}
                return real_request(path, method, payload, token, **options)

            def other_language(path, method="GET", payload=None, token=None, **options):
                if path == "/sessions" and method == "POST":
                    payload = {**payload, "language": "en"}
                return real_request(path, method, payload, token, **options)

            for fixture in (stale_create, other_language):
                with patch.object(runtime, "_request", side_effect=fixture):
                    expect_hold(db, repo, round_id)
            with patch.object(publication_proof, "public_main", side_effect=(commit, parent)):
                expect_hold(db, repo, round_id, "publishing branch changed")
            assert activate_round(db, repo, round_id) == "cleared"
            assert_payloads(db, 10, 2)
            assert activate_round(db, repo, round_id) == "already_cleared"
        assert real_request("/prompt-defaults/en/version") == english
    print("Activation fixture passed: stale catalog, stale session, wrong language and changed branch held;"
          " the exact new game cleared 10 evaluated batches and preserved two unrelated batches.")


def main():
    if not __debug__:
        raise RuntimeError("Run the activation fixture with assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service-tests", type=Path, required=True)
    parser.add_argument("--service-root", type=Path, required=True)
    args = parser.parse_args()
    with ExitStack() as scope:
        repo = Path(scope.enter_context(TemporaryDirectory(prefix="mafia-activation-e2e-")))
        node = scope.enter_context(Relay(["node", str(ROOT / "tests/postgres/activation-fixture.mjs")]))
        service = scope.enter_context(Relay(
            ["dotnet", str(args.service_tests.resolve()), str(args.service_root.resolve()), "--activation-fixture"],
            prefix="MAFIA_FIXTURE ",
        ))
        run(service, node, repo)


if __name__ == "__main__":
    main()
