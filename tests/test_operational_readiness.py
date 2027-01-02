import json
from contextlib import contextmanager
from unittest import TestCase

from test_round_activation import Database
from tuning.operational_readiness import ROLE_ENV, assess_connections


class OperationalReadinessTests(TestCase):
    def probe(self, identities, *, no_credential=None, error=None, statuses=None):
        statuses = statuses or {}
        urls = {stage: "fixture-connection-for-" + stage for stage in ROLE_ENV if stage != no_credential}
        used = []

        @contextmanager
        def connect(url, **options):
            used.append(options["sslmode"])
            stage = url.removeprefix("fixture-connection-for-")
            if stage == error:
                raise ValueError("Fixture private connection string must not be printed.")
            yield Database((statuses.get(stage, "ready"),), identities[stage])

        verdict = assess_connections(connect, urls)
        self.assertEqual(used, ["verify-full"] * len(urls))
        self.assertNotIn("fixture-", json.dumps(verdict))
        return verdict

    @staticmethod
    def identities():
        return {stage: ("fixture-login-for-" + stage, "fixture-private-instance", True) for stage in ROLE_ENV}

    def test_only_one_database_with_six_distinct_logins_and_current_retention_is_ready(self):
        identities = self.identities()
        verdict = self.probe(identities)
        self.assertEqual(verdict["status"], "ready")
        self.assertTrue(verdict["separated_logins"])
        self.assertTrue(verdict["retention_current"])
        identities["rollback"] = identities["publish"]
        verdict = self.probe(identities)
        self.assertEqual(verdict["status"], "not_ready")
        self.assertFalse(verdict["separated_logins"])
        identities = self.identities()
        identities["publish"] = ("fixture-unique", "fixture-other-instance", True)
        self.assertFalse(self.probe(identities)["same_database"])
        identities = self.identities()
        identities["retention"] = ("fixture-unique", "fixture-private-instance", False)
        self.assertFalse(self.probe(identities)["retention_current"])

    def test_missing_overprivileged_and_unreachable_roles_fail_without_leaking_principals(self):
        result = self.probe(self.identities(), no_credential="intake", error="activation",
                            statuses={"publish": "excess_privileges"})
        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["roles"]["intake"], "missing_connection")
        self.assertEqual(result["roles"]["activation"], "connection_or_probe_failed")
        self.assertEqual(result["roles"]["publish"], "excess_privileges")
