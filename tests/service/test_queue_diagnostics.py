"""Synthetic, no-network operator diagnostics."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from agent_service.__main__ import WorkerHealth
from agent_service.api import create_app
from agent_service.queue import ServiceStore
from agent_service.queue_diagnostics import queue_report


class QueueDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.clock = 1000.0
        self.store = ServiceStore(Path(temp.name) / "queue.sqlite", clock=lambda: self.clock)
        self.health = WorkerHealth(stale_after=10, clock=lambda: self.clock)
        self.service = SimpleNamespace(store=self.store, connectors={"jira": object(), "bitbucket": object()})

    def report(self):
        return queue_report(self.store, providers=self.service.connectors, reconcile_seconds=30,
                            worker=self.health.snapshot())

    def test_idle_is_not_stalled_and_unobserved_or_stopped_is_not_healthy(self):
        self.assertEqual(self.report()["worker"]["state"], "starting")
        self.health.progress()
        report = self.report()
        self.assertEqual(report["worker"]["state"], "healthy")
        self.assertEqual(report["queue_state"], "idle")
        self.assertEqual(report["stages"]["events"]["backlog"], 0)
        self.assertIsNone(report["stages"]["events"]["oldest_age_seconds"])
        self.assertEqual(report["reconciliation"]["jira"]["state"], "never_succeeded")
        self.clock += 11
        self.assertEqual(self.report()["worker"]["state"], "stale")
        self.health.stop()
        self.assertEqual(self.report()["worker"]["state"], "stopped")

    def test_backlog_due_delay_retries_and_reconciliation(self):
        with self.store._connect() as db:
            db.executescript("""
              INSERT INTO events VALUES
                ('jira','secret-event','webhook','update','secret-resource',null,'secret-digest',900,'RECEIVED','secret-error',0,901),
                ('jira','delayed','webhook','update','secret-resource',null,'digest',980,'RECEIVED','reason',2,1010),
                ('jira','failed','webhook','update','secret-resource',null,'digest',800,'FAILED','reason',4,801);
              INSERT INTO resources(resource_id,provider,kind,updated_at) VALUES ('secret-resource','jira','issue',950);
              INSERT INTO jobs(job_id,resource_id,generation,resource_version,event_id,state,attempts,not_before,deadline,
                               lease_expires,result,created_at,updated_at) VALUES
                ('secret-job','secret-resource',1,'v1','secret-event','RUNNING',1,900,1200,990,'secret-result',910,990);
              INSERT INTO intents(intent_id,resource_id,generation,resource_version,kind,body,body_digest,marker,
                                  state,attempts,not_before,created_at,updated_at) VALUES
                ('secret-intent','secret-resource',1,'v1','candidate','secret-body','digest','marker','UNKNOWN',1,1010,960,991),
                ('blocked','secret-resource',1,'v1','candidate','secret-body','digest','marker','BLOCKED',0,900,950,991);
              INSERT INTO checkpoints VALUES ('reconcile:jira','900'),('reconcile:bitbucket','990'),
                                              ('reconcile:secret-provider','999');
            """)
        self.health.progress()
        report = self.report()
        self.assertEqual(report["queue_state"], "backlog")
        event = report["stages"]["events"]
        self.assertEqual((event["backlog"], event["due"], event["delayed"], event["retrying"],
                          event["oldest_age_seconds"]), (2, 1, 1, 1, 100))
        self.assertEqual(report["stages"]["jobs"]["expired_leases"], 1)
        self.assertEqual(report["stages"]["jobs"]["retrying"], 0)
        self.assertEqual(report["stages"]["publication"]["blocked"], 1)
        self.assertEqual(report["stages"]["publication"]["retrying"], 1)
        self.assertEqual(report["reconciliation"]["jira"], {"state": "overdue", "age_seconds": 100,
                                                            "overdue_seconds": 70})
        self.assertEqual(report["reconciliation"]["bitbucket"]["state"], "current")
        self.assertNotIn("secret", json.dumps(report))

    def test_missing_database_is_not_created_or_disclosed(self):
        missing = self.store.path.with_name("secret-do-not-disclose.sqlite")
        broken = SimpleNamespace(path=missing, clock=lambda: self.clock)
        service = SimpleNamespace(store=broken, connectors={})
        app = create_app(service, status_token="synthetic-token")
        with TestClient(app) as client:
            response = client.get("/status/queue", headers={"Authorization": "Bearer synthetic-token"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "queue_diagnostics_unavailable"})
        self.assertFalse(missing.exists())

    def test_route_is_token_protected_and_does_not_cache(self):
        app = create_app(self.service, status_token="synthetic-token",
                         worker_status=self.health.snapshot, reconcile_seconds=30)
        with TestClient(app) as client:
            self.assertEqual(client.get("/status/queue").status_code, 401)
            self.assertEqual(client.get("/status/queue", headers={"Authorization": "Bearer wrong"}).status_code, 401)
            response = client.get("/status/queue", headers={"Authorization": "Bearer synthetic-token"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json()["queue_state"], "idle")
            self.assertEqual(client.get("/readyz").status_code, 503)
        with TestClient(create_app(self.service)) as client:
            self.assertEqual(client.get("/status/queue").status_code, 401)


if __name__ == "__main__":
    unittest.main()
