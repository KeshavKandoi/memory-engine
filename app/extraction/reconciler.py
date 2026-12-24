import hashlib
import json
from typing import Any

from app.extraction.types import FIELD_NAMES, CandidateProposal, FieldName, FieldProposal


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
    for name in FIELD_NAMES:
        if _normalized_value(left, name) != _normalized_value(right, name):
            return False
    return True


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


def reconcile_candidates(
    rule_candidates: list[CandidateProposal],
    model_candidates: list[CandidateProposal],
) -> tuple[list[CandidateProposal], int]:
    merged: list[CandidateProposal] = []
    duplicates_removed = 0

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
            merged.append(model_cand)
            continue

        existing = merged[overlapping_idx]
        if _same_normalized_fields(existing, model_cand):
            merged[overlapping_idx] = _merge_equivalent(existing, model_cand)
            duplicates_removed += 1
            continue

        conflicts = _detect_conflicts(existing, model_cand)
        if conflicts:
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
            continue

        merged[overlapping_idx] = _fill_missing_from_other(existing, model_cand)

    merged.sort(key=lambda c: (c.span_start, c.span_end, candidate_fingerprint(c)))
    return merged, duplicates_removed
