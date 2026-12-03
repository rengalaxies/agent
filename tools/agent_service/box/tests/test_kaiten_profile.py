"""Operator preflight exercises real strict configuration and pinned local Git."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_service.smoke import load_stand_module
from tools.agent_service.box import bootstrap, kaiten_profile as profile


class KaitenProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.stand = load_stand_module().build_stand(Path(tmp.name) / "fixture")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.policy = self.root / "policy.json"
        self.document = self.stand.policy(repositories=["orders", "reporting"])
        self.config = self.root / "profile.json"
        self.data = {
            "installation_id": self.document["installation_id"],
            "environment": self.document["environment"],
            "state_path": str(self.root / "queue/service.sqlite"),
            "dry_run_dir": str(self.root / "dry-run"),
            "core": {"policy_path": str(self.policy), "state_dir": str(self.root / "graph")},
            "bitbucket": {"api_base": "http://127.0.0.1:1000/2.0", "mode": "kaiten_delivery",
                          "workspace": "synthetic", "workspace_uuid": "11111111-1111-1111-1111-111111111111",
                          "repositories": {
                              "orders": {"uuid": "22222222-2222-2222-2222-222222222222", "repository_id": "orders"},
                              "reporting": {"uuid": "33333333-3333-3333-3333-333333333333", "repository_id": "reporting"},
                          }, "auth": {"email_env": "TEST_EMAIL", "token_env": "TEST_BITBUCKET_TOKEN"}},
            "kaiten": {"base_url": "http://127.0.0.1:1001", "board_ids": ["20"], "bot_id": "7",
                       "token_env": "TEST_KAITEN_TOKEN",
                       "bindings": {"bitbucket:11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222#7": "12"}},
            "allow_loopback_http": True,
        }
        self.env = {"TEST_EMAIL": "fixture@example.invalid", "TEST_BITBUCKET_TOKEN": "fixture-bb-value",
                    "TEST_KAITEN_TOKEN": "fixture-kt-value"}

    def validate(self, *, fixture=True, live=False):
        self.policy.write_text(json.dumps(self.document))
        self.config.write_text(json.dumps(self.data))
        return profile.validate(self.config, self.root, fixture=fixture, allow_live=live, env=self.env)

    def test_default_is_dry_run_and_checks_no_network_or_state_mutation(self):
        cfg = self.validate()
        self.assertEqual(cfg.publication, "dry_run")
        self.assertEqual({p.name for p in self.root.iterdir()}, {"profile.json", "policy.json"})

    def test_live_needs_separate_explicit_flag(self):
        self.data["publication"] = "live"
        with self.assertRaisesRegex(profile.ProfileError, "^explicit_live_flag_required$"):
            self.validate()
        self.assertEqual(self.validate(live=True).publication, "live")

    def test_loopback_is_opt_in_and_cannot_mix_real_endpoints(self):
        with self.assertRaisesRegex(profile.ProfileError, "^fixture_scope_mismatch$"):
            self.validate(fixture=False)
        self.data["kaiten"]["base_url"] = "https://example.invalid"
        with self.assertRaisesRegex(profile.ProfileError, "^fixture_scope_mismatch$"):
            self.validate()

    def test_state_escape_and_missing_pin_rejected(self):
        self.data["core"]["state_dir"] = str(self.root / "not-the-profile-graph")
        with self.assertRaisesRegex(profile.ProfileError, "^profile_state_layout_mismatch$"):
            self.validate()
        self.data["core"]["state_dir"] = str(self.root / "graph")
        self.document["repositories"][0]["revision"] = "a" * 40
        with self.assertRaisesRegex(profile.ProfileError, "^mirror_pin_unavailable$"):
            self.validate()

    def test_policy_scope_and_missing_credentials_are_distinct_safe_errors(self):
        self.document["environment"] = "other"
        with self.assertRaisesRegex(profile.ProfileError, "^policy_scope_mismatch$"):
            self.validate()
        self.document["environment"] = self.data["environment"]
        del self.env["TEST_KAITEN_TOKEN"]
        with self.assertRaisesRegex(profile.ProfileError, "^credentials_missing$"):
            self.validate()

    def test_live_cannot_reuse_dry_run_state_and_unmarked_data_is_refused(self):
        cfg = self.validate()
        profile.reserve_state(self.root, cfg, fixture=True)
        profile.reserve_state(self.root, cfg, fixture=True)
        self.data["publication"] = "live"
        with self.assertRaisesRegex(profile.ProfileError, "^profile_state_identity_mismatch$"):
            profile.reserve_state(self.root, self.validate(live=True), fixture=True)
        (self.root / "profile-state.json").unlink()
        (self.root / "queue").mkdir()
        (self.root / "queue/service.sqlite").write_text("existing")
        with self.assertRaisesRegex(profile.ProfileError, "^unmanaged_profile_state$"):
            profile.reserve_state(self.root, cfg, fixture=True)

    def test_staging_requires_expected_manifest_before_touching_destination(self):
        with patch.object(bootstrap, "stage") as stage:
            with self.assertRaisesRegex(bootstrap.StageError, "^installed_release_pin_mismatch$"):
                bootstrap.stage_kaiten(self.root / "absent", "a" * 40, "b" * 64,
                                       release=type("Release", (), {
                                           "SHA": profile.HEX_COMMIT,
                                           "verify_tree": staticmethod(lambda _: ({"code": {"commit": "a" * 40}}, "c" * 64)),
                                       }),
                                       layout=None)
            stage.assert_not_called()
            self.assertFalse((self.root / "absent").exists())
