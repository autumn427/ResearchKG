from __future__ import annotations

import csv
import json

import pytest

from retrieval_review_workflow import (
    evaluate_reviewed_pool,
    export_review_assignments,
    merge_review_judgments,
)


def _pool() -> dict:
    topics = []
    for topic_number in range(1, 5):
        topic_id = f"topic.{topic_number}"
        candidates = []
        for rank in range(1, 4):
            candidates.append(
                {
                    "candidate_id": f"candidate.{topic_number}.{rank}",
                    "node_id": f"paper.{topic_number}.{rank}",
                    "pool_rank": rank,
                    "title": f"论文 {topic_number}-{rank}",
                    "abstract": "用于人工相关性审核的摘要。",
                    "year": 2024,
                    "source": "test",
                    "source_url": f"https://example.test/{topic_number}/{rank}",
                    "channel_ranks": {
                        "semantic_vector": rank,
                        "lexical_fulltext": None,
                        "lexical_concept_terms": rank,
                    },
                    "retrieval_sources": ["semantic_vector"],
                    "matched_query_terms": ["测试"],
                    "judgment": None,
                    "reviewer": None,
                    "rationale": None,
                    "reviewed_at": None,
                }
            )
        topics.append(
            {
                "topic_id": topic_id,
                "query": f"测试主题 {topic_number}",
                "stratum": "测试学科",
                "review_scope": "测试范围",
                "candidate_count": len(candidates),
                "candidates": candidates,
            }
        )
    return {
        "schema_version": "researchkg.retrieval_review_pool.v1",
        "retrieval_version": "researchkg.semantic_query.v2",
        "topics": topics,
        "judgment_scale": {
            "0": "not_relevant",
            "1": "partially_relevant",
            "2": "highly_relevant",
        },
    }


def _fill_reviews(path, reviewer: str) -> None:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        fields = reader.fieldnames
    for row in rows:
        row["judgment"] = "2" if row["pool_rank"] == "1" else "0"
        row["reviewer"] = reviewer
        row["rationale"] = "第一名直接相关，其余不相关。"
        row["reviewed_at"] = "2026-08-10T10:00:00+08:00"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_export_merge_and_evaluate_review_assignments(tmp_path) -> None:
    pool_path = tmp_path / "pool.json"
    pool_path.write_text(json.dumps(_pool(), ensure_ascii=False), encoding="utf-8")
    assignments_dir = tmp_path / "assignments"

    manifest = export_review_assignments(
        pool_path,
        assignments_dir,
        reviewer_ids=["甲", "乙"],
    )

    assert manifest["reviewer_count"] == 2
    assert sum(row["topic_count"] for row in manifest["reviewers"]) == 4
    assert sum(row["candidate_count"] for row in manifest["reviewers"]) == 12
    assigned_topic_ids = [
        topic_id
        for reviewer in manifest["reviewers"]
        for topic_id in reviewer["topic_ids"]
    ]
    assert len(assigned_topic_ids) == len(set(assigned_topic_ids)) == 4

    csv_paths = []
    for reviewer in manifest["reviewers"]:
        csv_path = assignments_dir / reviewer["filename"]
        assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
        _fill_reviews(csv_path, reviewer["reviewer"])
        csv_paths.append(csv_path)

    reviewed_pool, imported = merge_review_judgments(pool_path, csv_paths)
    metrics = evaluate_reviewed_pool(reviewed_pool, k=2)

    assert imported["imported_judgments"] == 12
    assert imported["review_coverage"] == 1.0
    assert metrics["evaluated_topics"] == 4
    assert metrics["incomplete_topics"] == []
    assert metrics["macro_metrics"] == {
        "precision_at_k": 0.5,
        "pooled_recall_at_k": 1.0,
        "reciprocal_rank": 1.0,
        "ndcg_at_k": 1.0,
    }


def test_import_rejects_invalid_judgment(tmp_path) -> None:
    pool_path = tmp_path / "pool.json"
    pool_path.write_text(json.dumps(_pool(), ensure_ascii=False), encoding="utf-8")
    assignments_dir = tmp_path / "assignments"
    manifest = export_review_assignments(
        pool_path,
        assignments_dir,
        reviewer_ids=["甲"],
    )
    csv_path = assignments_dir / manifest["reviewers"][0]["filename"]
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        fields = reader.fieldnames
    rows[0]["judgment"] = "3"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(ValueError, match="judgment must be 0, 1, or 2"):
        merge_review_judgments(pool_path, [csv_path])
