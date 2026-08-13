from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from semantic_index import (
    DEFAULT_MODEL_PATH,
    SEMANTIC_QUERY_VERSION,
    SemanticPaperIndex,
    TextEncoder,
    fuse_query_candidates,
)


RETRIEVAL_REVIEW_POOL_VERSION = "researchkg.retrieval_review_pool.v1"


def _connect_read_only(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.execute("PRAGMA query_only = ON")
    connection.row_factory = sqlite3.Row
    return connection


def _load_topics(path: str | Path) -> list[dict[str, Any]]:
    topics: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line_number, line in enumerate(
        Path(path).read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        topic = json.loads(line)
        topic_id = str(topic.get("topic_id") or "").strip()
        query = " ".join(str(topic.get("query") or "").split())
        if not topic_id or not query:
            raise ValueError(f"Topic line {line_number} requires topic_id and query")
        if topic_id in seen:
            raise ValueError(f"Duplicate topic_id: {topic_id}")
        seen.add(topic_id)
        topics.append({**topic, "topic_id": topic_id, "query": query})
    if not topics:
        raise ValueError("At least one retrieval topic is required")
    return topics


def _existing_judgments(path: str | Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    if path is None or not Path(path).is_file():
        return {}
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    judgments: dict[tuple[str, str], dict[str, Any]] = {}
    for topic in payload.get("topics", []):
        topic_id = str(topic.get("topic_id") or "")
        for candidate in topic.get("candidates", []):
            if candidate.get("judgment") is None:
                continue
            node_id = str(candidate.get("node_id") or "")
            judgments[(topic_id, node_id)] = {
                key: candidate.get(key)
                for key in ("judgment", "reviewer", "rationale", "reviewed_at")
            }
    return judgments


def _paper_details(
    connection: sqlite3.Connection, node_ids: list[str]
) -> dict[str, dict[str, Any]]:
    if not node_ids:
        return {}
    placeholders = ",".join("?" for _ in node_ids)
    details: dict[str, dict[str, Any]] = {}
    for row in connection.execute(
        f"""
        SELECT node_id,title,label,year,source,source_url,properties_json
        FROM nodes
        WHERE node_type='paper' AND node_id IN ({placeholders})
        """,
        node_ids,
    ):
        properties = json.loads(row["properties_json"] or "{}")
        details[str(row["node_id"])] = {
            "title": row["title"] or row["label"],
            "abstract": str(properties.get("abstract") or ""),
            "year": row["year"],
            "source": row["source"],
            "source_url": row["source_url"],
        }
    return details


def build_retrieval_review_pool(
    db_path: str | Path,
    topics_path: str | Path,
    *,
    model_path: str | Path = DEFAULT_MODEL_PATH,
    encoder: TextEncoder | None = None,
    per_channel_limit: int = 10,
    minimum_candidates: int = 20,
    max_channel_limit: int = 40,
    existing_pool_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build an auditable candidate pool without assigning relevance labels."""

    channel_limit = max(1, int(per_channel_limit))
    minimum_pool_size = max(1, int(minimum_candidates))
    maximum_channel_limit = max(channel_limit, int(max_channel_limit))
    topics = _load_topics(topics_path)
    judgments = _existing_judgments(existing_pool_path)
    index = SemanticPaperIndex(db_path, model_path=model_path, encoder=encoder)
    connection = _connect_read_only(db_path)
    topic_outputs: list[dict[str, Any]] = []
    carried_judgments = 0
    try:
        for topic in topics:
            effective_channel_limit = channel_limit
            while True:
                channels = index.query_candidate_channels(
                    topic["query"],
                    limit=effective_channel_limit,
                    connection=connection,
                )
                unique_node_ids = {
                    str(row["node_id"])
                    for rows in channels.values()
                    for row in rows
                }
                if (
                    len(unique_node_ids) >= minimum_pool_size
                    or effective_channel_limit >= maximum_channel_limit
                ):
                    break
                effective_channel_limit = min(
                    maximum_channel_limit,
                    effective_channel_limit
                    + max(5, minimum_pool_size - len(unique_node_ids)),
                )
            candidate_limit = sum(len(rows) for rows in channels.values())
            ranked = fuse_query_candidates(
                channels["semantic_vector"],
                channels["lexical_fulltext"],
                channels["lexical_concept_terms"],
                limit=max(1, candidate_limit),
            )
            details = _paper_details(
                connection, [str(row["node_id"]) for row in ranked]
            )
            channel_ranks = {
                channel: {
                    str(row["node_id"]): rank
                    for rank, row in enumerate(rows, start=1)
                }
                for channel, rows in channels.items()
            }
            candidates = []
            for pool_rank, row in enumerate(ranked, start=1):
                node_id = str(row["node_id"])
                preserved = judgments.get((topic["topic_id"], node_id), {})
                if preserved:
                    carried_judgments += 1
                candidate_key = f"{topic['topic_id']}\0{node_id}".encode("utf-8")
                candidates.append(
                    {
                        "candidate_id": "retrieval-review:"
                        + hashlib.sha256(candidate_key).hexdigest()[:24],
                        "node_id": node_id,
                        "pool_rank": pool_rank,
                        **details.get(node_id, {}),
                        "channel_ranks": {
                            channel: ranks.get(node_id)
                            for channel, ranks in channel_ranks.items()
                        },
                        "query_score": row.get("query_score"),
                        "semantic_score": row.get("semantic_score"),
                        "term_score": row.get("term_score"),
                        "matched_query_terms": row.get("matched_query_terms", []),
                        "retrieval_sources": row.get("retrieval_sources", []),
                        "judgment": preserved.get("judgment"),
                        "reviewer": preserved.get("reviewer"),
                        "rationale": preserved.get("rationale"),
                        "reviewed_at": preserved.get("reviewed_at"),
                    }
                )
            topic_outputs.append(
                {
                    **topic,
                    "effective_channel_limit": effective_channel_limit,
                    "candidate_count": len(candidates),
                    "candidates": candidates,
                }
            )
    finally:
        connection.close()
    return {
        "schema_version": RETRIEVAL_REVIEW_POOL_VERSION,
        "retrieval_version": SEMANTIC_QUERY_VERSION,
        "topics_path": str(Path(topics_path)),
        "topics": topic_outputs,
        "topic_count": len(topic_outputs),
        "candidate_count": sum(
            topic["candidate_count"] for topic in topic_outputs
        ),
        "per_channel_limit": channel_limit,
        "minimum_candidates": minimum_pool_size,
        "max_channel_limit": maximum_channel_limit,
        "topics_below_minimum": [
            {
                "topic_id": topic["topic_id"],
                "candidate_count": topic["candidate_count"],
            }
            for topic in topic_outputs
            if topic["candidate_count"] < minimum_pool_size
        ],
        "carried_judgments": carried_judgments,
        "judgment_scale": {
            "0": "not_relevant",
            "1": "partially_relevant",
            "2": "highly_relevant",
        },
        "boundaries": [
            "This file is a review queue, not retrieval gold truth.",
            "Candidates are pooled from independent vector, full-text, and concept-term channels.",
            "A relevance judgment requires title/abstract review and a named reviewer.",
            "Regeneration preserves existing non-null judgments for unchanged topic-paper pairs.",
        ],
    }
