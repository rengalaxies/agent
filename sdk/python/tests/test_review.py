import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from impactmap_sdk import ReviewError, ReviewScope, build_review

FIXTURE = Path(__file__).parent / "fixtures"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads((FIXTURE / "payout-result.json").read_text())
        self.scope = json.loads((FIXTURE / "payout-scope.json").read_text())

    def review(self):
        return build_review(self.raw, ReviewScope.model_validate(self.scope))

    def test_real_payout_cutover_yields_handoff_not_green_light(self):
        brief = self.review()
        self.assertEqual(brief.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertFalse(brief.release_authorized)
        self.assertEqual(brief.provider_revision.repository, "payouts")
        self.assertEqual(brief.provider_revision.base_sha, self.scope["provider_revision"]["base_sha"])
        self.assertEqual(brief.provider_revision.head_sha, self.scope["provider_revision"]["head_sha"])
        [consumer] = brief.consumers
        self.assertEqual(consumer.service, "partner-statements")
        self.assertEqual(consumer.owner.status, "KNOWN")
        self.assertEqual([t.team for t in consumer.owner.teams], ["partner-platform"])
        self.assertEqual([f.code for f in consumer.findings], ["OPERATION_REMOVED"])
        self.assertTrue(consumer.proposed_checks)
        self.assertTrue(consumer.code_evidence_ids)
        self.assertTrue(all(e.commit and e.blob for e in brief.pinned_code_evidence))
        self.assertIn("requirement_unknown", {blocker.code for blocker in brief.coverage_blockers})
        self.assertEqual(brief.evidence_verification, "PRODUCER_METADATA_ONLY")

    def test_scope_missing_wrong_tuple_revoked_or_foreign_fails_closed(self):
        for patch in (
            {"request_id": "another-valid-request"},
            {"resource_version": "another-valid-release"},
            {"environment": "production"},
            {"repositories": ["payouts"]},
            {"ownership_sources": []},
            {"provider_revision": None},
            {"provider_revision": self.scope["provider_revision"] | {"head_sha": "a" * 40}},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(ReviewError):
                    build_review(self.raw, ReviewScope.model_validate(self.scope | patch))
        self.raw["affected"][0]["service"]["installation_id"] = "foreign-installation"
        with self.assertRaisesRegex(ReviewError, "scope_mismatch"):
            self.review()

    def test_unsupported_missing_evidence_or_unpinned_cannot_be_reviewed(self):
        original = copy.deepcopy(self.raw)
        for variant, expected in (("version", "unsupported_schema_major"), ("reference", "invalid_document"),
                                  ("worktree", "unpinned_snapshot")):
            with self.subTest(variant=variant):
                self.raw = copy.deepcopy(original)
                if variant == "version":
                    self.raw["schema_version"] = "9.0"
                if variant == "reference":
                    self.raw["checks"][0]["claim_refs"] = ["nonexistent"]
                if variant == "worktree":
                    self.raw["snapshots"][0].update(mode="WORKTREE", commit=None, tree=None)
                with self.assertRaisesRegex(ReviewError, expected):
                    self.review()

    def test_cli_emits_only_structured_bundle_and_rejects_duplicate_keys(self):
        base = [sys.executable, "-m", "impactmap_sdk", "--scope", str(FIXTURE / "payout-scope.json")]
        success = subprocess.run(base + [str(FIXTURE / "payout-result.json")], capture_output=True, text=True)
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertFalse(json.loads(success.stdout)["release_authorized"])
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            bad = Path(temp) / "bad.json"
            bad.write_text('{"secret":"do-not-echo","secret":2}')
            failure = subprocess.run(base + [str(bad)], capture_output=True, text=True)
        self.assertEqual(failure.returncode, 2)
        self.assertEqual(failure.stdout, "")
        self.assertEqual(json.loads(failure.stderr)["error"], "invalid_json")
        self.assertNotIn("do-not-echo", failure.stderr)

    def test_historical_evidence_is_visible_but_not_promoted_to_result_pins(self):
        evidence = self.raw["evidence"][1]
        evidence["commit"] = "e" * 40
        evidence["freshness"].update(status="STALE", reasons=["basis_changed"])
        brief = self.review()
        locator = next(item for item in brief.pinned_code_evidence if item.id == evidence["id"])
        self.assertFalse(locator.belongs_to_result_snapshots)
        self.assertEqual(locator.producer_freshness.status, "STALE")
        self.assertIn(("code_evidence_outside_result_pins", evidence["id"]),
                      {(item.code, item.subject) for item in brief.coverage_blockers})
        self.assertFalse(brief.release_authorized)
