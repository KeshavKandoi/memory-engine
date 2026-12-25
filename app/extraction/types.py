from dataclasses import dataclass, field
from typing import Any, Literal

FieldName = Literal["promisor", "recipient", "item", "due_date"]
ExtractionMethod = Literal["rules", "model", "hybrid"]
ExtractionMode = Literal["rules", "model", "model_only", "adaptive"]
CandidateStatus = Literal["pending", "confirmed", "ambiguous", "rejected", "invalidated"]
FieldValueStatus = Literal["extracted", "unknown", "ambiguous", "invalid"]

FIELD_NAMES: tuple[FieldName, ...] = ("promisor", "recipient", "item", "due_date")


@dataclass(frozen=True)
class FieldProposal:
    field_name: FieldName
    raw_value: str | None
    normalized_value: str | None
    span_start: int | None
    span_end: int | None
    value_status: FieldValueStatus
    extraction_method: ExtractionMethod
    validation_error: str | None = None


@dataclass(frozen=True)
class CandidateProposal:
    span_start: int
    span_end: int
    extraction_method: ExtractionMethod
    fields: dict[FieldName, FieldProposal]
    routing_reasons: tuple[str, ...] = ()
    conflict_details: tuple[dict[str, Any], ...] = ()
    status: CandidateStatus = "pending"


@dataclass(frozen=True)
class ClauseAssessment:
    span_start: int
    span_end: int
    text: str
    classification: Literal[
        "commitment",
        "negated",
        "uncertain",
        "conditional",
        "reported_speech",
        "instruction",
        "correction_only",
        "non_commitment",
        "uncovered",
    ]
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleExtractionResult:
    candidates: tuple[CandidateProposal, ...]
    assessments: tuple[ClauseAssessment, ...]
    routing_reasons: tuple[str, ...]
    coverage_ratio: float


@dataclass(frozen=True)
class ModelExtractionResult:
    status: Literal[
        "skipped",
        "ok",
        "unavailable",
        "timeout",
        "invalid_response",
        "empty_response",
        "oversized",
        "error",
    ]
    candidates: tuple[CandidateProposal, ...] = ()
    raw_error_count: int = 0
    raw_errors_by_reason: dict[str, int] = field(default_factory=dict)
    error_message: str | None = None
    latency_ms: float = 0.0
    candidate_clause_texts: tuple[str | None, ...] = ()


@dataclass(frozen=True)
class ExtractionOutcome:
    mode: ExtractionMode
    model_status: str
    fallback_triggered: bool
    routing_reasons: tuple[str, ...]
    candidates: tuple[CandidateProposal, ...]
    raw_model_error_count: int = 0
    surviving_error_count: int = 0
    unsupported_fields_dropped: int = 0
    rule_latency_ms: float = 0.0
    model_latency_ms: float = 0.0
    model_invoked: bool = False
    rejected_model_candidates: int = 0
    accepted_model_candidates: int = 0
    raw_errors_by_reason: dict[str, int] = field(default_factory=dict)
    extra_metadata: dict[str, Any] = field(default_factory=dict)
