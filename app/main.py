from collections.abc import Sequence
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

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
            "Reliable commitment memory engine with immutable note storage, rules-first "
            "extraction, evidence validation, explicit confirmation, optimistic concurrency, "
            "field-level revisions, revocation, and a commit-consistent change feed.\n\n"
            "### Quick start\n"
            "1. Send `X-User-ID` on every business request (simulated caller identity, "
            "not production auth).\n"
            "2. `POST /notes` — store a raw meeting note unchanged.\n"
            "3. `POST /notes/{note_id}/extract` — extract pending candidates with exact spans.\n"
            "4. `POST /candidates/{candidate_id}/confirm` with `Idempotency-Key` — create a "
            "confirmed commitment and follow-up task.\n"
            "5. `PATCH /commitments/{commitment_id}` or "
            "`POST /commitments/{commitment_id}/corrections` with `If-Match` — update safely.\n"
            "6. `GET /brief` — read evidence-backed commitments; `GET /changes` — consume "
            "committed events in order; `POST /notes/{note_id}/revoke` — revoke source evidence."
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
        swagger_ui_parameters={
            "docExpansion": "none",
            "defaultModelsExpandDepth": -1,
            "defaultModelExpandDepth": 1,
        },
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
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
