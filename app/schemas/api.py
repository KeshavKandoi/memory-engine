from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FieldNameLiteral = Literal["promisor", "recipient", "item", "due_date"]
ExtractionModeLiteral = Literal["rules", "model", "model_only", "adaptive"]


class ErrorResponse(BaseModel):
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
        json_schema_extra={"example": {"content": "I promised Priya the roadmap by 24 December."}},
    )

    content: str = Field(min_length=1, max_length=200000)


class NoteResponse(BaseModel):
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
    note_id: UUID
    revoked_at: datetime
    revocation_reason: str
    affected_commitment_ids: list[UUID]
    invalidated_candidate_ids: list[UUID]


class ExtractNoteRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": {"mode": "adaptive"}},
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

    task_title: str | None = Field(default=None, min_length=1, max_length=500)


class TaskResponse(BaseModel):
    id: UUID
    commitment_id: UUID
    title: str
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
                "source_note_id": "00000000-0000-0000-0000-000000000001",
                "expected_version": 1,
                "corrected_fields": [
                    {
                        "field_name": "due_date",
                        "value": "2026-12-28",
                        "span_start": 35,
                        "span_end": 46,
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
    events: list[ChangeEventResponse]
    next_cursor: str | None
    has_more: bool


class HealthResponse(BaseModel):
    status: Literal["ok"]
    database: Literal["ok"]
