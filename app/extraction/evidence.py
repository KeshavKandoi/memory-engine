import re
from dataclasses import dataclass, field
from datetime import date

from app.extraction.normalizer import (
    normalize_entity,
    normalize_item,
    normalize_whitespace,
    parse_due_date,
)
from app.extraction.rules import (
    ACTION_VERBS,
    EXPLICIT_COMMITMENT_CUE_RE,
    GERUND_VERBS,
    STOP_ENTITY_WORDS,
    classify_non_commitment_clause,
    split_clauses,
)
from app.extraction.types import CandidateProposal, FieldName, FieldProposal

_DEADLINE_CUE_PREFIX_RE = re.compile(
    r"(?:\b(?:by|on|before|due|until|no\s+later\s+than)\s+)$",
    re.IGNORECASE,
)
_BARE_RELATIVE_DUE_RE = re.compile(
    r"^(?:today|tomorrow|day\s+after\s+tomorrow)$",
    re.IGNORECASE,
)
_ACTION_VERB_ONLY_RE = re.compile(rf"^(?:{ACTION_VERBS}|{GERUND_VERBS})$", re.IGNORECASE)
_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?]\s+\S|\n\s*\S")
_STOP_ITEM_WORDS = frozenset(
    {"i", "me", "my", "you", "your", "he", "she", "they", "it", "the", "a", "an", "to"}
)


@dataclass(frozen=True)
class EvidenceValidationResult:
    valid: bool
    normalized_value: str | None
    raw_value: str | None
    error: str | None = None


@dataclass(frozen=True)
class CandidateValidationOutcome:
    candidate: CandidateProposal | None
    dropped_field_errors: int = 0
    error_reasons: tuple[str, ...] = field(default_factory=tuple)


def validate_span_bounds(content: str, span_start: int | None, span_end: int | None) -> str | None:
    if span_start is None or span_end is None:
        return "missing_span"
    if span_start < 0 or span_end <= span_start:
        return "invalid_span_range"
    if span_end > len(content):
        return "span_out_of_bounds"
    return None


def _is_deadline_context_valid(
    *,
    content: str,
    candidate_start: int,
    candidate_end: int,
    due_start: int,
    due_raw: str,
) -> tuple[bool, str | None]:
    clause_text = content[candidate_start:candidate_end]
    cue_match = EXPLICIT_COMMITMENT_CUE_RE.search(clause_text)
    rel_due_start = due_start - candidate_start
    if cue_match is not None and rel_due_start < cue_match.start():
        return False, "unrelated_date"
    prefix_start = max(candidate_start, due_start - 24)
    prefix = content[prefix_start:due_start]
    if _DEADLINE_CUE_PREFIX_RE.search(prefix):
        return True, None
    if _BARE_RELATIVE_DUE_RE.match(due_raw.strip()):
        return True, None
    return False, "unrelated_date"


