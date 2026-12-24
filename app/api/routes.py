from datetime import date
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

_ERROR_RESPONSES = {
    400: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    412: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    428: {"model": ErrorResponse},
}


@router.get("/health", response_model=HealthResponse, tags=["system"])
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
    responses=_ERROR_RESPONSES,
    tags=["notes"],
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
    responses=_ERROR_RESPONSES,
    tags=["notes"],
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
    responses=_ERROR_RESPONSES,
    tags=["extraction"],
)
def extract_note(
    note_id: UUID,
    payload: ExtractNoteRequest | None = None,
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> ExtractNoteResponse:
    mode = payload.mode if payload is not None else None
    return service.extract_note(user_id=user_id, note_id=note_id, mode=mode)


@router.get(
    "/notes/{note_id}/candidates",
    response_model=list[CandidateResponse],
    responses=_ERROR_RESPONSES,
    tags=["candidates"],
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
    responses=_ERROR_RESPONSES,
    tags=["candidates"],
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
    responses=_ERROR_RESPONSES,
    tags=["commitments"],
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
    responses=_ERROR_RESPONSES,
    tags=["commitments"],
)
def get_commitment(
    commitment_id: UUID,
    response: Response,
    include_revisions: bool = Query(default=True),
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
    responses=_ERROR_RESPONSES,
    tags=["commitments"],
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
    responses=_ERROR_RESPONSES,
    tags=["commitments"],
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


@router.post(
    "/notes/{note_id}/revoke",
    response_model=RevokeNoteResponse,
    responses=_ERROR_RESPONSES,
    tags=["notes"],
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
    "/brief",
    response_model=BriefResponse,
    responses=_ERROR_RESPONSES,
    tags=["brief"],
)
def get_brief(
    brief_date: date | None = Query(default=None, alias="date"),
    include_overdue: bool | None = Query(default=None),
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
    responses=_ERROR_RESPONSES,
    tags=["changes"],
)
def get_changes(
    after: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=500),
    user_id: str = Depends(get_caller_user_id),
    service: MemoryService = Depends(get_memory_service),
) -> ChangeFeedResponse:
    return service.get_changes(user_id=user_id, after=after, limit=limit)
