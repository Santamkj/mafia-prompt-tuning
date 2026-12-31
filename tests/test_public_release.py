from copy import deepcopy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase

from tuning.git_release import verify_commit
from tuning.release import PUBLIC_MANIFEST_PATH, prepare_public_release, validate_patch


class PublicManifestTests(TestCase):
    def setUp(self):
        self.baseline = {"schema_version": 1, "defaults": {
            language: {"base_version": f"fixture-{language}-1", "version": f"fixture-{language}-1", "rule": None}
            for language in ("ko", "en")
        }}
        self.candidate = deepcopy(self.baseline)
        self.candidate["defaults"]["ko"].update(version="fixture-ko-1-vote1", rule="verify_own_vote")

    def test_manifest_selects_only_one_known_rule_and_requires_its_stable_version(self):
        evidence = validate_patch(self.baseline, self.candidate,
                                  "ko", "fixture-ko-1-vote1", [PUBLIC_MANIFEST_PATH])
        self.assertEqual(evidence["rule"], "verify_own_vote")
        for values in ({"dialogue": "arbitrary text"}, {"rule": "unknown"}, {"version": "another"},
                       {"base_version": "other-pack", "version": "other-pack-vote1"}):
            altered = deepcopy(self.candidate)
            altered["defaults"]["ko"].update(values)
            with self.subTest(fields=tuple(values)), self.assertRaises(ValueError):
                validate_patch(self.baseline, altered, "ko", "fixture-ko-1-vote1", [PUBLIC_MANIFEST_PATH])

        altered = deepcopy(self.candidate)
        altered["defaults"]["en"].update(version="fixture-en-1-vote1", rule="verify_own_vote")
        with self.assertRaisesRegex(ValueError, "selected language"):
            validate_patch(self.baseline, altered, "ko", "fixture-ko-1-vote1", [PUBLIC_MANIFEST_PATH])

    def test_builds_the_same_manifest_for_each_language_without_touching_the_active_selection(self):
        for language in ("ko", "en"):
            with self.subTest(language=language):
                base = f"fixture-{language}-1"
                sibling = "en" if language == "ko" else "ko"
                proposed, evidence = prepare_public_release(self.baseline, language, base)
                self.assertEqual(evidence, validate_patch(self.baseline, proposed, language,
                                                         base + "-vote1", [PUBLIC_MANIFEST_PATH]))
                self.assertEqual(proposed["defaults"][sibling], self.baseline["defaults"][sibling])
                self.assertIsNone(self.baseline["defaults"][language]["rule"])
                with self.assertRaisesRegex(ValueError, "approved rule once"):
                    prepare_public_release(proposed, language, evidence["candidate_version"])
                with self.assertRaisesRegex(ValueError, "approved rule once"):
                    prepare_public_release(self.baseline, language, "fixture-stale")

    def test_real_git_manifest_rollback_restores_one_language_from_the_previous_commit(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            local = ["git", "-C", str(root)]

            def git(*arguments):
                return subprocess.check_output([*local, *arguments], stderr=subprocess.DEVNULL).decode().strip()

            git("init", "--quiet", "--initial-branch=main", "--template=")
            hooks = root / ".git" / "no-hooks"
            hooks.mkdir()
            git("config", "core.hooksPath", str(hooks))
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.test")
            git("config", "commit.gpgsign", "false")
            manifest = root / PUBLIC_MANIFEST_PATH
            manifest.parent.mkdir()

            def commit(value):
                manifest.write_text(json.dumps(value), encoding="utf-8")
                git("add", "--", PUBLIC_MANIFEST_PATH)
                git("commit", "-qm", "Fixture prompt manifest")
                return git("rev-parse", "HEAD")

            archived = commit(self.baseline)
            released = commit(self.candidate)
            evidence = verify_commit(root, archived, released, "ko", "fixture-ko-1-vote1")
            self.assertEqual(evidence["candidate_version"], "fixture-ko-1-vote1")
            release_en = deepcopy(self.candidate)
            release_en["defaults"]["en"].update(version="fixture-en-1-vote1", rule="verify_own_vote")
            latest = commit(release_en)
            rollback = deepcopy(release_en)
            rollback["defaults"]["ko"] = self.baseline["defaults"]["ko"]
            restored = commit(rollback)
            evidence = verify_commit(root, latest, restored, "ko", "fixture-ko-1", restore_from=archived)
            self.assertEqual(evidence["restore_from"], archived)
            git("checkout", "--quiet", "--detach", latest)
            bad = commit(self.baseline)
            with self.assertRaisesRegex(ValueError, "exact earlier catalog"):
                verify_commit(root, latest, bad, "ko", "fixture-ko-1", restore_from=archived)
