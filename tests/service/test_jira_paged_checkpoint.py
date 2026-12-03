"""Bounded periodic Jira scans remain recoverable past the legacy hard cap."""
import json
from unittest.mock import patch

from agent_service.http import Response, ServerError
from tests.service.helpers import ServiceCase


class PagedCheckpointTest(ServiceCase):
    def setUp(self):
        super().setUp()
        self.github.prs.clear()
        self.tokens = []
        sample = self.jira.issues["10001"]
        self.issues = [{**sample, "id": str(10001 + i), "key": f"ORD-{1 + i}"} for i in range(2105)]

    def page(self, method, path, *, query):
        self.assertEqual(path, "/rest/api/3/search/jql")
        token = query.get("nextPageToken")
        self.tokens.append(token)
        offset = int(token or 0)
        after = offset + 100
        result = {"issues": self.issues[offset:after], "isLast": after >= len(self.issues)}
        if not result["isLast"]:
            result["nextPageToken"] = str(after)
        return Response(200, {}, json.dumps(result).encode())

    def test_restart_continues_after_2000_without_checkpointing_completion_or_reopening(self):
        store = self.service.store
        target = self.service.connectors["jira"]
        with patch.object(target, "_call", side_effect=self.page):
            self.assertEqual(self.service.reconcile()["enqueued"], 2000)
        self.assertEqual(len(self.tokens), 20)
        self.assertIsNone(store.checkpoint("reconcile:jira"))
        self.restart()
        target = self.service.connectors["jira"]

        def interrupted(method, path, **kwargs):
            if kwargs["query"].get("nextPageToken") == "2100":
                raise ServerError(status=503)
            return self.page(method, path, **kwargs)

        with patch.object(target, "_call", side_effect=interrupted):
            self.assertEqual(self.service.reconcile()["enqueued"], 0)
        self.assertIsNone(store.checkpoint("reconcile:jira"))
        with patch.object(target, "_call", side_effect=self.page):
            self.assertEqual(self.service.reconcile()["enqueued"], 105)
        self.assertEqual(self.tokens[-3:], ["2000", "2000", "2100"])
        self.assertIsNotNone(store.checkpoint("reconcile:jira"))
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE provider='jira'").fetchone()[0], 2105)

    def test_partial_page_does_not_close_known_unlisted_issues_and_sweep_is_bounded(self):
        store = self.service.store
        for i in range(30001, 30151):
            store.apply_snapshot(resource_id=f"jira:{i}", provider="jira", kind="jira", version="previous",
                                 event_id=f"fixture:{i}", snapshot={}, stale_notice=None)
        target = self.service.connectors["jira"]
        with patch.object(target, "_call", side_effect=self.page):
            result = self.service.reconcile()
        self.assertEqual(result["enqueued"], 2100)  # 2,000 candidates, 100 known direct rechecks
        self.assertIsNone(store.checkpoint("reconcile:jira"))
        self.assertTrue(all(not row["closed"] for row in store.resources("jira")))
        self.assertEqual(store.checkpoint("reconcile:jira:known_after"), "jira:30100")
        with patch.object(target, "_call", side_effect=self.page):
            self.assertEqual(self.service.reconcile()["enqueued"], 155)  # 105 candidates, final 50 rechecks
        self.assertEqual(store.checkpoint("reconcile:jira:known_after"), "")
        self.assertTrue(all(not row["closed"] for row in store.resources("jira")))
