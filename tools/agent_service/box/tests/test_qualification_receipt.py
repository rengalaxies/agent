import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.agent_service.box.qualification_receipt import QualificationError, verify_receipt


def checksum(value):
    return hashlib.sha256(value).hexdigest()


class QualificationReceiptTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.report, self.archive, self.manifest = (root / key for key in ("receipt.json", "archive", "manifest.json"))
        self.commit = "a" * 40
        self.archive.write_bytes(b"fixture archive")
        self.manifest.write_text(json.dumps({"code": {"commit": self.commit}}, sort_keys=True), encoding="utf-8")
        self.digest = checksum(self.archive.read_bytes())
        profile = {"result": "PASS", "same_comment": True, "create_requests": 1, "update_requests": 2,
                   "loaded_commit": self.commit, "loaded_manifest_sha256": checksum(self.manifest.read_bytes()),
                   "cases": ["100_to_20", "restore_100", "process_restart"]}
        self.data = {"commit": self.commit, "archive_sha256": self.digest, "supervisor": "process",
                     "scope": "LOOPBACK_FIXTURES_ONLY",
                     "scenarios": {"fresh_install": "PASS", "end_to_end_on_installed_release": "PASS",
                                   "jira_installed_change_fix_restart": "PASS",
                                   "kaiten_installed_change_fix_restart": "PASS"},
                     "bitbucket_tracker_profiles": {"jira": dict(profile), "kaiten": dict(profile)}}

    def check(self):
        self.report.write_text(json.dumps(self.data), encoding="utf-8")
        return verify_receipt(self.report, self.archive, self.manifest, self.commit, self.digest)

    def test_complete_receipt_matches_exact_bytes_and_identity(self):
        self.assertEqual(self.check()["commit"], self.commit)

    def test_rejects_missing_tracker_or_changed_loaded_manifest(self):
        del self.data["bitbucket_tracker_profiles"]["kaiten"]
        with self.assertRaisesRegex(QualificationError, "tracker_profiles"):
            self.check()
        self.data["bitbucket_tracker_profiles"]["kaiten"] = dict(self.data["bitbucket_tracker_profiles"]["jira"])
        self.data["bitbucket_tracker_profiles"]["kaiten"]["loaded_manifest_sha256"] = "b" * 64
        with self.assertRaisesRegex(QualificationError, "tracker_profiles"):
            self.check()

    def test_rejects_changed_archive_or_failed_case(self):
        self.archive.write_bytes(b"wrong archive")
        with self.assertRaisesRegex(QualificationError, "archive_mismatch"):
            self.check()
        self.archive.write_bytes(b"fixture archive")
        self.data["scenarios"]["fresh_install"] = "FAIL"
        with self.assertRaisesRegex(QualificationError, "scenarios"):
            self.check()

    def test_rejects_unproven_comment_update_and_overclaiming_live_scope(self):
        self.data["bitbucket_tracker_profiles"]["jira"]["create_requests"] = True
        with self.assertRaisesRegex(QualificationError, "tracker_profiles"):
            self.check()
        self.data["bitbucket_tracker_profiles"]["jira"]["create_requests"] = 1
        self.data["scope"] = "PRODUCTION"
        with self.assertRaisesRegex(QualificationError, "scope"):
            self.check()
