from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable


COVERAGE_FORECAST_SCHEMA_VERSION = "researchkg.citation_coverage_forecast.v1"


def build_citation_coverage_forecast(
    evaluation_paths: Iterable[str | Path],
    *,
    target: float = 0.30,
    recent_interval_limit: int = 3,
) -> dict[str, Any]:
    """Estimate the source-record gap from finalized evaluation snapshots."""
    if not 0 < target <= 1:
        raise ValueError("target must be between 0 and 1")
    if recent_interval_limit < 1:
        raise ValueError("recent_interval_limit must be at least 1")

    snapshots_by_sources: dict[int, dict[str, Any]] = {}
    rejected_files: list[str] = []
    for raw_path in evaluation_paths:
        path = Path(raw_path)
        snapshot = _evaluation_snapshot(path)
        if snapshot is None:
            rejected_files.append(str(path))
            continue
        current = snapshots_by_sources.get(snapshot["source_records"])
        if current is None or (
            snapshot["network_papers"], snapshot["citation_edges"], snapshot["modified_at"]
        ) > (current["network_papers"], current["citation_edges"], current["modified_at"]):
            snapshots_by_sources[snapshot["source_records"]] = snapshot

    history = [snapshots_by_sources[key] for key in sorted(snapshots_by_sources)]
    intervals: list[dict[str, Any]] = []
    discarded_negative_intervals = 0
    for previous, current in zip(history, history[1:]):
        source_delta = current["source_records"] - previous["source_records"]
        network_delta = current["network_papers"] - previous["network_papers"]
        if source_delta <= 0:
            continue
        if network_delta < 0:
            discarded_negative_intervals += 1
            continue
        intervals.append(
            {
                "from_source_records": previous["source_records"],
                "to_source_records": current["source_records"],
                "source_record_delta": source_delta,
                "network_paper_delta": network_delta,
                "marginal_network_papers_per_source": round(
                    network_delta / source_delta, 6
                ),
            }
        )

    result: dict[str, Any] = {
        "schema_version": COVERAGE_FORECAST_SCHEMA_VERSION,
        "target_coverage": target,
        "history_points": [
            {key: value for key, value in row.items() if key != "modified_at"}
            for row in history
        ],
        "usable_intervals": len(intervals),
        "discarded_negative_intervals": discarded_negative_intervals,
        "rejected_evaluation_files": rejected_files,
        "available": False,
        "boundaries": [
            "This is an extrapolation from recent finalized imports, not a completion promise.",
            "Marginal network gain can decline as easier citation matches are exhausted.",
            "Only audited CITES edges contribute to network coverage.",
        ],
    }
    if not history:
        result["reason"] = "no compatible finalized evaluation snapshots"
        return result

    latest = history[-1]
    total_papers = latest["total_papers"]
    target_papers = math.ceil(total_papers * target)
    remaining_network_papers = max(target_papers - latest["network_papers"], 0)
    result.update(
        {
            "total_papers": total_papers,
            "current_source_records": latest["source_records"],
            "current_network_papers": latest["network_papers"],
            "current_network_coverage": _ratio(
                latest["network_papers"], total_papers
            ),
            "target_network_papers": target_papers,
            "remaining_network_papers": remaining_network_papers,
        }
    )
    if remaining_network_papers == 0:
        result.update(
            {
                "available": True,
                "confidence": "observed",
                "estimated_additional_source_records": 0,
                "estimated_total_source_records_at_target": latest["source_records"],
                "target_reachable_with_current_corpus": True,
            }
        )
        return result
    if not intervals:
        result["reason"] = "at least two increasing finalized snapshots are required"
        return result

    recent = intervals[-recent_interval_limit:]
    source_delta = sum(row["source_record_delta"] for row in recent)
    network_delta = sum(row["network_paper_delta"] for row in recent)
    if network_delta <= 0:
        result["reason"] = "recent finalized imports added no network papers"
        result["recent_intervals"] = recent
        return result

    marginal_yield = network_delta / source_delta
    interval_yields = [row["marginal_network_papers_per_source"] for row in recent]
    estimated_additional = math.ceil(remaining_network_papers / marginal_yield)
    estimated_total = latest["source_records"] + estimated_additional
    remaining_corpus_sources = max(total_papers - latest["source_records"], 0)
    projected_full_network = min(
        total_papers,
        latest["network_papers"] + round(remaining_corpus_sources * marginal_yield),
    )
    positive_yields = [value for value in interval_yields if value > 0]
    optimistic_yield = max(positive_yields) if positive_yields else 0.0
    conservative_yield = min(positive_yields) if positive_yields else 0.0
    confidence = "medium" if len(recent) >= 2 else "low"
    if not positive_yields or (
        optimistic_yield and conservative_yield / optimistic_yield < 0.5
    ):
        confidence = "low"
    result.update(
        {
            "available": True,
            "confidence": confidence,
            "recent_intervals": recent,
            "recent_source_record_delta": source_delta,
            "recent_network_paper_delta": network_delta,
            "marginal_network_papers_per_source": round(marginal_yield, 6),
            "estimated_additional_source_records": estimated_additional,
            "estimated_total_source_records_at_target": estimated_total,
            "optimistic_additional_source_records": (
                math.ceil(remaining_network_papers / optimistic_yield)
                if optimistic_yield
                else None
            ),
            "conservative_additional_source_records": (
                math.ceil(remaining_network_papers / conservative_yield)
                if conservative_yield
                else None
            ),
            "target_reachable_with_current_corpus": estimated_total <= total_papers,
            "projected_network_papers_at_full_collection": projected_full_network,
            "projected_full_collection_coverage": _ratio(
                projected_full_network, total_papers
            ),
        }
    )
    return result


def forecast_from_evaluation_directory(
    evaluation_dir: str | Path,
    *,
    target: float = 0.30,
    recent_interval_limit: int = 3,
) -> dict[str, Any]:
    directory = Path(evaluation_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"Evaluation directory not found: {directory}")
    return build_citation_coverage_forecast(
        directory.glob("system_evaluation_*.json"),
        target=target,
        recent_interval_limit=recent_interval_limit,
    )


def _evaluation_snapshot(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        quality = payload["operational_quality"]
        graph = quality["graph"]
        citations = quality["citations"]
        total_papers = int(graph["papers"])
        source_records = int(citations["source_records"])
        network_papers = int(citations["papers_in_network"])
        citation_edges = int(citations["citation_edges"])
        modified_at = path.stat().st_mtime_ns
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if min(total_papers, source_records, network_papers, citation_edges) < 0:
        return None
    return {
        "evaluation_path": str(path),
        "total_papers": total_papers,
        "source_records": source_records,
        "network_papers": network_papers,
        "citation_edges": citation_edges,
        "modified_at": modified_at,
    }


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 6) if denominator else 0.0
