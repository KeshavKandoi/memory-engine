import argparse
import json
import os
import random
import statistics
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import psutil

from app.config import Settings
from app.extraction.evidence import validate_span_bounds
from app.extraction.ollama_client import OllamaExtractorClient
from app.extraction.router import AdaptiveExtractionRouter
from app.extraction.rules import classify_non_commitment_clause
from app.extraction.types import FIELD_NAMES, CandidateProposal, ExtractionMode
from evaluation.dataset import EvalExample, LabelledCommitment, generate_dataset

VALID_CLI_MODES = ("rules", "model", "model_only", "adaptive", "all")


def _norm(value: str | None) -> str | None:
    if value is None:
        return None
    return " ".join(value.casefold().split())


def _span_iou(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    inter = max(0, min(a_end, b_end) - max(a_start, b_start))
    if inter == 0:
        return 0.0
    union = max(a_end, b_end) - min(a_start, b_start)
    return inter / union if union > 0 else 0.0


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if pct >= 99.9 and len(sorted_vals) < 1000:
        return None
    idx = min(len(sorted_vals) - 1, int(round((pct / 100.0) * (len(sorted_vals) - 1))))
    return round(sorted_vals[idx], 4)


def _field_values_match(pred_val: str | None, gold_val: str | None) -> bool:
    return _norm(pred_val) == _norm(gold_val)


def _fields_all_match(pred: CandidateProposal, gold: LabelledCommitment) -> bool:
    return (
        _field_values_match(pred.fields["promisor"].normalized_value, gold.promisor)
        and _field_values_match(pred.fields["recipient"].normalized_value, gold.recipient)
        and _field_values_match(pred.fields["item"].normalized_value, gold.item)
        and _field_values_match(pred.fields["due_date"].normalized_value, gold.due_date)
    )


def _candidate_span_exact(pred: CandidateProposal, gold: LabelledCommitment) -> bool:
    return pred.span_start == gold.span_start and pred.span_end == gold.span_end


def _field_spans_valid(pred: CandidateProposal, content: str) -> tuple[bool, int, int]:
    total = 0
    valid = 0
    if validate_span_bounds(content, pred.span_start, pred.span_end) is not None:
        return False, 0, len(FIELD_NAMES)
    for field in pred.fields.values():
        if field.value_status == "unknown":
            continue
        total += 1
        if (
            validate_span_bounds(content, field.span_start, field.span_end) is None
            and field.span_start is not None
            and field.span_end is not None
            and pred.span_start <= field.span_start < field.span_end <= pred.span_end
            and content[field.span_start : field.span_end] == field.raw_value
        ):
            valid += 1
    return valid == total, valid, total


def _semantic_evidence_valid(pred: CandidateProposal, content: str) -> bool:
    if validate_span_bounds(content, pred.span_start, pred.span_end) is not None:
        return False
    span_text = content[pred.span_start : pred.span_end]
    non_comm, _ = classify_non_commitment_clause(span_text)
    if non_comm is not None:
        return False
    all_ok, _, _ = _field_spans_valid(pred, content)
    return all_ok


def match_candidates_one_to_one(
    preds: list[CandidateProposal],
    golds: list[LabelledCommitment],
    *,
    min_iou: float = 0.5,
) -> tuple[list[tuple[int, int, float]], list[int], list[int]]:
    pairs: list[tuple[float, int, int]] = []
    for pi, pred in enumerate(preds):
        for gi, gold in enumerate(golds):
            iou = _span_iou(pred.span_start, pred.span_end, gold.span_start, gold.span_end)
            if iou >= min_iou:
                exact_bonus = 1.0 if _candidate_span_exact(pred, gold) else 0.0
                field_bonus = 0.5 if _fields_all_match(pred, gold) else 0.0
                pairs.append((iou + exact_bonus + field_bonus, pi, gi))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_pred: set[int] = set()
    used_gold: set[int] = set()
    matches: list[tuple[int, int, float]] = []
    for _, pi, gi in pairs:
        if pi in used_pred or gi in used_gold:
            continue
        used_pred.add(pi)
        used_gold.add(gi)
        matches.append(
            (
                pi,
                gi,
                _span_iou(
                    preds[pi].span_start,
                    preds[pi].span_end,
                    golds[gi].span_start,
                    golds[gi].span_end,
                ),
            )
        )
    unmatched_preds = [i for i in range(len(preds)) if i not in used_pred]
    unmatched_golds = [i for i in range(len(golds)) if i not in used_gold]
    return matches, unmatched_preds, unmatched_golds


def _make_simulated_model_transport() -> httpx.BaseTransport:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": '{"candidates":[]}'}})

    return httpx.MockTransport(handler)


def load_examples(
    *,
    dataset_path: Path | None,
    split: str,
    sample_size: int | None,
    seed: int,
) -> list[EvalExample]:
    if dataset_path is not None:
        raw_examples: list[EvalExample] = []
        with dataset_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                raw_examples.append(
                    EvalExample(
                        example_id=obj["example_id"],
                        split=obj["split"],
                        category=obj["category"],
                        reference_date=obj["reference_date"],
                        content=obj["content"],
                        expected=[LabelledCommitment(**g) for g in obj["expected"]],
                        requires_model=bool(obj.get("requires_model", False)),
                    )
                )
    else:
        raw_examples = generate_dataset(seed=seed)

    if split != "all":
        filtered = [e for e in raw_examples if e.split == split]
    else:
        filtered = list(raw_examples)

    if sample_size is not None and sample_size < len(filtered):
        rng = random.Random(seed)
        indices = sorted(rng.sample(range(len(filtered)), sample_size))
        filtered = [filtered[i] for i in indices]
    return filtered


def evaluate_mode(
    *,
    examples: list[EvalExample],
    mode: ExtractionMode,
    use_real_ollama: bool = False,
    model_name: str = "qwen2.5:3b",
    timeout_seconds: float = 15.0,
    ollama_base_url: str = "http://127.0.0.1:11434",
    include_diagnostics: bool = False,
    show_progress: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cfg = Settings(
        ollama_enabled=use_real_ollama,
        ollama_model=model_name,
        ollama_timeout_seconds=timeout_seconds,
        ollama_base_url=ollama_base_url,
    )
    transport = None if use_real_ollama else _make_simulated_model_transport()
    router = AdaptiveExtractionRouter(OllamaExtractorClient(cfg, transport=transport))

    process = psutil.Process(os.getpid())
    cpu_start = process.cpu_times()
    rss_start = process.memory_info().rss
    peak_rss = rss_start
    wall_start = time.perf_counter()

    tp = 0
    fp = 0
    fn = 0
    tn_examples = 0
    negative_examples_total = 0
    fp_on_negative_examples = 0
    exact_field_matches = 0
    per_field_hits = {name: 0 for name in FIELD_NAMES}
    exact_candidate_spans = 0
    field_span_valid = 0
    field_span_total = 0
    semantic_valid_count = 0
    unsupported_candidates = 0
    total_predicted = 0
    duplicate_candidates = 0
    rule_resolved = 0
    ai_fallbacks = 0
    ai_invocations = 0
    correctly_skipped = 0
    skipped_requires_model = 0
    routing_errors = 0
    routing_errors_by_category: dict[str, int] = {}
    empty_model_outputs = 0
    empty_model_outputs_on_positive = 0
    raw_model_errors = 0
    raw_errors_by_reason: dict[str, int] = {}
    rejected_model_candidates = 0
    accepted_model_candidates = 0
    accepted_incorrect_model_candidates = 0
    surviving_model_errors = 0
    model_timeouts = 0
    latencies_ms: list[float] = []
    diagnostics: list[dict[str, Any]] = []

    total = len(examples)
    for idx, ex in enumerate(examples, start=1):
        ref = date.fromisoformat(ex.reference_date)
        t0 = time.perf_counter()
        outcome = router.extract(content=ex.content, reference_date=ref, mode=mode)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        latencies_ms.append(elapsed_ms)

        current_rss = process.memory_info().rss
        peak_rss = max(peak_rss, current_rss)

        if outcome.model_invoked:
            ai_invocations += 1
            if (
                outcome.model_status == "ok"
                and outcome.accepted_model_candidates == 0
                and outcome.rejected_model_candidates == 0
            ):
                empty_model_outputs += 1
                if ex.expected:
                    empty_model_outputs_on_positive += 1
        if outcome.model_status == "timeout":
            model_timeouts += 1
        if outcome.model_status != "skipped":
            ai_fallbacks += 1
        else:
            rule_resolved += 1
            if ex.requires_model:
                skipped_requires_model += 1
                routing_errors += 1
                routing_errors_by_category[ex.category] = (
                    routing_errors_by_category.get(ex.category, 0) + 1
                )
            else:
                correctly_skipped += 1

        raw_model_errors += outcome.raw_model_error_count
        for r_key, r_cnt in outcome.raw_errors_by_reason.items():
            raw_errors_by_reason[r_key] = raw_errors_by_reason.get(r_key, 0) + r_cnt
        rejected_model_candidates += outcome.rejected_model_candidates
        accepted_model_candidates += outcome.accepted_model_candidates
        surviving_model_errors += outcome.surviving_error_count
        duplicate_candidates += int(outcome.extra_metadata.get("duplicates_removed", 0))

        preds = list(outcome.candidates)
        total_predicted += len(preds)
        if not ex.expected:
            negative_examples_total += 1
            if not preds:
                tn_examples += 1
            else:
                fp_on_negative_examples += 1

        matches, unmatched_preds, unmatched_golds = match_candidates_one_to_one(
            preds,
            ex.expected,
        )
        tp += len(matches)
        fp += len(unmatched_preds)
        fn += len(unmatched_golds)

        for pred in preds:
            _, f_ok, f_tot = _field_spans_valid(pred, ex.content)
            field_span_valid += f_ok
            field_span_total += f_tot
            if _semantic_evidence_valid(pred, ex.content):
                semantic_valid_count += 1
            else:
                unsupported_candidates += 1

        for pi, gi, _iou in matches:
            pred = preds[pi]
            gold = ex.expected[gi]
            if _candidate_span_exact(pred, gold):
                exact_candidate_spans += 1
            if _fields_all_match(pred, gold):
                exact_field_matches += 1
            elif pred.extraction_method == "model":
                accepted_incorrect_model_candidates += 1
            for fname in FIELD_NAMES:
                if _field_values_match(
                    pred.fields[fname].normalized_value,
                    getattr(gold, fname),
                ):
                    per_field_hits[fname] += 1

        for pi in unmatched_preds:
            if preds[pi].extraction_method == "model":
                accepted_incorrect_model_candidates += 1

        if include_diagnostics and (
            unmatched_preds
            or unmatched_golds
            or outcome.raw_model_error_count > 0
            or outcome.surviving_error_count > 0
            or (outcome.model_status == "skipped" and ex.requires_model)
            or any(not _fields_all_match(preds[pi], ex.expected[gi]) for pi, gi, _ in matches)
        ):
            diagnostics.append(
                {
                    "example_id": ex.example_id,
                    "category": ex.category,
                    "content": ex.content,
                    "routing_reasons": list(outcome.routing_reasons),
                    "model_status": outcome.model_status,
                    "raw_errors_by_reason": dict(outcome.raw_errors_by_reason),
                    "surviving_errors": outcome.surviving_error_count,
                    "unmatched_predictions": [
                        {
                            "span": [preds[pi].span_start, preds[pi].span_end],
                            "method": preds[pi].extraction_method,
                            "fields": {k: v.normalized_value for k, v in preds[pi].fields.items()},
                        }
                        for pi in unmatched_preds
                    ],
                    "unmatched_gold": [
                        {
                            "span": [ex.expected[gi].span_start, ex.expected[gi].span_end],
                            "promisor": ex.expected[gi].promisor,
                            "recipient": ex.expected[gi].recipient,
                            "item": ex.expected[gi].item,
                            "due_date": ex.expected[gi].due_date,
                        }
                        for gi in unmatched_golds
                    ],
                    "field_mismatches": [
                        {
                            "pred": {k: v.normalized_value for k, v in preds[pi].fields.items()},
                            "gold": {
                                "promisor": ex.expected[gi].promisor,
                                "recipient": ex.expected[gi].recipient,
                                "item": ex.expected[gi].item,
                                "due_date": ex.expected[gi].due_date,
                            },
                        }
                        for pi, gi, _ in matches
                        if not _fields_all_match(preds[pi], ex.expected[gi])
                    ],
                }
            )

        if show_progress and (idx % 10 == 0 or idx == total):
            print(f"[{mode}] {idx}/{total} examples processed", flush=True)

    wall_seconds = time.perf_counter() - wall_start
    cpu_end = process.cpu_times()
    rss_end = process.memory_info().rss
    cpu_time = (cpu_end.user - cpu_start.user) + (cpu_end.system - cpu_start.system)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    fdr = fp / (tp + fp) if (tp + fp) else 0.0
    fnr = fn / (tp + fn) if (tp + fn) else 0.0
    fpr = fp_on_negative_examples / negative_examples_total if negative_examples_total > 0 else None
    sorted_lat = sorted(latencies_ms)
    stdev_ms = statistics.stdev(latencies_ms) if len(latencies_ms) > 1 else 0.0

    summary = {
        "mode": mode,
        "transport": "real_ollama" if use_real_ollama else "mock_transport",
        "model_name": model_name if use_real_ollama else "mock-noop",
        "examples_evaluated": len(examples),
        "negative_examples": negative_examples_total,
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negative_examples": tn_examples,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1_score": round(f1, 4),
        "false_discovery_rate": round(fdr, 4),
        "false_negative_rate": round(fnr, 4),
        "false_positive_rate": round(fpr, 4) if fpr is not None else None,
        "exact_field_accuracy": round(exact_field_matches / tp, 4) if tp else 0.0,
        "per_field_accuracy": {
            fname: round(per_field_hits[fname] / tp, 4) if tp else 0.0 for fname in FIELD_NAMES
        },
        "exact_candidate_span_accuracy": round(exact_candidate_spans / tp, 4) if tp else 0.0,
        "field_span_accuracy": (
            round(field_span_valid / field_span_total, 4) if field_span_total else None
        ),
        "semantic_evidence_accuracy": (
            round(semantic_valid_count / total_predicted, 4) if total_predicted else None
        ),
        "unsupported_candidate_rate": (
            round(unsupported_candidates / total_predicted, 4) if total_predicted else None
        ),
        "duplicate_candidate_rate": (
            round(duplicate_candidates / total_predicted, 4) if total_predicted else None
        ),
        "rule_resolution_rate": round(rule_resolved / len(examples), 4) if examples else 0.0,
        "ai_fallback_rate": round(ai_fallbacks / len(examples), 4) if examples else 0.0,
        "ai_invocation_count": ai_invocations,
        "total_ai_calls_avoided": (len(examples) - ai_invocations if mode == "adaptive" else None),
        "ai_calls_avoided": (len(examples) - ai_invocations if mode == "adaptive" else None),
        "correctly_skipped_examples": correctly_skipped,
        "skipped_requires_model_count": skipped_requires_model if mode == "adaptive" else 0,
        "routing_errors": routing_errors if mode == "adaptive" else 0,
        "routing_errors_by_category": routing_errors_by_category if mode == "adaptive" else {},
        "requires_model_missed_count": routing_errors,
        "empty_model_output_count": empty_model_outputs,
        "empty_model_output_on_positive_count": empty_model_outputs_on_positive,
        "empty_model_output_rate": (
            round(empty_model_outputs / ai_invocations, 4) if ai_invocations else None
        ),
        "raw_model_errors": raw_model_errors,
        "raw_model_errors_by_reason": raw_errors_by_reason,
        "rejected_model_candidates": rejected_model_candidates,
        "accepted_model_candidates": accepted_model_candidates,
        "accepted_incorrect_model_candidates": accepted_incorrect_model_candidates,
        "surviving_model_errors": surviving_model_errors,
        "model_timeout_rate": (
            round(model_timeouts / ai_invocations, 4) if ai_invocations else 0.0
        ),
        "latency_ms": {
            "min": round(sorted_lat[0], 4) if sorted_lat else 0.0,
            "max": round(sorted_lat[-1], 4) if sorted_lat else 0.0,
            "avg": round(statistics.fmean(latencies_ms), 4) if latencies_ms else 0.0,
            "p50": _percentile(sorted_lat, 50),
            "p90": _percentile(sorted_lat, 90),
            "p95": _percentile(sorted_lat, 95),
            "p99": _percentile(sorted_lat, 99),
            "p99_9": _percentile(sorted_lat, 99.9),
            "stdev": round(stdev_ms, 4),
        },
        "throughput_notes_per_sec": (
            round(len(examples) / wall_seconds, 2) if wall_seconds > 0 else 0.0
        ),
        "evaluator_process_resources": {
            "scope": "python_evaluator_process_only_not_ollama",
            "cpu_utilization_pct": (
                round((cpu_time / wall_seconds) * 100, 2) if wall_seconds > 0 else 0.0
            ),
            "rss_start_mb": round(rss_start / (1024 * 1024), 2),
            "rss_end_mb": round(rss_end / (1024 * 1024), 2),
            "rss_peak_mb": round(peak_rss / (1024 * 1024), 2),
        },
    }
    return summary, diagnostics


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate Memory Engine extraction modes on synthetic labelled datasets.",
    )
    parser.add_argument("--mode", choices=VALID_CLI_MODES, default="all")
    transport_group = parser.add_mutually_exclusive_group()
    transport_group.add_argument("--real-ollama", action="store_true")
    transport_group.add_argument("--mock-transport", action="store_true")
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument(
        "--split",
        choices=("dev", "held_out", "independent", "validation", "conditional_audit", "all"),
        default="held_out",
    )
    parser.add_argument("--sample-size", type=int, default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--ollama-base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--diagnostics", type=Path, default=None)
    parser.add_argument("--progress", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    use_real_ollama = bool(args.real_ollama) and not bool(args.mock_transport)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = args.output or Path(f"results/eval_{args.split}_{args.mode}_{timestamp}.json")
    if out_path.exists() and not args.overwrite:
        raise FileExistsError(
            f"Refusing to overwrite existing output file {out_path}; pass --overwrite to replace."
        )

    examples = load_examples(
        dataset_path=args.dataset,
        split=args.split,
        sample_size=args.sample_size,
        seed=args.seed,
    )
    if args.mode == "all":
        modes: list[ExtractionMode] = ["rules", "model_only", "model", "adaptive"]
    else:
        modes = [args.mode]

    mode_results: dict[str, Any] = {}
    all_diagnostics: dict[str, list[dict[str, Any]]] = {}
    for mode in modes:
        summary, diags = evaluate_mode(
            examples=examples,
            mode=mode,
            use_real_ollama=use_real_ollama if mode != "rules" else False,
            model_name=args.model,
            timeout_seconds=args.timeout,
            ollama_base_url=args.ollama_base_url,
            include_diagnostics=args.diagnostics is not None,
            show_progress=args.progress,
        )
        mode_results[mode] = summary
        if args.diagnostics is not None:
            all_diagnostics[mode] = diags

    report = {
        "benchmark_name": "extraction_evaluation",
        "timestamp": timestamp,
        "dataset_path": str(args.dataset) if args.dataset is not None else "generated_default",
        "split": args.split,
        "sample_size": len(examples),
        "seed": args.seed,
        "transport": "real_ollama" if use_real_ollama else "mock_transport",
        "model": args.model if use_real_ollama else "mock-noop",
        "modes": mode_results,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.diagnostics is not None:
        args.diagnostics.parent.mkdir(parents=True, exist_ok=True)
        args.diagnostics.write_text(json.dumps(all_diagnostics, indent=2), encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