def validate_field_evidence(
    *,
    field_name: FieldName,
    content: str,
    reference_date: date,
    span_start: int | None,
    span_end: int | None,
    proposed_value: str | None,
    expected_raw_value: str | None = None,
    clause_prefix_text: str | None = None,
    strict_raw_match: bool = False,
) -> EvidenceValidationResult:
    bounds_error = validate_span_bounds(content, span_start, span_end)
    if bounds_error is not None:
        return EvidenceValidationResult(
            valid=False,
            normalized_value=None,
            raw_value=None,
            error=bounds_error,
        )
    assert span_start is not None and span_end is not None
    raw_slice = content[span_start:span_end]
    if not raw_slice.strip():
        return EvidenceValidationResult(
            valid=False,
            normalized_value=None,
            raw_value=raw_slice,
            error="empty_evidence_substring",
        )

    if strict_raw_match and expected_raw_value is not None:
        if field_name == "due_date":
            slice_parsed = parse_due_date(raw_slice, reference_date)
            exp_norm = normalize_whitespace(expected_raw_value)
            if (
                slice_parsed.status == "resolved"
                and slice_parsed.value is not None
                and exp_norm != slice_parsed.value.isoformat()
                and exp_norm.casefold() != normalize_whitespace(raw_slice).casefold()
            ):
                return EvidenceValidationResult(
                    valid=False,
                    normalized_value=None,
                    raw_value=raw_slice,
                    error="span_offset_mismatch",
                )
        elif (
            normalize_whitespace(expected_raw_value).casefold()
            != normalize_whitespace(raw_slice).casefold()
        ):
            return EvidenceValidationResult(
                valid=False,
                normalized_value=None,
                raw_value=raw_slice,
                error="span_offset_mismatch",
            )

    if field_name == "due_date":
        parsed = parse_due_date(raw_slice, reference_date)
        if parsed.status != "resolved" or parsed.value is None:
            return EvidenceValidationResult(
                valid=False,
                normalized_value=None,
                raw_value=raw_slice,
                error=parsed.reason or f"date_{parsed.status}",
            )
        iso_date = parsed.value.isoformat()
        if proposed_value is not None and proposed_value.strip() != iso_date:
            proposed_parsed = parse_due_date(proposed_value, reference_date)
            if proposed_parsed.status != "resolved" or proposed_parsed.value != parsed.value:
                return EvidenceValidationResult(
                    valid=False,
                    normalized_value=None,
                    raw_value=raw_slice,
                    error="date_mismatch_with_evidence",
                )
        return EvidenceValidationResult(
            valid=True,
            normalized_value=iso_date,
            raw_value=raw_slice,
        )

    if field_name in {"promisor", "recipient"}:
        slice_norm = normalize_entity(raw_slice)
        if not slice_norm:
            return EvidenceValidationResult(
                valid=False,
                normalized_value=None,
                raw_value=raw_slice,
                error="invalid_entity_token",
            )
        first_token = slice_norm.split()[0].casefold()
        if field_name == "recipient" and first_token in STOP_ENTITY_WORDS:
            return EvidenceValidationResult(
                valid=False,
                normalized_value=None,
                raw_value=raw_slice,
                error="invalid_entity_token",
            )
        if proposed_value is not None and proposed_value.strip():
            prop_norm = normalize_entity(proposed_value)
            prop_first = prop_norm.split()[0].casefold()
            if field_name == "recipient" and prop_first in STOP_ENTITY_WORDS:
                return EvidenceValidationResult(
                    valid=False,
                    normalized_value=None,
                    raw_value=raw_slice,
                    error="invalid_entity_token",
                )
            if prop_norm.casefold() != slice_norm.casefold():
                return EvidenceValidationResult(
                    valid=False,
                    normalized_value=None,
                    raw_value=raw_slice,
                    error="entity_not_supported_by_span",
                )
            return EvidenceValidationResult(
                valid=True,
                normalized_value=prop_norm,
                raw_value=raw_slice,
            )
        return EvidenceValidationResult(
            valid=True,
            normalized_value=slice_norm,
            raw_value=raw_slice,
        )

    slice_item = normalize_item(raw_slice)
    if not slice_item or slice_item.casefold() in _STOP_ITEM_WORDS:
        return EvidenceValidationResult(
            valid=False,
            normalized_value=None,
            raw_value=raw_slice,
            error="empty_item_evidence",
        )
    if proposed_value is not None and proposed_value.strip():
        prop_norm = normalize_item(proposed_value)
        slice_norm = normalize_whitespace(slice_item)
        if prop_norm.casefold() == slice_norm.casefold():
            return EvidenceValidationResult(
                valid=True,
                normalized_value=prop_norm,
                raw_value=raw_slice,
            )
        if clause_prefix_text is not None and prop_norm.casefold().endswith(
            " " + slice_norm.casefold()
        ):
            verb_prefix = prop_norm[: len(prop_norm) - len(slice_norm)].strip()
            if _ACTION_VERB_ONLY_RE.match(verb_prefix) and re.search(
                rf"\b{re.escape(verb_prefix)}\b",
                clause_prefix_text,
                re.IGNORECASE,
            ):
                return EvidenceValidationResult(
                    valid=True,
                    normalized_value=prop_norm,
                    raw_value=raw_slice,
                )
        return EvidenceValidationResult(
            valid=False,
            normalized_value=None,
            raw_value=raw_slice,
            error="item_not_supported_by_span",
        )
    return EvidenceValidationResult(
        valid=True,
        normalized_value=slice_item,
        raw_value=raw_slice,
    )


