"""Webhook receiver. It verifies and records deliveries; all work happens in the worker."""

from __future__ import annotations

from collections.abc import Callable
import hmac
import sqlite3

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from .connectors.base import MAX_WEBHOOK_BYTES
from .queue_diagnostics import queue_report


def create_app(service, *, status_token: str | None = None,
               worker_ready: Callable[[], bool] | None = None,
               worker_status: Callable[[], dict] | None = None,
               reconcile_seconds: float | None = None) -> FastAPI:
    app = FastAPI(title="agent-service", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/webhooks/{provider}")
    async def webhook(provider: str, request: Request):
        declared = request.headers.get("content-length")
        if declared and (not declared.isdigit() or int(declared) > MAX_WEBHOOK_BYTES):
            return JSONResponse({"error": "payload_too_large"}, status_code=413)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_WEBHOOK_BYTES:
                return JSONResponse({"error": "payload_too_large"}, status_code=413)
        status, payload = await run_in_threadpool(service.receive, provider, dict(request.headers), bytes(body))
        return JSONResponse(payload, status_code=status)

    @app.get("/healthz")
    async def healthz():
        # Liveness only: says nothing about Jira/Git permissions or the analysis.
        return {"live": True}

    @app.get("/readyz")
    async def readyz():
        # Queue processing readiness, not a check of every upstream provider.
        ready = worker_ready is not None and worker_ready()
        return JSONResponse({"ready": ready}, status_code=200 if ready else 503)

    def authorized(request: Request) -> bool:
        supplied = request.headers.get("authorization", "")
        return bool(status_token) and hmac.compare_digest(supplied.encode(), f"Bearer {status_token}".encode())

    @app.get("/status")
    async def status(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await run_in_threadpool(service.store.status)

    @app.get("/status/queue")
    async def status_queue(request: Request):
        headers = {"Cache-Control": "no-store"}
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401, headers=headers)
        try:
            report = await run_in_threadpool(
                queue_report, service.store, providers=service.connectors,
                reconcile_seconds=reconcile_seconds, worker=worker_status() if worker_status else None,
            )
        except sqlite3.Error:
            return JSONResponse({"error": "queue_diagnostics_unavailable"}, status_code=503, headers=headers)
        return JSONResponse(report, headers=headers)

    @app.get("/graph")
    async def graph(request: Request):
        """Read-only batch 3 view: impact paths, provenance and freshness, within the analysis grants."""
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        render = getattr(service.analyzer, "graph_html", None)
        if render is None:
            return JSONResponse({"error": "graph_not_configured"}, status_code=404)
        body = await run_in_threadpool(render)
        return HTMLResponse(body, headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    return app
