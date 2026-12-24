import time
from datetime import date

from app.extraction.evidence import validate_candidate_proposal
from app.extraction.ollama_client import OllamaExtractorClient
from app.extraction.reconciler import reconcile_candidates
from app.extraction.rules import extract_with_rules
from app.extraction.types import (
    CandidateProposal,
    ExtractionMode,
    ExtractionOutcome,
)

_FALLBACK_TRIGGER_REASONS = frozenset(
    {
        "UNCOVERED_CLAUSE",
        "COMPLEX_LANGUAGE",
        "MISSING_DUE_DATE",
        "MISSING_RECIPIENT",
        "AMBIGUOUS_DATE",
        "AMBIGUOUS_ENTITY",
        "MULTI_CLAUSE_POSSIBLE_MISS",
        "NEGATION_WITH_COMMITMENT_VERB",
    }
)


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
            validated, dropped = validate_candidate_proposal(candidate, content, reference_date)
            rule_dropped += dropped
            if validated is not None:
                validated_rule_candidates.append(validated)

        routing_reasons = list(rule_result.routing_reasons)

        if mode == "rules":
            reconciled, duplicates_removed = reconcile_candidates(validated_rule_candidates, [])
            return ExtractionOutcome(
                mode=mode,
                model_status="skipped",
                fallback_triggered=False,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled),
                unsupported_fields_dropped=rule_dropped,
                rule_latency_ms=rule_latency_ms,
                extra_metadata={
                    "coverage_ratio": rule_result.coverage_ratio,
                    "duplicates_removed": duplicates_removed,
                },
            )

        if mode == "model":
            routing_reasons.append("MODEL_MODE_REQUESTED")
            model_res = self._ollama_client.extract(content, reference_date.isoformat())
            validated_model_candidates: list[CandidateProposal] = []
            raw_model_errors = model_res.raw_error_count
            dropped_model_errors = 0
            for candidate in model_res.candidates:
                validated, dropped = validate_candidate_proposal(candidate, content, reference_date)
                dropped_model_errors += dropped
                if validated is not None:
                    validated_model_candidates.append(validated)
                else:
                    raw_model_errors += 1

            fallback_triggered = model_res.status != "ok"
            if fallback_triggered:
                routing_reasons.append(f"MODEL_FALLBACK_{model_res.status.upper()}")
                reconciled, duplicates_removed = reconcile_candidates(
                    validated_rule_candidates,
                    [],
                )
            else:
                reconciled, duplicates_removed = reconcile_candidates(
                    validated_rule_candidates if not validated_model_candidates else [],
                    validated_model_candidates,
                )

            return ExtractionOutcome(
                mode=mode,
                model_status=model_res.status,
                fallback_triggered=fallback_triggered,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled),
                raw_model_error_count=raw_model_errors,
                surviving_error_count=0,
                unsupported_fields_dropped=rule_dropped + dropped_model_errors,
                rule_latency_ms=rule_latency_ms,
                model_latency_ms=model_res.latency_ms,
                extra_metadata={
                    "coverage_ratio": rule_result.coverage_ratio,
                    "duplicates_removed": duplicates_removed,
                    "model_error_message": model_res.error_message,
                },
            )

        should_invoke_model = any(reason in _FALLBACK_TRIGGER_REASONS for reason in routing_reasons)
        if not should_invoke_model:
            reconciled, duplicates_removed = reconcile_candidates(validated_rule_candidates, [])
            return ExtractionOutcome(
                mode=mode,
                model_status="skipped",
                fallback_triggered=False,
                routing_reasons=tuple(dict.fromkeys(routing_reasons)),
                candidates=tuple(reconciled),
                unsupported_fields_dropped=rule_dropped,
                rule_latency_ms=rule_latency_ms,
                extra_metadata={
                    "coverage_ratio": rule_result.coverage_ratio,
                    "duplicates_removed": duplicates_removed,
                },
            )

        model_res = self._ollama_client.extract(content, reference_date.isoformat())
        validated_model_candidates = []
        raw_model_errors = model_res.raw_error_count
        dropped_model_errors = 0
        for candidate in model_res.candidates:
            validated, dropped = validate_candidate_proposal(candidate, content, reference_date)
            dropped_model_errors += dropped
            if validated is not None:
                validated_model_candidates.append(validated)
            else:
                raw_model_errors += 1

        fallback_triggered = model_res.status != "skipped"
        if model_res.status not in {"ok", "skipped"}:
            routing_reasons.append(f"MODEL_{model_res.status.upper()}")

        reconciled, duplicates_removed = reconcile_candidates(
            validated_rule_candidates,
            validated_model_candidates if model_res.status == "ok" else [],
        )
        return ExtractionOutcome(
            mode=mode,
            model_status=model_res.status,
            fallback_triggered=fallback_triggered,
            routing_reasons=tuple(dict.fromkeys(routing_reasons)),
            candidates=tuple(reconciled),
            raw_model_error_count=raw_model_errors,
            surviving_error_count=0,
            unsupported_fields_dropped=rule_dropped + dropped_model_errors,
            rule_latency_ms=rule_latency_ms,
            model_latency_ms=model_res.latency_ms,
            extra_metadata={
                "coverage_ratio": rule_result.coverage_ratio,
                "duplicates_removed": duplicates_removed,
                "model_error_message": model_res.error_message,
            },
        )
