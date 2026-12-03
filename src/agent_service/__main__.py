"""``python -m agent_service serve|reconcile|status|doctor --config service.yaml`` and ``python -m agent_service smoke``."""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import threading
import time

from .analysis import NotWiredAnalyzer
from .config import ServiceConfig, build, core_analyzer
from .service import Service


def _analyzer(spec: str | None, config: ServiceConfig):
    if spec:
        module, _, attr = spec.partition(":")
        return getattr(importlib.import_module(module), attr)()
    if config.core:
        return core_analyzer(config.core, code_version=config.analysis.get("code_version", "agent-service"))
    return NotWiredAnalyzer()


def _service(args) -> tuple[Service, ServiceConfig]:
    config = ServiceConfig.load(args.config)
    store, connectors, backends = build(config)
    service = Service(store=store, connectors=connectors, backends=backends,
                      analyzer=_analyzer(args.analyzer, config), installation_id=config.installation_id,
                      environment=config.environment, analysis_settings=config.analysis)
    return service, config


class WorkerHealth:
    """Monotonic progress marker shared by the HTTP and worker threads."""

    def __init__(self, *, stale_after: float, clock=time.monotonic):
        self._clock = clock
        self._stale_after = stale_after
        self._lock = threading.Lock()
        self._last_progress: float | None = None
        self._stopped = False

    def progress(self) -> None:
        with self._lock:
            self._last_progress = self._clock()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True

    def snapshot(self) -> dict:
        with self._lock:
            age = None if self._last_progress is None else max(0.0, self._clock() - self._last_progress)
            if self._stopped:
                state = "stopped"
            elif age is None:
                state = "starting"
            else:
                state = "stale" if age > self._stale_after else "healthy"
            return {"state": state, "last_progress_age_seconds": round(age, 3) if age is not None else None}

    def ready(self) -> bool:
        return self.snapshot()["state"] == "healthy"


def worker_loop(service: Service, reconcile_seconds: float, stop: threading.Event,
                health: WorkerHealth | None = None) -> None:
    service.recover()
    service.reconcile()
    if health is not None:
        health.progress()
    next_reconcile = service.store.clock() + reconcile_seconds
    while not stop.is_set():
        if service.store.clock() >= next_reconcile:
            service.reconcile()
            if health is not None:
                health.progress()
            next_reconcile = service.store.clock() + reconcile_seconds
            if stop.is_set():
                break
        outcome = service.step()
        if health is not None:
            health.progress()
        if outcome is None:
            stop.wait(0.5)


def doctor(service: Service) -> int:
    """Readable checks for a person; exit 1 when something configured does not work."""
    status = getattr(service.analyzer, "model_status", None)
    if status is None:
        print("Анализ: настоящий анализатор не настроен (нет секции core).")
        return 1
    model = status()
    print(model.message)
    return 0 if model.ok or model.reason_code == "model_not_configured" else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent_service")
    parser.add_argument("command", choices=["serve", "reconcile", "status", "doctor", "smoke", "bitbucket-probe"])
    parser.add_argument("--config", help="service configuration (all commands except smoke)")
    parser.add_argument("--analyzer", help="trusted module:factory returning an Analyzer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--keep", help="smoke: keep the stand and state in this new directory")
    args = parser.parse_args(argv)
    if args.command == "smoke":
        from .smoke import main as smoke

        return smoke(args.keep)
    if not args.config:
        parser.error("--config is required")
    if args.command == 'bitbucket-probe':
        from .bitbucket_probe import probe
        from .http import ConnectorError

        try:
            report = probe(ServiceConfig.load(args.config))
        except ConnectorError as exc:
            report = dict(status='FAILED', error=exc.code, reason=exc.detail)
        except (ValueError, OSError):
            # Validation inputs and arbitrary I/O messages may contain sensitive values.
            report = dict(status='FAILED', error='bitbucket_probe_configuration_invalid')
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report['status'] == 'READ_ONLY_VERIFIED' else 1
    service, config = _service(args)
    if args.command == "doctor":
        return doctor(service)
    if args.command == "status":
        print(json.dumps(service.store.status(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "reconcile":
        print(json.dumps(service.reconcile()))
        print(json.dumps(service.run_until_idle(10_000)))
        return 0
    import uvicorn

    from .api import create_app

    stop = threading.Event()
    failed = threading.Event()
    # A single reconcile/analysis may legitimately take minutes. This threshold
    # bounds the readiness signal, not upstream request or analysis timeouts.
    health = WorkerHealth(stale_after=900.0)
    app = create_app(service, status_token=os.environ.get("AGENT_SERVICE_STATUS_TOKEN"),
                     worker_ready=health.ready, worker_status=health.snapshot,
                     reconcile_seconds=config.reconcile_seconds)
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning"))

    def run_worker():
        try:
            worker_loop(service, config.reconcile_seconds, stop, health)
        except BaseException as exc:
            # Exception values may contain provider response data. Report only
            # the class, then let the process supervisor recover durable work.
            logging.getLogger(__name__).error("queue worker exited with %s", type(exc).__name__)
        finally:
            health.stop()
            if not stop.is_set():
                failed.set()
                server.should_exit = True

    worker = threading.Thread(target=run_worker, daemon=True, name="agent-service-worker")
    worker.start()
    try:
        server.run()
    finally:
        stop.set()
        health.stop()
        worker.join(timeout=30)
    return 1 if failed.is_set() else 0


if __name__ == "__main__":
    raise SystemExit(main())
