from __future__ import annotations

import json
import sqlite3

from dimension_enrichment import (
    dimension_enrichment_status,
    enrich_paper_dimensions,
    extract_paper_dimensions,
)
from entity_graph import build_entity_graph, write_entity_graph


def _papers() -> list[dict]:
    return [
        {
            "paper_id": "paper:1",
            "title": "基于双重差分法的数字经济政策效应研究",
            "abstract": "本文开展实证研究，结果表明政策有效，并提出政策建议。",
            "year": 2024,
        },
        {
            "paper_id": "paper:2",
            "title": "历史制度主义视角下的教育治理",
            "abstract": "采用案例研究与深度访谈，讨论高等教育治理路径。",
            "year": 2023,
        },
    ]


def test_extract_dimensions_requires_explicit_cues_and_keeps_evidence() -> None:
    rows = extract_paper_dimensions(
        paper_id="paper:x",
        title="平台经济监管研究",
        abstract="采用问卷调查，并给出政策建议。",
    )
    labels = {(row["dimension_type"], row["label"]) for row in rows}
    assert ("method", "问卷调查") in labels
    assert ("industry", "数字经济与互联网") in labels
    assert ("innovation_type", "政策应用型贡献") in labels
    assert all(row["evidence_text"] and row["evidence_path"] for row in rows)
    assert not any(row["dimension_type"] == "research_school" for row in rows)


def test_venue_evidence_only_adds_broad_research_field() -> None:
    rows = extract_paper_dimensions(
        paper_id="paper:venue",
        title="一个没有显式学科词的标题",
        abstract="讨论若干基础问题。",
        venues=["心理学报"],
    )

    assert {(row["dimension_type"], row["label"]) for row in rows} == {
        ("research_field", "心理学")
    }
    assert rows[0]["evidence_path"] == "relations.PUBLISHED_IN.label"
    assert rows[0]["evidence_text"] == "心理学报"


def test_incremental_dimension_enrichment_is_auditable_and_removes_stale_edges(tmp_path) -> None:
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"

    preview = enrich_paper_dimensions(db_path)
    assert preview["applied"] is False
    assert preview["papers_scanned"] == 2
    assert preview["coverage_by_dimension"]["method"]["papers"] == 2

    applied = enrich_paper_dimensions(db_path, apply=True)
    assert applied["labels_written"] >= 8
    assert applied["edges_upserted"] == applied["labels_written"]
    status = dimension_enrichment_status(db_path)
    assert status["available"] is True
    assert {row["dimension_type"] for row in status["dimensions"]} >= {
        "method",
        "research_school",
        "industry",
        "innovation_type",
    }

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        evidence = connection.execute(
            """
            SELECT evidence_json,properties_json FROM edges
            WHERE relation_type='USES_METHOD' AND source_id='paper:1'
            """
        ).fetchone()
        assert evidence is not None
        evidence_json = json.loads(evidence["evidence_json"])
        properties = json.loads(evidence["properties_json"])
        assert evidence_json["evidence_text"]
        assert evidence_json["rule_id"] == "method.did"
        assert properties["content_sha256"]

        paper = connection.execute(
            "SELECT properties_json FROM nodes WHERE node_id='paper:1'"
        ).fetchone()
        paper_props = json.loads(paper["properties_json"])
        paper_props["abstract"] = "本文讨论一般政策问题。"
        connection.execute(
            "UPDATE nodes SET title=?,label=?,properties_json=? WHERE node_id='paper:1'",
            ("一般政策问题", "一般政策问题", json.dumps(paper_props, ensure_ascii=False)),
        )
        connection.commit()
    finally:
        connection.close()

    refreshed = enrich_paper_dimensions(db_path, paper_ids=["paper:1"], apply=True)
    assert refreshed["stale_edges_deleted"] >= 3
    connection = sqlite3.connect(db_path)
    try:
        assert connection.execute(
            """
            SELECT COUNT(*) FROM edges
            WHERE source_id='paper:1'
              AND json_extract(properties_json,'$.extractor')='dimension_enrichment'
            """
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM paper_dimension_labels WHERE paper_id='paper:1' AND status='stale'"
        ).fetchone()[0] >= 3
    finally:
        connection.close()
