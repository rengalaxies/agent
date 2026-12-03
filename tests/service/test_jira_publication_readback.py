"""Jira receipts cannot certify delivery without exact provider readback."""
import json
from unittest.mock import patch

from agent_service.http import Response
from tests.service.helpers import ServiceCase


class JiraPublicationReadbackTest(ServiceCase):
    def test_uncertain_create_hidden_from_listing_is_not_recreated_then_recovers(self):
        connector = self.service.connectors["jira"]
        call = connector._call
        hidden = True

        def temporarily_hidden(method, path, **kwargs):
            response = call(method, path, **kwargs)
            if method == "GET" and path.endswith("/comment") and hidden:
                return Response(200, {}, b'{"startAt":0,"total":0,"comments":[]}')
            if method == "GET" and "/comment/" in path and hidden:
                data = response.json()
                data["body"] = {"type": "doc", "version": 1, "content": []}
                return Response(200, {}, json.dumps(data).encode())
            return response

        with patch.object(connector, "_call", side_effect=temporarily_hidden):
            self.deliver_jira(self.jira_payload())
            self.service.run_until_idle()
            rid = "jira:10001"
            self.assertEqual(self.service.store.intents(rid)[-1]["state"], "UNKNOWN")
            self.clock.advance(120)
            self.service.run_until_idle()
            self.assertEqual(len(self.jira.comments["10001"]), 1)
            self.assertNotEqual(self.service.store.intents(rid)[-1]["state"], "DELIVERED")
            persisted_attempt = self.service.store.resource(rid)["create_unknown_at"]
            for _ in range(self.service.store.limits.max_publish_attempts):
                self.clock.advance(10_000)
                self.service.run_until_idle()
            self.assertEqual(self.service.store.intents(rid)[-1]["state"], "FAILED")
            self.assertEqual(self.service.store.resource(rid)["create_unknown_at"], persisted_attempt)
            self.assertEqual(len(self.jira.comments["10001"]), 1)
            self.assertGreaterEqual(self.service.reconcile()["revived"], 1)
            self.service.run_until_idle()
            self.assertEqual(self.service.store.intents(rid)[-1]["state"], "UNKNOWN")
            self.assertEqual(self.service.store.resource(rid)["create_unknown_at"], persisted_attempt)
            self.assertEqual(len(self.jira.comments["10001"]), 1)
            hidden = False
            self.clock.advance(120)
            self.service.run_until_idle()
        self.assertEqual(len(self.jira.comments["10001"]), 1)
        self.assertEqual(self.service.store.intents(rid)[-1]["state"], "DELIVERED")
        self.assertIsNone(self.service.store.resource(rid)["create_unknown_at"])

    def test_mismatched_native_id_does_not_count_as_known_comment(self):
        from agent_service.http import ProviderResponseError
        jira = self.service.connectors["jira"]
        row = {"id": "22", "author": {"accountId": jira.bot_identity}, "body": "test comment"}
        with patch.object(jira, "_call", return_value=Response(200, {}, json.dumps(row).encode())):
            with self.assertRaisesRegex(ProviderResponseError, "comment_readback_id_mismatch"):
                jira.get_comment("jira:10001", "21")

    def test_duplicate_native_id_does_not_certify_a_complete_listing(self):
        from agent_service.http import ProviderResponseError
        jira = self.service.connectors["jira"]
        row = {"id": "21", "author": {"accountId": jira.bot_identity}, "body": "test comment"}
        pages = [Response(200, {}, json.dumps({"startAt": start, "total": 2, "comments": [row]}).encode())
                 for start in (0, 1)]
        with patch.object(jira, "_call", side_effect=pages):
            with self.assertRaisesRegex(ProviderResponseError, "duplicate_comment_page_id"):
                jira.list_comments("jira:10001")
