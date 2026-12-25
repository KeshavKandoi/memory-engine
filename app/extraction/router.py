import time
from datetime import date

from app.extraction.evidence import validate_candidate_detailed, validate_span_bounds
from app.extraction.ollama_client import OllamaExtractorClient
from app.extraction.reconciler import reconcile_candidates_detailed
from app.extraction.rules import classify_non_commitment_clause, extract_with_rules, split_clauses
from app.extraction.types import (
    CandidateProposal,
    ExtractionMode,
    ExtractionOutcome,
    ModelExtractionResult,
)

_FALLBACK_TRIGGER_REASONS = frozenset(
    {
        "UNCOVERED_CLAUSE",
        "COMPLEX_LANGUAGE",
        "MULTI_CLAUSE_POSSIBLE_MISS",
    }
)


def _merge_error_counts(
    target: dict[str, int],
    source: dict[str, int] | tuple[str, ...],
) -> None:
    if isinstance(source, dict):
        for key, value in source.items():
            target[key] = target.get(key, 0) + value
    else:
        for key in source:
            target[key] = target.get(key, 0) + 1


def _count_surviving_errors(
    candidates: list[CandidateProposal],
    content: str,
) -> int:
    errors = 0
    for cand in candidates:
        if validate_span_bounds(content, cand.span_start, cand.span_end) is not None:
            errors += 1
            continue
        span_text = content[cand.span_start : cand.span_end]
        non_comm, _ = classify_non_commitment_clause(span_text)
        if non_comm is None:
            for c_start, c_end, c_text in split_clauses(content):
                if c_start < cand.span_end and cand.span_start < c_end:
                    enc_class, _ = classify_non_commitment_clause(c_text)
                    if enc_class is not None:
                        non_comm = enc_class
                        break
        if non_comm is not None:
            errors += 1
            continue
        item_f = cand.fields.get("item")
        if item_f is None or item_f.value_status != "extracted":
            errors += 1
            continue
        for field in cand.fields.values():
            if field.value_status == "unknown":
                continue
            if validate_span_bounds(content, field.span_start, field.span_end) is not None:
                errors += 1
                break
            assert field.span_start is not None and field.span_end is not None
            if field.span_start < cand.span_start or field.span_end > cand.span_end:
                errors += 1
                break
            if content[field.span_start : field.span_end] != field.raw_value:
                errors += 1
                break
    return errors


def _validate_model_candidates(
    *,
    model_res: ModelExtractionResult,
    content: str,
    reference_date: date,
) -> tuple[list[CandidateProposal], int, int, dict[str, int]]:
    validated: list[CandidateProposal] = []
    raw_errors = model_res.raw_error_count
    dropped_errors = 0
    errors_by_reason = dict(model_res.raw_errors_by_reason)

    for idx, candidate in enumerate(model_res.candidates):
        expected_clause = (
            model_res.candidate_clause_texts[idx]
            if idx < len(model_res.candidate_clause_texts)
            else None
        )
        if (
            expected_clause is not None
            and expected_clause.strip()
            and validate_span_bounds(content, candidate.span_start, candidate.span_end) is None
        ):
            actual_clause = content[candidate.span_start : candidate.span_end]
            if " ".join(actual_clause.split()).casefold() != (
                " ".join(expected_clause.split()).casefold()
            ):
                raw_errors += 1
                dropped_errors += 1
                errors_by_reason["clause_text_mismatch"] = (
                    errors_by_reason.get("clause_text_mismatch", 0) + 1
                )
                continue

        check = validate_candidate_detailed(
            candidate,
            content,
            reference_date,
            strict_model_checks=True,
        )
        dropped_errors += check.dropped_field_errors
        _merge_error_counts(errors_by_reason, check.error_reasons)
        if check.candidate is not None:
            validated.append(check.candidate)
            if check.error_reasons:
                raw_errors += len(check.error_reasons)
        else:
            raw_errors += max(1, len(check.error_reasons))

    return validated, raw_errors, dropped_errors, errors_by_reason


