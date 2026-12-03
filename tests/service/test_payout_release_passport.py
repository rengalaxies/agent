import unittest

from examples.release_passport.payout_demo import run_payout_passport


class PayoutReleasePassportTest(unittest.TestCase):
    def test_real_payout_analysis_then_consumer_checks_retire_old_receipts(self):
        result = run_payout_passport()
        self.assertEqual(result["initial_discovery"], ["partner-statements"])
        self.assertEqual(result["final_discovery"], [])
        self.assertEqual(result["required_consumers_after"], ["finance-recon", "partner-statements"])
        self.assertEqual([check["status"] for check in result["before_checks"]], [200, 404])
        self.assertEqual([check["status"] for check in result["after_checks"]], [200, 200])
        self.assertEqual(result["initial"]["verdict"], "HOLD")
        self.assertEqual(result["stale_receipts"]["verdict"], "HOLD")
        self.assertTrue(any("receipt_binding_mismatch" in x for x in result["stale_receipts"]["reasons"]))
        self.assertEqual(result["fresh_receipts"]["verdict"], "READY_FOR_REVIEW")
        self.assertFalse(result["fresh_receipts"]["release_approved"])
