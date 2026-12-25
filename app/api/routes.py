from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import text

from app.api.dependencies import (
    get_caller_user_id,
    get_memory_service,
    parse_optional_if_match,
    require_idempotency_key,
    require_if_match,
)
from app.database import get_session_factory
from app.exceptions import DomainError
from app.schemas.api import (
    BriefResponse,
    CandidateResponse,
    ChangeFeedResponse,
    CommitmentResponse,
    ConfirmCandidateRequest,
    ConfirmCandidateResponse,
    CreateCorrectionRequest,
    CreateNoteRequest,
    ErrorResponse,
    ExtractNoteRequest,
    ExtractNoteResponse,
    HealthResponse,
    NoteResponse,
    PatchCommitmentRequest,
    RevokeNoteRequest,
    RevokeNoteResponse,
)
from app.services.memory_service import MemoryService

router = APIRouter()


def _err(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


_BAD_USER_ID = _err("Missing or invalid X-User-ID header")
_VALIDATION_ERROR = _err("Request validation failed")


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Check service health",
    responses={503: _err("Database connectivity check failed")},
    tags=["System"],
)
def health_check() -> HealthResponse:
    try:
        with get_session_factory()() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        raise DomainError(
            code="database_unavailable",
            message="Database connectivity check failed",
            status_code=503,
        ) from exc
    return HealthResponse(status="ok", database="ok")