class AdaptiveExtractionRouter:
    def __init__(self, ollama_client: OllamaExtractorClient) -> None:
        self._ollama_client = ollama_client

    def extract(
        self,
        *,
        content: str,
        reference_date: date,
        mode: ExtractionMode,
    ) -> ExtractionOutcome:
        rule_started = time.perf_counter()
        rule_result = extract_with_rules(content, reference_date)
        rule_latency_ms = (time.perf_counter() - rule_started) * 1000

        validated_rule_candidates: list[CandidateProposal] = []
        rule_dropped = 0
        for candidate in rule_result.candidates:
            check = validate_candidate_detailed(
                candidate,
                content,
                reference_date,
                strict_model_checks=False,
            )
            rule_dropped += check.dropped_field_errors
            if check.candidate is not None:
                validated_rule_candidates.append(check.candidate)

        routing_reasons = list(rule_result.routing_reasons)

        if mode == "rules":
            reconciled = reconcile_candidates_detailed(validated_rule_candidates, [])
            surviving_errors = _count_surviving_errors(reconciled.candidates, content)
            return ExtractionOutcome(
                mode=mode,
                model_status="skipped",
                fallback_triggered=False,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled.candidates),
                surviving_error_count=surviving_errors,
                unsupported_fields_dropped=rule_dropped,
                rule_latency_ms=rule_latency_ms,
                model_invoked=False,
                extra_metadata={
                    "coverage_ratio": rule_result.coverage_ratio,
                    "duplicates_removed": reconciled.duplicates_removed,
                },
            )

        if mode == "model_only":
            routing_reasons.append("MODEL_ONLY_REQUESTED")
            model_res = self._ollama_client.extract(content, reference_date.isoformat())
            model_invoked = model_res.status != "skipped"
            validated_model, raw_errors, dropped_model, errors_by_reason = (
                _validate_model_candidates(
                    model_res=model_res,
                    content=content,
                    reference_date=reference_date,
                )
            )
            reconciled = reconcile_candidates_detailed(
                [],
                validated_model if model_res.status == "ok" else [],
            )
            surviving_errors = _count_surviving_errors(reconciled.candidates, content)
            return ExtractionOutcome(
                mode=mode,
                model_status=model_res.status,
                fallback_triggered=False,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled.candidates),
                raw_model_error_count=raw_errors,
                surviving_error_count=surviving_errors,
                unsupported_fields_dropped=dropped_model,
                rule_latency_ms=0.0,
                model_latency_ms=model_res.latency_ms,
                model_invoked=model_invoked,
                rejected_model_candidates=max(
                    0,
                    len(model_res.candidates)
                    - len(validated_model)
                    + reconciled.rejected_model_candidates,
                ),
                accepted_model_candidates=reconciled.accepted_model_candidates,
                raw_errors_by_reason=errors_by_reason,
                extra_metadata={
                    "duplicates_removed": reconciled.duplicates_removed,
                    "model_error_message": model_res.error_message,
                    "reconciliation_rejections": reconciled.rejection_reasons,
                },
            )

        if mode == "model":
            routing_reasons.append("MODEL_MODE_REQUESTED")
            model_res = self._ollama_client.extract(content, reference_date.isoformat())
            model_invoked = model_res.status != "skipped"
            validated_model, raw_errors, dropped_model, errors_by_reason = (
                _validate_model_candidates(
                    model_res=model_res,
                    content=content,
                    reference_date=reference_date,
                )
            )
            fallback_triggered = False
            if model_res.status != "ok":
                fallback_triggered = True
                routing_reasons.append(f"MODEL_FALLBACK_{model_res.status.upper()}")
                reconciled = reconcile_candidates_detailed(validated_rule_candidates, [])
            elif not validated_model and validated_rule_candidates:
                fallback_triggered = True
                if model_res.candidates:
                    routing_reasons.append("MODEL_FALLBACK_INVALID_CANDIDATES")
                else:
                    routing_reasons.append("MODEL_FALLBACK_EMPTY_OUTPUT")
                reconciled = reconcile_candidates_detailed(validated_rule_candidates, [])
            else:
                reconciled = reconcile_candidates_detailed(
                    [],
                    validated_model,
                )
            surviving_errors = _count_surviving_errors(reconciled.candidates, content)
            return ExtractionOutcome(
                mode=mode,
                model_status=model_res.status,
                fallback_triggered=fallback_triggered,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled.candidates),
                raw_model_error_count=raw_errors,
                surviving_error_count=surviving_errors,
                unsupported_fields_dropped=rule_dropped + dropped_model,
                rule_latency_ms=rule_latency_ms,
                model_latency_ms=model_res.latency_ms,
                model_invoked=model_invoked,
                rejected_model_candidates=max(
                    0,
                    len(model_res.candidates)
                    - len(validated_model)
                    + reconciled.rejected_model_candidates,
                ),
                accepted_model_candidates=reconciled.accepted_model_candidates,
                raw_errors_by_reason=errors_by_reason,
                extra_metadata={
                    "coverage_ratio": rule_result.coverage_ratio,
                    "duplicates_removed": reconciled.duplicates_removed,
                    "model_error_message": model_res.error_message,
                    "reconciliation_rejections": reconciled.rejection_reasons,
                },
            )

        should_invoke_model = any(reason in _FALLBACK_TRIGGER_REASONS for reason in routing_reasons)
        if not should_invoke_model:
            reconciled = reconcile_candidates_detailed(validated_rule_candidates, [])
            surviving_errors = _count_surviving_errors(reconciled.candidates, content)
            return ExtractionOutcome(
                mode=mode,
                model_status="skipped",
                fallback_triggered=False,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled.candidates),
                surviving_error_count=surviving_errors,
                unsupported_fields_dropped=rule_dropped,
                rule_latency_ms=rule_latency_ms,
                model_invoked=False,
                extra_metadata={
                    "coverage_ratio": rule_result.coverage_ratio,
                    "duplicates_removed": reconciled.duplicates_removed,
                },
            )

        model_res = self._ollama_client.extract(content, reference_date.isoformat())
        model_invoked = model_res.status != "skipped"
        validated_model, raw_errors, dropped_model, errors_by_reason = _validate_model_candidates(
            model_res=model_res,
            content=content,
            reference_date=reference_date,
        )
        fallback_triggered = model_res.status != "skipped"
        if model_res.status not in {"ok", "skipped"}:
            routing_reasons.append(f"MODEL_{model_res.status.upper()}")

        reconciled = reconcile_candidates_detailed(
            validated_rule_candidates,
            validated_model if model_res.status == "ok" else [],
            clause_assessments=rule_result.assessments,
            preserve_rules_strictly=True,
        )
        _merge_error_counts(errors_by_reason, reconciled.rejection_reasons)
        surviving_errors = _count_surviving_errors(reconciled.candidates, content)
        return ExtractionOutcome(
            mode=mode,
            model_status=model_res.status,
            fallback_triggered=fallback_triggered,
            routing_reasons=tuple(dict.fromkeys(routing_reasons)),
            candidates=tuple(reconciled.candidates),
            raw_model_error_count=raw_errors,
            surviving_error_count=surviving_errors,
            unsupported_fields_dropped=rule_dropped + dropped_model,
            rule_latency_ms=rule_latency_ms,
            model_latency_ms=model_res.latency_ms,
            model_invoked=model_invoked,
            rejected_model_candidates=max(
                0,
                len(model_res.candidates)
                - len(validated_model)
                + reconciled.rejected_model_candidates,
            ),
            accepted_model_candidates=reconciled.accepted_model_candidates,
            raw_errors_by_reason=errors_by_reason,
            extra_metadata={
                "coverage_ratio": rule_result.coverage_ratio,
                "duplicates_removed": reconciled.duplicates_removed,
                "model_error_message": model_res.error_message,
                "reconciliation_rejections": reconciled.rejection_reasons,
            },
        )