def validate_candidate_detailed(
    candidate: CandidateProposal,
    content: str,
    reference_date: date,
    *,
    strict_model_checks: bool = False,
) -> CandidateValidationOutcome:
    bounds_error = validate_span_bounds(content, candidate.span_start, candidate.span_end)
    if bounds_error is not None:
        return CandidateValidationOutcome(
            candidate=None,
            dropped_field_errors=1,
            error_reasons=(bounds_error,),
        )

    span_text = content[candidate.span_start : candidate.span_end]
    if strict_model_checks and _SENTENCE_BOUNDARY_RE.search(span_text.strip()):
        return CandidateValidationOutcome(
            candidate=None,
            dropped_field_errors=1,
            error_reasons=("cross_clause_span",),
        )

    non_commitment_class, _ = classify_non_commitment_clause(span_text)
    if non_commitment_class is None:
        for c_start, c_end, c_text in split_clauses(content):
            if c_start < candidate.span_end and candidate.span_start < c_end:
                enclosing_class, _ = classify_non_commitment_clause(c_text)
                if enclosing_class is not None:
                    non_commitment_class = enclosing_class
                    break
    if non_commitment_class is not None:
        reason_map = {
            "negated": "negation_context",
            "uncertain": "uncertainty_context",
            "conditional": "conditional_context",
            "reported_speech": "reported_speech_context",
            "instruction": "instruction_context",
            "correction_only": "correction_only_context",
            "non_commitment": "non_commitment_header",
        }
        return CandidateValidationOutcome(
            candidate=None,
            dropped_field_errors=1,
            error_reasons=(reason_map.get(non_commitment_class, "non_commitment_context"),),
        )

    if EXPLICIT_COMMITMENT_CUE_RE.search(span_text) is None:
        return CandidateValidationOutcome(
            candidate=None,
            dropped_field_errors=1,
            error_reasons=("missing_commitment_cue",),
        )

    dropped_errors = 0
    error_reasons: list[str] = []
    validated_fields: dict[FieldName, FieldProposal] = {}
    has_ambiguous = False

    for field_name, proposal in candidate.fields.items():
        if proposal.value_status == "unknown":
            validated_fields[field_name] = proposal
            continue

        if (
            proposal.span_start is None
            or proposal.span_end is None
            or proposal.span_start < candidate.span_start
            or proposal.span_end > candidate.span_end
        ):
            dropped_errors += 1
            error_reasons.append("field_outside_candidate_span")
            validated_fields[field_name] = FieldProposal(
                field_name=field_name,
                raw_value=None,
                normalized_value=None,
                span_start=None,
                span_end=None,
                value_status="unknown",
                extraction_method=proposal.extraction_method,
                validation_error="field_outside_candidate_span",
            )
            continue

        clause_prefix = content[candidate.span_start : proposal.span_start]
        result = validate_field_evidence(
            field_name=field_name,
            content=content,
            reference_date=reference_date,
            span_start=proposal.span_start,
            span_end=proposal.span_end,
            proposed_value=proposal.normalized_value,
            expected_raw_value=proposal.raw_value if strict_model_checks else None,
            clause_prefix_text=clause_prefix if field_name == "item" else None,
            strict_raw_match=strict_model_checks,
        )
        if not result.valid:
            dropped_errors += 1
            error_reasons.append(result.error or "invalid_field")
            if proposal.value_status == "ambiguous":
                has_ambiguous = True
                validated_fields[field_name] = FieldProposal(
                    field_name=field_name,
                    raw_value=proposal.raw_value,
                    normalized_value=None,
                    span_start=proposal.span_start,
                    span_end=proposal.span_end,
                    value_status="ambiguous",
                    extraction_method=proposal.extraction_method,
                    validation_error=result.error,
                )
            else:
                validated_fields[field_name] = FieldProposal(
                    field_name=field_name,
                    raw_value=None,
                    normalized_value=None,
                    span_start=None,
                    span_end=None,
                    value_status="unknown",
                    extraction_method=proposal.extraction_method,
                    validation_error=result.error,
                )
            continue

        if field_name == "due_date":
            due_ok, due_err = _is_deadline_context_valid(
                content=content,
                candidate_start=candidate.span_start,
                candidate_end=candidate.span_end,
                due_start=proposal.span_start,
                due_raw=result.raw_value or "",
            )
            if not due_ok:
                dropped_errors += 1
                error_reasons.append(due_err or "unrelated_date")
                validated_fields[field_name] = FieldProposal(
                    field_name=field_name,
                    raw_value=None,
                    normalized_value=None,
                    span_start=None,
                    span_end=None,
                    value_status="unknown",
                    extraction_method=proposal.extraction_method,
                    validation_error=due_err,
                )
                continue

        validated_fields[field_name] = FieldProposal(
            field_name=field_name,
            raw_value=result.raw_value,
            normalized_value=result.normalized_value,
            span_start=proposal.span_start,
            span_end=proposal.span_end,
            value_status="extracted",
            extraction_method=proposal.extraction_method,
        )

    promisor_f = validated_fields.get("promisor")
    recipient_f = validated_fields.get("recipient")
    item_f = validated_fields.get("item")

    if (
        promisor_f is not None
        and recipient_f is not None
        and promisor_f.value_status == "extracted"
        and recipient_f.value_status == "extracted"
    ):
        same_span = (
            promisor_f.span_start == recipient_f.span_start
            and promisor_f.span_end == recipient_f.span_end
        )
        same_entity = (
            promisor_f.normalized_value is not None
            and recipient_f.normalized_value is not None
            and promisor_f.normalized_value.casefold() == recipient_f.normalized_value.casefold()
        )
        if same_span or same_entity:
            dropped_errors += 1
            error_reasons.append("duplicate_entity_role")
            validated_fields["recipient"] = FieldProposal(
                field_name="recipient",
                raw_value=None,
                normalized_value=None,
                span_start=None,
                span_end=None,
                value_status="unknown",
                extraction_method=recipient_f.extraction_method,
                validation_error="duplicate_entity_role",
            )

    if item_f is None or item_f.value_status != "extracted":
        error_reasons.append("item_invalid")
        return CandidateValidationOutcome(
            candidate=None,
            dropped_field_errors=max(1, dropped_errors),
            error_reasons=tuple(error_reasons),
        )

    item_norm_cf = (item_f.normalized_value or "").casefold()
    if (
        recipient_f is not None
        and recipient_f.value_status == "extracted"
        and item_norm_cf == (recipient_f.normalized_value or "").casefold()
    ):
        error_reasons.append("item_equals_recipient")
        return CandidateValidationOutcome(
            candidate=None,
            dropped_field_errors=max(1, dropped_errors),
            error_reasons=tuple(error_reasons),
        )

    status = candidate.status
    if has_ambiguous and status == "pending":
        status = "ambiguous"

    return CandidateValidationOutcome(
        candidate=CandidateProposal(
            span_start=candidate.span_start,
            span_end=candidate.span_end,
            extraction_method=candidate.extraction_method,
            fields=validated_fields,
            routing_reasons=candidate.routing_reasons,
            conflict_details=candidate.conflict_details,
            status=status,
        ),
        dropped_field_errors=dropped_errors,
        error_reasons=tuple(error_reasons),
    )


def validate_candidate_proposal(
    candidate: CandidateProposal,
    content: str,
    reference_date: date,
) -> tuple[CandidateProposal | None, int]:
    outcome = validate_candidate_detailed(
        candidate,
        content,
        reference_date,
        strict_model_checks=candidate.extraction_method == "model",
    )
    return outcome.candidate, outcome.dropped_field_errors
