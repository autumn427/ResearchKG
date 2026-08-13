from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


RETRIEVAL_REVIEW_ASSIGNMENT_VERSION = "researchkg.retrieval_review_assignments.v1"
RETRIEVAL_REVIEW_METRICS_VERSION = "researchkg.retrieval_review_metrics.v1"

REVIEW_COLUMNS = [
    "candidate_id",
    "topic_id",
    "query",
    "stratum",
    "review_scope",
    "pool_rank",
    "node_id",
    "title",
    "abstract",
    "year",
    "source",
    "source_url",
    "semantic_rank",
    "fulltext_rank",
    "concept_rank",
    "retrieval_sources",
    "matched_query_terms",
    "judgment",
    "reviewer",
    "rationale",
    "reviewed_at",
]


def _read_pool(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload.get("topics"), list):
        raise ValueError("Review pool requires a topics list")
    return payload


def _normalise_reviewers(reviewer_ids: Iterable[str]) -> list[str]:
    reviewers: list[str] = []
    seen: set[str] = set()
    for value in reviewer_ids:
        reviewer = " ".join(str(value).split())
        if not reviewer or reviewer in seen:
            continue
        seen.add(reviewer)
        reviewers.append(reviewer)
    if not reviewers:
        raise ValueError("At least one reviewer is required")
    return reviewers


def _topic_assignments(
    topics: list[dict[str, Any]], reviewer_ids: list[str]
) -> dict[str, list[dict[str, Any]]]:
    assignments = {reviewer: [] for reviewer in reviewer_ids}
    loads = {reviewer: 0 for reviewer in reviewer_ids}
    order = {reviewer: index for index, reviewer in enumerate(reviewer_ids)}
    for topic in sorted(
        topics,
        key=lambda row: (-len(row.get("candidates", [])), str(row.get("topic_id") or "")),
    ):
        reviewer = min(
            reviewer_ids,
            key=lambda item: (loads[item], len(assignments[item]), order[item]),
        )
        assignments[reviewer].append(topic)
        loads[reviewer] += len(topic.get("candidates", []))
    for rows in assignments.values():
        rows.sort(key=lambda row: str(row.get("topic_id") or ""))
    return assignments


def _candidate_row(
    topic: dict[str, Any], candidate: dict[str, Any], reviewer: str
) -> dict[str, Any]:
    ranks = candidate.get("channel_ranks") or {}
    return {
        "candidate_id": candidate.get("candidate_id"),
        "topic_id": topic.get("topic_id"),
        "query": topic.get("query"),
        "stratum": topic.get("stratum"),
        "review_scope": topic.get("review_scope"),
        "pool_rank": candidate.get("pool_rank"),
        "node_id": candidate.get("node_id"),
        "title": candidate.get("title"),
        "abstract": candidate.get("abstract"),
        "year": candidate.get("year"),
        "source": candidate.get("source"),
        "source_url": candidate.get("source_url"),
        "semantic_rank": ranks.get("semantic_vector"),
        "fulltext_rank": ranks.get("lexical_fulltext"),
        "concept_rank": ranks.get("lexical_concept_terms"),
        "retrieval_sources": "|".join(candidate.get("retrieval_sources") or []),
        "matched_query_terms": "|".join(candidate.get("matched_query_terms") or []),
        "judgment": "" if candidate.get("judgment") is None else candidate["judgment"],
        "reviewer": candidate.get("reviewer") or reviewer,
        "rationale": candidate.get("rationale") or "",
        "reviewed_at": candidate.get("reviewed_at") or "",
    }


