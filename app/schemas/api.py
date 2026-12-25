from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FieldNameLiteral = Literal["promisor", "recipient", "item", "due_date"]
ExtractionModeLiteral = Literal["rules", "model", "model_only", "adaptive"]


class ErrorResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "code": "note_not_found",
                "message": "Note not found",
                "details": {},
            }
        }
    )

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class EvidenceSpanSchema(BaseModel):
    source_note_id: UUID
    span_start: int = Field(ge=0)
    span_end: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self) -> "EvidenceSpanSchema":
        if self.span_end <= self.span_start:
            raise ValueError("span_end must be greater than span_start")
        return self


class TextRequest(BaseModel):
    @field_validator("*")
    @classmethod
    def validate_text(cls, value: Any) -> Any:
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Text cannot contain a null character")
        return value


class CreateNoteRequest(TextRequest):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {"content": "I promised Priya the roadmap by 24 December 2026."}
        },
    )

    content: str = Field(min_length=1, max_length=200000)


class NoteResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                "content": "I promised Priya the roadmap by 24 December 2026.",
                "created_at": "2026-12-20T09:15:00Z",
                "reference_date": "2026-12-20",
                "revoked_at": None,
                "revocation_reason": None,
            }
        }
    )

    id: UUID
    content: str
    created_at: datetime
    reference_date: date
    revoked_at: datetime | None = None
    revocation_reason: str | None = None


class RevokeNoteRequest(TextRequest):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"reason": "Source meeting note retracted"}},
    )

    reason: str = Field(default="source_revoked", min_length=1, max_length=512)


class RevokeNoteResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                "revoked_at": "2026-12-26T10:30:00Z",
                "revocation_reason": "Source meeting note retracted",
                "affected_commitment_ids": ["3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01"],
                "invalidated_candidate_ids": [],
            }
        }
    )

    note_id: UUID
    revoked_at: datetime
    revocation_reason: str
    affected_commitment_ids: list[UUID]
    invalidated_candidate_ids: list[UUID]


class ExtractNoteRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"mode": "rules"}},
    )

    mode: ExtractionModeLiteral | None = None


class CandidateFieldResponse(BaseModel):
    field_name: FieldNameLiteral
    raw_value: str | None
    normalized_value: str | None
    source_note_id: UUID | None
    span_start: int | None
    span_end: int | None
    value_status: Literal["extracted", "unknown", "ambiguous", "invalid"]
    extraction_method: Literal["rules", "model", "hybrid"]
    validation_error: str | None = None


class CandidateResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": "5c2d4e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
                "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                "extraction_method": "rules",
                "status": "pending",
                "routing_reasons": [],
                "conflict_details": [],
                "span_start": 0,
                "span_end": 49,
                "created_at": "2026-12-20T09:15:02Z",
                "confirmed_at": None,
                "fields": {
                    "promisor": {
                        "field_name": "promisor",
                        "raw_value": "I",
                        "normalized_value": "I",
                        "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                        "span_start": 0,
                        "span_end": 1,
                        "value_status": "extracted",
                        "extraction_method": "rules",
                        "validation_error": None,
                    },
                    "recipient": {
                        "field_name": "recipient",
                        "raw_value": "Priya",
                        "normalized_value": "Priya",
                        "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                        "span_start": 11,
                        "span_end": 16,
                        "value_status": "extracted",
                        "extraction_method": "rules",
                        "validation_error": None,
                    },
                    "item": {
                        "field_name": "item",
                        "raw_value": "the roadmap",
                        "normalized_value": "the roadmap",
                        "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                        "span_start": 17,
                        "span_end": 28,
                        "value_status": "extracted",
                        "extraction_method": "rules",
                        "validation_error": None,
                    },
                    "due_date": {
                        "field_name": "due_date",
                        "raw_value": "24 December 2026",
                        "normalized_value": "2026-12-24",
                        "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                        "span_start": 32,
                        "span_end": 48,
                        "value_status": "extracted",
                        "extraction_method": "rules",
                        "validation_error": None,
                    },
                },
            }
        }
    )

    id: UUID
    source_note_id: UUID
    extraction_method: Literal["rules", "model", "hybrid"]
    status: Literal["pending", "confirmed", "ambiguous", "rejected", "invalidated"]
    routing_reasons: list[str]
    conflict_details: list[dict[str, Any]]
    span_start: int
    span_end: int
    created_at: datetime
    confirmed_at: datetime | None = None
    fields: dict[str, CandidateFieldResponse]


class ExtractNoteResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                "mode": "rules",
                "model_status": "skipped",
                "fallback_triggered": False,
                "routing_reasons": [],
                "raw_model_error_count": 0,
                "surviving_error_count": 0,
                "unsupported_fields_dropped": 0,
                "rule_latency_ms": 0.12,
                "model_latency_ms": 0.0,
                "model_invoked": False,
                "rejected_model_candidates": 0,
                "accepted_model_candidates": 0,
                "raw_errors_by_reason": {},
                "candidates": [],
            }
        }
    )

    note_id: UUID
    mode: ExtractionModeLiteral
    model_status: str
    fallback_triggered: bool
    routing_reasons: list[str]
    raw_model_error_count: int
    surviving_error_count: int
    unsupported_fields_dropped: int
    rule_latency_ms: float
    model_latency_ms: float
    model_invoked: bool = False
    rejected_model_candidates: int = 0
    accepted_model_candidates: int = 0
    raw_errors_by_reason: dict[str, int] = Field(default_factory=dict)
    candidates: list[CandidateResponse]


