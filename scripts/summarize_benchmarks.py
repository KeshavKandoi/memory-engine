import argparse
import json
from pathlib import Path
from typing import Any


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def summarize_directory(results_dir: Path) -> dict[str, Any]:
    extraction_files: list[dict[str, Any]] = []
    db_files: list[dict[str, Any]] = []
    k6_files: list[dict[str, Any]] = []

    for path in sorted(results_dir.rglob("*.json")):
        if path.name.startswith("diagnostics_") or path.name.startswith("summary_"):
            continue
        data = _load_json(path)
        if data is None:
            continue
        if "modes" in data and isinstance(data["modes"], dict):
            extraction_files.append({"file": str(path), "data": data})
        elif "endpoints" in data and "dataset_totals" in data:
            db_files.append({"file": str(path), "data": data})
        elif "metrics" in data and "benchmark_name" in data:
            k6_files.append({"file": str(path), "data": data})
        elif "rules" in data and "adaptive" in data:
            extraction_files.append({"file": str(path), "data": {"modes": data}})

    return {
        "extraction_evaluations": [
            {
                "file": item["file"],
                "modes": {
                    mode_name: {
                        "precision": m.get("precision"),
                        "recall": m.get("recall"),
                        "f1_score": m.get("f1_score"),
                        "exact_field_accuracy": m.get("exact_field_accuracy"),
                        "false_positives": m.get("false_positives"),
                        "false_negatives": m.get("false_negatives"),
                        "raw_model_errors": m.get("raw_model_errors"),
                        "avg_latency_ms": (
                            m.get("latency_ms", {}).get("avg")
                            if isinstance(m.get("latency_ms"), dict)
                            else m.get("avg_latency_ms")
                        ),
                    }
                    for mode_name, m in item["data"]["modes"].items()
                    if isinstance(m, dict)
                },
            }
            for item in extraction_files
        ],
        "database_benchmarks": [
            {
                "file": item["file"],
                "notes": item["data"].get("dataset_totals", {}).get("notes"),
                "commitments": item["data"].get("dataset_totals", {}).get("commitments"),
                "correctness": item["data"].get("correctness"),
                "postgres": item["data"].get("postgres"),
            }
            for item in db_files
        ],
        "k6_benchmarks": [
            {
                "file": item["file"],
                "benchmark_name": item["data"].get("benchmark_name"),
                "config": item["data"].get("config"),
                "http_reqs": item["data"].get("metrics", {}).get("http_reqs"),
                "http_req_duration": item["data"].get("metrics", {}).get("http_req_duration"),
                "me_unexpected_error_rate": item["data"]
                .get("metrics", {})
                .get("me_unexpected_error_rate"),
            }
            for item in k6_files
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Summarize Memory Engine benchmark JSON artifacts."
    )
    parser.add_argument("--results-dir", type=Path, default=Path("results"))
    parser.add_argument("--output", type=Path, default=Path("results/summary_report.json"))
    args = parser.parse_args()
    summary = summarize_directory(args.results_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
