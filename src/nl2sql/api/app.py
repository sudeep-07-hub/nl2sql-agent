"""FastAPI application for NL2SQL — Local AI Database Analyst (Release 1).

Security layers (see docs/SECURITY.md):
- loopback client only (requests from non-local addresses are rejected);
- Origin allow-list for /api (Vite dev origins + same-origin);
- state-changing requests must carry `X-Requested-With: nl2sql-analyst`
  (a custom header forces a CORS preflight and blocks form-based CSRF);
- database path policy lives in ConnectionManager (allowed roots, SQLite
  header, read-only URI) and is never bypassable through query parameters.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..app.db_manager import ConnectionManager, DbError
from ..app.query_service import QueryService, UnknownQuery
from ..app.settings import APP_NAME, APP_VERSION, Settings, load_settings

CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "nl2sql-analyst"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1"}


class ConnectRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64)
    policy: str | None = Field(default=None, pattern="^(direct|plan)$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _err(status: int, code: str, message: str, **extra) -> JSONResponse:
    detail = {"code": code, "message": message}
    detail.update(extra)
    return JSONResponse(status_code=status, content={"detail": detail})


def create_app(settings: Settings | None = None, client=None) -> FastAPI:
    settings = settings or load_settings()
    settings.app_data_dir.mkdir(parents=True, exist_ok=True)
    db_manager = ConnectionManager(settings)
    service = QueryService(settings, db_manager, client=client)

    app = FastAPI(title=APP_NAME, version=APP_VERSION,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.db = db_manager
    app.state.queries = service

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", CSRF_HEADER],
    )

    @app.middleware("http")
    async def local_guard(request: Request, call_next):
        client_host = request.client.host if request.client else ""
        if client_host not in LOOPBACK_HOSTS:
            return _err(403, "forbidden_client", "This API only accepts local connections.")
        path = request.url.path
        if path.startswith("/api"):
            origin = request.headers.get("origin")
            same_origin = f"{request.url.scheme}://{request.url.netloc}"
            if origin and origin not in settings.allowed_origins and origin != same_origin:
                return _err(403, "forbidden_origin", "Origin is not allowed to call this API.")
            if request.method in ("POST", "DELETE", "PUT", "PATCH"):
                if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
                    return _err(400, "missing_request_header",
                                f"State-changing requests must include {CSRF_HEADER}: {CSRF_VALUE}.")
        return await call_next(request)

    # -- error shapes ---------------------------------------------------
    @app.exception_handler(DbError)
    async def _db_error(request: Request, exc: DbError):
        return _err(exc.status, exc.code, exc.message)

    @app.exception_handler(UnknownQuery)
    async def _unknown_query(request: Request, exc: UnknownQuery):
        return _err(404, "query_not_found", "No such query id.")

    @app.exception_handler(ValueError)
    async def _value_error(request: Request, exc: ValueError):
        return _err(422, "invalid_request", str(exc) or "Invalid request.")

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return _err(422, "invalid_request", "The request payload is invalid.",
                    errors=jsonable_encoder(exc.errors())[:6])

    # -- meta -----------------------------------------------------------
    @app.get("/api/health")
    def health():
        return {"status": "ok", "name": APP_NAME, "version": APP_VERSION,
                "time": _utc_now()}

    @app.get("/api/status")
    def status():
        return {
            "app": {"name": APP_NAME, "version": APP_VERSION},
            "database": db_manager.status(),
            "model": {"configured": settings.model, "url": settings.ollama_url},
            "limits": {"max_rows": settings.max_rows, "timeout_s": settings.timeout_s,
                       "num_predict": settings.num_predict},
            "access": {"default_mode": settings.access_mode},
            "frontend_built": (settings.frontend_dist / "index.html").exists(),
        }

    @app.get("/api/model/status")
    def model_status():
        return service.model_status()

    # -- database -------------------------------------------------------
    @app.post("/api/database/connect")
    def connect(req: ConnectRequest):
        cur = db_manager.connect(req.path)
        return {"connected": True, "database": cur.public(),
                "catalog": {"cached": cur.catalog_cached},
                "summary": cur.summary,
                "tables": [t["name"] for t in db_manager.tables()]}

    @app.get("/api/database/status")
    def db_status():
        return db_manager.status()

    @app.post("/api/database/disconnect")
    def disconnect():
        db_manager.disconnect()
        return {"connected": False}

    @app.get("/api/database/tables")
    def tables():
        return {"tables": db_manager.tables()}

    @app.get("/api/database/schema")
    def schema():
        return db_manager.schema()

    # -- queries --------------------------------------------------------
    @app.post("/api/query", status_code=202)
    def create_query(req: QueryRequest):
        return service.submit(req.question, req.conversation_id, req.policy)

    @app.get("/api/query/{query_id}")
    def get_query(query_id: str):
        state = service.state(query_id)
        if state is None:
            raise UnknownQuery(query_id)
        return state

    @app.post("/api/query/{query_id}/cancel")
    def cancel_query(query_id: str):
        return service.cancel(query_id)

    # -- history / traces ----------------------------------------------
    @app.get("/api/history")
    def history():
        return {"items": service.history()}

    @app.delete("/api/history")
    def clear_history():
        result = service.clear_history()
        return {"cleared": True, **result}

    @app.get("/api/traces/{query_id}")
    def trace(query_id: str):
        t = service.read_trace(query_id)
        if t is None:
            raise UnknownQuery(query_id)
        return t

    # -- built frontend (optional, same origin) -------------------------
    dist = Path(settings.frontend_dist)
    if (dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")

    return app


app = create_app()
