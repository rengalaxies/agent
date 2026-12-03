"""Graph traversal must be honest about weak hops and output limits."""
import unittest
from types import SimpleNamespace

from agent_graph.graph_query import GraphQuery
from agent_graph.graph_store import service_entity
from agent_graph.output_contracts import entity_id


class ImpactTraversalTests(unittest.TestCase):
    def graph(self):
        def service(name):
            return service_entity("test", "prod", name)

        orders = dict(kind="operation", installation_id="test", environment="prod",
                      service="orders", method="GET", route="/orders")
        op = entity_id(orders)
        rels, views = {}, {}
        def edge(key, consumer, target, status):
            views[key] = dict(id=key, source=service(consumer), target=target, status=status,
                              freshness=dict(status="STALE" if status == "STALE" else "CURRENT"))
            rels[key] = dict(id=key, kind="calls", target=entity_id(target))
        edge("archive-operation", "archive", orders, "STALE")
        edge("archive-service", "archive", service("orders"), "ACTIVE")
        edge("reporting-operation", "reporting", orders, "ACTIVE")
        edge("dashboards-service", "dashboards", service("archive"), "ACTIVE")
        query = SimpleNamespace(installation_id="test", environment="prod", version=1,
                                _entities={op: orders}, _rels=rels, relationship=lambda rid, **kw: views[rid],
                                source_freshness=lambda: [], evidence_records=lambda _: [],
                                operations_of=lambda _: [], owner=lambda _: {"status": "KNOWN"})
        return query, op

    def test_current_routeless_evidence_does_not_disappear_beside_stale_route(self):
        query, op = self.graph()
        impact = GraphQuery.impact(query, op, depth=1)
        self.assertEqual(set(impact["relationships"]),
                         {"archive-operation", "archive-service", "reporting-operation"})

    def test_each_transitive_path_is_as_current_as_its_weakest_hop(self):
        query, op = self.graph()
        impact = GraphQuery.impact(query, op)
        stale_route = next(p for p in impact["paths"]
                           if p["relationship_refs"] == ["archive-operation", "dashboards-service"])
        self.assertEqual(stale_route["status"], "STALE")

    def test_reports_truncation_and_lists_direct_before_transitive_paths(self):
        query, op = self.graph()
        impact = GraphQuery.impact(query, op, limit=3)
        self.assertTrue(impact["truncated"])
        self.assertEqual([p["depth"] for p in impact["paths"]], [1, 1, 1])
