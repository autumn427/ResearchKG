from __future__ import annotations

import sqlite3

import pytest

from entity_graph import build_entity_graph, search_entity_graph, write_entity_graph
from graph_connectivity import audit_entity_graph, find_related_papers, optimize_entity_database


def _papers() -> list[dict]:
    return [
        {
            "paper_id": "p:1",
            "title": "Knowledge graph retrieval for research",
            "abstract": "A graph retrieval method for scholarly documents.",
            "year": 2024,
            "venue": "Graph Journal",
            "keywords": ["knowledge graph"],
            "raw": {
                "authors": [
                    {
                        "name": "Alice",
                        "code": "alice",
                        "institution": "Graph University",
                        "institution_code": "graph-u",
                    }
                ]
            },
        },
        {
            "paper_id": "p:2",
            "title": "Explainable retrieval over knowledge graphs",
            "abstract": "Evidence-backed retrieval over a scholarly graph.",
            "year": 2025,
            "venue": "Graph Journal",
            "keywords": ["knowledge graph"],
            "raw": {
                "authors": [
                    {
                        "name": "Alice",
                        "code": "alice",
                        "institution": "Graph University",
                        "institution_code": "graph-u",
                    }
                ]
            },
        },
        {
            "paper_id": "p:3",
            "title": "Marine archive catalog",
            "abstract": "A catalog of historical marine records.",
            "year": 2023,
            "venue": "Archive Journal",
            "raw": {
                "authors": [
                    {
                        "name": "Bob",
                        "code": "bob",
                        "institution": "Archive Institute",
                        "institution_code": "archive-i",
                    }
                ]
            },
        },
    ]


def test_connectivity_audit_and_related_papers_are_explainable(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    summary = write_entity_graph(tmp_path, nodes, edges)

    assert summary["query_optimization"]["integrity_check"] == "ok"
    audit = audit_entity_graph(tmp_path / "graph.db")
    assert audit["integrity_check"] == "ok"
    assert audit["weak_connectivity"]["components"] == 2
    assert audit["weak_connectivity"]["largest_papers"] == 2
    assert audit["directed_structure"]["direct_paper_to_paper_edges"] == 0

    related = find_related_papers(tmp_path / "graph.db", "p:1", include_text=False)
    assert [row["node_id"] for row in related] == ["p:2"]
    relation_types = {
        explanation.get("relation_type")
        for explanation in related[0]["explanations"]
    }
    assert {"AUTHORED_BY", "AFFILIATED_WITH", "HAS_TOPIC", "PUBLISHED_IN"} <= relation_types
    assert related[0]["relatedness_score"] > 0

    if summary["query_optimization"]["paper_fts_enabled"]:
        related_with_text = find_related_papers(tmp_path / "graph.db", "p:1")
        assert any(
            explanation["feature_type"] == "lexical_similarity"
            for explanation in related_with_text[0]["explanations"]
        )


def test_database_optimization_is_idempotent_and_search_reports_full_degree(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)

    first = optimize_entity_database(tmp_path / "graph.db")
    second = optimize_entity_database(tmp_path / "graph.db")
    assert first["integrity_check"] == "ok"
    assert second["integrity_check"] == "ok"
    assert len(second["composite_indexes"]) == 3
    if second["paper_fts_enabled"]:
        assert second["paper_fts_rows"] == 3

    results = search_entity_graph(tmp_path / "graph.db", "Alice")
    assert results[0]["label"] == "Alice"
    assert results[0]["neighbor_count"] == 3
    assert sum(row["total"] for row in results[0]["neighbor_counts"]) == 3

    connection = sqlite3.connect(tmp_path / "graph.db")
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()


def test_lexical_ranking_downweights_generic_chinese_research_phrases(tmp_path):
    papers = [
        {
            "paper_id": "p:source",
            "title": "中国海洋碳中和价值实现机制研究",
            "abstract": "海洋碳汇、蓝碳生态产品和碳中和政策协同。",
            "venue": "Source Journal",
            "raw": {"authors": [{"name": "Source Author", "institution": "Source Institute"}]},
        },
        {
            "paper_id": "p:relevant",
            "title": "海洋碳汇与碳中和政策协同路径",
            "abstract": "分析蓝碳生态产品、海洋碳汇和双碳目标。",
            "venue": "Relevant Journal",
            "raw": {"authors": [{"name": "Relevant Author", "institution": "Relevant Institute"}]},
        },
        {
            "paper_id": "p:generic",
            "title": "档案价值实现机制研究",
            "abstract": "讨论档案信息资源规划和公共文化服务。",
            "venue": "Generic Journal",
            "raw": {"authors": [{"name": "Generic Author", "institution": "Generic Institute"}]},
        },
    ]
    nodes, edges = build_entity_graph(papers)
    summary = write_entity_graph(tmp_path, nodes, edges)
    if not summary["query_optimization"]["paper_fts_enabled"]:
        pytest.skip("SQLite FTS5 trigram tokenizer is unavailable")

    related = find_related_papers(tmp_path / "graph.db", "p:source", limit=3)
    assert related[0]["node_id"] == "p:relevant"
    assert related[0]["relatedness_score"] > next(
        (row["relatedness_score"] for row in related if row["node_id"] == "p:generic"),
        0.0,
    )


def test_direct_citation_neighbors_are_prioritized_with_direction_and_evidence(tmp_path):
    papers = _papers()
    papers[1]["references"] = ["p:1"]
    nodes, edges = build_entity_graph(papers)
    citation = next(edge for edge in edges if edge["relation_type"] == "CITES")
    citation["evidence"] = {
        "provenance": "zszwx_detail_reference_v1",
        "matches": [{"raw_reference": "[1] Knowledge graph retrieval for research."}],
    }
    citation["properties"] = {"resolution_method": "exact_title_in_reference"}
    write_entity_graph(tmp_path, nodes, edges)

    incoming = find_related_papers(tmp_path / "graph.db", "p:1", include_text=False)
    outgoing = find_related_papers(tmp_path / "graph.db", "p:2", include_text=False)
    assert incoming[0]["node_id"] == "p:2"
    assert incoming[0]["verified_citation"] is True
    assert incoming[0]["citation_directions"] == ["in"]
    assert outgoing[0]["node_id"] == "p:1"
    assert outgoing[0]["citation_directions"] == ["out"]
    citation_explanation = next(
        row for row in outgoing[0]["explanations"] if row["feature_type"] == "verified_citation"
    )
    assert citation_explanation["evidence"]["raw_reference"].startswith("[1]")
