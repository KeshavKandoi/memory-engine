from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import Settings, get_settings
from app.database import get_session_factory, reset_engine
from app.exceptions import DomainError
from app.extraction.ollama_client import OllamaExtractorClient
from app.extraction.router import AdaptiveExtractionRouter
from app.services.memory_service import MemoryService


def _sanitize_validation_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        loc = [part if isinstance(part, (str, int)) else str(part) for part in err.get("loc", ())]
        item: dict[str, Any] = {
            "type": str(err.get("type", "validation_error")),
            "loc": loc,
            "msg": str(err.get("msg", "Invalid request value")),
        }
        raw_ctx = err.get("ctx")
        if isinstance(raw_ctx, dict):
            safe_ctx = {
                str(key): value
                for key, value in raw_ctx.items()
                if key != "error"
                and not isinstance(value, BaseException)
                and isinstance(value, (str, int, float, bool, type(None)))
            }
            if safe_ctx:
                item["ctx"] = safe_ctx
        sanitized.append(item)
    return sanitized


_STATIC_DIR = Path(__file__).resolve().parent / "static"
_SWAGGER_UI_PARAMETERS: dict[str, Any] = {
    "docExpansion": "none",
    "defaultModelsExpandDepth": -1,
    "defaultModelExpandDepth": 1,
    "displayRequestDuration": True,
    "filter": True,
}


def create_app(
    settings: Settings | None = None,
    ollama_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    if settings is not None:
        reset_engine(cfg)

    ollama_client = OllamaExtractorClient(cfg, transport=ollama_transport)
    extraction_router = AdaptiveExtractionRouter(ollama_client)
    memory_service = MemoryService(
        settings=cfg,
        session_factory=get_session_factory(),
        router=extraction_router,
    )

    application = FastAPI(
        title="Memory Engine",
        version="0.1.0",
        description=(
            "Evidence-backed commitment memory API with immutable notes, rules-first extraction, "
            "explicit confirmation, optimistic concurrency, revisions, revocation, and an ordered "
            "change feed.\n\n"
            "**Workflow:** `POST /notes` → `POST /notes/{note_id}/extract` → "
            "`POST /candidates/{candidate_id}/confirm` (`Idempotency-Key`) → "
            "`GET /brief` · `PATCH /commitments/{commitment_id}` (`If-Match`) · "
            "`POST /commitments/{commitment_id}/corrections` (`If-Match`) · "
            "`POST /notes/{note_id}/revoke` · `GET /changes`\n\n"
            "**Caller identity:** pass `X-User-ID` on all business requests "
            "(simulated identity, not production authentication)."
        ),
        openapi_tags=[
            {"name": "System", "description": "Service and database health."},
            {"name": "Notes", "description": "Store, inspect, extract from, and revoke notes."},
            {"name": "Candidates", "description": "Inspect extracted candidates."},
            {
                "name": "Commitments",
                "description": "Confirm, inspect, update, and correct commitments.",
            },
            {"name": "Memory", "description": "Daily brief and change feed."},
        ],
        docs_url=None,
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
    application.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    application.state.settings = cfg
    application.state.memory_service = memory_service
    application.state.ollama_client = ollama_client

    @application.get("/docs", include_in_schema=False)
    async def swagger_ui() -> HTMLResponse:
        base = get_swagger_ui_html(
            openapi_url=application.openapi_url or "/openapi.json",
            title=f"{application.title} - API Docs",
            swagger_ui_parameters=_SWAGGER_UI_PARAMETERS,
        )
        custom_link = '<link rel="stylesheet" type="text/css" href="/static/swagger.css">'
        html = base.body.decode("utf-8").replace("</head>", f"{custom_link}\n</head>", 1)
        return HTMLResponse(content=html, status_code=200)

    application.state.settings = cfg
    application.state.memory_service = memory_service
    application.state.ollama_client = ollama_client

    @application.exception_handler(DomainError)
    async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            },
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "code": "request_validation_error",
                "message": "Request payload or parameters failed validation",
                "details": {"errors": _sanitize_validation_errors(exc.errors())},
            },
        )

    application.include_router(router)
    return application


app = create_app()