def export_review_assignments(
    pool_path: str | Path,
    output_dir: str | Path,
    *,
    reviewer_ids: Iterable[str],
) -> dict[str, Any]:
    """Split a review pool by whole topic and write Excel-friendly UTF-8 CSV files."""

    path = Path(pool_path)
    pool = _read_pool(path)
    reviewers = _normalise_reviewers(reviewer_ids)
    assignments = _topic_assignments(pool["topics"], reviewers)
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    reviewer_outputs: list[dict[str, Any]] = []
    for index, reviewer in enumerate(reviewers, start=1):
        filename = f"reviewer_{index:02d}.csv"
        csv_path = destination / filename
        topics = assignments[reviewer]
        rows = [
            _candidate_row(topic, candidate, reviewer)
            for topic in topics
            for candidate in topic.get("candidates", [])
        ]
        with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=REVIEW_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        reviewer_outputs.append(
            {
                "reviewer": reviewer,
                "filename": filename,
                "topic_count": len(topics),
                "candidate_count": len(rows),
                "topic_ids": [str(topic.get("topic_id") or "") for topic in topics],
            }
        )
    report = {
        "schema_version": RETRIEVAL_REVIEW_ASSIGNMENT_VERSION,
        "pool_path": str(path),
        "pool_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "reviewer_count": len(reviewers),
        "topic_count": len(pool["topics"]),
        "candidate_count": sum(
            len(topic.get("candidates", [])) for topic in pool["topics"]
        ),
        "reviewers": reviewer_outputs,
        "judgment_scale": pool.get("judgment_scale")
        or {"0": "not_relevant", "1": "partially_relevant", "2": "highly_relevant"},
        "instructions": [
            "Only edit judgment, reviewer, rationale, and reviewed_at.",
            "Judgment must be 0, 1, or 2; blank means not reviewed.",
            "Do not change candidate_id, topic_id, or node_id.",
            "Metrics are only final for topics whose candidates are all reviewed.",
        ],
    }
    (destination / "assignment_manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def merge_review_judgments(
    pool_path: str | Path,
    review_csv_paths: Iterable[str | Path],
    *,
    reviewed_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate reviewer CSVs and merge non-blank judgments into a pool copy."""

    payload = deepcopy(_read_pool(pool_path))
    candidate_index: dict[str, tuple[str, dict[str, Any]]] = {}
    for topic in payload["topics"]:
        topic_id = str(topic.get("topic_id") or "")
        for candidate in topic.get("candidates", []):
            candidate_id = str(candidate.get("candidate_id") or "")
            if not candidate_id or candidate_id in candidate_index:
                raise ValueError(f"Missing or duplicate candidate_id: {candidate_id}")
            candidate_index[candidate_id] = (topic_id, candidate)

    default_time = reviewed_at or datetime.now(timezone.utc).isoformat()
    updates: dict[str, dict[str, Any]] = {}
    rows_read = 0
    blank_rows = 0
    for csv_path in review_csv_paths:
        path = Path(csv_path)
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"candidate_id", "topic_id", "node_id", "judgment", "reviewer"}
            missing = required - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"{path} is missing columns: {sorted(missing)}")
            for row_number, row in enumerate(reader, start=2):
                rows_read += 1
                raw_judgment = str(row.get("judgment") or "").strip()
                if not raw_judgment:
                    blank_rows += 1
                    continue
                try:
                    judgment = int(raw_judgment)
                except ValueError as exc:
                    raise ValueError(
                        f"{path}:{row_number} judgment must be 0, 1, or 2"
                    ) from exc
                if judgment not in {0, 1, 2}:
                    raise ValueError(
                        f"{path}:{row_number} judgment must be 0, 1, or 2"
                    )
                candidate_id = str(row.get("candidate_id") or "").strip()
                if candidate_id not in candidate_index:
                    raise ValueError(f"{path}:{row_number} unknown candidate_id")
                topic_id, candidate = candidate_index[candidate_id]
                if str(row.get("topic_id") or "").strip() != topic_id:
                    raise ValueError(f"{path}:{row_number} topic_id does not match pool")
                if str(row.get("node_id") or "").strip() != str(candidate.get("node_id")):
                    raise ValueError(f"{path}:{row_number} node_id does not match pool")
                reviewer = " ".join(str(row.get("reviewer") or "").split())
                if not reviewer:
                    raise ValueError(f"{path}:{row_number} reviewer is required")
                update = {
                    "judgment": judgment,
                    "reviewer": reviewer,
                    "rationale": str(row.get("rationale") or "").strip(),
                    "reviewed_at": str(row.get("reviewed_at") or "").strip()
                    or default_time,
                }
                previous_update = updates.get(candidate_id)
                if previous_update and previous_update != update:
                    raise ValueError(f"Conflicting review rows for {candidate_id}")
                existing = candidate.get("judgment")
                if existing is not None and int(existing) != judgment:
                    raise ValueError(
                        f"Review conflicts with existing judgment for {candidate_id}"
                    )
                updates[candidate_id] = update

    for candidate_id, update in updates.items():
        candidate_index[candidate_id][1].update(update)
    judgment_counts = Counter(
        str(candidate["judgment"])
        for topic in payload["topics"]
        for candidate in topic.get("candidates", [])
        if candidate.get("judgment") is not None
    )
    total_candidates = len(candidate_index)
    judged_candidates = sum(judgment_counts.values())
    payload["judgment_summary"] = {
        "judged_candidates": judged_candidates,
        "total_candidates": total_candidates,
        "review_coverage": (
            round(judged_candidates / total_candidates, 6) if total_candidates else 0.0
        ),
        "judgment_counts": {
            label: judgment_counts.get(label, 0) for label in ("0", "1", "2")
        },
        "updated_at": default_time,
    }
    return payload, {
        "rows_read": rows_read,
        "blank_rows": blank_rows,
        "imported_judgments": len(updates),
        **payload["judgment_summary"],
    }


def _ndcg(judgments: list[int], k: int) -> float:
    gains = [(2**value) - 1 for value in judgments[:k]]
    dcg = sum(gain / math.log2(rank + 1) for rank, gain in enumerate(gains, start=1))
    ideal = sorted(((2**value) - 1 for value in judgments), reverse=True)[:k]
    idcg = sum(gain / math.log2(rank + 1) for rank, gain in enumerate(ideal, start=1))
    return dcg / idcg if idcg else 0.0


def evaluate_reviewed_pool(pool: dict[str, Any], *, k: int = 10) -> dict[str, Any]:
    """Evaluate completely judged topics; recall is bounded to the pooled candidates."""

    cutoff = max(1, int(k))
    per_topic: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    judgment_counts: Counter[str] = Counter()
    reviewer_counts: Counter[str] = Counter()
    total_candidates = 0
    judged_candidates = 0
    for topic in pool.get("topics", []):
        candidates = sorted(
            topic.get("candidates", []), key=lambda row: int(row.get("pool_rank") or 0)
        )
        total_candidates += len(candidates)
        reviewed = [row for row in candidates if row.get("judgment") is not None]
        judged_candidates += len(reviewed)
        for candidate in reviewed:
            judgment_counts[str(int(candidate["judgment"]))] += 1
            reviewer_counts[str(candidate.get("reviewer") or "unknown")] += 1
        if len(reviewed) != len(candidates):
            incomplete.append(
                {
                    "topic_id": topic.get("topic_id"),
                    "judged": len(reviewed),
                    "total": len(candidates),
                }
            )
            continue
        judgments = [int(row["judgment"]) for row in candidates]
        top_count = min(cutoff, len(judgments))
        relevant_total = sum(value >= 1 for value in judgments)
        relevant_top = sum(value >= 1 for value in judgments[:top_count])
        first_relevant = next(
            (rank for rank, value in enumerate(judgments, start=1) if value >= 1), None
        )
        per_topic.append(
            {
                "topic_id": topic.get("topic_id"),
                "query": topic.get("query"),
                "candidates": len(judgments),
                "relevant_candidates": relevant_total,
                "precision_at_k": round(relevant_top / top_count, 6)
                if top_count
                else 0.0,
                "pooled_recall_at_k": round(relevant_top / relevant_total, 6)
                if relevant_total
                else 0.0,
                "reciprocal_rank": round(1 / first_relevant, 6)
                if first_relevant
                else 0.0,
                "ndcg_at_k": round(_ndcg(judgments, top_count), 6)
                if top_count
                else 0.0,
            }
        )

    metric_names = (
        "precision_at_k",
        "pooled_recall_at_k",
        "reciprocal_rank",
        "ndcg_at_k",
    )
    macro = {
        name: (
            round(sum(row[name] for row in per_topic) / len(per_topic), 6)
            if per_topic
            else None
        )
        for name in metric_names
    }
    return {
        "schema_version": RETRIEVAL_REVIEW_METRICS_VERSION,
        "retrieval_version": pool.get("retrieval_version"),
        "k": cutoff,
        "topic_count": len(pool.get("topics", [])),
        "evaluated_topics": len(per_topic),
        "incomplete_topics": incomplete,
        "total_candidates": total_candidates,
        "judged_candidates": judged_candidates,
        "review_coverage": round(judged_candidates / total_candidates, 6)
        if total_candidates
        else 0.0,
        "judgment_counts": {
            label: judgment_counts.get(label, 0) for label in ("0", "1", "2")
        },
        "reviewer_counts": dict(sorted(reviewer_counts.items())),
        "macro_metrics": macro,
        "topic_metrics": per_topic,
        "boundaries": [
            "Metrics include only topics whose pooled candidates are all judged.",
            "pooled_recall_at_k uses relevant candidates in this pool, not all relevant papers in the corpus.",
            "The review pool must not be treated as an exhaustive corpus-level gold set.",
        ],
    }