class ConfirmCandidateRequest(TextRequest):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"task_title": "Send roadmap to Priya"}},
    )

    task_title: str | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description=(
            "Optional customizable label for the follow-up task. "
            "Treated as a user label, not a source-evidenced factual claim."
        ),
    )

    @field_validator("task_title")
    @classmethod
    def validate_non_blank_title(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("task_title must not be blank")
        return value


class TaskResponse(BaseModel):
    id: UUID
    commitment_id: UUID
    title: str
    title_source: Literal["generated", "user_label"] = "generated"
    status: Literal["open", "completed", "cancelled"]
    due_date: date | None
    created_at: datetime
    updated_at: datetime


class CommitmentFieldRevisionResponse(BaseModel):
    id: UUID
    field_name: FieldNameLiteral
    revision_number: int
    raw_value: str | None
    normalized_value: str | None
    source_note_id: UUID | None
    span_start: int | None
    span_end: int | None
    change_source: Literal["confirmation", "correction", "manual_edit", "revocation"]
    value_status: Literal["supported", "unknown", "unsupported"]
    is_current: bool
    superseded_by_id: UUID | None = None
    created_at: datetime


class CommitmentResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": "3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01",
                "candidate_id": "5c2d4e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
                "origin_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                "origin_span_start": 0,
                "origin_span_end": 49,
                "status": "confirmed",
                "support_status": "supported",
                "version": 1,
                "promisor": "I",
                "recipient": "Priya",
                "item": "the roadmap",
                "due_date": "2026-12-24",
                "due_date_status": "known",
                "created_at": "2026-12-20T09:16:00Z",
                "updated_at": "2026-12-20T09:16:00Z",
                "current_fields": {},
                "task": {
                    "id": "6d8c2a11-4b5e-4c7d-9e0f-2a3b4c5d6e7f",
                    "commitment_id": "3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01",
                    "title": "Send roadmap to Priya",
                    "status": "open",
                    "due_date": "2026-12-24",
                    "created_at": "2026-12-20T09:16:00Z",
                    "updated_at": "2026-12-20T09:16:00Z",
                },
                "revisions": None,
            }
        }
    )

    id: UUID
    candidate_id: UUID
    origin_note_id: UUID
    origin_span_start: int
    origin_span_end: int
    status: Literal["confirmed", "completed", "unsupported", "cancelled"]
    support_status: Literal["supported", "revoked_origin", "missing_required_evidence"]
    version: int
    promisor: str | None
    recipient: str | None
    item: str | None
    due_date: date | None
    due_date_status: Literal["known", "unknown", "unsupported"]
    created_at: datetime
    updated_at: datetime
    current_fields: dict[str, CommitmentFieldRevisionResponse]
    task: TaskResponse | None = None
    revisions: list[CommitmentFieldRevisionResponse] | None = None


class ConfirmCandidateResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "commitment": {
                    "id": "3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01",
                    "candidate_id": "5c2d4e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
                    "origin_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                    "origin_span_start": 0,
                    "origin_span_end": 49,
                    "status": "confirmed",
                    "support_status": "supported",
                    "version": 1,
                    "promisor": "I",
                    "recipient": "Priya",
                    "item": "the roadmap",
                    "due_date": "2026-12-24",
                    "due_date_status": "known",
                    "created_at": "2026-12-20T09:16:00Z",
                    "updated_at": "2026-12-20T09:16:00Z",
                    "current_fields": {},
                    "task": None,
                    "revisions": None,
                },
                "task": {
                    "id": "6d8c2a11-4b5e-4c7d-9e0f-2a3b4c5d6e7f",
                    "commitment_id": "3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01",
                    "title": "Send roadmap to Priya",
                    "status": "open",
                    "due_date": "2026-12-24",
                    "created_at": "2026-12-20T09:16:00Z",
                    "updated_at": "2026-12-20T09:16:00Z",
                },
                "idempotency_replayed": False,
            }
        }
    )

    commitment: CommitmentResponse
    task: TaskResponse
    idempotency_replayed: bool = False


class FactualFieldUpdate(TextRequest):
    model_config = ConfigDict(extra="forbid")

    field_name: FieldNameLiteral
    value: str = Field(min_length=1, max_length=2000)
    source_note_id: UUID
    span_start: int = Field(ge=0)
    span_end: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self) -> "FactualFieldUpdate":
        if self.span_end <= self.span_start:
            raise ValueError("span_end must be greater than span_start")
        return self


class PatchCommitmentRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "task_status": "completed",
                "status": "completed",
            }
        },
    )

    status: Literal["confirmed", "completed", "cancelled"] | None = None
    task_status: Literal["open", "completed", "cancelled"] | None = None
    field_updates: list[FactualFieldUpdate] | None = Field(default=None, max_length=4)

    @model_validator(mode="after")
    def validate_non_empty(self) -> "PatchCommitmentRequest":
        if self.status is None and self.task_status is None and not self.field_updates:
            raise ValueError("At least one field or status update must be provided")
        if self.field_updates:
            names = [u.field_name for u in self.field_updates]
            if len(names) != len(set(names)):
                raise ValueError("Duplicate field_name entries are not allowed")
        return self


class CorrectionFieldInput(TextRequest):
    model_config = ConfigDict(extra="forbid")

    field_name: FieldNameLiteral
    value: str = Field(min_length=1, max_length=2000)
    span_start: int = Field(ge=0)
    span_end: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self) -> "CorrectionFieldInput":
        if self.span_end <= self.span_start:
            raise ValueError("span_end must be greater than span_start")
        return self


class CreateCorrectionRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "source_note_id": "9b4e2f10-3c5d-4a7b-8e9f-0a1b2c3d4e5f",
                "expected_version": 1,
                "corrected_fields": [
                    {
                        "field_name": "due_date",
                        "value": "2026-12-28",
                        "span_start": 34,
                        "span_end": 50,
                    }
                ],
            }
        },
    )

    source_note_id: UUID
    expected_version: int | None = Field(default=None, ge=1)
    corrected_fields: list[CorrectionFieldInput] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def validate_unique_fields(self) -> "CreateCorrectionRequest":
        names = [f.field_name for f in self.corrected_fields]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate field_name entries in corrected_fields")
        return self


class BriefClaimResponse(BaseModel):
    value: str | None
    status: Literal["supported", "unknown", "unsupported"]
    source_note_id: UUID | None
    span_start: int | None
    span_end: int | None
    change_source: Literal["confirmation", "correction", "manual_edit", "revocation"] | None


class BriefItemResponse(BaseModel):
    commitment_id: UUID
    version: int
    status: Literal["confirmed"]
    origin_note_id: UUID
    origin_span_start: int
    origin_span_end: int
    promisor: BriefClaimResponse
    recipient: BriefClaimResponse
    item: BriefClaimResponse
    due_date: BriefClaimResponse
    is_overdue: bool
    task_id: UUID | None
    task_status: Literal["open", "completed", "cancelled"] | None


class BriefResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "brief_date": "2026-12-24",
                "timezone": "UTC",
                "include_overdue": True,
                "items": [
                    {
                        "commitment_id": "3a7e1b40-92c1-4f88-8b2d-5e6f7a8b9c01",
                        "version": 1,
                        "status": "confirmed",
                        "origin_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                        "origin_span_start": 0,
                        "origin_span_end": 49,
                        "promisor": {
                            "value": "I",
                            "status": "supported",
                            "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                            "span_start": 0,
                            "span_end": 1,
                            "change_source": "confirmation",
                        },
                        "recipient": {
                            "value": "Priya",
                            "status": "supported",
                            "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                            "span_start": 11,
                            "span_end": 16,
                            "change_source": "confirmation",
                        },
                        "item": {
                            "value": "the roadmap",
                            "status": "supported",
                            "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                            "span_start": 17,
                            "span_end": 28,
                            "change_source": "confirmation",
                        },
                        "due_date": {
                            "value": "2026-12-24",
                            "status": "supported",
                            "source_note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                            "span_start": 32,
                            "span_end": 48,
                            "change_source": "confirmation",
                        },
                        "is_overdue": False,
                        "task_id": "6d8c2a11-4b5e-4c7d-9e0f-2a3b4c5d6e7f",
                        "task_status": "open",
                    }
                ],
            }
        }
    )

    brief_date: date
    timezone: str
    include_overdue: bool
    items: list[BriefItemResponse]


class ChangeEventResponse(BaseModel):
    id: UUID
    position: int
    event_type: str
    entity_type: str
    entity_id: UUID
    entity_version: int | None
    payload: dict[str, Any]
    created_at: datetime


class ChangeFeedResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "events": [
                    {
                        "id": "1c9e8d7f-6a5b-4c3d-8e2f-1a0b9c8d7e6f",
                        "position": 1,
                        "event_type": "note_created",
                        "entity_type": "note",
                        "entity_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                        "entity_version": 1,
                        "payload": {
                            "note_id": "8f1c9a2e-4d5b-4e6f-9a1b-2c3d4e5f6a70",
                            "reference_date": "2026-12-20",
                        },
                        "created_at": "2026-12-20T09:15:00Z",
                    }
                ],
                "next_cursor": "opaque-cursor-token",
                "has_more": False,
            }
        }
    )

    events: list[ChangeEventResponse]
    next_cursor: str | None
    has_more: bool


class HealthResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"status": "ok", "database": "ok"}})

    status: Literal["ok"]
    database: Literal["ok"]
