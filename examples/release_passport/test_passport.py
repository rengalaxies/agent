from dataclasses import replace
import hashlib
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from examples.release_passport.passport import (
    Discovery, Policy, TrustedCheck, compile_plan, evaluate, issue_receipt,
)


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class PassportTest(unittest.TestCase):
    def setUp(self):
        self.ops = "GET https://payouts.test/v1/payouts/export"
        self.keys = {name: Ed25519PrivateKey.generate() for name in ("finance", "partners")}
        self.checks = tuple(TrustedCheck(name, "export-parity", sha(name + " spec"),
                                        "ci-demo", key.public_key().public_bytes_raw().hex())
                            for name, key in self.keys.items())
        self.policy = Policy("payout-retirement-v1", "synthetic", "payouts", self.ops, self.checks, ())
        self.findings = Discovery("synthetic", "payouts", self.ops, ("finance", "partners"), True, True)
        self.pins = {"provider_source": sha("source"), "artifact": sha("runnable fixture"),
                     "consumers": {"finance": sha("fin-v2"), "partners": sha("partner-v2")}}
        self.plan = compile_plan(self.policy, self.findings, nonce="candidate-1", **self.pins)
        self.now = 1000

    def receipt(self, check, *, plan=None, key=None, status="PASS", start=900, end=1100):
        return issue_receipt(plan or self.plan, check, key or self.keys[check.consumer],
                             result=status, result_sha256=sha("evidence " + check.consumer), issued_at=start,
                             expires_at=end)

    def gate(self, receipts, *, plan=None, policy=None):
        return evaluate(policy or self.policy, plan or self.plan, receipts, now=self.now)

    def test_partial_and_zero_hold_and_all_pass_only_ready_for_review(self):
        self.assertEqual(self.gate([]).verdict, "HOLD")
        self.assertEqual(self.gate([self.receipt(self.checks[0])]).verdict, "HOLD")
        verdict = self.gate([self.receipt(c) for c in self.checks])
        self.assertEqual(verdict.verdict, "READY_FOR_REVIEW")
        self.assertFalse(verdict.release_approved)

    def test_failure_error_expiry_and_wrong_consumer_signer_hold(self):
        good = self.receipt(self.checks[1])
        for bad in (self.receipt(self.checks[0], status="FAIL"),
                    self.receipt(self.checks[0], status="ERROR"),
                    self.receipt(self.checks[0], start=800, end=self.now),
                    self.receipt(self.checks[0], key=self.keys["partners"])):
            with self.subTest(receipt=bad):
                self.assertEqual(self.gate([bad, good]).verdict, "HOLD")

    def test_revalidation_retains_discovered_obligations_and_rejects_stale_receipts(self):
        migrated = replace(self.findings, consumers=())
        prior_receipts = [self.receipt(c) for c in self.checks]
        next_plan = compile_plan(self.policy, migrated, prior=self.plan, nonce="candidate-2", **self.pins)
        self.assertEqual(set(next_plan.required_consumers), {"finance", "partners"})
        self.assertEqual(self.gate(prior_receipts, plan=next_plan).verdict, "HOLD")
        self.assertEqual(self.gate([self.receipt(c, plan=next_plan) for c in self.checks],
                                   plan=next_plan).verdict, "READY_FOR_REVIEW")

    def test_provider_source_artifact_consumer_drift_and_missing_code_hold(self):
        signed = [self.receipt(c) for c in self.checks]
        for overrides in ({"provider_source": sha("new source")},
                          {"artifact": sha("new artifact")},
                          {"consumers": {**self.pins["consumers"], "finance": sha("new consumer")}}):
            plan = compile_plan(self.policy, self.findings, nonce="candidate-1", **{**self.pins, **overrides})
            self.assertEqual(self.gate(signed, plan=plan).verdict, "HOLD")
        missing = compile_plan(self.policy, replace(self.findings, code_present=False), nonce="candidate-2",
                               prior=self.plan, **self.pins)
        self.assertEqual(self.gate([self.receipt(c, plan=missing) for c in self.checks], plan=missing).verdict,
                         "HOLD")

    def test_new_discovered_consumer_has_no_implicit_trust_and_no_zero_consumer_release(self):
        for names in (("finance", "partners", "unknown"), ()):
            plan = compile_plan(self.policy, replace(self.findings, consumers=names), nonce="candidate-1",
                                **self.pins)
            self.assertEqual(self.gate([], plan=plan).verdict, "HOLD")

    def test_empty_first_discovery_never_substitutes_policy_for_missing_coverage(self):
        single = replace(self.policy, mandatory=("finance",))
        plan = compile_plan(single, replace(self.findings, consumers=()), nonce="first", **self.pins)
        verdict = self.gate([self.receipt(self.checks[0], plan=plan)], policy=single, plan=plan)
        self.assertEqual(verdict.verdict, "HOLD")
        self.assertIn("empty_discovery_without_prior_plan", verdict.reasons)

    def test_policy_check_spec_change_and_payload_tampering_cannot_authorize_review(self):
        original = self.receipt(self.checks[0])
        tampered = replace(original, payload={**original.payload, "result_sha256": sha("not signed")})
        self.assertIn("invalid_consumer_signature:finance/export-parity",
                      self.gate([tampered, self.receipt(self.checks[1])]).reasons)
        changed = replace(self.checks[0], spec_sha256=sha("updated specification"))
        policy = replace(self.policy, checks=(changed, self.checks[1]))
        plan = compile_plan(policy, self.findings, nonce="candidate-2", prior=self.plan, **self.pins)
        self.assertIn("receipt_binding_mismatch:finance/export-parity",
                      self.gate([original, self.receipt(self.checks[1], plan=plan)],
                                policy=policy, plan=plan).reasons)

    def test_nonadjacent_nonce_reuse_cannot_replay_old_receipts(self):
        second = compile_plan(self.policy, self.findings, nonce="middle", prior=self.plan, **self.pins)
        third = compile_plan(self.policy, self.findings, nonce=self.plan.nonce, prior=second, **self.pins)
        self.assertNotEqual(third.sha256, self.plan.sha256)
        self.assertEqual(self.gate([self.receipt(c) for c in self.checks], plan=third).verdict, "HOLD")
