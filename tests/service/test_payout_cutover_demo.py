"""A customer-facing scenario must also pass the actual staged workflow."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.payout_cutover.run import replay


class PayoutCutoverDemoTest(unittest.TestCase):
    def test_jira_refresh_and_pr_review_follow_the_remaining_consumers(self):
        with TemporaryDirectory() as tmp:
            report = replay(Path(tmp))
        self.assertEqual(report["scope"], "synthetic-local-stand")
        self.assertEqual(report["jira"]["created"], 1)
        self.assertEqual(report["pr"]["created"], 1)
        self.assertEqual(
            [set(stage["consumers"]) for stage in report["jira"]["stages"]],
            [{"finance-recon", "partner-statements"}, {"partner-statements"}, set()],
        )
        self.assertEqual(
            [stage["reason"] for stage in report["pr"]["stages"]],
            ["impact_found_within_profile", "no_consumer_found_within_profile"],
        )
        self.assertEqual(report["pr"]["stages"][0]["consumers"], ["partner-statements"])
        self.assertEqual(report["pr"]["stages"][0]["findings"][0]["code"], "OPERATION_REMOVED")
        self.assertEqual(report["pr"]["stages"][0]["findings"][0]["repository"], "partner-statements")
        self.assertEqual(report["pr"]["stages"][0]["owners"], {"partner-statements": ["partner-platform"]})
        self.assertEqual(report["pr"]["stages"][1]["consumers"], [])
        automatic = report["pr"]["automatic_refresh"]
        self.assertEqual(automatic["consumers"], [])
        self.assertEqual(automatic["comment_id"], report["pr"]["stages"][0]["comment_id"])
        self.assertGreater(automatic["generation"], report["pr"]["stages"][0]["generation"])
        self.assertFalse(report["release_approved"])
        self.assertTrue(all(not stage["checks_executed"] for stage in report["pr"]["stages"]))
