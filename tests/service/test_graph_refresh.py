"""Local Jira/graph stand: refresh only a published result whose inputs changed."""
import tempfile
import unittest
from pathlib import Path

from agent_service.smoke import SmokeBench, load_stand_module
from tests.graph.test_graph_store import add_branch


class GraphRefreshTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bench = SmokeBench(Path(tmp.name), ownership=False)
        self.addCleanup(self.bench.close)
        self.bench.github.prs.clear()
        self.bench.jira.add_issue(10013, "ORD-13", "ORD", "Billing: change GET /orders", "")
        self.bench.service.reconcile()
        self.bench.drain()

    def resource(self, issue=10012):
        return self.bench.service.store.resource(f"jira:{issue}")

    def head(self, repository, branch):
        self.bench.github.branches[(f"acme/{repository}", "main")] = branch

    def remove_reporting_call(self):
        stand = load_stand_module()
        revised = add_branch(self.bench.stand, "reporting", "no-orders-call", {
            "client.py": 'def load_day(day):\n    return []\n',
            "requirements.md": stand.REPORTING_REQUIREMENTS,
        })
        self.head("reporting", revised)

    def test_only_relevant_consumer_change_refreshes_same_comment_after_restart(self):
        before = self.resource()
        unaffected = self.resource(10013)
        self.head("orders", self.bench.stand.head("orders", "readme-only"))
        self.bench.service.reconcile()
        self.bench.drain()
        self.assertEqual(self.resource()["generation"], before["generation"])
        self.assertEqual(self.resource(10013)["generation"], unaffected["generation"])

        self.remove_reporting_call()
        outcome = self.bench.service.reconcile()
        self.assertEqual(outcome["graph_reanalysed"], 1)
        self.assertEqual(self.resource()["generation"], before["generation"] + 1)
        self.assertEqual(self.resource()["version"], before["version"])
        self.assertEqual(self.resource(10013)["generation"], unaffected["generation"])
        self.assertEqual(self.resource()["comment_id"], before["comment_id"])
        self.bench.service = self.bench._service()  # new worker on same SQLite state
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)
        self.bench.drain()
        self.assertEqual(self.resource()["published_generation"], before["generation"] + 1)
        self.assertEqual(self.resource()["comment_id"], before["comment_id"])
        [comment] = self.bench.jira.comments["10012"]
        self.assertEqual(str(comment["id"]), before["comment_id"])
        result = self.bench.service.store.jobs("jira:10012")[-1]["result"]
        self.assertEqual({a["service"]["service"] for a in result["affected"]}, {"archive"})
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)

    def test_real_jira_edit_takes_priority_without_duplicate_graph_job(self):
        before = self.resource()
        self.remove_reporting_call()
        self.bench.jira.set_summary(10012, "Orders: change GET /orders pagination")
        self.bench.deliver_jira("jira:issue_updated", "issue_generic")
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)
        self.assertEqual(self.resource()["generation"], before["generation"])
        self.bench.drain()
        after = self.resource()
        self.assertEqual(after["generation"], before["generation"] + 1)
        self.assertNotEqual(after["version"], before["version"])
        self.assertEqual(after["comment_id"], before["comment_id"])
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)

    def test_unavailable_code_defers_until_reconciliation_can_verify_the_change(self):
        before = self.resource()
        self.head("reporting", "f" * 40)
        outcome = self.bench.service.reconcile()
        self.assertEqual(outcome["graph_reanalysed"], 0)
        self.assertEqual(self.resource()["generation"], before["generation"])
        self.assertIn("UNAVAILABLE", {row.get("status") for row in outcome["graph"]})
        self.remove_reporting_call()
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 1)
        self.bench.drain()
        self.assertEqual(self.resource()["comment_id"], before["comment_id"])

    def test_graph_comparison_failure_is_retried_next_reconcile_without_queuing_stale_work(self):
        from unittest.mock import patch

        from agent_graph.contracts import GraphError

        before = self.resource()
        self.remove_reporting_call()
        with patch.object(self.bench.analyzer, "published_jira_dependency_bases", side_effect=GraphError("busy")):
            self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)
        self.assertEqual(self.resource()["generation"], before["generation"])
        self.assertIn("jira_graph_refresh_failed", {n["kind"] for n in self.bench.service.store.notices()})
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 1)
        self.bench.drain()
        self.assertNotIn("jira_graph_refresh_failed", {n["kind"] for n in self.bench.service.store.notices()})
