from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from graph_connectivity import find_related_papers
from semantic_index import SemanticPaperIndex


HYBRID_RETRIEVAL_VERSION = "researchkg.hybrid_retrieval.v1"
RRF_K = 60


def hybrid_related_papers(
    db_path: str | Path,
    paper_id: str,
    limit: int = 10,
    *,
    include_text: bool = True,
    max_feature_degree: int = 2000,
    connection: sqlite3.Connection | None = None,
    semantic_index: SemanticPaperIndex | None = None,
) -> list[dict[str, Any]]:
    """Fuse graph/lexical and semantic candidates while keeping evidence types distinct."""

    if limit < 1:
        return []
    candidate_limit = max(20, limit * 3)
    graph_rows = find_related_papers(
        db_path,
        paper_id,
        candidate_limit if semantic_index is not None else limit,
        max_feature_degree=max_feature_degree,
        include_text=include_text,
        connection=connection,
    )
    if semantic_index is None:
        return graph_rows[:limit]

    semantic_rows = semantic_index.similar_papers(
        paper_id,
        limit=candidate_limit,
        connection=connection,
    )
    candidates: dict[str, dict[str, Any]] = {}
    for rank, row in enumerate(graph_rows, start=1):
        node_id = str(row["node_id"])
        record = {**row}
        record["retrieval_sources"] = ["graph_lexical"]
        record["graph_rank"] = rank
        record["semantic_rank"] = None
        record["hybrid_score"] = 1.0 / (RRF_K + rank)
        candidates[node_id] = record

    for rank, row in enumerate(semantic_rows, start=1):
        node_id = str(row["node_id"])
        semantic_score = float(row.get("semantic_score") or 0.0)
        record = candidates.get(node_id)
        if record is None:
            record = {
                **row,
                "relatedness_score": 0.0,
                "verified_citation": False,
                "citation_directions": [],
                "explanations": [],
                "retrieval_sources": [],
                "graph_rank": None,
                "hybrid_score": 0.0,
            }
            candidates[node_id] = record
        record["retrieval_sources"].append("semantic")
        record["semantic_rank"] = rank
        record["semantic_score"] = round(semantic_score, 6)
        record["hybrid_score"] += 0.85 / (RRF_K + rank)
        record["explanations"].append(
            {
                "feature_type": "semantic_similarity",
                "relation_type": None,
                "feature_id": row.get("semantic_model_revision"),
                "label": "标题与摘要向量相似",
                "semantic_score": round(semantic_score, 6),
                "contribution": round(0.85 / (RRF_K + rank), 6),
                "assertion_boundary": "retrieval_evidence_not_lineage",
            }
        )

    ranked = sorted(
        candidates.values(),
        key=lambda row: (
            -int(bool(row.get("verified_citation"))),
            -float(row.get("hybrid_score") or 0.0),
            -float(row.get("relatedness_score") or 0.0),
            str(row["node_id"]),
        ),
    )[:limit]
    for row in ranked:
        row["hybrid_score"] = round(float(row["hybrid_score"]), 8)
        row["retrieval_sources"] = sorted(set(row["retrieval_sources"]))
    return ranked


def hybrid_query_seeds(
    lexical_rows: list[dict[str, Any]],
    semantic_rows: list[dict[str, Any]],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Reciprocal-rank fusion for query-to-paper seed selection."""

    candidates: dict[str, dict[str, Any]] = {}
    for rank, row in enumerate(lexical_rows, start=1):
        record = {**row}
        record["seed_retrieval_sources"] = ["lexical"]
        record["seed_retrieval_score"] = 1.0 / (RRF_K + rank)
        record["lexical_rank"] = rank
        record["semantic_rank"] = None
        candidates[str(row["node_id"])] = record
    for rank, row in enumerate(semantic_rows, start=1):
        node_id = str(row["node_id"])
        record = candidates.get(node_id)
        if record is None:
            record = {
                **row,
                "seed_retrieval_sources": [],
                "seed_retrieval_score": 0.0,
                "lexical_rank": None,
            }
            candidates[node_id] = record
        record["seed_retrieval_sources"].append("semantic")
        record["semantic_rank"] = rank
        record["semantic_score"] = round(float(row.get("semantic_score") or 0.0), 6)
        record["seed_retrieval_score"] += 0.85 / (RRF_K + rank)
    ranked = sorted(
        candidates.values(),
        key=lambda row: (-float(row["seed_retrieval_score"]), str(row["node_id"])),
    )[:limit]
    for row in ranked:
        row["seed_retrieval_score"] = round(float(row["seed_retrieval_score"]), 8)
        row["seed_retrieval_sources"] = sorted(set(row["seed_retrieval_sources"]))
    return ranked
