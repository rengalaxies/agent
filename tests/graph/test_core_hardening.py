"""Core regression cases for ordinary long handlers and shared callsite lines."""
import json
import tempfile
import unittest
from pathlib import Path

from agent_graph.contracts import GraphError
from agent_graph.engine import Graph
from agent_graph.store import Store
from tests.graph.test_results import ResultCase
from tests.graph.test_discovery_regressions import create_fixture
from stand import _git, _tree, git_env, ORDERS_API


class LongCitationTests(ResultCase):
    def test_long_handler_still_publishes_pinned_evidence(self):
        repo = self.stand.repo("orders")
        source = ORDERS_API.format(default=20, extra="")
        source = source.replace("    return ", "    count = 0\n" + "    count += 1\n" * 75 + "    return ", 1)
        env = git_env(self.stand.root / "git-home")
        tree = _tree(repo, env, {"api.py": source})
        commit = _git(repo, env, "commit-tree", tree, "-p", self.stand.head(), "-m", "Expand handler")
        _git(repo, env, "update-ref", "refs/heads/long", commit)
        self.stand.commits["orders"]["long"] = commit
        result = self.pr("long")
        self.assertIn("POSSIBLE_TRUNCATION", {finding.code for finding in result.findings})
        evidence = [e for e in result.evidence if e.repository == "orders" and e.commit == commit]
        self.assertTrue(any(e.end_line - e.start_line + 1 > 60 for e in evidence))
        context = self.graph.context(self.graph.store.head(self.graph.view)[1])
        operation = next(o for o in context["graph"]["operations"] if o["service"] == "orders")
        with self.assertRaisesRegex(GraphError, "evidence_range_limit"):
            self.graph.get_evidence(context["id"], operation["evidence"][0])


class ContractAndCallsiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "corpus"
        policy = create_fixture(self.tmp.name)
        self.store = Store(Path(self.tmp.name) / "state")
        self.addCleanup(self.store.close)
        self.graph = Graph(policy, self.store)

    def test_response_changes_follow_references_and_ignore_unrelated_components(self):
        (self.root / "orders/api.py").unlink()
        path = self.root / "orders/openapi.json"
        doc = {
            "openapi": "3.1.0",
            "paths": {"/orders": {"get": {"responses": {"200": {"$ref": "#/components/responses/Ok"}}}}},
            "components": {
                "responses": {"Ok": {"description": "Success", "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Orders~1View"}}}}},
                "schemas": {"Orders/View": {"type": "object", "properties": {"id": {"type": "integer"}}},
                            "Unrelated": {"type": "boolean"}},
            },
        }
        def write():
            path.write_text(json.dumps(doc))
        write()
        base = self.graph.prepare_context()
        doc["components"]["schemas"]["Unrelated"]["type"] = "string"
        write()
        self.assertEqual(self.graph.analyze_change(base["id"])["deltas"], [])
        doc["components"]["schemas"]["Orders/View"]["properties"]["id"]["type"] = "string"
        write()
        result = self.graph.analyze_change(base["id"])
        self.assertEqual([d["code"] for d in result["deltas"]], ["UNCLASSIFIED_OPERATION_CHANGE"])
        doc["components"]["responses"]["Ok"] = {"$ref": "./external.json"}
        write()
        result = self.graph.analyze_change(base["id"])
        self.assertIn("openapi_ref_unsupported", {gap["code"] for gap in result["gaps"]})

    def test_two_calls_on_one_line_keep_both_usage_kinds(self):
        (self.root / "reporting/client.py").write_text(
            'import requests\n\ndef fetch():\n'
            '    return (requests.get("https://orders.test/orders"), '
            'requests.get("https://orders.test/orders", params={"page_size": 50}))\n'
        )
        base = self.graph.prepare_context()
        provider = self.root / "orders/api.py"
        provider.write_text(provider.read_text().replace("page_size: int | None = None", "page_size: int | None = 100"))
        result = self.graph.analyze_change(base["id"])
        reporting = [f for f in result["findings"] if f["consumer"] == "reporting"]
        self.assertEqual({f["code"] for f in reporting}, {"POSSIBLE_TRUNCATION", "RECHECK_REQUIRED"})
        self.assertEqual(len({f["dependency_id"] for f in reporting}), 2)
