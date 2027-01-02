"""ARGUS Connect: conversations between people, the machine and ARGUS. README.md is the map."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.concurrency import run_in_threadpool

from app import logs, metrics, problems
from app.argus.worker import worker
from app.config import settings
from app.db import SessionLocal
from app.messages.types import TYPES
from app.realtime.bus import Listener
from app.realtime.hub import hub
from app.routers import admin, broadcasts, channels, me, messages, ws
from app.schemas import MetaOut

VERSION = os.environ.get("CONNECT_VERSION", "dev")
logs.install(os.environ.get("CONNECT_LOG_LEVEL", "INFO"))
log = logging.getLogger("connect")


async def heard(event: dict) -> None:
    if event["t"] == "argus":
        worker.wake()
    else:
        await hub.handle(event)


listener = Listener(heard, hub.resync)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.loop = asyncio.get_running_loop()
    metrics.serve(settings.metrics_port)
    metrics.BUS_UP.set_function(lambda: float(listener.connected))
    tasks = [asyncio.create_task(listener.run()), asyncio.create_task(hub.beat()), asyncio.create_task(worker.run())]
    log.info("started", extra={"version": VERSION, "replica": hub.replica, "scopes": list(settings.scopes), "providers": list(settings.providers)})
    yield
    await hub.close_all()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="ARGUS Connect API", version="1.0.0", lifespan=lifespan,
              description="Conversations, announcements and the operational feed of an EPIK8s facility. The live connection is in asyncapi.json.")
problems.install(app)
app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"], expose_headers=["Idempotent-Replayed", "Retry-After"], max_age=3600)
for r in (me, channels, messages, broadcasts, admin, ws):
    app.include_router(r.router)


@app.middleware("http")
async def observe(request: Request, call_next):
    """One log line and one measure per request; the route and not the address, which would name people and channels."""
    rid = logs.request_id.set(uuid.uuid4().hex[:16])
    began, status = time.monotonic(), 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-Id"] = logs.request_id.get()
        return response
    finally:
        route = getattr(request.scope.get("route"), "path", "none")
        took = time.monotonic() - began
        if route not in ("/health", "/ready"):
            metrics.REQUESTS.labels(request.method, route, str(status)).inc()
            metrics.SECONDS.labels(request.method, route).observe(took)
            log.log(logging.WARNING if status >= 500 else logging.INFO, "request", extra={
                "method": request.method, "route": route, "status": status, "ms": round(took * 1000, 1)})
        logs.request_id.reset(rid)


@app.exception_handler(IntegrityError)
async def conflict(request: Request, exc: IntegrityError):
    # Two requests did the same thing at the same moment: the one that lost may simply try again.
    log.warning("a write lost against another", extra={"constraint": getattr(getattr(exc.orig, "diag", None), "constraint_name", None)})
    detail = {"error": "Somebody did the same thing at the same moment. Try again.", "code": "conflict"}
    return JSONResponse(status_code=409, content={"detail": detail, "problem": detail})


@app.exception_handler(OperationalError)
async def database_away(request: Request, exc: OperationalError):
    log.error("the database does not answer", extra={"error": type(exc.orig).__name__})
    detail = {"error": "ARGUS Connect cannot reach its database. Try again shortly.", "code": "unavailable"}
    return JSONResponse(status_code=503, content={"detail": detail, "problem": detail}, headers={"Retry-After": "5"})


@app.exception_handler(Exception)
async def unexpected(request: Request, exc: Exception):
    log.error("a request failed", exc_info=exc)
    detail = {"error": "ARGUS Connect failed to handle the request.", "code": "server_error"}
    return JSONResponse(status_code=500, content={"detail": detail, "problem": detail})


@app.get("/v1/meta", response_model=MetaOut, tags=["meta"])
def meta():
    """What this installation is, for a client before sign-in."""
    return MetaOut(version=VERSION, facility=settings.facility_name, scopes=list(settings.scopes), message_max_chars=settings.message_max_chars,
                   attachment_max_bytes=settings.attachment_max_bytes, message_types={t: sorted(v) for t, v in TYPES.items()},
                   features=["broadcasts", "attachments", "search", *(["argus"] if settings.argus else [])])


@app.get("/health", include_in_schema=False)
async def health():
    """The process runs. Says nothing of the database, or an outage of it would restart every replica."""
    return {"status": "ok"}


def _database() -> None:
    with SessionLocal() as db:
        db.execute(text("select 1"))


@app.get("/ready", include_in_schema=False)
async def ready():
    """This replica can serve: the database answers, and it hears what the others do."""
    try:
        await asyncio.wait_for(run_in_threadpool(_database), 3)
    except Exception:  # noqa: BLE001
        return JSONResponse(status_code=503, content={"status": "no database"})
    if not listener.connected and time.monotonic() - listener.down_since > 15:
        return JSONResponse(status_code=503, content={"status": "no events"})
    return {"status": "ready"}
