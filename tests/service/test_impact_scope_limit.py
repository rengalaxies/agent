"""A bounded graph walk must not create an apparently complete tracker result."""
from unittest.mock import patch
import unittest

from agent_graph.graph_query import GraphQuery
from tests.service.test_graph_memory import GraphCase


class ImpactScopeLimitTest(GraphCase):
    def setUp(self):
        super().setUp()
        real = GraphQuery.impact

        def cap(self, entity, depth=2, limit=50):
            return real(self, entity, depth=depth, limit=1)

        override = patch.object(GraphQuery, "impact", cap)
        override.start()
        self.addCleanup(override.stop)

    def test_jira_publishes_partial_coverage_and_keeps_supported_paths(self):
        body = self.jira_comment()
        result = self.jira_result()
        self.assertEqual((result["status"], result["reason_code"]), ("PARTIAL", "coverage_gaps"))
        self.assertEqual(len(result["impact_paths"]), 1)
        self.assertIn("impact_scope_truncated", {u["code"] for u in result["unknowns"]})
        self.assertIn("лимита обхода графа", body)

    def test_pr_does_not_certify_complete_coverage_after_a_capped_runtime_lookup(self):
        self.bench.push("pr-7")
        self.bench.drain()
        [job] = [j for j in self.bench.service.store.jobs("github:acme/orders#7") if j["state"] == "DONE"]
        result = job["result"]
        self.assertEqual((result["status"], result["reason_code"]), ("PARTIAL", "coverage_gaps"))
        self.assertTrue(result["findings"])
        self.assertIn("impact_scope_truncated", {u["code"] for u in result["unknowns"]})
        self.assertIn("лимита обхода графа", self.bench.pr_comments()[0]["body"])


class MissingCodeSourceTest(GraphCase):
    def setUp(self):
        super().setUp()
        repo = self.bench.stand.repo("archive")
        hidden = repo.with_name("archive-offline")
        repo.rename(hidden)
        self.addCleanup(hidden.rename, repo)

    def test_jira_keeps_visible_consumer_without_marking_coverage_complete(self):
        body = self.jira_comment()
        doc = self.jira_result()
        self.assertEqual((doc["status"], doc["reason_code"]), ("PARTIAL", "coverage_gaps"))
        self.assertIn({"code": "code_scope_unavailable", "subject": "archive"}, doc["unknowns"])
        self.assertIn("источник кода недоступен", body.lower())
        self.assertIn("reporting", {item["service"]["service"] for item in doc["affected"]})

    def test_pr_keeps_visible_finding_but_missing_consumer_repo_degrades_coverage(self):
        self.bench.push("pr-7")
        self.bench.drain()
        [job] = [j for j in self.bench.service.store.jobs("github:acme/orders#7") if j["state"] == "DONE"]
        doc = job["result"]
        self.assertEqual((doc["status"], doc["reason_code"]), ("PARTIAL", "coverage_gaps"))
        self.assertIn({"code": "code_scope_unavailable", "subject": "archive"}, doc["unknowns"])
        self.assertIn("reporting", {f["consumer"]["service"] for f in doc["findings"]})


if __name__ == "__main__":
    unittest.main()
