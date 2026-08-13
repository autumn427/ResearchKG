from __future__ import annotations

import json

import numpy as np

from entity_graph import build_entity_graph, write_entity_graph
from retrieval_evaluation_pool import build_retrieval_review_pool
from semantic_index import build_semantic_index


class FakeEncoder:
    model_name = "fake-review-encoder"
    model_revision = "fake-review-v1"
    dimensions = 2

    def encode(self, texts):
        rows = []
        for text in texts:
            if "数字" in text:
                rows.append([1.0, 0.1])
            elif "乡村" in text or "农村" in text:
                rows.append([0.1, 1.0])
            else:
                rows.append([0.5, 0.5])
        return np.asarray(rows, dtype=np.float32)


def test_retrieval_review_pool_is_auditable_and_preserves_judgments(tmp_path) -> None:
    papers = [
        {
            "paper_id": "p:digital",
            "title": "数字经济推动制造业升级",
            "abstract": "研究数字技术与制造业转型。",
            "year": 2024,
        },
        {
            "paper_id": "p:rural",
            "title": "乡村振兴与农村金融",
            "abstract": "讨论金融支农机制。",
            "year": 2023,
        },
        {
            "paper_id": "p:other",
            "title": "社会思想史",
            "abstract": "思想传统研究。",
            "year": 2020,
        },
    ]
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    encoder = FakeEncoder()
    build_semantic_index(db_path, encoder=encoder, apply=True)
    topics_path = tmp_path / "topics.jsonl"
    topics_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "topic_id": "topic.digital",
                        "query": "数字经济与制造业转型",
                        "stratum": "经济学",
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "topic_id": "topic.rural",
                        "query": "乡村振兴与农村金融",
                        "stratum": "经济学",
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    report = build_retrieval_review_pool(
        db_path,
        topics_path,
        encoder=encoder,
        per_channel_limit=2,
        minimum_candidates=2,
        max_channel_limit=2,
    )

    assert report["topic_count"] == 2
    assert report["candidate_count"] >= 2
    assert report["retrieval_version"] == "researchkg.semantic_query.v2"
    first = report["topics"][0]["candidates"][0]
    assert first["candidate_id"].startswith("retrieval-review:")
    assert first["title"]
    assert first["abstract"]
    assert set(first["channel_ranks"]) == {
        "semantic_vector",
        "lexical_fulltext",
        "lexical_concept_terms",
    }
    assert first["judgment"] is None

    first["judgment"] = 2
    first["reviewer"] = "reviewer-a"
    first["rationale"] = "题名与摘要均直接覆盖查询主题。"
    first["reviewed_at"] = "2026-08-10T00:00:00+08:00"
    existing_path = tmp_path / "pool.json"
    existing_path.write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8"
    )
    refreshed = build_retrieval_review_pool(
        db_path,
        topics_path,
        encoder=encoder,
        per_channel_limit=2,
        minimum_candidates=2,
        max_channel_limit=2,
        existing_pool_path=existing_path,
    )

    assert refreshed["carried_judgments"] == 1
    preserved = next(
        candidate
        for topic in refreshed["topics"]
        for candidate in topic["candidates"]
        if candidate["candidate_id"] == first["candidate_id"]
    )
    assert preserved["judgment"] == 2
    assert preserved["reviewer"] == "reviewer-a"
