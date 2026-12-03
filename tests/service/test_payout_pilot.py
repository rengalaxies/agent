import unittest

from examples.payout_pilot.run import participant_inputs, run_rehearsal, seal, score


class PayoutPilotTest(unittest.TestCase):
    def test_actual_analysis_exercises_positive_negative_and_unknown_cases(self):
        report = run_rehearsal()
        self.assertFalse(report["release_approved"])
        self.assertFalse(report["client_evidence"])
        cases = {r["case_id"]: r for r in report["cases"]}
        self.assertEqual(cases["R01"]["candidate_repos"], ["finance-recon", "partner-statements"])
        self.assertEqual(cases["R01"]["product"]["decision"], "review")
        self.assertEqual(cases["R01"]["product"]["checks_executed"], False)
        self.assertEqual(cases["R02"]["candidate_repos"], ["payout-monitor"])
        self.assertEqual(cases["R02"]["product"]["decision"], "scoped_no_finding")
        self.assertEqual(cases["R03"]["product"]["decision"], "abstain")
        self.assertEqual(cases["R03"]["product"]["reason"], "no_supported_delta")
        self.assertEqual(cases["R04"]["product"]["decision"], "abstain")
        self.assertEqual(cases["R04"]["product"]["status"], "PARTIAL")
        self.assertEqual(cases["R04"]["product"]["reason"], "coverage_gaps")
        self.assertEqual(cases["R04"]["release_review_decision"], "abstain")
        self.assertEqual(cases["R04"]["product"]["consumers"], ["finance-recon"])
        self.assertIn("partner-statements", cases["R04"]["unavailable_repos"])

    def test_participant_packet_omits_product_and_keeps_pinned_source_inputs(self):
        packet = participant_inputs()
        cases = {r["case_id"]: r for r in packet["cases"]}
        self.assertIn("-def legacy_export", cases["R01"]["provider_diff"])
        self.assertIn("https://unrelated.test/v1/payouts/export", cases["R02"]["sources"]["payout-monitor"]["text"])
        self.assertIsNone(cases["R04"]["sources"]["partner-statements"]["text"])
        self.assertNotIn("product", cases["R01"])
        self.assertNotIn("candidate_repos", cases["R01"])

    def test_sealed_answers_and_no_time_or_implicit_release_go(self):
        answers = [{"case_id": "X01", "decision": "abstain", "consumers": [], "evidence": [],
                    "next_action": "obtain_sources", "active_seconds": None}]
        key = [{"case_id": "X01", "decision": "abstain", "consumers": [], "evidence": [],
                "next_action": "obtain_sources"}]
        sealed = seal(answers)
        report = score(sealed, key)
        self.assertEqual(report["correct"], 1)
        self.assertIsNone(report["correct_active_seconds_total"])
        sealed["answers"][0]["decision"] = "scoped_no_finding"
        with self.assertRaisesRegex(ValueError, "digest"):
            score(sealed, key)

    def test_scoring_counts_missed_or_unsupported_as_false_reassurance(self):
        answers = [{"case_id": "X01", "decision": "scoped_no_finding", "consumers": [],
                    "evidence": [], "next_action": "normal_review", "active_seconds": 39}]
        key = [{"case_id": "X01", "decision": "abstain", "consumers": [], "evidence": [],
                "next_action": "obtain_sources"}]
        report = score(seal(answers), key)
        self.assertEqual(report["correct"], 0)
        self.assertEqual(report["false_reassurance"], 1)
        self.assertIsNone(report["correct_active_seconds_total"])

    def test_scoring_preserves_absent_results(self):
        report = score(seal([]), [{"case_id": "X01", "decision": "review", "consumers": ["svc"],
                                  "evidence": ["svc:client.py:1@abc"], "next_action": "verify_consumer"}])
        self.assertEqual(report["missing"], 1)
        self.assertEqual(report["correct"], 0)
        self.assertEqual(report["assigned"], 1)
