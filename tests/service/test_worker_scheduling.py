"""Each worker stage makes progress even while another stage has a backlog."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from agent_service.service import Service


class WorkerSchedulingTest(unittest.TestCase):
    def make_service(self, *, events=True, intents=True, jobs=True):
        store = Mock()
        store.due_event.return_value = {"kind": "event"} if events else None
        store.claim_intent.return_value = {"kind": "intent"} if intents else None
        store.claim_job.return_value = {"kind": "job"} if jobs else None
        service = Service(store=store, connectors={"github": SimpleNamespace()}, analyzer=None,
                          installation_id="stand", environment="test")
        service._ingest = Mock(return_value="ingest:done")
        service.publisher.publish = Mock(return_value="done")
        service._analyze = Mock(return_value="analyze:done")
        return service

    def test_continuous_ingress_does_not_starve_other_stages(self):
        service = self.make_service()
        outcomes = [service.step() for _ in range(10)]
        self.assertEqual(outcomes[:2], ["ingest:done", "ingest:done"])
        self.assertIn("publish:done", outcomes)
        self.assertIn("analyze:done", outcomes)

    def test_continuous_publication_does_not_starve_analysis(self):
        service = self.make_service(events=False)
        outcomes = [service.step() for _ in range(10)]
        self.assertEqual(outcomes[0], "publish:done")
        self.assertIn("analyze:done", outcomes)

    def test_yield_slots_do_not_idle_when_only_one_stage_is_ready(self):
        service = self.make_service(events=False, intents=False)
        self.assertEqual([service.step() for _ in range(12)], ["analyze:done"] * 12)