@router.post(
    "/notes",
    response_model=NoteResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a raw note",
    responses={
        400: _BAD_USER_ID,
        422: _VALIDATION_ERROR,
    },
    tags=["Notes"],
)
def create_note(
    payload: CreateNoteRequest,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> NoteResponse:
    return service.create_note(user_id=user_id, content=payload.content)


@router.get(
    "/notes/{note_id}",
    response_model=NoteResponse,
    summary="Get a note",
    responses={
        400: _BAD_USER_ID,
        404: _err("Note not found"),
        422: _VALIDATION_ERROR,
    },
    tags=["Notes"],
)
def get_note(
    note_id: UUID,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> NoteResponse:
    return service.get_note(user_id=user_id, note_id=note_id)


@router.post(
    "/notes/{note_id}/extract",
    response_model=ExtractNoteResponse,
    summary="Extract candidates from a note",
    responses={
        400: _BAD_USER_ID,
        404: _err("Note not found"),
        409: _err("Note is revoked"),
        422: _VALIDATION_ERROR,
    },
    tags=["Notes"],
)
def extract_note(
    note_id: UUID,
    payload: ExtractNoteRequest | None = None,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> ExtractNoteResponse:
    mode = payload.mode if payload is not None else None
    return service.extract_note(user_id=user_id, note_id=note_id, mode=mode)


@router.post(
    "/notes/{note_id}/revoke",
    response_model=RevokeNoteResponse,
    summary="Revoke a note",
    responses={
        400: _BAD_USER_ID,
        404: _err("Note not found"),
        422: _VALIDATION_ERROR,
    },
    tags=["Notes"],
)
def revoke_note(
    note_id: UUID,
    payload: RevokeNoteRequest | None = None,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> RevokeNoteResponse:
    reason = payload.reason if payload is not None else "source_revoked"
    return service.revoke_note(user_id=user_id, note_id=note_id, reason=reason)


@router.get(
    "/notes/{note_id}/candidates",
    response_model=list[CandidateResponse],
    summary="List note candidates",
    responses={
        400: _BAD_USER_ID,
        404: _err("Note not found"),
        422: _VALIDATION_ERROR,
    },
    tags=["Candidates"],
)
def list_note_candidates(
    note_id: UUID,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> list[CandidateResponse]:
    return service.list_note_candidates(user_id=user_id, note_id=note_id)


@router.get(
    "/candidates/{candidate_id}",
    response_model=CandidateResponse,
    summary="Get a candidate",
    responses={
        400: _BAD_USER_ID,
        404: _err("Candidate not found"),
        422: _VALIDATION_ERROR,
    },
    tags=["Candidates"],
)
def get_candidate(
    candidate_id: UUID,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> CandidateResponse:
    return service.get_candidate(user_id=user_id, candidate_id=candidate_id)


@router.post(
    "/candidates/{candidate_id}/confirm",
    response_model=ConfirmCandidateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Confirm a candidate",
    responses={
        400: _err("Missing or invalid X-User-ID or Idempotency-Key header"),
        404: _err("Candidate or source note not found"),
        409: _err("Idempotency conflict, already confirmed, revoked note, or invalid evidence"),
        422: _VALIDATION_ERROR,
    },
    tags=["Commitments"],
)
def confirm_candidate(
    candidate_id: UUID,
    response: Response,
    payload: ConfirmCandidateRequest | None = None,
    user_id: str = Depends(get_caller_user_id),
    idempotency_key: str = Depends(require_idempotency_key),
    service: MemoryService = Depends(get_memory_service),
) -> ConfirmCandidateResponse:
    req = payload or ConfirmCandidateRequest()
    status_code, body = service.confirm_candidate(
        user_id=user_id,
        candidate_id=candidate_id,
        idempotency_key=idempotency_key,
        request=req,
    )
    response.status_code = status_code
    response.headers["ETag"] = f'"{body.commitment.version}"'
    return body


@router.get(
    "/commitments/{commitment_id}",
    response_model=CommitmentResponse,
    summary="Get a commitment",
    responses={
        400: _BAD_USER_ID,
        404: _err("Commitment not found"),
        422: _VALIDATION_ERROR,
    },
    tags=["Commitments"],
)
def get_commitment(
    commitment_id: UUID,
    response: Response,
    include_revisions: bool = Query(
        default=True, description="Include full field revision history."
    ),
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> CommitmentResponse:
    result = service.get_commitment(
        user_id=user_id,
        commitment_id=commitment_id,
        include_revisions=include_revisions,
    )
    response.headers["ETag"] = f'"{result.version}"'
    return result


@router.patch(
    "/commitments/{commitment_id}",
    response_model=CommitmentResponse,
    summary="Update a commitment",
    responses={
        400: _err("Missing or invalid X-User-ID or If-Match header"),
        404: _err("Commitment or evidence note not found"),
        409: _err("Revoked evidence note or unsupported commitment"),
        412: _err("Stale If-Match version"),
        422: _VALIDATION_ERROR,
        428: _err("Missing If-Match header"),
    },
    tags=["Commitments"],
)
def patch_commitment(
    commitment_id: UUID,
    payload: PatchCommitmentRequest,
    response: Response,
    user_id: str = Depends(get_caller_user_id),
    expected_version: int = Depends(require_if_match),
    service: MemoryService = Depends(get_memory_service),
) -> CommitmentResponse:
    result = service.patch_commitment(
        user_id=user_id,
        commitment_id=commitment_id,
        expected_version=expected_version,
        request=payload,
    )
    response.headers["ETag"] = f'"{result.version}"'
    return result


@router.post(
    "/commitments/{commitment_id}/corrections",
    response_model=CommitmentResponse,
    summary="Correct commitment fields",
    responses={
        400: _err("Missing or invalid X-User-ID or If-Match header"),
        404: _err("Commitment or correction note not found"),
        409: _err("Revoked correction note or revoked origin note"),
        412: _err("Stale expected version"),
        422: _VALIDATION_ERROR,
        428: _err("Missing expected version"),
    },
    tags=["Commitments"],
)
def correct_commitment(
    commitment_id: UUID,
    payload: CreateCorrectionRequest,
    response: Response,
    user_id: str = Depends(get_caller_user_id),
    header_version: int | None = Depends(parse_optional_if_match),
    service: MemoryService = Depends(get_memory_service),
) -> CommitmentResponse:
    result = service.correct_commitment(
        user_id=user_id,
        commitment_id=commitment_id,
        header_version=header_version,
        request=payload,
    )
    response.headers["ETag"] = f'"{result.version}"'
    return result


@router.get(
    "/brief",
    response_model=BriefResponse,
    summary="Get daily brief",
    responses={
        400: _BAD_USER_ID,
        422: _VALIDATION_ERROR,
    },
    tags=["Memory"],
)
def get_brief(
    brief_date: date | None = Query(
        default=None,
        alias="date",
        description="Target brief date (YYYY-MM-DD). Defaults to current date in app timezone.",
    ),
    include_overdue: bool | None = Query(
        default=None,
        description="Include commitments due before the target date.",
    ),
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> BriefResponse:
    return service.get_brief(
        user_id=user_id,
        brief_date=brief_date,
        include_overdue=include_overdue,
    )


@router.get(
    "/changes",
    response_model=ChangeFeedResponse,
    summary="List committed changes",
    responses={
        400: _err("Missing or invalid X-User-ID or cursor"),
        422: _VALIDATION_ERROR,
    },
    tags=["Memory"],
)
def get_changes(
    after: str | None = Query(
        default=None,
        description="Opaque forward cursor returned by a previous page.",
    ),
    limit: int | None = Query(
        default=None,
        ge=1,
        le=500,
        description="Maximum number of events to return (1-500).",
    ),
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> ChangeFeedResponse:
    return service.get_changes(user_id=user_id, after=after, limit=limit)
