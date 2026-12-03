"""Worker readiness is separate from HTTP liveness and fatal work exits serve."""

from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agent_service import __main__ as entry
from agent_service.api import create_app
from fastapi.testclient import TestClient


class WorkerReadinessTest(unittest.TestCase):
    def test_http_liveness_is_independent_of_worker_readiness(self):
        ticks = [1.0]
        monitor = entry.WorkerHealth(stale_after=10, clock=lambda: ticks[0])
        client = TestClient(create_app(None, worker_ready=monitor.ready))
        self.assertEqual(client.get("/healthz").json(), {"live": True})
        self.assertEqual(client.get("/readyz").status_code, 503)

        monitor.progress()
        self.assertEqual(client.get("/readyz").json(), {"ready": True})
        ticks[0] = 12
        self.assertEqual(client.get("/readyz").status_code, 503)

        monitor.progress()
        self.assertEqual(client.get("/readyz").status_code, 200)
        monitor.stop()
        self.assertEqual(client.get("/readyz").status_code, 503)

    def test_app_without_a_worker_does_not_claim_ready(self):
        with TestClient(create_app(None)) as client:
            self.assertEqual(client.get("/readyz").status_code, 503)


class ManagedWorkerTest(unittest.TestCase):
    def test_uncaught_worker_error_stops_http_and_returns_nonzero(self):
        observed = {}

        class FakeServer:
            should_exit = False

            def __init__(self, config):
                self.config = config

            def run(self):
                deadline = time.monotonic() + 2.0
                while not self.should_exit and time.monotonic() < deadline:
                    time.sleep(0.01)
                observed["exit"] = self.should_exit

        def fail_step():
            raise RuntimeError("upstream response detail")

        service = SimpleNamespace(recover=lambda: None, reconcile=lambda: None, step=fail_step,
                                  store=SimpleNamespace(clock=lambda: 1.0))
        with (patch("uvicorn.Server", FakeServer), patch("uvicorn.run"),
              patch.object(entry, "_service", return_value=(service, SimpleNamespace(reconcile_seconds=900))),
              self.assertLogs(entry.__name__, level="ERROR") as logs):
            result = entry.main(["serve", "--config", "service.json"])
        self.assertTrue(observed["exit"])
        self.assertEqual(result, 1)
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("upstream response detail", logs.output[0])

    def test_normal_http_shutdown_stops_worker_and_returns_zero(self):
        running = threading.Event()
        stopped = threading.Event()

        class FakeServer:
            should_exit = False

            def __init__(self, config):
                pass

            def run(self):
                if not running.wait(2.0):
                    raise AssertionError("worker did not start")

        def wait_for_shutdown(service, reconcile_seconds, stop, health):
            running.set()
            if stop.wait(2.0):
                stopped.set()

        with (patch("uvicorn.Server", FakeServer), patch("uvicorn.run"),
              patch.object(entry, "_service", return_value=(None, SimpleNamespace(reconcile_seconds=900))),
              patch.object(entry, "worker_loop", side_effect=wait_for_shutdown)):
            result = entry.main(["serve", "--config", "service.json"])
        self.assertEqual(result, 0)
        self.assertTrue(stopped.is_set())
