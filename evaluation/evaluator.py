import json
import os
import time
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import psutil

from app.config import Settings
from app.extraction.ollama_client import OllamaExtractorClient
from app.extraction.router import AdaptiveExtractionRouter
from app.extraction.types import CandidateProposal, ExtractionMode
from evaluation.dataset import EvalExample, LabelledCommitment, generate_dataset


def _spans_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _norm(value: str | None) -> str | None:
    if value is None:
        return None
    return " ".join(value.casefold().split())


def _fields_match(pred: CandidateProposal, gold: LabelledCommitment) -> bool:
    return (
        _norm(pred.fields["promisor"].normalized_value) == _norm(gold.promisor)
        and _norm(pred.fields["recipient"].normalized_value) == _norm(gold.recipient)
        and _norm(pred.fields["item"].normalized_value) == _norm(gold.item)
        and _norm(pred.fields["due_date"].normalized_value) == _norm(gold.due_date)
    )


def _spans_valid(pred: CandidateProposal, content: str) -> bool:
    if not (0 <= pred.span_start < pred.span_end <= len(content)):
        return False
    for field in pred.fields.values():
        if field.value_status == "unknown":
            continue
        if (
            field.span_start is None
            or field.span_end is None
            or not (0 <= field.span_start < field.span_end <= len(content))
            or content[field.span_start : field.span_end] != field.raw_value
        ):
            return False
    return True


def _make_simulated_model_transport() -> httpx.BaseTransport:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"candidates":[]}'}},
        )

    return httpx.MockTransport(handler)


def evaluate_mode(
    *,
    examples: list[EvalExample],
    mode: ExtractionMode,
    use_real_ollama: bool = False,
) -> dict[str, Any]:
    cfg = Settings(ollama_enabled=use_real_ollama)
    transport = None if use_real_ollama else _make_simulated_model_transport()
    router = AdaptiveExtractionRouter(OllamaExtractorClient(cfg, transport=transport))

    process = psutil.Process(os.getpid())
    cpu_start = process.cpu_times()
    rss_start = process.memory_info().rss
    wall_start = time.perf_counter()

    tp = 0
    fp = 0
    fn = 0
    exact_field_matches = 0
    valid_span_count = 0
    total_predicted = 0
    unsupported_count = 0
    duplicate_candidates = 0
    rule_resolved = 0
    ai_fallbacks = 0
    ai_calls_avoided = 0
    routing_errors = 0
    raw_model_errors = 0
    surviving_model_errors = 0
    latencies_ms: list[float] = []

    for ex in examples:
        ref = date.fromisoformat(ex.reference_date)
        t0 = time.perf_counter()
        outcome = router.extract(content=ex.content, reference_date=ref, mode=mode)
        latencies_ms.append((time.perf_counter() - t0) * 1000)

        invoked_model = outcome.model_status != "skipped"
        if invoked_model:
            ai_fallbacks += 1
        else:
            rule_resolved += 1
            if ex.requires_model:
                routing_errors += 1
            else:
                ai_calls_avoided += 1

        raw_model_errors += outcome.raw_model_error_count
        surviving_model_errors += outcome.surviving_error_count
        duplicate_candidates += int(outcome.extra_metadata.get("duplicates_removed", 0))

        preds = list(outcome.candidates)
        total_predicted += len(preds)
        matched_gold: set[int] = set()
        for pred in preds:
            if _spans_valid(pred, ex.content):
                valid_span_count += 1
            else:
                unsupported_count += 1
            hit_idx: int | None = None
            for gi, gold in enumerate(ex.expected):
                if gi in matched_gold:
                    continue
                if _spans_overlap(pred.span_start, pred.span_end, gold.span_start, gold.span_end):
                    hit_idx = gi
                    break
            if hit_idx is not None:
                matched_gold.add(hit_idx)
                tp += 1
                if _fields_match(pred, ex.expected[hit_idx]):
                    exact_field_matches += 1
            else:
                fp += 1
        fn += len(ex.expected) - len(matched_gold)

    wall_seconds = time.perf_counter() - wall_start
    cpu_end = process.cpu_times()
    rss_end = process.memory_info().rss
    cpu_time = (cpu_end.user - cpu_start.user) + (cpu_end.system - cpu_start.system)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    sorted_lat = sorted(latencies_ms)
    p50 = sorted_lat[int(0.50 * (len(sorted_lat) - 1))] if sorted_lat else 0.0
    p95 = sorted_lat[int(0.95 * (len(sorted_lat) - 1))] if sorted_lat else 0.0

    return {
        "mode": mode,
        "use_real_ollama": use_real_ollama,
        "examples_evaluated": len(examples),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1_score": round(f1, 4),
        "exact_field_accuracy": round(exact_field_matches / tp, 4) if tp else 0.0,
        "source_span_accuracy": round(valid_span_count / total_predicted, 4)
        if total_predicted
        else 1.0,
        "false_positive_rate": round(fp / (tp + fp), 4) if (tp + fp) else 0.0,
        "false_negative_rate": round(fn / (tp + fn), 4) if (tp + fn) else 0.0,
        "unsupported_extraction_rate": round(unsupported_count / total_predicted, 4)
        if total_predicted
        else 0.0,
        "duplicate_candidate_rate": round(duplicate_candidates / total_predicted, 4)
        if total_predicted
        else 0.0,
        "rule_resolution_rate": round(rule_resolved / len(examples), 4) if examples else 0.0,
        "ai_fallback_rate": round(ai_fallbacks / len(examples), 4) if examples else 0.0,
        "ai_calls_avoided": ai_calls_avoided,
        "routing_errors": routing_errors,
        "raw_model_errors": raw_model_errors,
        "surviving_model_errors": surviving_model_errors,
        "avg_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 4) if latencies_ms else 0.0,
        "p50_latency_ms": round(p50, 4),
        "p95_latency_ms": round(p95, 4),
        "throughput_notes_per_sec": round(len(examples) / wall_seconds, 2)
        if wall_seconds > 0
        else 0.0,
        "cpu_utilization_pct": round((cpu_time / wall_seconds) * 100, 2)
        if wall_seconds > 0
        else 0.0,
        "memory_rss_mb_end": round(rss_end / (1024 * 1024), 2),
        "memory_rss_delta_mb": round((rss_end - rss_start) / (1024 * 1024), 2),
    }


def main() -> None:
    dataset = generate_dataset(seed=42)
    held_out = [e for e in dataset if e.split == "held_out"]
    results = {
        "split": "held_out",
        "total_examples": len(dataset),
        "held_out_examples": len(held_out),
        "modes": {
            "rules": evaluate_mode(examples=held_out, mode="rules"),
            "model_simulated_noop": evaluate_mode(examples=held_out, mode="model"),
            "adaptive_simulated_noop": evaluate_mode(examples=held_out, mode="adaptive"),
        },
        "note": (
            "Model transport was unavailable locally during automated evaluation; "
            "model and adaptive runs above use a deterministic mock transport returning empty JSON "
            "to verify routing, validation, and fallback metrics without fabricating accuracy."
        ),
    }
    out_path = Path("results/extraction_evaluation.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
