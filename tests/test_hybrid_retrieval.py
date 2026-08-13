from __future__ import annotations

import numpy as np

from entity_graph import build_entity_graph, write_entity_graph
from hybrid_retrieval import hybrid_related_papers
from semantic_index import SemanticPaperIndex, build_semantic_index


class FakeEncoder:
    model_name = "fake"
    model_revision = "fake-hybrid-v1"
    dimensions = 2

    def encode(self, texts: list[str]) -> np.ndarray:
        rows = []
        for text in texts:
            rows.append([1.0, 0.0] if "数字" in text or "平台" in text else [0.0, 1.0])
        return np.asarray(rows, dtype=np.float32)


def test_hybrid_retrieval_keeps_verified_citation_ahead_of_semantic_match(tmp_path) -> None:
    papers = [
        {
            "paper_id": "p:seed",
            "title": "数字平台治理",
            "abstract": "平台规则与公共治理。",
            "year": 2024,
            "references": ["p:cited"],
        },
        {
            "paper_id": "p:cited",
            "title": "古典社会理论",
            "abstract": "社会理论史。",
            "year": 2020,
        },
        {
            "paper_id": "p:semantic",
            "title": "数字经济监管",
            "abstract": "平台经济与监管机制。",
            "year": 2023,
        },
    ]
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    encoder = FakeEncoder()
    build_semantic_index(db_path, encoder=encoder, apply=True)
    index = SemanticPaperIndex(db_path, encoder=encoder)

    results = hybrid_related_papers(
        db_path, "p:seed", limit=2, semantic_index=index
    )

    assert results[0]["node_id"] == "p:cited"
    assert results[0]["verified_citation"] is True
    semantic = next(row for row in results if row["node_id"] == "p:semantic")
    assert "semantic" in semantic["retrieval_sources"]
    assert any(
        row["feature_type"] == "semantic_similarity"
        and row["assertion_boundary"] == "retrieval_evidence_not_lineage"
        for row in semantic["explanations"]
    )
