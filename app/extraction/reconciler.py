import hashlib
import json
from dataclasses import dataclass
from typing import Any

from app.extraction.types import (
    FIELD_NAMES,
    CandidateProposal,
    ClauseAssessment,
    FieldName,
    FieldProposal,
)


@dataclass(frozen=True)
class ReconciliationResult:
    candidates: list[CandidateProposal]
    duplicates_removed: int
    accepted_model_candidates: int
    rejected_model_candidates: int
    rejection_reasons: dict[str, int]


def _spans_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _normalized_value(candidate: CandidateProposal, field_name: FieldName) -> str | None:
    field = candidate.fields.get(field_name)
    if field is None or field.value_status != "extracted" or field.normalized_value is None:
        return None
    return field.normalized_value.casefold().strip()


def candidate_fingerprint(candidate: CandidateProposal) -> str:
    payload = {
        "span_start": candidate.span_start,
        "span_end": candidate.span_end,
        "fields": {
            name: {
                "value_status": candidate.fields[name].value_status,
                "normalized_value": candidate.fields[name].normalized_value,
                "span_start": candidate.fields[name].span_start,
                "span_end": candidate.fields[name].span_end,
            }
            for name in FIELD_NAMES
            if name in candidate.fields
        },
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _same_normalized_fields(left: CandidateProposal, right: CandidateProposal) -> bool:
    return all(
        _normalized_value(left, name) == _normalized_value(right, name) for name in FIELD_NAMES
    )


def _detect_conflicts(left: CandidateProposal, right: CandidateProposal) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    for name in FIELD_NAMES:
        lv = _normalized_value(left, name)
        rv = _normalized_value(right, name)
        if lv is not None and rv is not None and lv != rv:
            conflicts.append(
                {
                    "field": name,
                    "left_value": left.fields[name].normalized_value,
                    "left_method": left.fields[name].extraction_method,
                    "right_value": right.fields[name].normalized_value,
                    "right_method": right.fields[name].extraction_method,
                }
            )
    return conflicts


def _merge_equivalent(rule_cand: CandidateProposal, other: CandidateProposal) -> CandidateProposal:
    merged_fields: dict[FieldName, FieldProposal] = {}
    for name in FIELD_NAMES:
        rf = rule_cand.fields.get(name)
        of = other.fields.get(name)
        if rf is not None and rf.value_status == "extracted":
            merged_fields[name] = rf
        elif of is not None and of.value_status == "extracted":
            merged_fields[name] = of
        elif rf is not None:
            merged_fields[name] = rf
        elif of is not None:
            merged_fields[name] = of
    method = rule_cand.extraction_method
    if rule_cand.extraction_method != other.extraction_method:
        method = "hybrid"
    reasons = tuple(dict.fromkeys((*rule_cand.routing_reasons, *other.routing_reasons)))
    return CandidateProposal(
        span_start=min(rule_cand.span_start, other.span_start),
        span_end=max(rule_cand.span_end, other.span_end),
        extraction_method=method,
        fields=merged_fields,
        routing_reasons=reasons,
        conflict_details=rule_cand.conflict_details,
        status=rule_cand.status,
    )


def _fill_missing_from_other(
    base: CandidateProposal, other: CandidateProposal
) -> CandidateProposal:
    merged_fields: dict[FieldName, FieldProposal] = dict(base.fields)
    changed = False
    for name in FIELD_NAMES:
        bf = base.fields.get(name)
        of = other.fields.get(name)
        if (
            (bf is None or bf.value_status == "unknown")
            and of is not None
            and of.value_status == "extracted"
        ):
            merged_fields[name] = of
            changed = True
    if not changed:
        return base
    return CandidateProposal(
        span_start=base.span_start,
        span_end=base.span_end,
        extraction_method="hybrid",
        fields=merged_fields,
        routing_reasons=tuple(dict.fromkeys((*base.routing_reasons, *other.routing_reasons))),
        conflict_details=base.conflict_details,
        status=base.status,
    )


def _blocked_by_assessments(
    candidate: CandidateProposal,
    assessments: tuple[ClauseAssessment, ...],
) -> str | None:
    if not assessments:
        return None
    overlapping = [
        a
        for a in assessments
        if _spans_overlap(a.span_start, a.span_end, candidate.span_start, candidate.span_end)
    ]
    if not overlapping:
        return None
    for item in overlapping:
        if item.classification != "uncovered":
            return f"blocked_by_{item.classification}_clause"
    return None


def reconcile_candidates_detailed(
    rule_candidates: list[CandidateProposal],
    model_candidates: list[CandidateProposal],
    *,
    clause_assessments: tuple[ClauseAssessment, ...] = (),
    preserve_rules_strictly: bool = False,
) -> ReconciliationResult:
    merged: list[CandidateProposal] = []
    duplicates_removed = 0
    accepted_model = 0
    rejected_model = 0
    rejection_reasons: dict[str, int] = {}

    for candidate in rule_candidates:
        matched_idx: int | None = None
        for idx, existing in enumerate(merged):
            if _spans_overlap(
                existing.span_start,
                existing.span_end,
                candidate.span_start,
                candidate.span_end,
            ) and _same_normalized_fields(existing, candidate):
                matched_idx = idx
                break
        if matched_idx is not None:
            merged[matched_idx] = _merge_equivalent(merged[matched_idx], candidate)
            duplicates_removed += 1
        else:
            merged.append(candidate)

    for model_cand in model_candidates:
        overlapping_idx: int | None = None
        for idx, existing in enumerate(merged):
            if _spans_overlap(
                existing.span_start,
                existing.span_end,
                model_cand.span_start,
                model_cand.span_end,
            ):
                overlapping_idx = idx
                break

        if overlapping_idx is None:
            if preserve_rules_strictly:
                block_reason = _blocked_by_assessments(model_cand, clause_assessments)
                if block_reason is not None:
                    rejected_model += 1
                    rejection_reasons[block_reason] = rejection_reasons.get(block_reason, 0) + 1
                    continue
            merged.append(model_cand)
            accepted_model += 1
            continue

        existing = merged[overlapping_idx]
        if _same_normalized_fields(existing, model_cand):
            merged[overlapping_idx] = _merge_equivalent(existing, model_cand)
            duplicates_removed += 1
            accepted_model += 1
            continue

        conflicts = _detect_conflicts(existing, model_cand)
        if conflicts:
            if preserve_rules_strictly and existing.extraction_method == "rules":
                rejected_model += 1
                rejection_reasons["rule_evidence_preserved_on_conflict"] = (
                    rejection_reasons.get("rule_evidence_preserved_on_conflict", 0) + 1
                )
                combined_conflicts = tuple([*existing.conflict_details, *conflicts])
                merged[overlapping_idx] = CandidateProposal(
                    span_start=existing.span_start,
                    span_end=existing.span_end,
                    extraction_method=existing.extraction_method,
                    fields=existing.fields,
                    routing_reasons=tuple(
                        dict.fromkeys(
                            (
                                *existing.routing_reasons,
                                "MODEL_CONFLICT_IGNORED",
                            )
                        )
                    ),
                    conflict_details=combined_conflicts,
                    status=existing.status,
                )
                continue

            combined_conflicts = tuple([*existing.conflict_details, *conflicts])
            merged[overlapping_idx] = CandidateProposal(
                span_start=existing.span_start,
                span_end=existing.span_end,
                extraction_method="hybrid",
                fields=existing.fields,
                routing_reasons=tuple(
                    dict.fromkeys(
                        (
                            *existing.routing_reasons,
                            *model_cand.routing_reasons,
                            "CONFLICTING_INTERPRETATION",
                        )
                    )
                ),
                conflict_details=combined_conflicts,
                status="ambiguous",
            )
            rejected_model += 1
            rejection_reasons["conflicting_interpretation"] = (
                rejection_reasons.get("conflicting_interpretation", 0) + 1
            )
            continue

        if preserve_rules_strictly and existing.extraction_method == "rules":
            rejected_model += 1
            rejection_reasons["rule_candidate_already_complete"] = (
                rejection_reasons.get("rule_candidate_already_complete", 0) + 1
            )
            continue

        merged[overlapping_idx] = _fill_missing_from_other(existing, model_cand)
        accepted_model += 1

    merged.sort(key=lambda c: (c.span_start, c.span_end, candidate_fingerprint(c)))
    return ReconciliationResult(
        candidates=merged,
        duplicates_removed=duplicates_removed,
        accepted_model_candidates=accepted_model,
        rejected_model_candidates=rejected_model,
        rejection_reasons=rejection_reasons,
    )


def reconcile_candidates(
    rule_candidates: list[CandidateProposal],
    model_candidates: list[CandidateProposal],
) -> tuple[list[CandidateProposal], int]:
    result = reconcile_candidates_detailed(rule_candidates, model_candidates)
    return result.candidates, result.duplicates_removed
