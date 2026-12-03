import tempfile
import unittest
from pathlib import Path

from agent_service.smoke import SmokeBench, load_stand_module
from tests.graph.test_graph_store import add_branch
from tests.service.test_graph_memory import GraphCase


class ScopedPrRefreshTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bench = SmokeBench(Path(temp.name), ownership=False)
        self.addCleanup(self.bench.close)
        self.bench.github.set_head("acme/orders", 7, self.bench.stand.head("orders", "pr-7"))
        self.bench.github.add_pr("acme/orders", 8, head=self.bench.stand.head("orders", "readme-only"),
                                 base=self.bench.stand.head(), title="Documentation")
        self.bench.service.reconcile()
        self.bench.drain()

    def resource(self, pr=7):
        return self.bench.service.store.resource(f"github:acme/orders#{pr}")

    def remove_reporting_dependency(self):
        head = add_branch(self.bench.stand, "reporting", "no-orders-call", {
            "client.py": "def load_day(day):\n    return []\n",
            "requirements.md": load_stand_module().REPORTING_REQUIREMENTS,
        })
        self.bench.github.branches[("acme/reporting", "main")] = head

    def test_same_tuple_refreshes_only_changed_pr_and_reuses_native_comment_after_restart(self):
        old = self.resource()
        no_scope = self.resource(8)
        stem = load_stand_module().REPORTING_CLIENT
        head = add_branch(self.bench.stand, "reporting", "docs-only", {
            "client.py": stem, "README.md": "Documentation.",
            "requirements.md": load_stand_module().REPORTING_REQUIREMENTS,
        })
        self.bench.github.branches[("acme/reporting", "main")] = head
        self.bench.service.reconcile()
        self.assertEqual(self.resource()["generation"], old["generation"])
        self.remove_reporting_dependency()
        self.bench.service.reconcile()
        self.assertEqual(self.resource()["generation"], old["generation"] + 1)
        self.assertEqual(self.resource()["version"], old["version"])
        self.assertEqual(self.resource(8)["generation"], no_scope["generation"])
        self.bench.service = self.bench._service()
        self.bench.service.reconcile()
        self.assertEqual(self.resource()["generation"], old["generation"] + 1)
        self.bench.drain()
        self.assertEqual(self.resource()["comment_id"], old["comment_id"])
        result = self.bench.service.store.jobs("github:acme/orders#7")[-1]["result"]
        self.assertNotIn("reporting", {f["consumer"]["service"] for f in result["findings"]})

    def test_new_provider_tuple_and_closure_cannot_open_background_pr_job(self):
        old = self.resource()
        self.remove_reporting_dependency()
        self.bench.github.set_head("acme/orders", 7, self.bench.stand.head("orders", "readme-only"))
        self.bench.service.reconcile()
        self.assertEqual(self.resource()["generation"], old["generation"])
        self.bench.github.prs[("acme/orders", 7)]["state"] = "closed"
        self.bench.drain()
        self.assertTrue(self.resource()["closed"])
        self.assertEqual(self.resource()["generation"], old["generation"])

    def test_refresh_scan_advances_past_a_pending_pr_and_resumes_after_restart(self):
        from agent_service.envelope import EventEnvelope, digest

        store = self.bench.service.store
        store.limits.refresh_scan_limit = 1
        store.limits.refresh_max_pending = 1
        store.checkpoint("graph_refresh_position", "")
        resource = self.resource()
        reason = "example_pending_delivery"
        event = EventEnvelope(provider="github", source="acme/orders", event_id=reason,
                              event_kind="pull_request", resource_id=resource["resource_id"],
                              payload_digest=digest(reason), received_at=store.clock())
        store.add_event(event)
        store.defer_event(dict(provider="github", event_id=reason, resource_id=resource["resource_id"], attempts=0),
                          reason, delay=3600)
        jira = store.resource("jira:10012")
        self.remove_reporting_dependency()
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)
        self.assertEqual(store.checkpoint("graph_refresh_position"), resource["resource_id"])
        self.bench.service = self.bench._service()
        self.bench.service.store.limits.refresh_scan_limit = 1
        self.bench.service.store.limits.refresh_max_pending = 1
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 0)  # README-only PR #8
        self.assertEqual(self.bench.service.reconcile()["graph_reanalysed"], 1)  # next: Jira
        self.assertEqual(self.resource()["generation"], resource["generation"])
        self.assertEqual(store.resource("jira:10012")["generation"], jira["generation"] + 1)
        self.bench.drain()
        self.assertEqual(store.resource("jira:10012")["comment_id"], jira["comment_id"])

    def test_legacy_rebuild_caps_inflight_jobs_and_resumes_cursor(self):
        store = self.bench.service.store
        store.limits.refresh_scan_limit = 1
        store.limits.refresh_max_pending = 1
        targets = ["github:acme/orders#7", "github:acme/orders#8", "jira:10012"]
        before = {rid: store.resource(rid)["generation"] for rid in targets}
        store.checkpoint("analysis_basis", "legacy")
        self.assertEqual(self.bench.service.reconcile()["reanalysed"], 1)
        self.assertEqual(self.bench.service.reconcile()["reanalysed"], 0)  # still occupied
        self.assertEqual(store.checkpoint("analysis_basis"), "legacy")
        self.bench.service = self.bench._service()
        self.bench.service.store.limits.refresh_scan_limit = 1
        self.bench.service.store.limits.refresh_max_pending = 1
        for _ in range(2):
            self.bench.drain()
            self.assertEqual(self.bench.service.reconcile()["reanalysed"], 1)
        self.bench.drain()
        self.assertEqual(self.bench.service.reconcile()["reanalysed"], 0)
        self.assertTrue(all(store.resource(rid)["generation"] == before[rid] + 1 for rid in targets))
        self.assertNotEqual(store.checkpoint("analysis_basis"), "legacy")


class ScopedPrRuntimeRefreshTest(GraphCase):
    runtime = True

    def test_new_runtime_only_consumer_refreshes_affected_pr(self):
        self.bench.push("pr-7")
        self.bench.drain()
        store = self.bench.service.store
        rid = "github:acme/orders#7"
        self.bench.service.reconcile()  # initialization of the global analysis-basis record
        self.bench.drain()
        before = store.resource(rid)
        self.write_segment([dict(client="reporting", route="/orders"), dict(client="audit", route="/orders")])
        self.assertGreaterEqual(self.bench.service.reconcile()["graph_reanalysed"], 1)
        self.bench.drain()
        self.assertEqual(store.resource(rid)["comment_id"], before["comment_id"])
        self.assertEqual(store.resource(rid)["generation"], before["generation"] + 1)
        result = store.jobs(rid)[-1]["result"]
        self.assertIn("audit", {a["service"]["service"] for a in result["affected"]})
