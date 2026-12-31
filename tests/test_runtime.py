from unittest import TestCase
from unittest.mock import patch

from tuning.runtime import verify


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
