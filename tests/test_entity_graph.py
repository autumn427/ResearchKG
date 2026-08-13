from __future__ import annotations

import json
import sqlite3

from entity_graph import build_entity_graph, write_entity_graph


def test_entity_graph_deduplicates_entities_and_keeps_provenance(tmp_path):
    papers = [
        {
            "paper_id": "p:1",
            "title": "论文一",
            "year": 2025,
            "venue": "测试期刊",
            "keywords": ["知识图谱"],
            "raw": {
                "detail_url": "https://example.test/1",
                "authors": [{"name": "张三", "code": "zhangsan", "institution": "甲大学", "institution_code": "u1"}],
            },
        },
        {
            "paper_id": "p:2",
            "title": "论文二",
            "venue": "测试期刊",
            "keywords": ["知识图谱"],
            "references": ["p:1"],
            "raw": {
                "authors": [{"name": "张三", "code": "zhangsan", "institution": "甲大学", "institution_code": "u1"}],
            },
        },
    ]
    nodes, edges = build_entity_graph(papers)
    assert len(nodes) == 6
    assert len(edges) == 8
    assert sum(row["node_type"] == "author" for row in nodes) == 1
    affiliations = [row for row in edges if row["relation_type"] == "AFFILIATED_WITH"]
    assert len(affiliations) == 1
    assert affiliations[0]["properties"]["evidence_count"] == 2
    assert len(affiliations[0]["evidence"]) == 2
    assert sum(row["relation_type"] == "CITES" for row in edges) == 1

    summary = write_entity_graph(tmp_path, nodes, edges)
    assert summary["node_counts"]["paper"] == 2
    assert (tmp_path / "neo4j" / "nodes.csv").exists()
    assert "year:int" in (tmp_path / "neo4j" / "nodes.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    connection = sqlite3.connect(tmp_path / "graph.db")
    try:
        assert connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 6
        assert connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 8
    finally:
        connection.close()
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))["edges"] == 8


def test_entity_graph_only_links_high_confidence_non_unknown_profile_labels():
    papers = [{"paper_id": "p:1", "title": "论文", "raw": {}}]
    profiles = {
        "p:1": [
            {"dimension_id": "method", "label": "案例研究", "confidence": 0.8},
            {"dimension_id": "industry", "label": "unknown", "confidence": 1.0},
            {"dimension_id": "research_field", "label": "经济学", "confidence": 0.4},
        ]
    }
    nodes, edges = build_entity_graph(papers, profiles)
    assert sum(row["node_type"] == "method" for row in nodes) == 1
    assert sum(row["relation_type"] == "USES_METHOD" for row in edges) == 1


def test_no_code_namesakes_are_not_merged_before_resolution():
    papers = [
        {
            "paper_id": "p:one",
            "title": "论文一",
            "raw": {"authors": [{"name": "张伟", "institution": "甲大学"}]},
        },
        {
            "paper_id": "p:two",
            "title": "论文二",
            "raw": {"authors": [{"name": "张伟", "institution": "乙大学"}]},
        },
    ]

    nodes, _ = build_entity_graph(papers)
    authors = [row for row in nodes if row["node_type"] == "author"]
    assert len(authors) == 2
    assert {row["properties"]["identity_strategy"] for row in authors} == {
        "paper_scoped_name_hash"
    }
