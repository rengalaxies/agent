"""Typed retirement discovery must not outlive or misstate reviewed source pins."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from examples.release_passport.passport import (
    Policy, TrustedCheck, compile_plan, discovery_from_result, evaluate, issue_receipt,
)

FIXTURE = Path(__file__).resolve().parents[2] / "sdk/python/tests/fixtures/payout-result.json"
PROVIDER, CONSUMER = "payouts", "partner-statements"


class DiscoveryFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.original = json.loads(FIXTURE.read_text(encoding="utf-8"))
        # Positive control: isolate coverage flags from the fixture's known
        # unsupported-call gap. Other semantics, including consumer refs, remain.
        self.original["gaps"] = []
        heads = [s["commit"] for s in self.original["snapshots"]
                 if s["role"] == "head" and s["repository"] == PROVIDER]
        self.provider_sha, = heads
        self.consumer_sha, = [s["commit"] for s in self.original["snapshots"]
                              if s["role"] == "consumer" and s["repository"] == CONSUMER]
        self.key = Ed25519PrivateKey.generate()
        self.check = TrustedCheck(CONSUMER, "export-parity", "e" * 64, "test-ci",
                                  self.key.public_key().public_bytes_raw().hex())
        self.policy = Policy("fixture-policy", "payout-demo/synthetic", PROVIDER,
                             "GET /v1/payouts/export", (self.check,), ())

    def compile(self, raw, *, pin=None, prior=None, nonce="fixture-review"):
        found = discovery_from_result(raw, provider=PROVIDER, provider_source=self.provider_sha)
        plan = compile_plan(self.policy, found, provider_source=self.provider_sha, artifact="a" * 64,
                            consumers={CONSUMER: pin or self.consumer_sha}, nonce=nonce, prior=prior)
        return found, plan

    def evaluate(self, plan, now=50):
        receipt = issue_receipt(plan, self.check, self.key, result="PASS", result_sha256="a" * 64,
                                issued_at=10, expires_at=90)
        return evaluate(self.policy, plan, [receipt], now=now)

    def test_found_consumer_retains_exact_git_basis_but_not_mismatched_ci_pin(self):
        found, plan = self.compile(self.original)
        self.assertEqual(found.consumers, (CONSUMER,))
        self.assertEqual(self.evaluate(plan).verdict, "READY_FOR_REVIEW")
        _, different_pin = self.compile(self.original, pin="b" * 40)
        result = self.evaluate(different_pin)
        self.assertEqual(result.verdict, "HOLD")
        self.assertIn(f"consumer_discovery_pin_mismatch:{CONSUMER}", result.reasons)

    def test_missing_truncated_or_stale_sources_do_not_hide_positive_findings(self):
        cases = []
        for code in ("impact_scope_truncated", "code_scope_unavailable"):
            changed = deepcopy(self.original)
            changed["unknowns"].append({"code": code, "subject": None})
            cases.append(changed)
        changed = deepcopy(self.original)
        changed["source_freshness"] = [
            f for f in changed["source_freshness"] if f["source_id"] != CONSUMER]
        cases.append(changed)
        changed = deepcopy(self.original)
        for row in changed["source_freshness"]:
            if row["source_id"] == CONSUMER:
                row["freshness"]["status"] = "STALE"
        cases.append(changed)
        changed = deepcopy(self.original)
        for row in changed["evidence"]:
            if row.get("repository") == CONSUMER and row["origin"] == "code":
                row["freshness"]["status"] = "STALE"
        cases.append(changed)
        for changed in cases:
            with self.subTest(changed=changed["unknowns"]):
                found, plan = self.compile(changed)
                self.assertEqual(found.consumers, (CONSUMER,))
                self.assertFalse(found.complete)
                self.assertEqual(self.evaluate(plan).verdict, "HOLD")

    def test_malformed_consumer_snapshot_role_does_not_count_as_consumer_pin(self):
        changed = deepcopy(self.original)
        for row in changed["snapshots"]:
            if row["repository"] == CONSUMER:
                row["role"] = "head"
        found, plan = self.compile(changed)
        self.assertEqual(found.consumers, (CONSUMER,))
        self.assertIn(f"missing_consumer_discovery_pin:{CONSUMER}", plan.blockers)
        self.assertEqual(self.evaluate(plan).verdict, "HOLD")

    def test_retained_consumer_still_needs_current_typed_pin_after_migration(self):
        _, prior = self.compile(self.original)
        changed = deepcopy(self.original)
        changed["findings"] = []
        changed["affected"] = []
        changed["status"] = "ABSTAINED"
        changed["reason_code"] = "no_consumer_found_within_profile"
        found, ready = self.compile(changed, prior=prior, nonce="after-removal")
        self.assertEqual(found.consumers, ())
        self.assertEqual(self.evaluate(ready).verdict, "READY_FOR_REVIEW")
        _, mismatch = self.compile(changed, prior=prior, pin="c" * 40, nonce="after-removal")
        self.assertEqual(self.evaluate(mismatch).verdict, "HOLD")

    def test_receipt_remains_fresh_but_discovery_source_window_expires(self):
        changed = deepcopy(self.original)
        for row in changed["source_freshness"]:
            if row["source_id"] == CONSUMER:
                row["freshness"]["valid_until"] = "1970-01-01T00:01:00Z"
        found, plan = self.compile(changed)
        self.assertTrue(found.complete)
        self.assertEqual(self.evaluate(plan, now=59).verdict, "READY_FOR_REVIEW")
        self.assertIn("discovery_source_window_not_current", self.evaluate(plan, now=60).reasons)

    def test_snapshot_and_ci_pin_cannot_substitute_different_callsite_evidence_revision(self):
        changed = deepcopy(self.original)
        new = "d" * 40
        for row in changed["snapshots"]:
            if row["repository"] == CONSUMER and row["role"] == "consumer":
                row["commit"] = new
        found, plan = self.compile(changed, pin=new)
        self.assertEqual(found.consumers, (CONSUMER,))
        self.assertFalse(found.complete)
        self.assertEqual(self.evaluate(plan).verdict, "HOLD")
