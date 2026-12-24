import re
from dataclasses import dataclass
from datetime import date

from app.extraction.normalizer import (
    normalize_entity,
    normalize_item,
    normalize_whitespace,
    parse_due_date,
)
from app.extraction.types import CandidateProposal, FieldName, FieldProposal

_NEGATION_CONTEXT_RE = re.compile(
    r"\b(?:did\s+not|didn't|didn’t|never|will\s+not|won't|won’t|cannot|can't|can’t|"
    r"not\s+going\s+to|refused\s+to|declined\s+to|no\s+longer)\b",
    re.IGNORECASE,
)
_HYPOTHETICAL_CONTEXT_RE = re.compile(
    r"\b(?:maybe|might|could|perhaps|possibly|if\s+we|if\s+i|wonder\s+if|hypothetically)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EvidenceValidationResult:
    valid: bool
    normalized_value: str | None
    raw_value: str | None
    error: str | None = None


def validate_span_bounds(content: str, span_start: int | None, span_end: int | None) -> str | None:
    if span_start is None or span_end is None:
        return "missing_span"
    if span_start < 0 or span_end <= span_start:
        return "invalid_span_range"
    if span_end > len(content):
        return "span_out_of_bounds"
    return None


def validate_field_evidence(
    *,
    field_name: FieldName,
    content: str,
    reference_date: date,
    span_start: int | None,
    span_end: int | None,
    proposed_value: str | None,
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
        if proposed_value is not None and proposed_value.strip():
            prop_norm = normalize_entity(proposed_value)
            if prop_norm.casefold() != slice_norm.casefold() and (
                prop_norm.casefold() not in slice_norm.casefold()
            ):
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
    if not slice_item:
        return EvidenceValidationResult(
            valid=False,
            normalized_value=None,
            raw_value=raw_slice,
            error="empty_item_evidence",
        )
    if proposed_value is not None and proposed_value.strip():
        prop_norm = normalize_whitespace(proposed_value)
        slice_norm = normalize_whitespace(slice_item)
        if prop_norm.casefold() != slice_norm.casefold() and (
            slice_norm.casefold() not in prop_norm.casefold()
            and prop_norm.casefold() not in slice_norm.casefold()
        ):
            return EvidenceValidationResult(
                valid=False,
                normalized_value=None,
                raw_value=raw_slice,
                error="item_not_supported_by_span",
            )
        return EvidenceValidationResult(
            valid=True,
            normalized_value=prop_norm
            if prop_norm.casefold() in slice_norm.casefold()
            else slice_item,
            raw_value=raw_slice,
        )
    return EvidenceValidationResult(
        valid=True,
        normalized_value=slice_item,
        raw_value=raw_slice,
    )


def validate_candidate_proposal(
    candidate: CandidateProposal,
    content: str,
    reference_date: date,
) -> tuple[CandidateProposal | None, int]:
    bounds_error = validate_span_bounds(content, candidate.span_start, candidate.span_end)
    if bounds_error is not None:
        return None, 1

    span_text = content[candidate.span_start : candidate.span_end]
    if _NEGATION_CONTEXT_RE.search(span_text) or _HYPOTHETICAL_CONTEXT_RE.search(span_text):
        return None, 1

    dropped_errors = 0
    validated_fields: dict[FieldName, FieldProposal] = {}
    has_ambiguous = False

    for field_name, proposal in candidate.fields.items():
        if proposal.value_status == "unknown":
            validated_fields[field_name] = proposal
            continue

        result = validate_field_evidence(
            field_name=field_name,
            content=content,
            reference_date=reference_date,
            span_start=proposal.span_start,
            span_end=proposal.span_end,
            proposed_value=proposal.normalized_value,
        )
        if not result.valid:
            dropped_errors += 1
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

        validated_fields[field_name] = FieldProposal(
            field_name=field_name,
            raw_value=result.raw_value,
            normalized_value=result.normalized_value,
            span_start=proposal.span_start,
            span_end=proposal.span_end,
            value_status="extracted",
            extraction_method=proposal.extraction_method,
        )

    item_field = validated_fields.get("item")
    if item_field is None or item_field.value_status != "extracted":
        return None, max(1, dropped_errors)

    status = candidate.status
    if has_ambiguous and status == "pending":
        status = "ambiguous"

    return (
        CandidateProposal(
            span_start=candidate.span_start,
            span_end=candidate.span_end,
            extraction_method=candidate.extraction_method,
            fields=validated_fields,
            routing_reasons=candidate.routing_reasons,
            conflict_details=candidate.conflict_details,
            status=status,
        ),
        dropped_errors,
    )
