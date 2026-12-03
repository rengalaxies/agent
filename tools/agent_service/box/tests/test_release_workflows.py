"""Release/promotion boundaries for the offline qualification CI."""
from pathlib import Path
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[4] / ".github" / "workflows"


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


class ReleaseWorkflowTest(unittest.TestCase):
    def test_publish_depends_on_read_only_artifact_smoke(self):
        definition = workflow("agent-service-release.yml")
        self.assertEqual(definition["permissions"], {"contents": "read"})
        jobs = definition["jobs"]
        self.assertIn("qualify", jobs)
        qualify = jobs["qualify"]
        self.assertNotIn("permissions", qualify)
        self.assertNotIn("GH_TOKEN", str(qualify))
        self.assertEqual(jobs["release"]["needs"], "qualify")
        self.assertEqual(jobs["release"]["permissions"], {"contents": "write"})
        self.assertEqual(jobs["install-published"]["needs"], "release")
        self.assertEqual(jobs["recovery-published"]["needs"], "release")
        steps = [step.get("name") for step in qualify["steps"]]
        self.assertLess(steps.index("Smoke the built archive on loopback"),
                        steps.index("Pass qualified bytes to publication"))

    def test_write_job_rechecks_and_publishes_the_qualification_receipt(self):
        definition = workflow("agent-service-release.yml")["jobs"]
        self.assertIn("qualification_sha", definition["qualify"]["outputs"])
        upload = next(step for step in definition["qualify"]["steps"]
                      if step.get("name") == "Pass qualified bytes to publication")
        self.assertIn("dist/A/qualification.json", upload["with"]["path"])
        steps = {step["name"]: step for step in definition["release"]["steps"] if "name" in step}
        self.assertIn("qualification_receipt.py", steps["Check exact qualified bytes before publication"]["run"])
        self.assertIn("QUALIFICATION_SHA", steps["Download the published asset and verify it"]["run"])
        self.assertIn("dist/A/qualification.json", steps["Publish (refuses an existing tag)"]["run"])

    def test_archive_gate_requires_both_tracker_profiles(self):
        script = (WORKFLOWS.parents[1] / "tools/agent_service/box/qualify_archive.sh").read_text(encoding="utf-8")
        self.assertIn('"kaiten_installed_change_fix_restart": "PASS"', script)
        self.assertIn('"jira_same_comment_updated"', script)

    def test_candidate_smoke_precedes_positive_qualification_evidence(self):
        steps = workflow("pilot-candidate.yml")["jobs"]["qualify"]["steps"]
        names = [step.get("name") for step in steps]
        self.assertLess(names.index("Smoke the built archive on loopback"),
                        names.index("Record candidate qualification"))
