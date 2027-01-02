from unittest import TestCase
from unittest.mock import patch

from tuning.runtime import verify, verify_published


class RuntimeProofTests(TestCase):
    version = "cozy-test-2"
    fingerprint = "v1-" + "6" * 64
    identity = "9" * 32
    token = "A" * 64

    def metadata(self, **changes):
        return {"language": "ko", "source": "default", "default_version": self.version,
                "effective_version": self.version, "default_fingerprint": self.fingerprint,
                "effective_fingerprint": self.fingerprint, **changes}

    def created(self, **changes):
        return {"session_id": self.identity, "session_token": self.token,
                "prompt_version": self.metadata(**changes)}

    @patch("tuning.runtime._request")
    def test_reads_a_fresh_game_and_deletes_only_its_test_session(self, request):
        request.side_effect = [self.metadata(), self.created(), self.metadata(), self.metadata(), None]
        proof = verify("ko", self.version, self.fingerprint)
        self.assertEqual(proof, {"language": "ko", "version": self.version,
                                 "fingerprint": self.fingerprint, "source": "default",
                                 "new_session_verified": True})
        post = request.call_args_list[1]
        self.assertEqual(post.args[:2], ("/sessions", "POST"))
        self.assertEqual(post.args[2]["prompt_mode"], "default")
        self.assertEqual(request.call_args_list[2].kwargs, {"token": self.token})
        self.assertEqual(request.call_args.args, ("/sessions/" + self.identity,))
        self.assertEqual(request.call_args.kwargs, {"method": "DELETE", "token": self.token})

    @patch("tuning.runtime._request")
    def test_stale_catalog_never_creates_a_probe(self, request):
        request.return_value = self.metadata(effective_version="previous")
        with self.assertRaisesRegex(ValueError, "effective default"):
            verify("ko", self.version, self.fingerprint)
        self.assertEqual(request.call_count, 1)

    @patch("tuning.runtime._request")
    def test_wrong_fingerprint_or_experiment_cannot_prove_activation(self, request):
        for differing in ({"effective_fingerprint": "v1-" + "7" * 64}, {"source": "experiment"}):
            with self.subTest(differing=differing):
                request.reset_mock()
                request.side_effect = [self.metadata(), self.created(), self.metadata(**differing), None]
                with self.assertRaisesRegex(ValueError, "effective default"):
                    verify("ko", self.version, self.fingerprint)
                self.assertEqual(request.call_args.kwargs["method"], "DELETE")

    @patch("tuning.runtime._request")
    def test_rollback_between_session_and_final_read_invalidates_the_proof(self, request):
        request.side_effect = [self.metadata(), self.created(), self.metadata(),
                               self.metadata(effective_version="previous"), None]
        with self.assertRaisesRegex(ValueError, "effective default"):
            verify("ko", self.version, self.fingerprint)
        self.assertEqual(request.call_args.kwargs["method"], "DELETE")

    @patch("tuning.runtime._manifest_selection")
    @patch("tuning.runtime._request")
    def test_a_published_manifest_needs_pages_render_and_an_authenticated_new_session(self, request, selection):
        selection.return_value = {"base_version": "cozy-test", "version": self.version, "rule": "fixture"}
        request.side_effect = [{"status": "ok", "prompt_release": "published"},
                               self.metadata(), self.created(), self.metadata(), self.metadata(), None]
        proof = verify_published("ko", self.version, self.fingerprint)
        self.assertTrue(proof["new_session_verified"])
        self.assertEqual(selection.call_count, 2)
        self.assertEqual(request.call_args_list[0].args, ("/health",))
        self.assertEqual(request.call_args.kwargs["method"], "DELETE")

    @patch("tuning.runtime._manifest_selection")
    @patch("tuning.runtime._request")
    def test_hosted_gate_rejects_stale_pages_or_a_baked_only_render(self, request, selection):
        selection.return_value = {"version": "stale"}
        with self.assertRaisesRegex(ValueError, "Pages"):
            verify_published("ko", self.version, self.fingerprint)
        request.assert_not_called()
        selection.return_value = {"version": self.version}
        request.return_value = {"status": "ok", "prompt_release": "baked"}
        with self.assertRaisesRegex(ValueError, "Render"):
            verify_published("ko", self.version, self.fingerprint)
        self.assertEqual(request.call_count, 1)

    @patch("tuning.runtime._manifest_selection")
    @patch("tuning.runtime._request")
    def test_manifest_rollback_after_the_session_proof_blocks_activation(self, request, selection):
        selection.side_effect = [{"version": self.version}, {"version": "rolled-back"}]
        request.side_effect = [{"status": "ok", "prompt_release": "published"},
                               self.metadata(), self.created(), self.metadata(), self.metadata(), None]
        with self.assertRaisesRegex(ValueError, "changed during verification"):
            verify_published("ko", self.version, self.fingerprint)
        self.assertEqual(request.call_args.kwargs["method"], "DELETE")

    @patch("tuning.runtime._manifest_selection")
    @patch("tuning.runtime._request")
    def test_pages_must_match_the_approved_selection_before_starting_a_game(self, request, selection):
        approved = {"base_version": "fixture", "version": self.version, "rule": "fixture"}
        selection.return_value = {**approved, "base_version": "different"}
        with self.assertRaisesRegex(ValueError, "approved Git release"):
            verify_published("ko", self.version, self.fingerprint, expected_selection=approved)
        request.assert_not_called()
